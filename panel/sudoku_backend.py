"""Backend that mirrors the sudoku-dash (install.sh) logic in Python.

Everything that touches the system (config.json, systemd/OpenRC, the sudoku
binary, the internal stats API, GitHub releases) lives here so the Flask layer
stays thin.  Where a bash implementation is complex and already proven (the
WARP toggle), the installed ``sudoku-dash`` script is reused through its
``SUDOKU_DASH_SOURCE_ONLY`` hook.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import random
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

DASH_MARKER = "SUDOKU-DASH-MARKER"
DEFAULT_TEMPLATE_RULE_PROVIDERS = True


class BackendError(Exception):
    pass


class NotInstalled(BackendError):
    pass


# ── formatting (mirrors fmt_bytes / fmt_dbytes from the bash script) ─────────
UNITS = ["B", "KB", "MB", "GB", "TB", "PB"]


def fmt_bytes(value: int | float) -> str:
    b = int(value or 0)
    scaled = b * 100
    unit = 0
    while scaled >= 102400 and unit < 5:
        scaled //= 1024
        unit += 1
    if unit == 0:
        return f"{b} B"
    return f"{scaled // 100}.{scaled % 100:02d} {UNITS[unit]}"


def fmt_dbytes(value: int | float) -> str:
    """Decimal (1000-based) units — quotas are counted in 1 GB = 1e9 bytes."""
    b = int(value or 0)
    scaled = b * 100
    unit = 0
    while scaled >= 100000 and unit < 5:
        scaled //= 1000
        unit += 1
    if unit == 0:
        return f"{b} B"
    return f"{scaled // 100}.{scaled % 100:02d} {UNITS[unit]}"


def fmt_rate(value: int | float) -> str:
    return f"{fmt_bytes(value)}/s"


def fmt_mbps(value: int | float) -> str:
    bits = int(value or 0) * 8 * 10 // 1000000
    return f"{bits // 10}.{bits % 10} Mbps"


def fmt_duration(seconds: int) -> str:
    d, rem = divmod(int(seconds or 0), 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    if d:
        return f"{d}d {h}h {m}m"
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m"
    return f"{_}s"


def month_reset_date() -> str:
    now = time.localtime()
    if now.tm_mon == 12:
        return f"{now.tm_year + 1:04d}-01-01"
    return f"{now.tm_year:04d}-{now.tm_mon + 1:02d}-01"


# ── validators (mirror the bash validators) ──────────────────────────────────
def is_valid_port(value) -> bool:
    try:
        p = int(str(value))
    except (TypeError, ValueError):
        return False
    return 1 <= p <= 65535


def is_alias(value: str) -> bool:
    return bool(value) and len(value) <= 32 and '"' not in value and "\\" not in value and not any(
        ord(c) < 32 for c in value
    )


def is_hex_key(value: str) -> bool:
    if not value or not re.fullmatch(r"[0-9a-fA-F]+", value):
        return False
    return len(value) in (64, 128) or 8 <= len(value) <= 16


def is_nonneg_number(value) -> bool:
    try:
        float(str(value))
    except (TypeError, ValueError):
        return False
    return str(value).strip() != "" and float(str(value)) >= 0


def join_host_port(host: str, port) -> str:
    host = host or ""
    if not host:
        return f":{port}"
    if ":" in host and not host.startswith("["):
        return f"[{host}]:{port}"
    return f"{host}:{port}"


def _bash_q(value: str) -> str:
    """Approximate printf '%q' for export-state.env values."""
    if value == "":
        return "''"
    if re.fullmatch(r"[A-Za-z0-9_@%+=:,./-]+", value):
        return value
    return "'" + value.replace("'", "'\\''") + "'"


def parse_env_file(text: str) -> dict[str, str]:
    """Parse KEY=VALUE lines produced by bash (handles printf %q quoting)."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        if not line or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, _, raw = line.partition("=")
        key = key.strip()
        raw = raw.strip()
        if not key:
            continue
        if raw.startswith("$'") and raw.endswith("'"):
            body = raw[2:-1]
            body = (
                body.replace("\\n", "\n")
                .replace("\\t", "\t")
                .replace("\\\\", "\\")
                .replace("\\'", "'")
            )
            out[key] = body
            continue
        if len(raw) >= 2 and raw[0] == "'" and raw[-1] == "'":
            out[key] = raw[1:-1].replace("'\\''", "'")
            continue
        if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
            out[key] = raw[1:-1]
            continue
        # Unquoted: bash %q escapes special characters with backslashes.
        out[key] = re.sub(r"\\(.)", r"\1", raw)
    return out


# Default Mihomo template (identical to write_default_subscription_template).
SUBSCRIPTION_TEMPLATE = """mixed-port: 7890
allow-lan: false
mode: rule
log-level: info
ipv6: false
unified-delay: true

profile:
  store-selected: true

rule-providers:
  awavenue-ads:
    type: http
    behavior: classical
    format: yaml
    path: ./ruleset/awavenue-ads.yaml
    url: "https://gcore.jsdelivr.net/gh/TG-Twilight/AWAvenue-Ads-Rule@main/Filters/AWAvenue-Ads-Rule-Clash-Classical.yaml"
    interval: 86400
    proxy: DIRECT

  china-max-noip:
    type: http
    behavior: classical
    format: text
    path: ./ruleset/china-max-noip.list
    url: "https://fastly.jsdelivr.net/gh/blackmatrix7/ios_rule_script@master/rule/Clash/ChinaMaxNoIP/ChinaMaxNoIP.list"
    interval: 86400
    proxy: DIRECT

  chn-ipv4:
    type: http
    behavior: ipcidr
    format: yaml
    path: ./ruleset/chn-ipv4.yaml
    url: "https://fastly.jsdelivr.net/gh/fernvenue/chn-cidr-list@master/ipv4.yaml"
    interval: 86400
    proxy: DIRECT

  chn-ipv6:
    type: http
    behavior: ipcidr
    format: yaml
    path: ./ruleset/chn-ipv6.yaml
    url: "https://fastly.jsdelivr.net/gh/fernvenue/chn-cidr-list@master/ipv6.yaml"
    interval: 86400
    proxy: DIRECT

rules:
  - RULE-SET,awavenue-ads,REJECT
  - RULE-SET,china-max-noip,DIRECT
  - RULE-SET,chn-ipv4,DIRECT
  - RULE-SET,chn-ipv6,DIRECT
  - MATCH,Proxy
"""


class Backend:
    def __init__(self) -> None:
        env = os.environ
        self.install_dir = Path(env.get("SUDOKU_INSTALL_DIR", "/usr/local/bin"))
        self.config_dir = Path(env.get("SUDOKU_CONFIG_DIR", "/etc/sudoku"))
        self.config_file = self.config_dir / "config.json"
        self.versions_file = self.config_dir / "versions.env"
        self.export_state_file = self.config_dir / "export-state.env"
        self.backup_dir = self.config_dir / "backup"
        self.applied_file = self.config_dir / ".applied"
        self.systemd_dir = Path(env.get("SUDOKU_SYSTEMD_DIR", "/etc/systemd/system"))
        self.openrc_dir = Path(env.get("SUDOKU_OPENRC_DIR", "/etc/init.d"))
        self.log_dir = Path(env.get("SUDOKU_LOG_DIR", "/var/log"))
        self.sing_box_config_dir = Path(env.get("SUDOKU_SING_BOX_CONFIG_DIR", "/etc/sing-box"))
        self.sing_box_config_file = self.sing_box_config_dir / "sudoku-warp.json"
        self.sing_box_cache_dir = Path(env.get("SUDOKU_SING_BOX_CACHE_DIR", "/var/lib/sudoku-sing-box"))
        self.fallback_lib_dir = Path(env.get("SUDOKU_FALLBACK_LIB_DIR", "/usr/local/lib/sudoku-fallback"))
        self.service_name = "sudoku"
        self.sing_box_service_name = "sudoku-sing-box"
        self.fallback_service_name = "sudoku-fallback"
        self.dash_bin = self.install_dir / "sudoku-dash"
        self.sudoku_bin = self.install_dir / "sudoku"
        self.sing_box_bin = self.install_dir / "sudoku-sing-box"

        self.init_system = self._detect_init()
        self._probe_cache: dict = {"key": None, "users": False, "controller": False, "ts": 0.0}

    # ── environment / init system ────────────────────────────────────────────
    @staticmethod
    def _shell_env() -> dict:
        env = dict(os.environ)
        env["PATH"] = (
            "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:" + env.get("PATH", "")
        )
        env["LC_ALL"] = env.get("LC_ALL") or "C.UTF-8"
        return env

    def _detect_init(self) -> str:
        if os.environ.get("SUDOKU_INIT") == "openrc":
            return "openrc"
        if os.environ.get("SUDOKU_INIT") == "systemd":
            return "systemd"
        if shutil.which("rc-service") and not Path("/run/systemd/system").is_dir():
            return "openrc"
        return "systemd"

    def _run(self, cmd: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
        return subprocess.run(
            cmd, capture_output=True, text=True, errors="replace", env=self._shell_env(),
            timeout=timeout,
        )

    # ── install state ────────────────────────────────────────────────────────
    @property
    def installed(self) -> bool:
        return self.config_file.is_file() or self.sudoku_bin.is_file() or self._service_file_exists(
            self.service_name
        ) or self._service_file_exists(self.sing_box_service_name)

    def require_installed(self) -> None:
        if not self.config_file.is_file():
            raise NotInstalled("sudoku is not installed")

    def _service_file_exists(self, name: str) -> bool:
        return (
            (self.systemd_dir / f"{name}.service").is_file()
            or (self.openrc_dir / name).is_file()
            or Path(f"/lib/systemd/system/{name}.service").is_file()
            or Path(f"/usr/lib/systemd/system/{name}.service").is_file()
        )

    def warp_enabled(self) -> bool:
        return self._service_file_exists(self.sing_box_service_name) and self.sing_box_config_file.is_file()

    def service_name_now(self) -> str:
        return self.sing_box_service_name if self.warp_enabled() else self.service_name

    def core_bin(self) -> Path:
        return self.sing_box_bin if self.warp_enabled() else self.sudoku_bin

    # ── config.json ──────────────────────────────────────────────────────────
    def read_config(self) -> dict:
        try:
            return json.loads(self.config_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise NotInstalled("config not found") from None
        except (OSError, ValueError) as exc:
            raise BackendError(f"cannot read config: {exc}") from exc

    def cfg_get(self, path: str, default=None):
        """Tiny dotted-path getter, e.g. cfg_get('local_port')."""
        node = self.read_config()
        for part in path.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def cfg_edit(self, mutate) -> dict:
        """Atomic config edit validated with `sudoku -test` (mirrors cfg_edit)."""
        self.require_installed()
        original = self.read_config()
        edited = mutate(copy.deepcopy(original))
        tmp = self.config_dir / f".config.json.tmp.{os.getpid()}"
        backup = Path(str(self.config_file) + ".bak")
        text = json.dumps(edited, indent=2, ensure_ascii=False) + "\n"
        tmp.write_text(text, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        shutil.copy2(self.config_file, backup)
        tmp.replace(self.config_file)
        proc = self._run([str(self.sudoku_bin), "-c", str(self.config_file), "-test"])
        if proc.returncode != 0:
            shutil.copy2(backup, self.config_file)
            msg = (proc.stdout + proc.stderr).strip() or "config validation failed"
            raise BackendError(msg)
        return edited

    def config_dirty(self) -> bool:
        if not self.applied_file.is_file() or not self.config_file.is_file():
            return False
        try:
            applied = self.applied_file.read_text(encoding="utf-8").strip()
        except OSError:
            return False
        try:
            digest = hashlib.sha256(self.config_file.read_bytes()).hexdigest()
        except OSError:
            return False
        return applied != digest

    def mark_applied(self) -> None:
        try:
            digest = hashlib.sha256(self.config_file.read_bytes()).hexdigest()
            self.applied_file.write_text(digest + "\n", encoding="utf-8")
        except OSError:
            pass

    # ── versions.env / export-state.env ──────────────────────────────────────
    def ver_get(self, key: str) -> str:
        if not self.versions_file.is_file():
            return ""
        for line in self.versions_file.read_text(encoding="utf-8").splitlines():
            if line.startswith(f"{key}="):
                return line.partition("=")[2]
        return ""

    def ver_set(self, key: str, value: str) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        lines: list[str] = []
        if self.versions_file.is_file():
            lines = [
                ln for ln in self.versions_file.read_text(encoding="utf-8").splitlines()
                if not ln.startswith(f"{key}=")
            ]
        lines.append(f"{key}={value}")
        tmp = self.versions_file.with_suffix(".tmp")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(self.versions_file)

    def export_state(self) -> dict[str, str]:
        if not self.export_state_file.is_file():
            return {}
        try:
            return parse_env_file(self.export_state_file.read_text(encoding="utf-8"))
        except OSError:
            return {}

    def persist_export_state(self, **values) -> None:
        state = self.export_state()
        state.update({k: v for k, v in values.items() if v is not None})
        keys = [
            "AVAILABLE_PRIVATE_KEY",
            "MASTER_PUBLIC_KEY",
            "EXPORTED_CLIENT_PORT",
            "SHORT_LINK",
            "PUBLIC_HOST",
            "EXPORTED_SUBSCRIPTION_NODE_NAME",
            "EXPORTED_SUBSCRIPTION_OUTPUT_FILE",
        ]
        self.config_dir.mkdir(parents=True, exist_ok=True)
        body = "".join(f"{k}={_bash_q(state.get(k, ''))}\n" for k in keys)
        tmp = self.export_state_file.with_suffix(".tmp")
        tmp.write_text(body, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(self.export_state_file)

    # ── service control ──────────────────────────────────────────────────────
    def svc_name(self) -> str:
        return self.service_name_now()

    def svc_is_active(self) -> bool:
        name = self.svc_name()
        if self.init_system == "openrc":
            return self._run(["rc-service", name, "status"]).returncode == 0
        return self._run(["systemctl", "is-active", "--quiet", name]).returncode == 0

    def svc_action(self, action: str) -> None:
        name = self.svc_name()
        if action == "restart":
            if self.init_system == "openrc":
                proc = self._run(["rc-service", name, "restart"], timeout=90)
            else:
                self._run(["systemctl", "daemon-reload"])
                proc = self._run(["systemctl", "restart", name], timeout=90)
            if proc.returncode != 0:
                raise BackendError((proc.stdout + proc.stderr).strip() or "restart failed")
            port = self.cfg_get("local_port")
            if is_valid_port(port):
                self.wait_for_port(int(port), 12)
            self.mark_applied()
            return
        if action in ("start", "stop"):
            if self.init_system == "openrc":
                proc = self._run(["rc-service", name, action], timeout=60)
            else:
                if action == "start":
                    self._selinux_restore()
                proc = self._run(["systemctl", action, name], timeout=60)
            if proc.returncode != 0:
                raise BackendError((proc.stdout + proc.stderr).strip() or f"{action} failed")
            return
        raise BackendError(f"unknown action {action}")

    def svc_pid(self) -> int:
        name = self.svc_name()
        if self.init_system == "openrc":
            try:
                pid = int(Path(f"/run/{name}.pid").read_text().strip())
                return pid if pid > 0 else 0
            except (OSError, ValueError):
                return 0
        proc = self._run(["systemctl", "show", "-p", "MainPID", "--value", name])
        try:
            pid = int(proc.stdout.strip())
        except ValueError:
            return 0
        return pid if pid > 0 else 0

    def wait_for_port(self, port: int, attempts: int = 12) -> bool:
        for _ in range(attempts):
            if self.port_in_use(port):
                return True
            time.sleep(1)
        return False

    @staticmethod
    def port_in_use(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.4)
            return sock.connect_ex(("127.0.0.1", int(port))) == 0

    def _selinux_restore(self) -> None:
        if not shutil.which("restorecon"):
            return
        if not (shutil.which("selinuxenabled") or shutil.which("getenforce")):
            return
        for path in (
            self.sudoku_bin, self.sing_box_bin, self.install_dir / "sudoku-dash",
            self.config_dir, self.sing_box_config_dir,
        ):
            if path.exists():
                self._run(["restorecon", "-RF", str(path)])

    def logs(self, lines: int = 200) -> list[str]:
        name = self.svc_name()
        if self.init_system == "openrc":
            path = self.log_dir / f"{name}.log"
            try:
                content = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                return []
            return content[-lines:]
        proc = self._run(
            ["journalctl", "-u", name, "-n", str(lines), "--no-pager", "-o", "short-iso"],
            timeout=30,
        )
        return [ln[:400] for ln in proc.stdout.splitlines() if ln.strip()]

    # ── capability probes (mirror users_capable / controller_capable) ────────
    def users_capable(self) -> bool:
        return self._probe("users")

    def controller_capable(self) -> bool:
        return self._probe("controller")

    def _probe(self, which: str) -> bool:
        key = self._probe_key()
        now = time.time()
        if self._probe_cache["key"] == key and now - self._probe_cache["ts"] < 120:
            return bool(self._probe_cache[which])
        self._probe_cache = {"key": key, "users": False, "controller": False, "ts": now}

        if self.warp_enabled():
            tag = self.ver_get("SING_BOX_VERSION")
            self._probe_cache["users"] = self._version_ge_052(tag)
            self._probe_cache["controller"] = self._singbox_has_usage()
            return bool(self._probe_cache[which])

        if not (self.sudoku_bin.is_file() and self.config_file.is_file()):
            return False
        try:
            base = self.read_config()
        except BackendError:
            return False

        # users: a kernel with user control rejects an invalid user key.
        tmp = dict(base)
        tmp["users"] = [{"key": "zz"}]
        self._probe_cache["users"] = self._test_rejects(tmp, "users[")
        # controller: a kernel without the API rejects unknown fields.
        tmp2 = dict(base)
        tmp2["external_controller"] = "zz"
        self._probe_cache["controller"] = self._test_rejects(tmp2, "external_controller")
        return bool(self._probe_cache[which])

    def _test_rejects(self, candidate: dict, needle: str) -> bool:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
            json.dump(candidate, fh)
            path = fh.name
        try:
            proc = self._run([str(self.sudoku_bin), "-c", path, "-test"])
            out = (proc.stdout + proc.stderr) or ""
            return needle in out
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    @staticmethod
    def _version_ge_052(tag: str) -> bool:
        match = re.search(r"sudoku\.(\d+)\.(\d+)\.(\d+)", tag or "")
        if not match:
            return False
        ver = tuple(int(x) for x in match.groups())
        return ver >= (0, 5, 2)

    def _singbox_has_usage(self) -> bool:
        if not self.sing_box_bin.is_file():
            return False
        try:
            with open(self.sing_box_bin, "rb") as fh:
                return b"usage_file" in fh.read()
        except OSError:
            return False

    def _probe_key(self) -> str:
        parts = []
        for path in (self.config_file, self.sudoku_bin, self.sing_box_bin, self.versions_file):
            try:
                st = path.stat()
                parts.append(f"{path}:{st.st_mtime_ns}:{st.st_size}")
            except OSError:
                parts.append(f"{path}:x")
        return "|".join(parts)

    # ── internal stats API ───────────────────────────────────────────────────
    def api_endpoint(self) -> tuple[str, str]:
        """Return (base_url, secret) for the kernel's external_controller."""
        addr = str(self.cfg_get("external_controller") or "")
        secret = str(self.cfg_get("secret") or "")
        if not addr:
            return "", ""
        if addr.startswith(":"):
            addr = "127.0.0.1" + addr
        elif addr.startswith("0.0.0.0:"):
            addr = "127.0.0.1:" + addr[len("0.0.0.0:"):]
        elif addr.startswith("[::]:"):
            addr = "[::1]:" + addr[len("[::]:"):]
        return f"http://{addr}", secret

    @staticmethod
    def _http_get(url: str, secret: str = "", timeout: float = 2.0) -> str:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        if secret:
            req.add_header("Authorization", f"Bearer {secret}")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")

    def api_fetch_users(self) -> dict | None:
        if not self.svc_is_active():
            return None
        base, secret = self.api_endpoint()
        if not base:
            return None
        try:
            raw = self._http_get(f"{base}/users", secret)
            data = json.loads(raw)
        except (OSError, ValueError, urllib.error.URLError):
            return None
        if not isinstance(data.get("users"), list):
            return None
        data["used_sum"] = sum(int(u.get("used") or 0) for u in data["users"])
        return data

    def api_enable(self) -> None:
        """Loopback-only random port + random token (mirrors api_enable)."""
        service_port = int(self.cfg_get("local_port") or 0)
        port = 0
        for _ in range(8):
            candidate = random.randint(50001, 65535)
            if candidate != service_port and not self.port_in_use(candidate):
                port = candidate
                break
        if not port:
            raise BackendError("could not find a free port for the stats API")
        secret = secrets.token_hex(16)
        self.cfg_edit(
            lambda cfg: {**cfg, "external_controller": f"127.0.0.1:{port}", "secret": secret}
        )

    # ── users ────────────────────────────────────────────────────────────────
    @staticmethod
    def users_of(cfg: dict) -> list[dict]:
        users = cfg.get("users")
        return users if isinstance(users, list) else []

    def users_count(self) -> int:
        return len(self.users_of(self.read_config()))

    def user_by_index(self, index: int) -> dict:
        users = self.users_of(self.read_config())
        if index < 0 or index >= len(users):
            raise BackendError("no such user")
        return dict(users[index])

    def add_user(self, alias: str, key: str, down: float, up: float, data: float) -> None:
        if not is_alias(alias):
            raise BackendError("invalid alias")
        if user_exists(self.read_config(), alias=alias):
            raise BackendError("alias already exists")
        key = (key or "").strip().lower()
        if key and not is_hex_key(key):
            raise BackendError("invalid key")
        if key and user_exists(self.read_config(), key=key):
            raise BackendError("key already used by another user")
        if not key:
            key = self.generate_split_key()
        # First user turns the whitelist on: keep the install key working.
        if not self.users_of(self.read_config()):
            default_key = self.export_state().get("AVAILABLE_PRIVATE_KEY", "")
            if default_key:
                self.cfg_edit(lambda cfg: {**cfg, "users": [{"alias": "default", "key": default_key}]})
        bw = [float(down or 0), float(up or 0)]
        payload = {"alias": alias, "key": key}
        if bw[0] or bw[1]:
            payload["bandwidth"] = bw
        if float(data or 0) > 0:
            payload["data"] = float(data)

        def mutate(cfg: dict) -> dict:
            users = self.users_of(cfg)
            users.append(payload)
            cfg["users"] = users
            return cfg

        self.cfg_edit(mutate)

    def edit_user_limits(self, index: int, down: float, up: float, data: float) -> None:
        bw = [float(down or 0), float(up or 0)]

        def mutate(cfg: dict) -> dict:
            users = self.users_of(cfg)
            if index >= len(users):
                raise BackendError("no such user")
            user = dict(users[index])
            user.pop("bandwidth", None)
            user.pop("data", None)
            if bw[0] or bw[1]:
                user["bandwidth"] = bw
            if float(data or 0) > 0:
                user["data"] = float(data)
            users[index] = user
            cfg["users"] = users
            return cfg

        self.cfg_edit(mutate)

    def toggle_block(self, index: int) -> None:
        def mutate(cfg: dict) -> dict:
            users = self.users_of(cfg)
            if index >= len(users):
                raise BackendError("no such user")
            user = dict(users[index])
            if user.get("blocked") is True:
                user.pop("blocked", None)
            else:
                user["blocked"] = True
            users[index] = user
            cfg["users"] = users
            return cfg

        self.cfg_edit(mutate)

    def delete_user(self, index: int) -> None:
        def mutate(cfg: dict) -> dict:
            users = self.users_of(cfg)
            if index >= len(users):
                raise BackendError("no such user")
            del users[index]
            if users:
                cfg["users"] = users
            else:
                cfg.pop("users", None)
            return cfg

        self.cfg_edit(mutate)

    def users_apply(self) -> None:
        """Persist users into the WARP config (when needed) and restart."""
        if self.warp_enabled():
            self._sync_singbox_users()
            proc = self._run([str(self.sing_box_bin), "check", "-c", str(self.sing_box_config_file)])
            if proc.returncode != 0:
                raise BackendError((proc.stdout + proc.stderr).strip() or "sing-box check failed")
        self.svc_action("restart")

    def _sync_singbox_users(self) -> None:
        if not (self.sing_box_config_file.is_file() and self.config_file.is_file()):
            return
        cfg = self.read_config()
        sb = json.loads(self.sing_box_config_file.read_text(encoding="utf-8"))
        usage_supported = self._singbox_has_usage()
        usage = str(self.config_dir / "config.usage.json") if usage_supported else ""
        controller = str(cfg.get("external_controller") or "") if usage_supported else ""
        secret = str(cfg.get("secret") or "") if usage_supported else ""
        users = self.users_of(cfg)

        for inbound in sb.get("inbounds", []):
            if inbound.get("tag") != "sudoku-in":
                continue
            if users:
                inbound["users"] = users
            else:
                inbound.pop("users", None)
            if usage:
                inbound["usage_file"] = usage
            else:
                inbound.pop("usage_file", None)

        if controller:
            experimental = sb.get("experimental") or {}
            clash = {"external_controller": controller}
            if secret:
                clash["secret"] = secret
            experimental["clash_api"] = clash
            sb["experimental"] = experimental
        elif isinstance(sb.get("experimental"), dict):
            sb["experimental"].pop("clash_api", None)
            if not sb["experimental"]:
                sb.pop("experimental", None)

        tmp = self.sing_box_config_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(sb, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(self.sing_box_config_file)

    # ── per-user journal activity (last seen / 24h sessions) ─────────────────
    def collect_activity(self) -> dict[str, dict]:
        if self.init_system != "systemd":
            return {}
        proc = self._run(
            [
                "journalctl", "-u", self.svc_name(), "--since", "24 hours ago",
                "-o", "short-iso", "--no-pager", "-n", "5000",
            ],
            timeout=30,
        )
        out: dict[str, dict] = {}
        user_re = re.compile(r"\[User:([^\]]+)\]")
        inbound_re = re.compile(r"inbound Sudoku user (\S+) from")
        for line in proc.stdout.splitlines():
            low = line.lower()
            alias = None
            match = user_re.search(line)
            if match:
                alias = match.group(1)
                if "session start" in low:
                    pass
                else:
                    # counted below only for session starts, but keep last-seen
                    out.setdefault(alias, {"n": 0, "last": "", "q": 0})
                    out[alias]["last"] = line.split()[0] if line.split() else ""
                    continue
            else:
                match = inbound_re.search(line)
                if match:
                    alias = match.group(1)
                else:
                    continue
            entry = out.setdefault(alias, {"n": 0, "last": "", "q": 0})
            entry["n"] += 1
            entry["last"] = line.split()[0] if line.split() else ""
            if "quota" in low or "exceed" in low or "limit" in low:
                entry["q"] = 1
        return out

    # ── keys / share links ───────────────────────────────────────────────────
    def generate_keypair(self) -> tuple[str, str]:
        proc = self._run([str(self.sudoku_bin), "-keygen"], timeout=30)
        out = proc.stdout + proc.stderr
        priv = re.search(r"Available Private Key:\s*([0-9a-fA-F]+)", out)
        pub = re.search(r"Master Public Key:\s*([0-9a-fA-F]+)", out)
        if not priv or not pub:
            raise BackendError(out.strip() or "key generation failed")
        return priv.group(1), pub.group(1)

    def generate_split_key(self) -> str:
        master = self.export_state().get("AVAILABLE_PRIVATE_KEY", "")
        if not master:
            raise BackendError("master key not found (export-state.env)")
        proc = self._run(
            [str(self.sudoku_bin), "-keygen", "-more", master], timeout=30
        )
        out = proc.stdout + proc.stderr
        match = re.search(r"Split Private Key:\s*([0-9a-fA-F]+)", out)
        if not match:
            raise BackendError(out.strip() or "key generation failed")
        return match.group(1)

    def public_host(self) -> str:
        host = os.environ.get("SERVER_IP", "").strip()
        if host:
            return host
        host = self.export_state().get("PUBLIC_HOST", "").strip()
        if host:
            return host
        return self.detect_public_ip()

    @staticmethod
    def detect_public_ip() -> str:
        apis = [
            "https://api.ipify.org", "https://ifconfig.me", "https://icanhazip.com",
            "https://ipinfo.io/ip", "https://api.ip.sb/ip",
        ]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for api in apis:
            try:
                with opener.open(api, timeout=6) as resp:
                    value = resp.read().decode("utf-8", "replace").strip()
            except (OSError, urllib.error.URLError):
                continue
            if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", value) or re.fullmatch(r"[0-9a-fA-F:]+", value):
                return value
        return ""

    def client_port(self) -> int:
        raw = self.export_state().get("EXPORTED_CLIENT_PORT", "") or "10233"
        try:
            port = int(raw)
        except ValueError:
            port = 10233
        return port if is_valid_port(port) else 10233

    def make_short_link(self, key: str) -> str:
        host = self.public_host()
        if not host:
            raise BackendError("public host unknown")
        cfg = self.read_config()
        client_cfg = {
            "mode": "client",
            "transport": "tcp",
            "local_port": self.client_port(),
            "server_address": join_host_port(host, cfg.get("local_port")),
            "key": key,
            "aead": cfg.get("aead", "chacha20-poly1305"),
            "ascii": cfg.get("ascii", "up_ascii_down_entropy"),
            "padding_min": 5,
            "padding_max": 15,
            "custom_table": cfg.get("custom_table", ""),
            "enable_pure_downlink": False,
            "httpmask": {
                "disable": True,
                "mode": (cfg.get("httpmask") or {}).get("mode", "auto"),
                "tls": (cfg.get("httpmask") or {}).get("tls", False),
                "host": (cfg.get("httpmask") or {}).get("host", ""),
                "path_root": (cfg.get("httpmask") or {}).get("path_root", ""),
                "multiplex": (cfg.get("httpmask") or {}).get("multiplex", "on"),
            },
            "rule_urls": ["global"],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "client.json"
            path.write_text(json.dumps(client_cfg, indent=2), encoding="utf-8")
            proc = self._run(
                [str(self.sudoku_bin), "-c", str(path), "-export-link"], timeout=30
            )
        out = proc.stdout + proc.stderr
        links = re.findall(r"sudoku://\S+", out)
        if not links:
            raise BackendError(out.strip() or "share link generation failed")
        return links[-1]

    def node_yaml(self, key: str, name: str) -> str:
        cfg = self.read_config()
        mask = cfg.get("httpmask") or {}
        host = self.public_host()
        lines = [
            f'- name: "{yaml_escape(name)}"',
            "  type: sudoku",
            f'  server: "{yaml_escape(host)}"',
            f"  port: {cfg.get('local_port')}",
            f'  key: "{yaml_escape(key)}"',
            f"  aead-method: {cfg.get('aead', 'chacha20-poly1305')}",
            "  padding-min: 2",
            "  padding-max: 7",
            f"  table-type: {cfg.get('ascii', 'up_ascii_down_entropy')}",
        ]
        if cfg.get("custom_table"):
            lines.append(f"  custom-table: {cfg['custom_table']}")
        lines += [
            "  httpmask:",
            "    disable: true",
            f"    mode: {mask.get('mode', 'auto')}",
            f"    tls: {'true' if mask.get('tls') else 'false'}",
            f'    host: "{yaml_escape(mask.get("host", ""))}"',
            f'    multiplex: "{mask.get("multiplex", "on")}"',
            f'    path-root: "{yaml_escape(mask.get("path_root", ""))}"',
            "  enable-pure-downlink: false",
        ]
        return "\n".join(lines)

    def subscription_yaml(self, key: str, name: str) -> str:
        template = SUBSCRIPTION_TEMPLATE
        head: list[str] = []
        tail: list[str] = []
        found = False
        for line in template.splitlines():
            if not found and re.match(r"^(proxies:|proxy-groups:|rule-providers:)\s*$", line):
                found = True
            if not found:
                head.append(line)
            elif re.match(r"^rule-providers:\s*$", line):
                tail.append(line)
        if not tail:
            raise BackendError("subscription template is missing rule-providers")
        node = self.node_yaml(key, name)
        parts = [
            "\n".join(head),
            "",
            "proxies:",
            "\n".join("  " + ln for ln in node.splitlines()),
            "",
            "proxy-groups:",
            '  - name: Proxy',
            "    type: select",
            "    proxies:",
            f'      - "{yaml_escape(name)}"',
            "",
            "\n".join(tail),
        ]
        return "\n".join(parts) + "\n"

    # ── versions / upgrade / rollback ────────────────────────────────────────
    @staticmethod
    def _github(repo: str, path: str, timeout: float = 15.0) -> str:
        url = f"https://api.github.com/repos/{repo}/{path}"
        req = urllib.request.Request(
            url, headers={"Accept": "application/vnd.github+json", "User-Agent": "sudoku-panel"}
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")

    def latest_tag(self, repo: str = "SUDOKU-ASCII/sudoku") -> str:
        try:
            data = json.loads(self._github(repo, "releases/latest"))
            tag = data.get("tag_name") or ""
            if tag:
                return tag
        except (OSError, ValueError, urllib.error.URLError, urllib.error.HTTPError):
            pass
        # Fallback: follow the redirect of the web "latest" page.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            req = urllib.request.Request(
                f"https://github.com/{repo}/releases/latest",
                headers={"User-Agent": "sudoku-panel"},
            )
            with opener.open(req, timeout=10) as resp:
                final = resp.geturl()
            tag = final.rsplit("/", 1)[-1]
            return "" if tag in ("", "latest") else tag
        except (OSError, urllib.error.URLError):
            return ""

    def list_releases(self, repo: str = "SUDOKU-ASCII/sudoku", count: int = 12) -> list[dict]:
        try:
            data = json.loads(self._github(repo, f"releases?per_page={count}"))
        except (OSError, ValueError, urllib.error.URLError, urllib.error.HTTPError):
            return []
        out = []
        for item in data if isinstance(data, list) else []:
            out.append(
                {
                    "tag": item.get("tag_name", ""),
                    "prerelease": bool(item.get("prerelease")),
                    "date": (item.get("published_at") or "")[:10],
                }
            )
        return [r for r in out if r["tag"]]

    def list_backups(self) -> list[dict]:
        if not self.backup_dir.is_dir():
            return []
        out = []
        for path in sorted(self.backup_dir.glob("sudoku@*"), key=lambda p: p.stat().st_mtime, reverse=True):
            name = path.name
            rest = name[len("sudoku@"):]
            ver, _, ts = rest.partition("@")
            out.append({"file": name, "ver": ver, "ts": ts, "mtime": int(path.stat().st_mtime)})
        return out

    def do_rollback(self, filename: str) -> None:
        if not re.fullmatch(r"sudoku@[A-Za-z0-9._+-]+@\d+", filename):
            raise BackendError("invalid backup name")
        source = self.backup_dir / filename
        if not source.is_file():
            raise BackendError("backup not found")
        rest = filename[len("sudoku@"):]
        ver, _, _ts = rest.partition("@")
        dest = self.sudoku_bin
        tmp = Path(str(dest) + ".new")
        shutil.copy2(source, tmp)
        os.chmod(tmp, 0o755)
        tmp.replace(dest)
        self.ver_set("SUDOKU_VERSION", ver)
        self.svc_action("restart")

    def upgrade_cmd(self, tag: str = "") -> list[str]:
        if not self.dash_bin.is_file():
            raise BackendError("sudoku-dash not found; re-run the easy-install installer")
        return [str(self.dash_bin), "--upgrade"]

    def warp_toggle_cmd(self) -> list[str]:
        """Reuse the proven bash implementation through its source-only hook."""
        source = self.dash_bin if self.dash_bin.is_file() else None
        if source is None and self.config_file.is_file():
            # Fall back to any local copy of install.sh next to nothing else.
            source = None
        if source is None:
            raise BackendError("sudoku-dash not found; re-run the easy-install installer")
        script = (
            'export SUDOKU_DASH_SOURCE_ONLY=1 SUDOKU_YES=1;\n'
            f'source "{source}" || {{ echo "failed to source {source}"; exit 1; }};\n'
            "toggle_warp\n"
        )
        return ["bash", "-c", script]

    # ── settings changes ─────────────────────────────────────────────────────
    def change_port(self, new_port: int) -> None:
        new_port = int(new_port)
        if not is_valid_port(new_port):
            raise BackendError("invalid port")
        old_port = int(self.cfg_get("local_port") or 0)
        if new_port != old_port and self.port_in_use(new_port):
            raise BackendError(f"port {new_port} is already in use")
        if new_port == old_port:
            return
        self.cfg_edit(lambda cfg: {**cfg, "local_port": new_port})
        if self.warp_enabled() and self.sing_box_config_file.is_file():
            sb = json.loads(self.sing_box_config_file.read_text(encoding="utf-8"))
            for inbound in sb.get("inbounds", []):
                if inbound.get("tag") == "sudoku-in":
                    inbound["listen_port"] = new_port
            tmp = self.sing_box_config_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(sb, indent=2) + "\n", encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            tmp.replace(self.sing_box_config_file)
        self._remove_firewall(old_port)
        self._add_firewall(new_port)
        self.svc_action("restart")
        # Regenerate the default share link with the new port.
        default_key = self.export_state().get("AVAILABLE_PRIVATE_KEY", "")
        if default_key and self.public_host():
            try:
                self.persist_export_state(SHORT_LINK=self.make_short_link(default_key))
            except BackendError:
                pass

    def set_public_host(self, host: str) -> None:
        host = (host or "").strip()
        if not is_alias(host):
            raise BackendError("invalid host")
        self.persist_export_state(PUBLIC_HOST=host)

    def _add_firewall(self, port: int) -> None:
        if shutil.which("ufw"):
            status = self._run(["ufw", "status"])
            if "Status: active" in (status.stdout or ""):
                self._run(["ufw", "allow", f"{port}/tcp"])
        elif shutil.which("firewall-cmd"):
            active = self._run(
                ["systemctl", "is-active", "--quiet", "firewalld"]
            ) if self.init_system == "systemd" else None
            if active is None or active.returncode == 0:
                self._run(["firewall-cmd", "--permanent", f"--add-port={port}/tcp"])
                self._run(["firewall-cmd", "--reload"])

    def _remove_firewall(self, port: int) -> None:
        if not port:
            return
        if shutil.which("ufw"):
            status = self._run(["ufw", "status"])
            if "Status: active" in (status.stdout or ""):
                self._run(["ufw", "delete", "allow", f"{port}/tcp"])
        elif shutil.which("firewall-cmd"):
            self._run(["firewall-cmd", "--permanent", f"--remove-port={port}/tcp"])
            self._run(["firewall-cmd", "--reload"])

    # ── uninstall (mirrors do_uninstall) ─────────────────────────────────────
    def uninstall(self, purge: bool) -> list[str]:
        notes: list[str] = []
        port = int(self.cfg_get("local_port") or 0)
        units = [self.service_name, self.sing_box_service_name, self.fallback_service_name]
        if self.init_system == "openrc":
            for name in units:
                self._run(["rc-service", name, "stop"])
                self._run(["rc-update", "del", name, "default"])
                unit = self.openrc_dir / name
                if unit.is_file():
                    unit.unlink()
                log = self.log_dir / f"{name}.log"
                if log.is_file():
                    log.unlink()
        else:
            for name in units:
                self._run(["systemctl", "stop", name])
                self._run(["systemctl", "disable", name])
                for unit in (
                    self.systemd_dir / f"{name}.service",
                    Path(f"/lib/systemd/system/{name}.service"),
                    Path(f"/usr/lib/systemd/system/{name}.service"),
                ):
                    if unit.is_file():
                        try:
                            unit.unlink()
                        except OSError:
                            pass
                log = self.log_dir / f"{name}.log"
                if log.is_file():
                    try:
                        log.unlink()
                    except OSError:
                        pass
                logrotate = Path(f"/etc/logrotate.d/{name}")
                if logrotate.is_file():
                    try:
                        logrotate.unlink()
                    except OSError:
                        pass
            # Legacy helpers the installer cleans up too.
            for name in (
                "sudoku-subscription", "sudoku-acme-renew.timer",
                "sudoku-acme-renew.service", "sudoku-singbox-route",
            ):
                self._run(["systemctl", "stop", name])
                self._run(["systemctl", "disable", name])
                unit = self.systemd_dir / f"{name}.service"
                if unit.is_file():
                    try:
                        unit.unlink()
                    except OSError:
                        pass
            self._run(["systemctl", "daemon-reload"])

        if port:
            self._remove_firewall(port)

        for name in ("sudoku", "sudoku-sing-box"):
            path = self.install_dir / name
            if path.is_file():
                path.unlink()
                notes.append(f"removed {path}")
        if self.ver_get("WGCF_INSTALLED"):
            wgcf = self.install_dir / "wgcf"
            if wgcf.is_file():
                wgcf.unlink()
        if self.fallback_lib_dir.is_dir():
            shutil.rmtree(self.fallback_lib_dir, ignore_errors=True)
        if self.sing_box_cache_dir.is_dir():
            shutil.rmtree(self.sing_box_cache_dir, ignore_errors=True)
        if self.sing_box_config_file.is_file():
            self.sing_box_config_file.unlink()
        try:
            self.sing_box_config_dir.rmdir()
        except OSError:
            pass

        dash_link = self.install_dir / "dash"
        if dash_link.is_symlink() and dash_link.resolve() == self.dash_bin.resolve():
            dash_link.unlink()
        if self.dash_bin.is_file():
            self.dash_bin.unlink()

        if purge:
            if self.config_dir.is_dir():
                shutil.rmtree(self.config_dir, ignore_errors=True)
                notes.append(f"removed {self.config_dir}")
        else:
            if self.backup_dir.is_dir():
                shutil.rmtree(self.backup_dir, ignore_errors=True)
            notes.append(f"config kept in {self.config_dir}")
        return notes


def user_exists(cfg: dict, alias: str | None = None, key: str | None = None) -> bool:
    users = cfg.get("users") if isinstance(cfg.get("users"), list) else []
    if alias is not None:
        return any(u.get("alias") == alias for u in users)
    if key is not None:
        target = key.lower()
        return any(str(u.get("key") or "").lower() == target for u in users)
    return False


def yaml_escape(value: str) -> str:
    return (
        str(value or "")
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
    )
