"""Flask application factory for the Sudoku web panel."""
from __future__ import annotations

import json

from flask import Flask, g

from .auth import csrf_token, require_login
from .config import Settings
from .i18n import STRINGS, t
from .jobs import Jobs
from .sampler import Sampler
from .sudoku_backend import Backend


def create_app(settings: Settings | None = None) -> Flask:
    settings = settings or Settings()

    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.secret_key = settings.secret_key
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["PANEL_IDLE_MINUTES"] = settings.idle_minutes
    app.config["PANEL_SETTINGS"] = settings
    app.config["JSON_SORT_KEYS"] = False

    backend = Backend()
    jobs = Jobs()
    sampler = Sampler(backend)

    app.extensions["panel_backend"] = backend
    app.extensions["panel_jobs"] = jobs
    app.extensions["panel_sampler"] = sampler

    from .auth import AuthStore

    app.extensions["panel_auth"] = AuthStore(
        settings.auth_file, settings.username, settings.password_seed
    )

    # ── i18n + CSRF context ──────────────────────────────────────────────────
    from .auth import current_user
    from flask import request

    def _lang() -> str:
        cookie = request.cookies.get("panel_lang")
        if cookie in ("fa", "en"):
            return cookie
        session_lang = None
        try:
            from flask import session as _session

            session_lang = _session.get("lang")
        except RuntimeError:
            session_lang = None
        return session_lang if session_lang in ("fa", "en") else settings.lang

    @app.context_processor
    def _ctx():  # noqa: ANN001
        lang = _lang()
        return {
            "t": lambda key, **fmt: t(lang, key, **fmt),
            "lang": lang,
            "lang_other": "en" if lang == "fa" else "fa",
            "csrf_token": csrf_token(),
            "current_user": current_user(),
            "t_json": json.dumps(STRINGS[lang], ensure_ascii=False),
            "dir": "rtl" if lang == "fa" else "ltr",
        }

    require_login(app)

    from .routes import api_bp, pages_bp

    app.register_blueprint(pages_bp)
    app.register_blueprint(api_bp)

    @app.errorhandler(404)
    def _not_found(_err):  # noqa: ANN001
        from flask import jsonify, redirect, request, url_for

        if request.path.startswith("/api/"):
            return jsonify(ok=False, code="not_found", error="not found"), 404
        return redirect(url_for("pages.dashboard"))

    @app.errorhandler(Exception)
    def _boom(err):  # noqa: ANN001
        from flask import jsonify, request

        code = getattr(err, "code", 500)
        if request.path.startswith("/api/") or request.method in (
            "POST", "PUT", "PATCH", "DELETE"
        ):
            message = str(err) if code != 500 else "internal error"
            return jsonify(ok=False, code="error", error=message), (code if code >= 400 else 500)
        return str(err), (code if isinstance(code, int) else 500)

    # Stash request-scoped helpers.
    @app.before_request
    def _load():  # noqa: ANN001
        g.backend = backend
        g.jobs = jobs
        g.sampler = sampler

    return app


def start_sampler(app: Flask) -> None:
    sampler: Sampler = app.extensions["panel_sampler"]
    if not sampler.is_alive():
        sampler.start()
