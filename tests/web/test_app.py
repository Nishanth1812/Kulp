import re
import subprocess
import sys

import pytest

from kulp.deps import Deps
from kulp.models import Culprit, Decision, Fix, ReproTest, RunResult, RunState, Tried
from kulp.nodes.approve import publish_review
from kulp.web import app as web
from kulp.web.app import create_app, diff_files, from_env, trail
from tests.fixtures.fakes import MemoryStore, bug_report

PASSWORD, SECRET = "correct horse battery", "k" * 32
TESTED = [
    Tried(sha="eeee1111", subject="Release 1.0", verdict="good", back=9, order=1),
    Tried(sha="dddd2222", subject="Tidy", verdict="skip", back=5, order=2),
    Tried(sha="0123456789abcdef", subject="Rename separate()", verdict="bad", back=4, order=3),
    Tried(sha="ffff0000", subject="Newest", verdict="bad", back=0, order=0),
]


def a_run(**fields) -> RunState:
    """A finished run, as the review step would be given it."""
    return RunState(
        **{
            "run_id": "r",
            "issue_url": "https://github.com/o/r/issues/7",
            "head_sha": "abc123def456789",
            "status": "culprit_found",
            "report": bug_report(repo="o/r", issue_number=7, title="parse fails on leap days"),
            "test": ReproTest(path="tests/test_kulp_7.py", code="def test_leap():\n    parse('29-02')"),
            "head_run": RunResult(
                outcome="failed",
                exception_type="ValueError",
                message="ValueError: bad date",
                log_tail="E  Traceback here",
            ),
            "model": "tiny (groq)",
            "tested": TESTED,
            "culprit": Culprit(sha="0123456789abcdef", subject="Rename separate()", diff="-old line\n+new line"),
            "explanation": "It renamed the function but not its caller.",
            "fix": Fix(files={"a.py": "x"}, diff="@@ -1 +1 @@\n-x = 0\n+x = 1", source="model"),
            "test_after": RunResult(outcome="passed", log_tail="1 passed in 0.01s"),
            "suite_note": "the project's tests pass with the fix",
            **fields,
        }
    )


def stored(**fields) -> MemoryStore:
    store = MemoryStore()
    publish_review(a_run(**fields), Deps(None, None, None, None, store=store))
    return store


@pytest.fixture
def store():
    return stored()


@pytest.fixture
def resumed():
    return []


def rendered(text, repo):
    return f"<p>{repo} shows <em>{len(text)}</em></p>"


def client_for(store, resumed, preview=rendered):
    app = create_app(store, resumed.append, PASSWORD, SECRET, preview)
    app.testing = True
    return app.test_client()


@pytest.fixture
def client(store, resumed):
    return client_for(store, resumed)


def try_password(client, password, query=None, **options):
    """As a browser does it: read the form, then send it back with its token."""
    options.setdefault("base_url", "https://localhost")
    found = re.search(rb'name="csrf" value="([^"]+)"', client.get("/login", base_url=options["base_url"]).data)
    data = {"password": password, "csrf": found.group(1).decode() if found else ""}
    return client.post("/login", query_string=query, data=data, **options)


def sign_in(client):
    try_password(client, PASSWORD)
    return client


@pytest.fixture
def logged_in(client):
    return sign_in(client)


def get(client, path="/runs/r"):
    return client.get(path, base_url="https://localhost")


def decide(client, action="approve", comment="Looks right.", csrf=None, **extra):
    if csrf is None:
        csrf = re.search(rb'name="csrf" value="([^"]+)"', get(client).data).group(1).decode()
    data = {"action": action, "comment": comment, "csrf": csrf, **extra}
    return client.post("/runs/r/decision", data=data, base_url="https://localhost")


def test_logged_out_is_redirected_and_sees_nothing(client, store, resumed):
    response = get(client)
    assert response.status_code == 302 and response.location == "/login?next=/runs/r"
    assert b"leap" not in response.data
    posted = client.post("/runs/r/decision", data={"action": "approve", "comment": "x"})
    assert posted.status_code == 302 and store.get("r")["status"] == "awaiting_approval" and resumed == []


def test_signing_in_goes_back_to_the_run(client):
    response = try_password(client, PASSWORD, query={"next": "/runs/r"})
    assert response.status_code == 302 and response.location == "/runs/r"


@pytest.mark.parametrize("csrf", ["", "wrong"])
def test_another_site_cannot_fill_the_sign_in_counter(client, store, csrf):
    # With no cookie there is no token to match, and an empty one must not match either.
    assert client.post("/login", data={"password": "wrong", "csrf": csrf}).status_code == 400
    assert store.sign_ins == {}


def test_signing_out(logged_in):
    assert logged_in.post("/logout", data={"csrf": "wrong"}, base_url="https://localhost").status_code == 400
    token = re.search(rb'name="csrf" value="([^"]+)"', get(logged_in, "/login").data).group(1).decode()
    logged_in.post("/logout", data={"csrf": token}, base_url="https://localhost")
    assert get(logged_in).status_code == 302


def test_a_new_password_ends_the_old_sessions(logged_in, store, resumed):
    cookie = logged_in.get_cookie("session", domain="localhost").value
    changed = create_app(store, resumed.append, "another long password here", SECRET, rendered).test_client()
    changed.set_cookie("session", cookie, domain="localhost")
    assert get(changed).status_code == 302


def test_signed_in_lists_the_runs_waiting(logged_in):
    assert b'href="/runs/r"' in get(logged_in, "/login").data


@pytest.mark.parametrize("after", ["https://evil.example", "//evil.example", "/runs/r/../../x", "/login"])
def test_signing_in_never_goes_somewhere_else(client, after):
    response = try_password(client, PASSWORD, query={"next": after})
    assert response.location == "/login"


def test_the_bare_address_leads_to_the_sign_in_page(client):
    reply = client.get("/")
    assert (reply.status_code, reply.headers["Location"]) == (302, "/login")
    assert client.get("/nothing-here").status_code == 404  # only the bare address is passed on


def test_the_bare_address_tells_someone_signed_in_what_to_do(logged_in):
    assert "You are signed in" in logged_in.get("/", follow_redirects=True).get_data(as_text=True)


def test_signed_in_with_nowhere_to_go_says_what_to_do(logged_in):
    assert b"link Kulp printed" in get(logged_in, "/login").data


@pytest.mark.parametrize("password", ["wrong", "", "correct horse battery ", "pässwörd"])
def test_wrong_password_is_refused(client, password):
    response = try_password(client, password)
    assert response.status_code == 401 and b"not the password" in response.data
    assert get(client).status_code == 302


def test_the_session_cookie_is_locked_down(client):
    response = try_password(client, PASSWORD)
    cookie = response.headers["Set-Cookie"]
    assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=Lax" in cookie


@pytest.mark.parametrize("password,secret", [("short", SECRET), ("", SECRET), (PASSWORD, "short"), (PASSWORD, "")])
def test_a_weak_password_or_key_will_not_start(password, secret):
    with pytest.raises(ValueError, match="at least"):
        create_app(MemoryStore(), print, password, secret)


def guess(client, password, address="203.0.113.1", **options):
    return try_password(client, password, environ_base={"REMOTE_ADDR": address}, **options)


def test_too_many_guesses_are_refused_even_the_right_one(client):
    assert [guess(client, "wrong").status_code for _ in range(10)] == [401] * 10
    refused = guess(client, PASSWORD)
    assert refused.status_code == 429 and b"Too many tries" in refused.data and "Set-Cookie" not in refused.headers
    assert guess(client, PASSWORD, address="203.0.113.2").status_code == 302  # only that address is shut out


def test_signing_in_clears_the_count(client, store):
    for _ in range(2):
        for _ in range(9):
            guess(client, "wrong")
        assert guess(client, PASSWORD).status_code == 302
        client.delete_cookie("session", domain="localhost")  # signed out, to guess again
    assert store.sign_ins == {}


def approve_with(store, failure, action="approve"):
    def resume(run_id):
        raise failure

    app = create_app(store, resume, PASSWORD, SECRET, rendered)
    client = sign_in(app.test_client())
    extra = {"confirm_reject": "yes"} if action == "reject" else {}
    return decide(client, action, **extra)


def test_an_approval_that_cannot_be_passed_on_is_asked_again(store):
    response = approve_with(store, RuntimeError("GitHub request /repos/o/r/dispatches failed: HTTP Error 403"))
    page = response.get_data(as_text=True)
    assert response.status_code == 502 and "HTTP Error 403" in page and 'value="approve"' in page
    assert store.get("r")["status"] == "awaiting_approval" and store.get("r")["payload"]["comment"] == "Looks right."


def test_an_unexpected_failure_to_pass_it_on_shows_only_its_kind(store):
    response = approve_with(store, ValueError("Invalid header value b'Bearer secret'"))
    assert response.status_code == 502 and b"ValueError" in response.data and b"secret" not in response.data
    assert store.get("r")["status"] == "awaiting_approval"


def test_a_rejection_stands_even_if_it_cannot_be_passed_on(store):
    response = approve_with(store, RuntimeError("GitHub is down"), "reject")
    assert response.status_code == 303 and store.get("r")["status"] == "rejected"


HOSTED = {
    "DATABASE_URL": "postgres://db",
    "KULP_WEB_PASSWORD": PASSWORD + "\n",  # as pasted into a host's settings
    "KULP_SECRET_KEY": SECRET,
    "KULP_DISPATCH_REPO": "o/demo",
    "KULP_DISPATCH_TOKEN": "tok",
}


def test_the_hosted_page_passes_an_approval_to_the_workflow(monkeypatch, store):
    sent = []
    monkeypatch.setattr(web, "Store", lambda url: store)
    monkeypatch.setattr(web, "dispatch_resume", lambda *args: sent.append(args))
    client = from_env(HOSTED).test_client()
    proxied = {"X-Forwarded-For": "198.51.100.7", "X-Forwarded-Proto": "https"}
    try_password(client, "wrong", headers=proxied, base_url="http://localhost")
    assert store.sign_ins == {"198.51.100.7": 1}  # the visitor, not the host's own proxy
    assert decide(sign_in(client)).status_code == 303 and sent == [("o/demo", "tok", "r")]
    assert client.application.config["SESSION_COOKIE_SECURE"] is True


@pytest.mark.parametrize("name", list(HOSTED))
def test_the_hosted_page_will_not_start_half_set_up(name):
    with pytest.raises(ValueError, match=name):
        from_env(HOSTED | {name: " "})


def test_page_shows_test_culprit_results_and_fix(logged_in):
    response = get(logged_in)
    page = response.get_data(as_text=True)
    for wanted in (
        "o/r#7",
        "parse fails on leap days",
        "https://github.com/o/r/issues/7",
        "0123456789ab",
        "Rename separate()",
        "It renamed the function but not its caller.",
        "def test_leap():",
        "ValueError: bad date",
        "passed",
        "+x = 1",
        "The project&#39;s tests pass with the fix",
        "written by a model",
        "tiny (groq)",
        "E  Traceback here",
        "1 passed in 0.01s",
        'href="https://github.com/o/r/commit/ffff0000"',
        "4 of the 10 commits",
        "Release 1.0",
        '<label for="comment">',
        'maxlength="60000"',  # less than GitHub's limit, to leave room for what posting adds
        'value="approve"',
        'value="edit"',
        'value="reject"',
        'name="open_pr"',
    ):
        assert wanted in page, wanted
    assert page.index('value="edit"') < page.index('value="approve"')  # Enter must not approve
    assert response.headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]


def test_an_unsure_run_shows_why_and_offers_no_pull_request(resumed):
    store = stored(status="not_sure", reason="the test is flaky", culprit=None, explanation="", fix=None, tested=[],
                   test_after=None, suite_note="")  # fmt: skip
    page = get(sign_in(client_for(store, resumed))).get_data(as_text=True)
    assert "the test is flaky" in page and "def test_leap():" in page and 'name="open_pr"' not in page


def test_a_suspect_is_named_as_one(resumed):
    suspect = Culprit(sha="fedcba9876543210", subject="Move things", diff="+x")
    store = stored(status="not_sure", reason="cannot be undone", culprit=None, suspect=suspect, fix=None)
    page = get(sign_in(client_for(store, resumed))).get_data(as_text=True)
    assert "Suspect, not confirmed" in page and "fedcba987654" in page


def unfolded(page):
    """What is on the page without opening anything."""
    return re.sub(r"<details>.*?</details>", "", page, flags=re.S)


def words(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def test_the_page_tells_the_story_in_the_order_it_happened(logged_in):
    page = get(logged_in).get_data(as_text=True)
    steps = ("A test written from the issue", "Run on the latest code", "Where it started failing", "A fix, and what")
    assert [page.index(step) for step in steps] == sorted(page.index(step) for step in steps)
    shown = words(unfolded(page))
    assert "def test_leap():" in shown and "ValueError: bad date" in shown
    for wanted in ("eeee1111 Release 1.0 ✓ passes", "dddd2222 Tidy ? no clear answer",
                   "0123456789ab Rename separate() ✕ fails, broke it", "ffff0000 Newest ✕ fails"):  # fmt: skip
        assert wanted in shown, wanted
    for wanted in ("Just before 0123456789ab", "With 0123456789ab undone", "With the fix"):
        assert wanted in shown, wanted


def test_the_picture_of_the_search_has_a_key(logged_in):
    key = words(re.search(r'<ul class="key".*?</ul>', get(logged_in).get_data(as_text=True), re.S).group())
    assert key == "passes fails no clear answer the commit that broke it"


def test_an_unsure_run_claims_no_culprit_and_shows_no_empty_steps(resumed):
    store = stored(status="not_sure", reason="the test is flaky", culprit=None, explanation="", fix=None, tested=[],
                   test_after=None, suite_note="")  # fmt: skip
    page = words(get(sign_in(client_for(store, resumed))).get_data(as_text=True).split("<textarea")[0])
    assert "Not sure which commit broke it" in page and "the test is flaky" in page
    for unwanted in ("Where it started failing", "A fix, and what", "Just before", "undone"):
        assert unwanted not in page, unwanted


def test_a_suspect_is_never_said_to_have_broke_it(resumed):
    suspect = Culprit(sha="0123456789abcdef", subject="Move things", diff="+x")
    store = stored(status="not_sure", reason="cannot be undone", culprit=None, suspect=suspect, fix=None)
    page = words(get(sign_in(client_for(store, resumed))).get_data(as_text=True).split("<textarea")[0])
    assert "fails, suspect" in page and "broke it, suspect" not in page and "fails, broke it" not in page
    assert "Just before" not in page and "the suspect" in page


def test_code_is_shown_without_ligatures(logged_in):
    assert b"font-variant-ligatures: none" in get(logged_in).data  # or != may be drawn as one sign


def test_code_in_the_explanation_is_shown_as_code(resumed):
    page = get(sign_in(client_for(stored(explanation="Changed: `a.py:3` (<b>)"), resumed))).data
    assert b"Changed: <code>a.py:3</code> (&lt;b&gt;)" in page


def test_a_run_saved_before_evidence_was_recorded_still_shows(logged_in, store):
    for name in ("tested", "model", "evidence"):
        store.rows["r"]["payload"].pop(name, None)
    response = get(logged_in)
    assert response.status_code == 200 and b"commits tested" not in response.data.lower()


def test_the_trail_marks_the_culprit_and_which_side_each_commit_is_on():
    steps = trail([tried.model_dump() for tried in TESTED], "0123456789abcdef")
    assert [step["side"] for step in steps] == ["before", "before", "culprit", "after"]
    assert [step["verdict"] for step in steps] == ["good", "skip", "bad", "bad"]
    # Commits next to each other sit close; a long untested stretch is wider, but never by its full length.
    assert [step["gap"] for step in steps] == [0, 3.0, 1.0, 3.0]
    assert steps[3]["delay"] == 0 and steps[2]["delay"] == max(step["delay"] for step in steps)


def test_a_long_search_does_not_take_long_to_show():
    many = [Tried(sha=str(n), verdict="bad", back=99 - n, order=n).model_dump() for n in range(100)]
    assert max(step["delay"] for step in trail(many, "0")) <= 1500


def test_the_icon_is_served_to_anyone_and_allowed_by_the_page(client):
    page = client.get("/login", base_url="https://localhost")
    assert "img-src 'self'" in page.headers["Content-Security-Policy"] and b"/static/icon.svg" in page.data
    icon = client.get("/static/icon.svg", base_url="https://localhost")
    assert icon.status_code == 200 and icon.mimetype == "image/svg+xml"


DIFF = """diff --git a/pkg/a.py b/pkg/a.py
index 1..2 100644
--- a/pkg/a.py
+++ b/pkg/a.py
@@ -4,3 +4,3 @@ def f():
 same
--- a comment
+++ better
 end
diff --git a/new.py b/new.py
new file mode 100644
@@ -0,0 +1 @@
+x
\\ No newline at end of file
"""


def test_a_diff_is_split_into_files_with_line_numbers():
    first, second = diff_files(DIFF)
    assert (first["name"], second["name"]) == ("pkg/a.py", "new.py")
    assert first["lines"] == [
        ("hunk", "", "", "@@ -4,3 +4,3 @@ def f():"),
        ("", 4, 4, " same"),
        ("del", 5, "", "--- a comment"),
        ("add", "", 5, "+++ better"),
        ("", 6, 6, " end"),
    ]
    assert second["lines"][0] == ("hunk", "", "", "new file mode 100644")
    assert second["lines"][2] == ("add", "", 1, "+x") and second["lines"][3][0] == "hunk"


def test_a_diff_without_headers_still_shows():
    assert diff_files("+a\n-b") == [{"name": "", "lines": [("add", "", "", "+a"), ("del", "", "", "-b")]}]
    assert diff_files("") == []


def test_post_without_csrf_token_is_400(logged_in, store, resumed):
    for csrf in ("", "wrong", "wröng"):
        assert decide(logged_in, csrf=csrf).status_code == 400
    assert store.get("r")["status"] == "awaiting_approval" and resumed == []


@pytest.mark.parametrize("action,comment", [("delete", "x"), ("", "x"), ("approve", "x" * 60_001)])
def test_a_request_that_makes_no_sense_is_400(logged_in, store, resumed, action, comment):
    assert decide(logged_in, action, comment).status_code == 400
    assert store.get("r")["status"] == "awaiting_approval" and resumed == []


def test_approve_saves_edited_comment_and_resumes_once(logged_in, store, resumed):
    response = decide(logged_in, comment="Line one.\r\nLine two.")
    assert response.status_code == 303 and response.location == "/runs/r"
    row = store.get("r")
    assert row["status"] == "approved" and resumed == ["r"]
    assert row["decision"] == {"action": "approve", "comment": "Line one.\nLine two.", "open_pr": False}
    assert row["payload"]["comment"] == "Line one.\nLine two."
    page = get(logged_in).get_data(as_text=True)
    assert "Line one." in page and "kulp resume r" in page and "<textarea" not in page


def test_approve_can_ask_for_a_pull_request(logged_in, store):
    decide(logged_in, open_pr="on")
    assert store.get("r")["decision"]["open_pr"] is True


def test_an_empty_comment_cannot_be_approved(logged_in, store, resumed):
    response = decide(logged_in, comment="  \n ")
    assert response.status_code == 400 and b"comment is empty" in response.data
    assert store.get("r")["status"] == "awaiting_approval" and resumed == []


def test_second_approve_is_409_and_does_not_resume(logged_in, store, resumed):
    token = re.search(rb'name="csrf" value="([^"]+)"', get(logged_in).data).group(1).decode()
    decide(logged_in, csrf=token, comment="first")
    for action in ("approve", "reject", "edit"):
        extra = {"confirm_reject": "yes"} if action == "reject" else {}
        response = decide(logged_in, action, "second", csrf=token, **extra)
        assert response.status_code == 409 and b"already been decided" in response.data
    assert resumed == ["r"] and store.get("r")["payload"]["comment"] == "first"


def test_edit_saves_without_resuming(logged_in, store, resumed):
    assert decide(logged_in, "edit", "Reworded.").status_code == 303
    row = store.get("r")
    assert (row["status"], row["payload"]["comment"], row["decision"]) == ("awaiting_approval", "Reworded.", None)
    assert resumed == [] and "Reworded." in get(logged_in).get_data(as_text=True)


def decide_page(client, **data):
    token = re.search(rb'name="csrf" value="([^"]+)"', get(client).data).group(1).decode()
    return client.post("/runs/r/decision", data={"csrf": token, **data}, base_url="https://localhost")


def test_preview_shows_what_github_makes_of_it_and_decides_nothing(logged_in, store, resumed):
    before = store.get("r")["payload"]["comment"]
    response = decide_page(logged_in, action="preview", comment="a <b> c", open_pr="on")
    page = response.get_data(as_text=True)
    assert response.status_code == 200 and "<p>o/r shows <em>7</em></p>" in page
    assert ">a &lt;b&gt; c</textarea>" in page and 'name="open_pr" checked' in page  # nothing typed is lost
    assert store.get("r")["payload"]["comment"] == before and store.get("r")["status"] == "awaiting_approval"
    assert resumed == [] and "<em>" not in get(logged_in).get_data(as_text=True)


def test_a_preview_that_fails_keeps_what_was_typed(store, resumed):
    def down(text, repo):
        raise RuntimeError("GitHub request /markdown failed: <timed out>")

    response = decide_page(sign_in(client_for(store, resumed, down)), action="preview", comment="my words")
    page = response.get_data(as_text=True)
    assert response.status_code == 502 and "my words</textarea>" in page and "&lt;timed out&gt;" in page


def test_a_decided_run_has_no_preview(logged_in, store):
    token = re.search(rb'name="csrf" value="([^"]+)"', get(logged_in).data).group(1).decode()
    store.decide("r", Decision(action="reject", comment="no"))
    data = {"csrf": token, "action": "preview", "comment": "x"}
    response = logged_in.post("/runs/r/decision", data=data, base_url="https://localhost")
    assert response.status_code == 409 and b"<em>" not in response.data


def test_reject_is_recorded_and_the_run_is_finished(logged_in, store, resumed):
    assert decide(logged_in, "reject", "", confirm_reject="yes", open_pr="on").status_code == 303
    row = store.get("r")
    assert row["status"] == "rejected" and row["decision"]["open_pr"] is False and resumed == ["r"]
    assert b"Rejected" in get(logged_in).data


def test_a_failed_post_is_shown_with_its_reason_until_it_is_approved_again(logged_in, store):
    decide(logged_in)
    store.reopen("r", "GitHubError: 403 <b>no</b>")
    page = get(logged_in).get_data(as_text=True)
    assert "The last approval failed" in page and "403 &lt;b&gt;no&lt;/b&gt;" in page and "<textarea" in page
    decide(logged_in)
    assert b"The last approval failed" not in get(logged_in).data


def test_a_run_that_never_failed_shows_no_failure(logged_in):
    assert b"last approval failed" not in get(logged_in).data


def test_a_posted_run_links_to_the_comment(logged_in, store):
    store.decide("r", Decision(action="approve", comment="ok"))
    store.mark("r", "posted", "https://github.com/o/r/issues/7#issuecomment-1")
    assert b'href="https://github.com/o/r/issues/7#issuecomment-1"' in get(logged_in).data


def test_issue_text_is_escaped(resumed):
    bad = "<script>x</script>"
    store = stored(
        report=bug_report(repo="o/r", issue_number=7, title=bad),
        explanation=bad,
        culprit=Culprit(sha="a" * 40, subject=bad, diff="+" + bad),
        fix=Fix(files={}, diff="+" + bad, source="revert"),
        test=ReproTest(path=bad, code=bad),
    )
    page = get(sign_in(client_for(store, resumed))).data
    assert b"<script>x" not in page and b"&lt;script&gt;x" in page


def test_unknown_run_is_404(logged_in):
    assert get(logged_in, "/runs/nope").status_code == 404
    token = re.search(rb'name="csrf" value="([^"]+)"', get(logged_in).data).group(1).decode()
    data = {"action": "approve", "comment": "x", "csrf": token}
    assert logged_in.post("/runs/nope/decision", data=data, base_url="https://localhost").status_code == 404


def test_importing_app_does_not_load_agent_packages():
    code = (
        "import sys, kulp.web.app\n"
        "print([m for m in ('langgraph', 'openai', 'mcp', 'langfuse', 'psycopg_pool') if m in sys.modules])"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "[]"
