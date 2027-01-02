"""Where Vercel finds the review page. On your own machine, use `kulp serve`."""

import sys
from pathlib import Path

# The host installs what the page needs, but perhaps not Kulp itself.
sys.path.insert(0, str(Path(__file__).parent / "src"))

from flask import Flask  # noqa: E402

from kulp.web.app import from_env  # noqa: E402


def _broken_app(message: str) -> Flask:
    app = Flask(__name__)

    @app.get("/health")
    def health():
        return {"ok": False, "error": message}, 503

    @app.route("/", defaults={"_path": ""})
    @app.route("/<path:_path>")
    def missing(_path):
        return message, 503

    return app


def _app() -> Flask:
    try:
        return from_env()
    except ValueError as error:
        return _broken_app(str(error))


app = _app()  # the host looks for this line, so it must stay at the top level