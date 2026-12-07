# Sudoku Web Panel 🀄

A web UI for the [easy-install](https://github.com/SUDOKU-ASCII/easy-install) / `sudoku-dash`
ecosystem — everything the terminal dashboard does, in the browser.

**پنل وب سودوکو** — همهٔ قابلیت‌های داشبورد `sudoku-dash` در قالب یک رابط وب دوزبانه (فارسی/انگلیسی).

---

## Features / قابلیت‌ها

| | |
|---|---|
| 📊 **Live bandwidth** | 1 Hz RX/TX chart, per-client top talkers, session totals & peaks (from `ss -tin`) |
| 👥 **Users** | add / edit limits (Mbps) / monthly quota (GB) / block / delete + one-click share links |
| 🔗 **Share** | `sudoku://` links + Mihomo YAML node & full subscription file |
| ⬆️ **Versions** | installed vs latest release, upgrade, pick a version, rollback from backups |
| ⚙️ **Service** | start / stop / restart + live `journalctl` logs |
| ☰ **Settings** | port change, WARP toggle, public host, login credentials, uninstall |
| 🌐 **Bilingual** | فارسی (RTL) ⇄ English, one click |
| 🔐 **Auth** | username/password you set, PBKDF2 hashing, login rate-limit, CSRF, HTTPS (self-signed cert) |

## Requirements / پیش‌نیازها

- Linux with the **sudoku** server installed via `easy-install` (`/etc/sudoku/config.json` exists)
- Python **≥ 3.10** with the `venv` module (the installer builds a virtualenv; on Debian/Ubuntu this is `python3-venv`)
- root (the panel edits `/etc/sudoku`, drives `systemctl`)
- `openssl` for the HTTPS certificate

## Install / نصب

```bash
git clone https://github.com/amirmsv0003-design/sudoku-web-panel.git
cd sudoku-web-panel
sudo bash install.sh
```

Optional environment variables for the installer:

```bash
sudo PANEL_PORT=8443 PANEL_DOMAIN=panel.example.com \
     PANEL_USERNAME=admin PANEL_PASSWORD='change-me-now' \
     bash install.sh
```

Then open `https://<server>:8443/` (or `https://<domain>:8443/`).

### First login / اولین ورود

- If you passed `PANEL_PASSWORD`, use it with `PANEL_USERNAME` (default `admin`).
- Otherwise a random password is generated and written to
  `/etc/sudoku/web-panel/initial-credentials.txt` (mode `600`).
- You can change credentials any time from **Settings**, or:

```bash
python3 /opt/sudoku-web-panel/app.py set-password --username admin
```

## Run manually / اجرای دستی

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt

python app.py run                 # HTTPS on 0.0.0.0:8443
PANEL_PORT=9000 python app.py run
python app.py run --no-tls        # plain HTTP (not recommended)
```

> On Debian/Ubuntu the `venv` module may be a separate package:
> `sudo apt-get install -y python3-venv`. The installer handles this automatically.

### Environment / متغیرها

| Variable | Default | Meaning |
|---|---|---|
| `PANEL_HOST` | `0.0.0.0` | bind address |
| `PANEL_PORT` | `8443` | panel port |
| `PANEL_DOMAIN` | *(empty)* | domain used in the cert & displayed URL |
| `PANEL_LANG` | `fa` | default language (`fa`/`en`) |
| `PANEL_USERNAME` | `admin` | initial login user |
| `PANEL_PASSWORD` | *(random)* | initial password (hashed at rest) |
| `PANEL_IDLE_MINUTES` | `120` | session idle timeout |
| `PANEL_TLS_CERT` / `PANEL_TLS_KEY` | auto | use your own certificate |
| `PANEL_STATE_DIR` | `/etc/sudoku/web-panel` (root) | secrets/auth/session state |

## Architecture / معماری

```
app.py                 entry point (run / set-password / gen-cert)
panel/
├── config.py          env settings, TLS cert generation
├── auth.py            PBKDF2 password hash, sessions, rate-limit, CSRF
├── i18n.py            fa/en string tables
├── sudoku_backend.py  mirrors install.sh: config.json edits (atomic +
│                      `sudoku -test` validation), users, share links,
│                      stats API, versions/upgrades, WARP, uninstall
├── sampler.py         1 Hz background thread: `ss -tin`, /proc resources
├── jobs.py            background job runner (upgrade, WARP, uninstall)
├── routes.py          HTML pages + JSON API
├── templates/         Jinja2 (base, login, dashboard, users, share,
│                      versions, service, settings)
└── static/            CSS (RTL-capable) + vanilla JS (canvas chart)
```

Security notes: passwords are stored only as PBKDF2-SHA256 hashes; failed
logins are rate-limited (5 attempts / 5 min per IP); every mutating request
needs a CSRF token; config edits are atomic and validated with `sudoku -test`
with automatic rollback on failure.

## Uninstall / حذف

From **Settings → Danger zone**, or:

```bash
sudo systemctl disable --now sudoku-web-panel
sudo rm -rf /opt/sudoku-web-panel /etc/systemd/system/sudoku-web-panel.service
```

The sudoku server itself is removed from the panel's Settings page (keep or
purge config/keys).

## License

Same as the upstream easy-install project.
