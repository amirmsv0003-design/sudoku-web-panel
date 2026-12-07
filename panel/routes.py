"""HTTP routes: HTML pages and the JSON API the SPA-ish frontend consumes."""
from __future__ import annotations

import re
import time

from flask import (
    Blueprint,
    current_app,
    g,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)

from .auth import (
    AuthStore,
    RateLimiter,
    client_ip,
    csrf_token,
    current_user,
    new_session,
)
from .i18n import t
from .sudoku_backend import (
    Backend,
    BackendError,
    NotInstalled,
    fmt_bytes,
    fmt_dbytes,
    fmt_rate,
    is_hex_key,
    is_nonneg_number,
    is_valid_port,
    month_reset_date,
)

pages_bp = Blueprint("pages", __name__)
api_bp = Blueprint("api", __name__)

_login_limiter = RateLimiter()
_activity_cache: dict = {"ts": 0.0, "data": {}}


def backend() -> Backend:
    return g.backend


def fail(message: str, code: str = "error", status: int = 400):
    return jsonify(ok=False, code=code, error=message), status


# ═══════════════════════════════════════════════════════════════════════════
# Pages
# ═══════════════════════════════════════════════════════════════════════════
@pages_bp.route("/login")
def login():
    return render_template("login.html")


@pages_bp.route("/")
def dashboard():
    return render_template("dashboard.html")


@pages_bp.route("/users")
def users():
    return render_template("users.html")


@pages_bp.route("/share")
def share():
    return render_template("share.html")


@pages_bp.route("/versions")
def versions():
    return render_template("versions.html")


@pages_bp.route("/service")
def service():
    return render_template("service.html")


@pages_bp.route("/settings")
def settings():
    return render_template("settings.html")


@pages_bp.route("/lang/<code>")
def set_lang(code: str):
    if code not in ("fa", "en"):
        code = "fa"
    resp = make_response(redirect(request.referrer or url_for("pages.dashboard")))
    resp.set_cookie("panel_lang", code, max_age=31536000, samesite="Lax")
    return resp


# ═══════════════════════════════════════════════════════════════════════════
# Auth
# ═══════════════════════════════════════════════════════════════════════════
@api_bp.route("/api/login", methods=["POST"])
def api_login():
    store: AuthStore = current_app.extensions["panel_auth"]
    data = request.get_json(silent=True) or {}
    username = str(data.get("username") or "")
    password = str(data.get("password") or "")
    lang = request.cookies.get("panel_lang") or "fa"

    key = f"{client_ip()}|{username.lower()}"
    if _login_limiter.locked(key) or _login_limiter.locked(client_ip()):
        return fail(t(lang, "login_locked"), code="locked", status=429)
    if not store.check(username, password):
        _login_limiter.fail(key)
        _login_limiter.fail(client_ip())
        return fail(t(lang, "login_failed"), code="bad_credentials", status=401)

    _login_limiter.reset(key)
    _login_limiter.reset(client_ip())
    new_session(store.username)
    resp = jsonify(ok=True, user=store.username)
    resp.set_cookie("panel_lang", lang, max_age=31536000, samesite="Lax")
    return resp


@api_bp.route("/api/logout", methods=["POST"])
def api_logout():
    from flask import session

    session.clear()
    return jsonify(ok=True)


# ═══════════════════════════════════════════════════════════════════════════
# Overview / live data
# ═══════════════════════════════════════════════════════════════════════════
def _api_hint(bk: Backend, api: dict | None) -> str | None:
    if not bk.controller_capable():
        return "hint_no_stats_kernel"
    if not bk.cfg_get("external_controller"):
        return "hint_stats_off"
    if not bk.svc_is_active():
        return "hint_service_stopped"
    if api is None:
        return "hint_api_down"
    return None


def _state_text(live: dict | None, blocked: bool) -> str:
    if blocked:
        return "blocked"
    if live:
        if live.get("exceeded"):
            return "exceeded"
        if int(live.get("conns") or 0) > 0:
            return "online"
        return "idle"
    return "active"


def _activity(bk: Backend) -> dict:
    now = time.time()
    if now - _activity_cache["ts"] < 60 and _activity_cache["data"] is not None:
        return _activity_cache["data"]
    data = bk.collect_activity()
    _activity_cache["ts"] = now
    _activity_cache["data"] = data
    return data


@api_bp.route("/api/overview")
def api_overview():
    bk = backend()
    if not bk.config_file.is_file():
        return jsonify(ok=True, installed=False)
    sampler = g.sampler
    live = sampler.formatted()
    try:
        cfg = bk.read_config()
    except BackendError as exc:
        return fail(str(exc), code="config_error", status=500)

    active = bk.svc_is_active()
    pid = bk.svc_pid()
    users = bk.users_of(cfg)
    blocked_n = sum(1 for u in users if u.get("blocked") is True)
    api = bk.api_fetch_users() if active else None
    warp = bk.warp_enabled()

    users_line: dict = {"count": len(users), "blocked": blocked_n, "capable": bk.users_capable()}
    if users:
        if api:
            users_line["online"] = int(api.get("active") or 0)
    elif bk.users_capable():
        users_line["whitelist_off"] = True

    traffic = None
    if api:
        traffic = {
            "up": int(api.get("up") or 0),
            "down": int(api.get("down") or 0),
            "up_text": fmt_rate(int(api.get("up") or 0)),
            "down_text": fmt_rate(int(api.get("down") or 0)),
            "month_used": int(api.get("used_sum") or 0),
            "month_used_text": fmt_dbytes(int(api.get("used_sum") or 0)),
        }

    port = cfg.get("local_port")
    return jsonify(
        ok=True,
        installed=True,
        running=active,
        pid=pid or 0,
        uptime=live["proc"].get("uptime", 0),
        mode="warp" if warp else "direct",
        listen=f"{bk.public_host() or ''}:{port}".lstrip(":"),
        port=port,
        kernel=bk.ver_get("SUDOKU_VERSION") or "?",
        singbox=bk.ver_get("SING_BOX_VERSION") if warp else "",
        resources={
            "cpu": live["proc"].get("cpu", 0),
            "rss": live["proc"].get("rss", 0),
            "rss_text": live["proc"].get("rss_text", "0 B"),
            "conns": live["conns"],
            "threads": live["proc"].get("threads", 0),
            "fds": live["proc"].get("fds", 0),
        },
        users=users_line,
        traffic=traffic,
        system=live["system"],
        dirty=bk.config_dirty(),
        stats_api=bool(bk.cfg_get("external_controller")),
        stats_hint=_api_hint(bk, api) if bk.users_capable() else None,
        controller_capable=bk.controller_capable(),
        dash_version=_dash_version(bk),
    )


def _dash_version(bk: Backend) -> str:
    try:
        text = bk.dash_bin.read_text(encoding="utf-8", errors="replace")[:4000]
        match = re.search(r'^DASH_VERSION="([^"]+)"', text, re.M)
        return match.group(1) if match else ""
    except OSError:
        return ""


@api_bp.route("/api/bandwidth")
def api_bandwidth():
    return jsonify(ok=True, **g.sampler.formatted())


# ═══════════════════════════════════════════════════════════════════════════
# Users
# ═══════════════════════════════════════════════════════════════════════════
def _users_payload(bk: Backend) -> dict:
    if not bk.config_file.is_file():
        return {"ok": True, "installed": False}
    capable = bk.users_capable()
    if not capable:
        return {"ok": True, "installed": True, "capable": False}

    cfg = bk.read_config()
    users = bk.users_of(cfg)
    dirty = bk.config_dirty()
    api = bk.api_fetch_users()
    activity = _activity(bk)
    api_by_name = {str(u.get("name") or ""): u for u in (api or {}).get("users", [])}

    rows = []
    for i, user in enumerate(users):
        alias = str(user.get("alias") or "")
        key = str(user.get("key") or "")
        bandwidth = user.get("bandwidth") or [0, 0]
        try:
            down = float(bandwidth[0] or 0)
            up = float(bandwidth[1] or 0)
        except (IndexError, TypeError, ValueError):
            down = up = 0.0
        try:
            data = float(user.get("data") or 0)
        except (TypeError, ValueError):
            data = 0.0

        live = None
        if api:
            if alias and alias in api_by_name:
                live = api_by_name[alias]
            elif not dirty and int(api.get("count") or 0) == len(users) and i < len(api["users"]):
                live = api["users"][i]

        act = activity.get(alias, {})
        used = int((live or {}).get("used") or 0)
        limit = int((live or {}).get("limit") or 0)
        if not limit and data > 0:
            limit = int(data * 1_000_000_000)
        rows.append(
            {
                "i": i,
                "alias": alias,
                "key_prefix": key[:8],
                "has_full_key": is_hex_key(key) and len(key) >= 64,
                "down": down,
                "up": up,
                "data": data,
                "blocked": user.get("blocked") is True,
                "state": _state_text(live, user.get("blocked") is True),
                "conns": int((live or {}).get("conns") or 0),
                "live_up": int((live or {}).get("up") or 0),
                "live_down": int((live or {}).get("down") or 0),
                "live_up_text": fmt_rate(int((live or {}).get("up") or 0)),
                "live_down_text": fmt_rate(int((live or {}).get("down") or 0)),
                "used": used,
                "used_text": fmt_dbytes(used),
                "limit": limit,
                "limit_text": fmt_dbytes(limit) if limit else "",
                "pct": (used * 100 // limit) if limit else 0,
                "up_total": int((live or {}).get("upTotal") or 0),
                "down_total": int((live or {}).get("downTotal") or 0),
                "sessions_24h": int(act.get("n") or 0),
                "quota_event": bool(act.get("q")),
                "last_seen": str(act.get("last") or ""),
            }
        )

    summary = None
    if api:
        summary = {
            "count": int(api.get("count") or 0),
            "active": int(api.get("active") or 0),
            "up": int(api.get("up") or 0),
            "down": int(api.get("down") or 0),
            "up_text": fmt_rate(int(api.get("up") or 0)),
            "down_text": fmt_rate(int(api.get("down") or 0)),
            "used_sum": int(api.get("used_sum") or 0),
            "used_sum_text": fmt_dbytes(int(api.get("used_sum") or 0)),
        }

    return {
        "ok": True,
        "installed": True,
        "capable": True,
        "users": rows,
        "summary": summary,
        "dirty": dirty,
        "api_enabled": bool(bk.cfg_get("external_controller")),
        "controller_capable": bk.controller_capable(),
        "hint": _api_hint(bk, api),
        "reset_date": month_reset_date(),
        "count": len(users),
        "blocked_count": sum(1 for u in users if u.get("blocked") is True),
    }


@api_bp.route("/api/users")
def api_users_list():
    try:
        return jsonify(_users_payload(backend()))
    except BackendError as exc:
        return fail(str(exc), code="backend", status=500)


def _num(data: dict, field: str, default: float = 0.0) -> float:
    value = data.get(field, default)
    if value in (None, ""):
        return default
    if not is_nonneg_number(str(value)):
        raise BackendError(f"invalid {field}")
    return float(value)


@api_bp.route("/api/users", methods=["POST"])
def api_user_add():
    bk = backend()
    data = request.get_json(silent=True) or {}
    try:
        alias = str(data.get("alias") or "").strip()
        key = str(data.get("key") or "").strip()
        down = _num(data, "down")
        up = _num(data, "up")
        quota = _num(data, "data")
        bk.add_user(alias, key, down, up, quota)
    except BackendError as exc:
        return fail(str(exc), code="backend")
    return jsonify(ok=True, dirty=bk.config_dirty())


@api_bp.route("/api/users/<int:index>/limits", methods=["POST"])
def api_user_limits(index: int):
    bk = backend()
    data = request.get_json(silent=True) or {}
    try:
        bk.edit_user_limits(index, _num(data, "down"), _num(data, "up"), _num(data, "data"))
    except BackendError as exc:
        return fail(str(exc), code="backend")
    return jsonify(ok=True, dirty=bk.config_dirty())


@api_bp.route("/api/users/<int:index>/block", methods=["POST"])
def api_user_block(index: int):
    bk = backend()
    try:
        bk.toggle_block(index)
    except BackendError as exc:
        return fail(str(exc), code="backend")
    return jsonify(ok=True, dirty=bk.config_dirty())


@api_bp.route("/api/users/<int:index>/delete", methods=["POST"])
def api_user_delete(index: int):
    bk = backend()
    try:
        bk.delete_user(index)
    except BackendError as exc:
        return fail(str(exc), code="backend")
    return jsonify(ok=True, dirty=bk.config_dirty())


@api_bp.route("/api/users/<int:index>/share", methods=["POST"])
def api_user_share(index: int):
    bk = backend()
    try:
        user = bk.user_by_index(index)
    except BackendError as exc:
        return fail(str(exc), code="backend", status=404)
    return _share_payload(bk, str(user.get("key") or ""), str(user.get("alias") or "sudoku"))


@api_bp.route("/api/users/apply", methods=["POST"])
def api_users_apply():
    bk = backend()
    try:
        bk.users_apply()
    except BackendError as exc:
        return fail(str(exc), code="backend", status=500)
    return jsonify(ok=True, dirty=bk.config_dirty())


@api_bp.route("/api/stats/enable", methods=["POST"])
def api_stats_enable():
    bk = backend()
    try:
        if not bk.controller_capable():
            raise BackendError("kernel has no stats API")
        if not bk.cfg_get("external_controller"):
            bk.api_enable()
        bk.svc_action("restart")
    except BackendError as exc:
        return fail(str(exc), code="backend", status=500)
    return jsonify(ok=True)


# ═══════════════════════════════════════════════════════════════════════════
# Share
# ═══════════════════════════════════════════════════════════════════════════
def _share_payload(bk: Backend, key: str, name: str) -> dict:
    if not is_hex_key(key) or len(key) < 64:
        return jsonify(ok=False, code="key_hash", error="hash-only key"), 400
    try:
        host = bk.public_host()
        if not host:
            return jsonify(ok=False, code="no_host", error="public host unknown"), 400
        link = bk.make_short_link(key)
        yaml_text = bk.subscription_yaml(key, name or "sudoku")
    except BackendError as exc:
        return fail(str(exc), code="backend", status=500)
    return jsonify(
        ok=True,
        link=link,
        yaml=yaml_text,
        server=f"{host}:{bk.cfg_get('local_port')}",
        name=name,
    )


@api_bp.route("/api/share")
def api_share():
    bk = backend()
    if not bk.config_file.is_file():
        return jsonify(ok=True, installed=False)
    target = request.args.get("user", "default")
    state = bk.export_state()
    if target in ("", "default"):
        key = state.get("AVAILABLE_PRIVATE_KEY", "")
        name = state.get("EXPORTED_SUBSCRIPTION_NODE_NAME") or "sudoku"
        if not key:
            return jsonify(ok=False, code="no_key", error="default key not found"), 400
        return _share_payload(bk, key, name)
    try:
        user = bk.user_by_index(int(target))
    except (BackendError, ValueError):
        return fail("no such user", code="backend", status=404)
    return _share_payload(bk, str(user.get("key") or ""), str(user.get("alias") or "sudoku"))


@api_bp.route("/api/subscription")
def api_subscription():
    bk = backend()
    if not bk.config_file.is_file():
        return jsonify(ok=True, installed=False)
    state = bk.export_state()
    key = state.get("AVAILABLE_PRIVATE_KEY", "")
    name = state.get("EXPORTED_SUBSCRIPTION_NODE_NAME") or "sudoku"
    if not key:
        return fail("default key not found", code="no_key", status=400)
    try:
        return jsonify(ok=True, content=bk.subscription_yaml(key, name))
    except BackendError as exc:
        return fail(str(exc), code="backend", status=500)


# ═══════════════════════════════════════════════════════════════════════════
# Versions / upgrade / rollback
# ═══════════════════════════════════════════════════════════════════════════
@api_bp.route("/api/versions")
def api_versions():
    bk = backend()
    if not bk.config_file.is_file():
        return jsonify(ok=True, installed=False)
    current = bk.ver_get("SUDOKU_VERSION")
    latest = bk.latest_tag()
    releases = bk.list_releases()
    warp = bk.warp_enabled()
    singbox = bk.ver_get("SING_BOX_VERSION")
    singbox_latest = bk.latest_tag("SUDOKU-ASCII/sudoku-sing-box") if warp else ""
    return jsonify(
        ok=True,
        installed=True,
        current=current,
        latest=latest,
        update_available=bool(latest and current and latest != current),
        releases=releases,
        backups=bk.list_backups(),
        users_capable=bk.users_capable(),
        controller_capable=bk.controller_capable(),
        warp=warp,
        singbox=singbox,
        singbox_latest=singbox_latest,
        singbox_update=bool(warp and singbox and singbox_latest and singbox != singbox_latest),
        dash_version=_dash_version(bk),
    )


@api_bp.route("/api/versions/upgrade", methods=["POST"])
def api_upgrade():
    bk = backend()
    data = request.get_json(silent=True) or {}
    tag = str(data.get("tag") or "").strip()
    try:
        cmd = bk.upgrade_cmd()
    except BackendError as exc:
        return fail(str(exc), code="backend", status=500)
    env = {"SUDOKU_VERSION": tag} if tag and tag != "latest" else None

    def job_fn(job):
        rc = g.jobs.run_cmd(job, cmd, env=env, timeout=2400)
        if rc != 0:
            raise BackendError(f"upgrade failed (exit {rc})")
        return {"rc": rc}

    job = g.jobs.submit("upgrade", job_fn)
    return jsonify(ok=True, job=job.id)


@api_bp.route("/api/versions/rollback", methods=["POST"])
def api_rollback():
    bk = backend()
    data = request.get_json(silent=True) or {}
    filename = str(data.get("file") or "")

    def job_fn(job):
        job.append(f"rolling back to {filename}")
        bk.do_rollback(filename)
        job.append("service restarted")
        return {"file": filename}

    job = g.jobs.submit("rollback", job_fn)
    return jsonify(ok=True, job=job.id)


# ═══════════════════════════════════════════════════════════════════════════
# Service / logs
# ═══════════════════════════════════════════════════════════════════════════
@api_bp.route("/api/service")
def api_service():
    bk = backend()
    if not bk.config_file.is_file():
        return jsonify(ok=True, installed=False)
    return jsonify(
        ok=True,
        installed=True,
        name=bk.svc_name(),
        init=bk.init_system,
        active=bk.svc_is_active(),
        pid=bk.svc_pid(),
        mode="warp" if bk.warp_enabled() else "direct",
        port=bk.cfg_get("local_port"),
        dirty=bk.config_dirty(),
    )


@api_bp.route("/api/service", methods=["POST"])
def api_service_action():
    bk = backend()
    data = request.get_json(silent=True) or {}
    action = str(data.get("action") or "")
    if action not in ("start", "stop", "restart"):
        return fail("unknown action", code="backend")
    try:
        bk.svc_action(action)
    except BackendError as exc:
        return fail(str(exc), code="backend", status=500)
    return jsonify(ok=True, active=bk.svc_is_active())


@api_bp.route("/api/logs")
def api_logs():
    bk = backend()
    if not bk.config_file.is_file():
        return jsonify(ok=True, installed=False)
    try:
        lines = int(request.args.get("lines") or 200)
    except ValueError:
        lines = 200
    lines = max(20, min(lines, 1000))
    return jsonify(ok=True, lines=bk.logs(lines), service=bk.svc_name())


# ═══════════════════════════════════════════════════════════════════════════
# Settings
# ═══════════════════════════════════════════════════════════════════════════
@api_bp.route("/api/settings")
def api_settings():
    bk = backend()
    settings = current_app.config["PANEL_SETTINGS"]
    from .config import APP_DIR

    installed = bk.config_file.is_file()
    return jsonify(
        ok=True,
        installed=installed,
        port=bk.cfg_get("local_port") if installed else None,
        warp=bk.warp_enabled() if installed else False,
        public_host=(bk.export_state().get("PUBLIC_HOST") or "") if installed else "",
        auto_host=bk.public_host() if installed else "",
        panel_domain=settings.domain,
        panel_port=settings.port,
        panel_url=settings.public_url(),
        panel_dir=str(APP_DIR),
        username=current_user(),
        users_capable=bk.users_capable() if installed else False,
        controller_capable=bk.controller_capable() if installed else False,
    )


@api_bp.route("/api/settings/port", methods=["POST"])
def api_settings_port():
    bk = backend()
    data = request.get_json(silent=True) or {}
    port = data.get("port")
    if not is_valid_port(str(port)):
        return fail("invalid port", code="validation")
    try:
        bk.change_port(int(port))
    except BackendError as exc:
        return fail(str(exc), code="backend", status=500)
    return jsonify(ok=True, port=bk.cfg_get("local_port"))


@api_bp.route("/api/settings/host", methods=["POST"])
def api_settings_host():
    bk = backend()
    data = request.get_json(silent=True) or {}
    try:
        bk.set_public_host(str(data.get("host") or ""))
    except BackendError as exc:
        return fail(str(exc), code="validation")
    return jsonify(ok=True, public_host=bk.export_state().get("PUBLIC_HOST", ""))


@api_bp.route("/api/settings/warp", methods=["POST"])
def api_settings_warp():
    bk = backend()
    try:
        cmd = bk.warp_toggle_cmd()
    except BackendError as exc:
        return fail(str(exc), code="backend", status=500)

    def job_fn(job):
        rc = g.jobs.run_cmd(job, cmd, timeout=1800)
        if rc != 0:
            raise BackendError(f"WARP toggle failed (exit {rc})")
        return {"rc": rc, "warp": bk.warp_enabled()}

    job = g.jobs.submit("warp", job_fn)
    return jsonify(ok=True, job=job.id)


@api_bp.route("/api/settings/password", methods=["POST"])
def api_settings_password():
    store: AuthStore = current_app.extensions["panel_auth"]
    data = request.get_json(silent=True) or {}
    current = str(data.get("current") or "")
    new = str(data.get("password") or "")
    username = str(data.get("username") or "").strip()
    lang = request.cookies.get("panel_lang") or "fa"

    if not store.check(current_user() or "", current):
        return fail(t(lang, "password_wrong"), code="validation")
    if len(new) < 8:
        return fail(t(lang, "password_short"), code="validation")
    if data.get("confirm") is not None and str(data.get("confirm")) != new:
        return fail(t(lang, "password_mismatch"), code="validation")
    store.set_credentials(username or current_user() or "admin", new)
    if username:
        from flask import session

        session["user"] = username
    return jsonify(ok=True)


# ═══════════════════════════════════════════════════════════════════════════
# Jobs
# ═══════════════════════════════════════════════════════════════════════════
@api_bp.route("/api/jobs/<job_id>")
def api_job(job_id: str):
    job = g.jobs.get(job_id)
    if not job:
        return fail("job not found", code="not_found", status=404)
    return jsonify(ok=True, job=job.snapshot())


@api_bp.route("/api/jobs")
def api_jobs():
    return jsonify(ok=True, jobs=g.jobs.recent())


@api_bp.route("/api/uninstall", methods=["POST"])
def api_uninstall():
    bk = backend()
    data = request.get_json(silent=True) or {}
    purge = bool(data.get("purge", True))
    remove_panel = bool(data.get("remove_panel", False))
    panel_dir = str(data.get("panel_dir") or "")

    def job_fn(job):
        notes = bk.uninstall(purge)
        for note in notes:
            job.append(note)
        if remove_panel and panel_dir and panel_dir.startswith("/"):
            job.append("removing the web panel…")
            import subprocess

            cmd = (
                "sleep 3; systemctl disable --now sudoku-web-panel 2>/dev/null; "
                f"rm -rf {panel_dir} /etc/sudoku/web-panel"
            )
            subprocess.Popen(["sh", "-c", cmd], start_new_session=True)
        return {"purge": purge, "notes": notes}

    job = g.jobs.submit("uninstall", job_fn)
    return jsonify(ok=True, job=job.id)
