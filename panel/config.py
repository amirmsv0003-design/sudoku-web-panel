"""Environment-driven settings for the Sudoku web panel."""
from __future__ import annotations

import os
import secrets
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def default_state_dir() -> str:
    if os.name == "posix":
        try:
            if os.geteuid() == 0:
                return "/etc/sudoku/web-panel"
        except AttributeError:
            pass
    return str(APP_DIR / ".state")


class Settings:
    def __init__(self) -> None:
        self.host = os.environ.get("PANEL_HOST", "").strip() or "0.0.0.0"
        self.port = _env_int("PANEL_PORT", 8443)
        self.domain = os.environ.get("PANEL_DOMAIN", "").strip()
        self.lang = os.environ.get("PANEL_LANG", "fa").strip().lower()
        if self.lang not in ("fa", "en"):
            self.lang = "fa"
        self.username = os.environ.get("PANEL_USERNAME", "").strip() or "admin"
        self.password_seed = os.environ.get("PANEL_PASSWORD", "")
        self.idle_minutes = max(5, _env_int("PANEL_IDLE_MINUTES", 120))
        self.tls_cert = os.environ.get("PANEL_TLS_CERT", "").strip()
        self.tls_key = os.environ.get("PANEL_TLS_KEY", "").strip()

        self.state_dir = Path(os.environ.get("PANEL_STATE_DIR", "").strip() or default_state_dir())
        self.state_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.state_dir, 0o700)
        except OSError:
            pass

        self.auth_file = self.state_dir / "auth.json"
        self.secret_file = self.state_dir / "secret_key"
        self.auto_cert_dir = self.state_dir / "tls"
        self.secret_key = self._load_secret()

    # ── Flask session secret ────────────────────────────────────────────────
    def _load_secret(self) -> str:
        try:
            value = self.secret_file.read_text(encoding="utf-8").strip()
            if len(value) >= 32:
                return value
        except OSError:
            pass
        value = secrets.token_hex(32)
        self.secret_file.write_text(value, encoding="utf-8")
        try:
            os.chmod(self.secret_file, 0o600)
        except OSError:
            pass
        return value

    # ── TLS ─────────────────────────────────────────────────────────────────
    def ensure_tls(self) -> tuple[str, str] | None:
        """Return (certfile, keyfile). None means plain HTTP."""
        if self.tls_cert and self.tls_key:
            if not (Path(self.tls_cert).is_file() and Path(self.tls_key).is_file()):
                raise RuntimeError(
                    f"PANEL_TLS_CERT / PANEL_TLS_KEY not found: {self.tls_cert} {self.tls_key}"
                )
            return self.tls_cert, self.tls_key

        self.auto_cert_dir.mkdir(parents=True, exist_ok=True)
        cert = self.auto_cert_dir / "cert.pem"
        key = self.auto_cert_dir / "key.pem"
        if not (cert.is_file() and key.is_file()):
            self._generate_cert(cert, key)
        try:
            os.chmod(key, 0o600)
        except OSError:
            pass
        return str(cert), str(key)

    def _generate_cert(self, cert: Path, key: Path) -> None:
        openssl = shutil.which("openssl")
        if not openssl:
            raise RuntimeError(
                "openssl is required to generate the panel certificate. "
                "Install openssl, or set PANEL_TLS_CERT / PANEL_TLS_KEY."
            )
        cn = self.domain or socket.gethostname() or "sudoku-panel"
        names: list[str] = ["DNS:localhost"]
        if self.domain:
            names.append(f"DNS:{self.domain}")
        hostname = socket.gethostname()
        if hostname and hostname != cn:
            names.append(f"DNS:{hostname}")
        try:
            names.append(f"IP:{socket.gethostbyname(socket.gethostname())}")
        except OSError:
            pass
        names.append("IP:127.0.0.1")

        cnf = f"""
[req]
distinguished_name = dn
x509_extensions = v3
prompt = no

[dn]
CN = {cn}

[v3]
subjectAltName = @alt
basicConstraints = CA:FALSE
keyUsage = digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth

[alt]
{chr(10).join(f"{i + 1} = {n}" for i, n in enumerate(names))}
"""
        with tempfile.NamedTemporaryFile("w", suffix=".cnf", delete=False, encoding="utf-8") as fh:
            fh.write(cnf)
            cnf_path = fh.name
        try:
            proc = subprocess.run(
                [
                    openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-days", "1825",
                    "-keyout", str(key), "-out", str(cert),
                    "-config", cnf_path,
                ],
                capture_output=True, text=True, timeout=60,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"openssl failed: {proc.stderr.strip()}")
        finally:
            try:
                os.unlink(cnf_path)
            except OSError:
                pass

    def public_url(self) -> str:
        host = self.domain or (self.host if self.host not in ("0.0.0.0", "::") else socket.gethostname())
        scheme = "https" if (self.tls_cert or True) else "http"
        return f"{scheme}://{host}:{self.port}"
