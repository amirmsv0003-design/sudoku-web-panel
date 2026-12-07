"""Credentials, sessions, login rate-limiting and CSRF protection."""
from __future__ import annotations

import functools
import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path

from flask import jsonify, redirect, request, session, url_for

PBKDF2_ITERATIONS = 310_000
MAX_FAILS = 5
LOCK_SECONDS = 300


def _hash_password(password: str, salt_hex: str | None = None) -> tuple[str, str]:
    salt_hex = salt_hex or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), PBKDF2_ITERATIONS
    )
    return salt_hex, dk.hex()


def _verify_password(password: str, salt_hex: str, good_hex: str) -> bool:
    try:
        _, candidate = _hash_password(password, salt_hex)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(candidate, good_hex)


class AuthStore:
    """JSON file with a PBKDF2 password hash (never the plaintext)."""

    def __init__(self, path: Path, default_user: str, seed_password: str = "") -> None:
        self.path = path
        self.default_user = default_user
        self.seed_password = seed_password
        self._data: dict = {}
        self._load()

    def _load(self) -> None:
        if self.path.is_file():
            try:
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._data = {}
        if not self._data.get("username") or not self._data.get("hash"):
            self._bootstrap()

    def _bootstrap(self) -> None:
        password = self.seed_password or secrets.token_urlsafe(12)
        salt, digest = _hash_password(password)
        self._data = {
            "username": self.default_user,
            "salt": salt,
            "hash": digest,
            "created_at": int(time.time()),
            "seeded_plaintext": bool(self.seed_password),
        }
        self._save()
        if not self.seed_password:
            note = self.path.parent / "initial-credentials.txt"
            try:
                note.write_text(
                    f"username: {self.default_user}\npassword: {password}\n", encoding="utf-8"
                )
                note.chmod(0o600)
            except OSError:
                pass

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        tmp.replace(self.path)

    @property
    def username(self) -> str:
        return str(self._data.get("username") or self.default_user)

    def check(self, username: str, password: str) -> bool:
        user_ok = hmac.compare_digest(username.strip(), self.username)
        # Always run a verification to keep the timing similar.
        salt = str(self._data.get("salt") or "00")
        good = str(self._data.get("hash") or "00")
        pw_ok = _verify_password(password, salt, good)
        return user_ok and pw_ok

    def set_credentials(self, username: str, password: str) -> None:
        salt, digest = _hash_password(password)
        self._data.update(
            {"username": username.strip(), "salt": salt, "hash": digest, "seeded_plaintext": False}
        )
        self._save()
        note = self.path.parent / "initial-credentials.txt"
        try:
            note.unlink()
        except OSError:
            pass


class RateLimiter:
    """In-memory sliding-window limiter for failed logins."""

    def __init__(self) -> None:
        self._fails: dict[str, list[float]] = {}

    def _prune(self, key: str, now: float) -> list[float]:
        times = [ts for ts in self._fails.get(key, []) if now - ts < LOCK_SECONDS]
        if times:
            self._fails[key] = times
        else:
            self._fails.pop(key, None)
        return times

    def locked(self, key: str) -> bool:
        now = time.time()
        times = self._prune(key, now)
        return len(times) >= MAX_FAILS

    def fail(self, key: str) -> None:
        now = time.time()
        times = self._prune(key, now)
        times.append(now)
        self._fails[key] = times

    def reset(self, key: str) -> None:
        self._fails.pop(key, None)


def client_ip() -> str:
    return request.remote_addr or "?"


def new_session(username: str) -> None:
    session.clear()
    session["user"] = username
    session["login_at"] = int(time.time())
    session["last_seen"] = int(time.time())
    session["csrf"] = secrets.token_urlsafe(24)


def session_expired(idle_minutes: int) -> bool:
    now = int(time.time())
    login_at = session.get("login_at", 0)
    last_seen = session.get("last_seen", 0)
    if not login_at or not last_seen:
        return True
    if now - last_seen > idle_minutes * 60:
        return True
    if now - login_at > 24 * 3600:
        return True
    return False


def touch_session(idle_minutes: int) -> None:
    if session_expired(idle_minutes):
        session.clear()
    else:
        session["last_seen"] = int(time.time())


def current_user() -> str | None:
    return session.get("user")


def csrf_token() -> str:
    token = session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(24)
        session["csrf"] = token
    return token


def is_public_path(path: str) -> bool:
    return path in ("/login", "/static/css/app.css", "/static/js/app.js") or path.startswith(
        "/static/"
    )


def check_csrf() -> bool:
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return True
    expected = session.get("csrf") or ""
    provided = request.headers.get("X-CSRF-Token", "")
    return bool(expected) and hmac.compare_digest(expected, provided)


def require_login(app):
    """before_request hook enforcing auth + CSRF + idle timeout."""

    @app.before_request
    def _guard():  # noqa: ANN001
        path = request.path
        if path.startswith("/static/") or path == "/favicon.ico":
            return None
        if path == "/login":
            if current_user() and not session_expired(app.config["PANEL_IDLE_MINUTES"]):
                return redirect(url_for("pages.dashboard"))
            return None
        if path == "/api/login":
            if not check_csrf():
                return jsonify(ok=False, code="csrf", error="csrf token mismatch"), 403
            return None
        if not current_user():
            if path.startswith("/api/"):
                return jsonify(ok=False, code="unauthorized", error="unauthorized"), 401
            return redirect(url_for("pages.login"))
        if session_expired(app.config["PANEL_IDLE_MINUTES"]):
            session.clear()
            if path.startswith("/api/"):
                return jsonify(ok=False, code="expired", error="session expired"), 401
            return redirect(url_for("pages.login"))
        touch_session(app.config["PANEL_IDLE_MINUTES"])
        if not check_csrf():
            if path.startswith("/api/"):
                return jsonify(ok=False, code="csrf", error="csrf token mismatch"), 403
            return jsonify(ok=False, error="csrf"), 403
        return None
