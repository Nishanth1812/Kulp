"""The review page. It reads and writes the run table only, so it can be deployed without the agent's packages."""

import hmac
import math
import re
import secrets
from collections.abc import Callable
from functools import wraps

from flask import Flask, abort, redirect, render_template, request, session, url_for
from markupsafe import Markup

from kulp.models import COMMENT_LIMIT, Decision
from kulp.services.github import render_markdown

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


def diff_files(text: str) -> list[dict]:
    """A git diff as files, each with its lines as (kind, old line number, new line number, text)."""
    files, old, new, header = [], 0, 0, False
    for line in text.rstrip("\n").split("\n") if text else []:
        started = line.startswith("diff --git ")
        if started or not files:
            files.append({"name": line.rpartition(" b/")[2] if started else "", "lines": []})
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
    pace = min(160, 1500 // max(len(tested), 1))
    found = next((place for place, step in enumerate(tested) if step["sha"] == culprit), len(tested))
    steps = []
    for place, step in enumerate(tested):
        skipped = tested[place - 1]["back"] - step["back"] if place else 0
        gap = 1 + math.log2(max(skipped, 1)) if place else 0
        side = "culprit" if place == found else "before" if place < found else "after"
        steps.append({**step, "side": side, "gap": round(gap, 2), "delay": step["order"] * pace})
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
    if len(password) < 12:
        raise ValueError("KULP_WEB_PASSWORD must be at least 12 characters")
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
        return response

    def signed_in(view):
        @wraps(view)
        def guarded(run_id):
            if not session.get("signed_in"):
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

    # shortcut: no login rate limit, use a 20+ character random password; add a limiter if the page gets more users
    @app.route("/login", methods=["GET", "POST"])
    def login():
        after = request.args.get("next", "")
        if not re.fullmatch(r"/runs/[\w-]+", after):  # never send someone to another site
            after = ""
        wrong = False
        if request.method == "POST":
            if _same(request.form.get("password", ""), password):
                session.clear()
                session.update(signed_in=True, csrf=secrets.token_urlsafe(32))
                return redirect(after or url_for("login"))
            wrong = True
        return render_template("login.html", wrong=wrong), 401 if wrong else 200

    @app.get("/runs/<run_id>")
    @signed_in
    def show(run_id):
        return page(run_id)

    @app.post("/runs/<run_id>/decision")
    @signed_in
    def decide(run_id):
        if not _same(request.form.get("csrf", ""), session["csrf"]):
            abort(400)
        action = request.form.get("action")
        comment = request.form.get("comment", "").replace("\r\n", "\n")  # browsers send Windows line ends
        if action not in ("preview", "approve", "edit", "reject") or len(comment) > COMMENT_LIMIT:
            abort(400)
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
                resume(run_id)
        if not taken:
            return page(run_id, "This run has already been decided. Nothing was changed.", 409)
        return redirect(url_for("show", run_id=run_id), 303)

    return app
