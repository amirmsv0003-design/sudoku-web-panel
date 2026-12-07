"""Smoke test: boot the app, exercise pages and auth flow (no sudoku installed)."""
import os
import sys
import tempfile

os.environ["PANEL_STATE_DIR"] = tempfile.mkdtemp(prefix="panel-test-")
os.environ["PANEL_PASSWORD"] = "test-password-123"
os.environ["PANEL_USERNAME"] = "admin"
os.environ["PANEL_LANG"] = "en"

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from panel import create_app, start_sampler  # noqa: E402
from panel.config import Settings  # noqa: E402

settings = Settings()
app = create_app(settings)
start_sampler(app)

client = app.test_client()

failures = []


def check(name, cond, extra=""):
    status = "ok" if cond else "FAIL"
    print(f"[{status}] {name}{(' — ' + str(extra)) if extra and not cond else ''}")
    if not cond:
        failures.append(name)


# 1. login page renders
r = client.get("/login")
check("GET /login -> 200", r.status_code == 200, r.status_code)
check("login page has form", b"login-form" in r.data)

# 2. protected page redirects
r = client.get("/", follow_redirects=False)
check("GET / redirects to login", r.status_code == 302 and "/login" in str(r.headers.get("Location", "")), r.status_code)

# 3. bad login rejected (CSRF first)
r = client.post("/api/login", json={"username": "admin", "password": "wrong"})
check("login without CSRF -> 403", r.status_code == 403, r.status_code)

# 4. good login — CSRF token comes from the session set by GET /login
import re  # noqa: E402

html = client.get("/login").get_data(as_text=True)
m = re.search(r'name="csrf-token" content="([^"]+)"', html)
token = m.group(1) if m else ""
check("csrf meta present on login page", bool(token))

r = client.post("/api/login", json={"username": "admin", "password": "wrong"},
                headers={"X-CSRF-Token": token})
check("bad password -> 401", r.status_code == 401, (r.status_code, r.get_json()))

r = client.post("/api/login", json={"username": "admin", "password": "test-password-123"},
                headers={"X-CSRF-Token": token})
check("good login -> 200", r.status_code == 200 and r.get_json().get("ok"), (r.status_code, r.get_json()))

# 5. pages render after login
for path, needle in [
    ("/", b"dash-body"),
    ("/users", b"users-body"),
    ("/share", b"share-body"),
    ("/versions", b"ver-body"),
    ("/service", b"svc-body"),
    ("/settings", b"set-body"),
    ("/lang/fa", None),
]:
    r = client.get(path, follow_redirects=False)
    if needle is None:
        check(f"GET {path} -> 302", r.status_code == 302, r.status_code)
    else:
        check(f"GET {path} -> 200", r.status_code == 200 and needle in r.data,
              (r.status_code, needle))

# 6. API endpoints answer (sudoku not installed -> installed:false)
r = client.get("/api/overview")
j = r.get_json()
check("GET /api/overview", r.status_code == 200 and j.get("ok") and j.get("installed") is False, j)

r = client.get("/api/bandwidth")
j = r.get_json()
check("GET /api/bandwidth", r.status_code == 200 and "rate_rx_text" in j, j)

r = client.get("/api/users")
j = r.get_json()
check("GET /api/users", r.status_code == 200 and j.get("installed") is False, j)

r = client.get("/api/settings")
j = r.get_json()
check("GET /api/settings", r.status_code == 200 and "panel_url" in j, j)

# 7. CSRF enforced on API
r = client.post("/api/settings/port", json={"port": 9999})
check("POST without CSRF -> 403", r.status_code == 403, r.status_code)

# 8. i18n: switch to fa
r = client.get("/lang/fa", follow_redirects=True)
check("lang switch works", r.status_code == 200, r.status_code)
html = client.get("/").get_data(as_text=True)
check("RTL html after fa switch", 'dir="rtl"' in html, html[:200])
check("persian strings present", "پنل" in html or "داشبورد" in html)

# 9. logout
html = client.get("/").get_data(as_text=True)
m = re.search(r'name="csrf-token" content="([^"]+)"', html)
token2 = m.group(1) if m else ""
r = client.post("/api/logout", json={}, headers={"X-CSRF-Token": token2})
check("logout", r.status_code == 200 and r.get_json().get("ok"), r.get_json())
r = client.get("/", follow_redirects=False)
check("after logout -> redirect", r.status_code == 302, r.status_code)

print()
if failures:
    print(f"FAILED: {len(failures)} check(s): {failures}")
    sys.exit(1)
print("ALL SMOKE TESTS PASSED")
