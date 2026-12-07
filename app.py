#!/usr/bin/env python3
"""Sudoku web panel — entry point.

Usage:
  python3 app.py run                 start the HTTPS server (default)
  python3 app.py set-password ...    change the panel login credentials
  python3 app.py gen-cert            (re)generate the self-signed certificate
  python3 app.py version             print the panel version
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

PANEL_VERSION = "1.0.0"
INSTALL_CMD = (
    "curl -fsSL "
    "https://raw.githubusercontent.com/SUDOKU-ASCII/easy-install/main/install.sh "
    "-o /tmp/sudoku-dash.sh && sudo bash /tmp/sudoku-dash.sh"
)


def cmd_run(args: argparse.Namespace) -> int:
    from panel import create_app, start_sampler
    from panel.config import Settings

    settings = Settings()
    if args.port:
        settings.port = args.port
    if args.host:
        settings.host = args.host

    app = create_app(settings)
    start_sampler(app)

    tls = None
    if not args.no_tls:
        try:
            tls = settings.ensure_tls()
        except RuntimeError as exc:
            print(f"[x] {exc}", file=sys.stderr)
            print("[!] starting without TLS (PANEL_NO_TLS=1 disables it explicitly).", file=sys.stderr)
            tls = None

    print(f"[*] Sudoku panel v{PANEL_VERSION}")
    print(f"    listening on {settings.host}:{settings.port} "
          f"({'https' if tls else 'http'})")
    if settings.domain:
        print(f"    url: {'https' if tls else 'http'}://{settings.domain}:{settings.port}/")
    auth = app.extensions["panel_auth"]
    print(f"    login user: {auth.username}")
    print("    (change it in Settings, or: python3 app.py set-password)")

    app.run(
        host=settings.host,
        port=settings.port,
        ssl_context=tls,
        threaded=True,
        use_reloader=False,
    )
    return 0


def cmd_set_password(args: argparse.Namespace) -> int:
    from panel.auth import AuthStore
    from panel.config import Settings

    settings = Settings()
    store = AuthStore(settings.auth_file, settings.username, settings.password_seed)

    username = args.username or store.username
    password = args.password
    if not password:
        if not sys.stdin.isatty():
            print("[x] --password is required in non-interactive mode", file=sys.stderr)
            return 2
        import getpass

        first = getpass.getpass("new password: ")
        second = getpass.getpass("repeat:       ")
        if first != second:
            print("[x] passwords do not match", file=sys.stderr)
            return 2
        password = first
    if len(password) < 8:
        print("[x] password must be at least 8 characters", file=sys.stderr)
        return 2

    store.set_credentials(username, password)
    print(f"[+] credentials updated: user = {username}")
    return 0


def cmd_gen_cert(args: argparse.Namespace) -> int:
    from panel.config import Settings

    settings = Settings()
    cert, key = settings.ensure_tls()
    print(f"[+] certificate: {cert}")
    print(f"[+] private key: {key}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sudoku web panel")
    sub = parser.add_subparsers(dest="command")

    run_p = sub.add_parser("run", help="start the server")
    run_p.add_argument("--port", type=int, default=0)
    run_p.add_argument("--host", default="")
    run_p.add_argument("--no-tls", action="store_true")
    run_p.set_defaults(func=cmd_run)

    pw_p = sub.add_parser("set-password", help="set panel credentials")
    pw_p.add_argument("--username", default="")
    pw_p.add_argument("--password", default="")
    pw_p.set_defaults(func=cmd_set_password)

    cert_p = sub.add_parser("gen-cert", help="generate the TLS certificate")
    cert_p.set_defaults(func=cmd_gen_cert)

    ver_p = sub.add_parser("version", help="print version")
    ver_p.set_defaults(func=lambda _a: print(f"sudoku-web-panel {PANEL_VERSION}") or 0)

    args = parser.parse_args(argv)
    if not args.command:
        args = parser.parse_args(["run"])
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
