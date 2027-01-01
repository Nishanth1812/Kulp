"""The review page. It reads and writes the run table only, so it can be deployed without the agent's packages."""

import hmac
import ipaddress
import logging
import math
import os
import re
import secrets
from collections.abc import Callable, Mapping
from functools import partial, wraps

from flask import Flask, abort, redirect, render_template, request, session, url_for
from markupsafe import Markup
from werkzeug.middleware.proxy_fix import ProxyFix

from kulp.models import COMMENT_LIMIT, Decision
from kulp.services.github import dispatch_resume, render_markdown
from kulp.services.store import Store

log = logging.getLogger(__name__)

SIGN_IN_TRIES = 10  # from one address in 15 minutes
HOSTED = ("DATABASE_URL", "KULP_WEB_PASSWORD", "KULP_SECRET_KEY", "KULP_DISPATCH_REPO", "KULP_DISPATCH_TOKEN")

HEADERS = {
    # No scripts, nothing from elsewhere, and nobody may put the Approve button inside their own page.
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    ),
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}

HUNK = re.compile(r"@@ -(\d+)(?:,\d+)? \+(\d+)")


def _same(given: str, expected: str) -> bool:
    """Compared in constant time, so that a guess learns nothing from how long it took."""
    return hmac.compare_digest(given.encode(), expected.encode())


def _auth_token(secret_key: str, password: str) -> str:
    return hmac.new(secret_key.encode(), password.encode(), "sha256").hexdigest()


def _dispatch_uncertain(error: Exception) -> bool:
    """True when GitHub may have accepted a resume signal but did not answer in time."""
    text = str(error).lower()
    return "timed out" in text or "timeout" in text


def _address(given: str) -> str:
    """One spelling for each address, so that an IPv6 one cannot be counted twice."""
    try:
        return ipaddress.ip_address(given).compressed
    except ValueError:
        return given


def _file_name(header: str) -> str:
    """The path a "diff --git" line is about. Twice the same unless renamed, so it may itself hold " b/"."""
    names = header.removeprefix("diff --git ")
    middle = len(names) // 2
    if names[:2] == "a/" and names[middle + 1 : middle + 3] == "b/" and names[2:middle] == names[middle + 3 :]:
        return names[middle + 3 :]
    return names.rpartition(" b/")[2]


def diff_files(text: str) -> list[dict]:
    """A git diff as files, each with its lines as (kind, old line number, new line number, text)."""
    files, old, new, header = [], 0, 0, False
    for line in text.replace("\r\n", "\n").rstrip("\n").split("\n") if text else []:
        started = line.startswith("diff --git ")
        if started or not files:
            files.append({"name": _file_name(line) if started else "", "lines": []})
            header = started
            if started:
                continue
        lines = files[-1]["lines"]
        if hunk := HUNK.match(line):
            old, new, header = int(hunk[1]), int(hunk[2]), False
            lines.append(("hunk", "", "", line))
        elif header:  # between the file's name and its first change
            if not line.startswith(("index ", "--- ", "+++ ")):
                lines.append(("hunk", "", "", line))
        elif line.startswith("\\"):  # "No newline at end of file"
            lines.append(("hunk", "", "", line))
        else:
            kind = {"+": "add", "-": "del"}.get(line[:1], "")
            lines.append((kind, "" if kind == "add" else old or "", "" if kind == "del" else new or "", line))
            old += bool(old) and kind != "add"  # 0 means the diff never said where it is
            new += bool(new) and kind != "del"
    return files


def trail(tested: list[dict], culprit: str) -> list[dict]:
    """The tested commits, oldest first, with where each is drawn.

    `gap` is the room before it: it grows with the commits skipped, but slowly, so a long history still fits.
    `delay` (ms) shows them in the order they were tested.
    """
    tested = [step for step in tested if {"sha", "back", "order", "verdict"} <= step.keys()]
    pace = min(160, 1500 // max(len(tested), 1))
    found = next((place for place, step in enumerate(tested) if step["sha"] == culprit), len(tested))
    steps = []
    for place, step in enumerate(tested):
        skipped = tested[place - 1]["back"] - step["back"] if place else 0
        gap = 1 + math.log2(max(skipped, 1)) if place else 0
        side = "culprit" if place == found else "before" if place < found else "after"
        verdict = step["verdict"] if step["verdict"] in ("good", "bad") else "skip"
        steps.append({**step, "verdict": verdict, "side": side, "gap": round(gap, 2), "delay": step["order"] * pace})
    return steps


def create_app(
    store,
    resume: Callable[[str], None],
    password: str,
    secret_key: str,
    preview: Callable[[str, str], str] = render_markdown,
) -> Flask:
    """`store` is a Store; `resume` carries a decided run on, and must not make the request wait.

    `preview` turns (comment, repository) into the HTML GitHub would show. It goes on the page as it is.
    """
    if len(password) < 20:
        raise ValueError("KULP_WEB_PASSWORD must be at least 20 characters")
    if len(secret_key) < 32:  # whoever can guess it can sign themselves in
        raise ValueError("KULP_SECRET_KEY must be at least 32 characters")
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secret_key,
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        MAX_CONTENT_LENGTH=1_000_000,
        MAX_FORM_MEMORY_SIZE=1_000_000,
    )

    app.jinja_env.globals["comment_limit"] = COMMENT_LIMIT
    app.jinja_env.filters.update(diff_files=diff_files, trail=trail)

    @app.after_request
    def harden(response):
        response.headers.update(HEADERS)
        if request.path.startswith("/static/"):  # the icon holds nothing, so let the browser keep it
            response.headers.pop("Cache-Control")
        return response

    def authed() -> bool:
        return session.get("signed_in") and _same(session.get("auth", ""), _auth_token(secret_key, password))

    def signed_in(view):
        @wraps(view)
        def guarded(run_id):
            if not authed():
                return redirect(url_for("login", next=url_for("show", run_id=run_id)))
            return view(run_id)

        return guarded

    def page(run_id: str, message: str = "", status: int = 200, **draft):
        row = store.get(run_id) or abort(404)
        return render_template("run.html", row=row, run=row["payload"], message=message, draft=draft), status

    def previewed(run_id: str, repo: str, comment: str):
        draft, status = {"comment": comment, "open_pr": "open_pr" in request.form}, 200
        try:
            draft["html"] = Markup(preview(comment, repo) if comment.strip() else "<p>Nothing to preview.</p>")
        except RuntimeError as error:
            draft["problem"], status = str(error), 502
        return page(run_id, status=status, **draft)

    @app.get("/")
    def home():
        return redirect(url_for("login"))

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.route("/login", methods=["GET", "POST"])
    def login():
        after = request.args.get("next", "")
        if not re.fullmatch(r"/runs/[\w-]+", after):  # never send someone to another site
            after = ""
        problem, status = "", 200
        if request.method == "GET" and not authed():
            session.setdefault("login_csrf", secrets.token_urlsafe(32))
        if request.method == "POST":
            # Without this another site could fill the counter and lock the maintainer out.
            expected = session.get("login_csrf")
            if not expected or not _same(request.form.get("csrf", ""), expected):
                abort(400)
            address = _address(request.remote_addr or "")
            if store.sign_in_tries(address) > SIGN_IN_TRIES:  # counted first, and the password is not even looked at
                problem, status = "Too many tries. Wait 15 minutes, then try again.", 429
            elif _same(request.form.get("password", ""), password):
                store.forget_sign_ins(address)
                session.clear()
                session.update(
                    signed_in=True,
                    auth=_auth_token(secret_key, password),
                    csrf=secrets.token_urlsafe(32),
                )
                log.info("Signed in from %s", address)
                return redirect(after or url_for("login"))
            else:
                log.info("Failed sign-in from %s", address)
                problem, status = "That is not the password.", 401
        runs = store.waiting() if authed() else []
        return render_template("login.html", problem=problem, signed_in=authed(), runs=runs), status

    @app.post("/logout")
    def logout():
        if authed() and not _same(request.form.get("csrf", ""), session.get("csrf", "")):
            abort(400)
        if authed():
            session.clear()
        return redirect(url_for("login"))

    @app.get("/runs/<run_id>")
    @signed_in
    def show(run_id):
        return page(run_id)

    @app.post("/runs/<run_id>/decision")
    @signed_in
    def decide(run_id):
        if not _same(request.form.get("csrf", ""), session.get("csrf", "")):
            abort(400)
        action = request.form.get("action")
        comment = request.form.get("comment", "").replace("\r\n", "\n")  # browsers send Windows line ends
        if action not in ("preview", "approve", "edit", "reject") or len(comment) > COMMENT_LIMIT:
            abort(400)
        if action == "reject" and "confirm_reject" not in request.form:
            return page(run_id, "Check the box to confirm a rejection.", 400)
        row = store.get(run_id) or abort(404)
        if action == "preview" and row["status"] == "awaiting_approval":
            return previewed(run_id, row["payload"]["repo"], comment)
        if action == "approve" and not comment.strip():
            return page(run_id, "Nothing was approved: the comment is empty.", 400)
        taken = action != "preview" and store.save_comment(run_id, comment)
        if taken and action != "edit":
            open_pr = action == "approve" and "open_pr" in request.form
            taken = store.decide(run_id, Decision(action=action, comment=comment, open_pr=open_pr))
            if taken:
                log.info("Run %s decision %s", run_id, action)
                try:
                    resume(run_id)
                except Exception as error:  # nobody will post it unless it is approved again
                    log.warning("Run %s was not carried on: %s", run_id, type(error).__name__)
                    if action == "approve":  # a rejection stands, and needs nothing posted
                        if _dispatch_uncertain(error):
                            return page(
                                run_id,
                                "GitHub did not answer in time. The resume job may still start: reload in a minute.",
                                502,
                            )
                        # our own errors are safe to show; any other may quote a header, and so the token
                        store.reopen(run_id, str(error) if isinstance(error, RuntimeError) else type(error).__name__)
                        return page(run_id, status=502)
        if not taken:
            return page(run_id, "This run has already been decided. Nothing was changed.", 409)
        return redirect(url_for("show", run_id=run_id), 303)

    return app


def from_env(env: Mapping[str, str] = os.environ) -> Flask:
    """The hosted page. An approval is carried on by a GitHub Actions job, not in this process."""
    if missing := [name for name in HOSTED if not env.get(name, "").strip()]:
        raise ValueError(f"Set {', '.join(missing)}")
    logging.basicConfig(level=logging.INFO)
    url, password, key, repo, token = (env[name].strip() for name in HOSTED)
    resume = partial(dispatch_resume, repo, token)
    app = create_app(Store(url), resume, password, key, partial(render_markdown, token=token))
    # One proxy, the host's, says who is really asking. Behind none, anyone could claim any address.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
    return app
