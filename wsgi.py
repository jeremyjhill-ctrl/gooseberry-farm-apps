"""One server, several storefronts.

- The playdate booking app (playdates/app.py) runs exactly as it does on its own. This file
  doesn't change it; it only decides which app answers each visitor.
- Mollie's bakery answers at its own web address (any host starting with "bakery.", or the
  hosts listed in BAKERY_HOSTS), and at /bakery/ on this server for local testing.
- Every other address is the farm's one address (shop.gooseberrybridge.com once it's connected; the
  onrender.com address meanwhile): playdate booking at /book, the staff admin at /admin, and the farm
  shop at /shop/ (its admin at /shop/admin). The front page shows the shop while it's open, and the
  booking page while the shop is hidden (see farm_passes.register). One layout everywhere means a pass
  or ticket link works the same on any of the farm's addresses. The shop shares the playdate database
  so passes can pay for bookings; it shares nothing with the bakery.

Run locally:   python wsgi.py           -> http://127.0.0.1:5050/book, /shop/ and /bakery/
On Render:     gunicorn wsgi:application
"""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("FARM_DATA_DIR") or os.path.join(ROOT, "data")
os.makedirs(DATA, exist_ok=True)
os.environ["FARM_DATA_DIR"] = DATA
os.environ.setdefault("PLAYDATE_DB", os.path.join(DATA, "playdates.db"))

# On the live server, refuse to start with test passwords or missing keys rather than run unsafely.
if os.environ.get("DATABASE_URL") and not os.environ.get("FARM_TEST_MODE"):
    missing = [name for name in ("SECRET_KEY", "BAKERY_PASSWORD", "BAKERY_SECRET_KEY") if not os.environ.get(name)]
    if os.environ.get("ADMIN_PASSWORD", "playdate") == "playdate":
        missing.append("ADMIN_PASSWORD (still the test password)")
    if missing:
        sys.exit("Not starting: set these in Render's Environment settings first: " + ", ".join(missing))

sys.path.insert(0, os.path.join(ROOT, "playdates"))
import app as playdates  # noqa: E402  (the playdate app, unchanged)
from bakery import create_app  # noqa: E402
import farm_stores  # noqa: E402
import shop as farm_shop  # noqa: E402
from werkzeug.middleware.dispatcher import DispatcherMiddleware  # noqa: E402
from werkzeug.middleware.proxy_fix import ProxyFix  # noqa: E402

bakery = create_app()
shop = farm_shop.create_app()
# Friends' shops (farm_stores.py): each at its own web address, and at /<key>/ on the farm's.
stores = {s["key"]: farm_shop.create_app(s, farm=shop) for s in farm_stores.STORES}
BAKERY_HOSTS = {h.strip().lower() for h in os.environ.get("BAKERY_HOSTS", "").split(",") if h.strip()}
# Behind Render, every request arrives from Render's own front door. ProxyFix lets the farm pages (booking, the staff
# admin and the sign-in page) see each visitor's real address, like the shop and bakery already do. Without it the
# "too many wrong passwords" pause counted everyone's typos together (found Nov 26, 2026: Staci couldn't sign in).
farm_side = ProxyFix(playdates.app.wsgi_app, x_for=1, x_proto=1, x_host=1)
by_path = DispatcherMiddleware(farm_side, dict({"/bakery": bakery.wsgi_app, "/shop": shop.wsgi_app},
                                              **{"/" + key: a.wsgi_app for key, a in stores.items()}))
BARE_PATHS = {"/bakery", "/shop"} | {"/" + key for key in stores}


# The farm's icon (Nov 26, 2026): the gooseberry leaf from the farm logo for browser tabs, and the whole sprig for a
# phone's home screen. Served at the top of every farm address, where browsers look for them; Mollie's bakery keeps its own.
ICONS = {"/favicon.ico": ("favicon.ico", "image/x-icon"), "/icon.svg": ("icon.svg", "image/svg+xml"),
         "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
         "/apple-touch-icon-precomposed.png": ("apple-touch-icon.png", "image/png")}
ICON_BYTES = {path: (open(os.path.join(ROOT, "icons", name), "rb").read(), kind) for path, (name, kind) in ICONS.items()}


def application(environ, start_response):
    host = environ.get("HTTP_X_FORWARDED_HOST") or environ.get("HTTP_HOST", "")
    host = host.split(",")[0].split(":")[0].strip().lower()
    if host in BAKERY_HOSTS or host.startswith("bakery."):
        return bakery.wsgi_app(environ, start_response)
    friend = farm_stores.by_host(host)
    if friend:
        return stores[friend["key"]].wsgi_app(environ, start_response)
    if environ.get("PATH_INFO") in ICON_BYTES and environ.get("REQUEST_METHOD") in ("GET", "HEAD"):
        data, kind = ICON_BYTES[environ["PATH_INFO"]]
        start_response("200 OK", [("Content-Type", kind), ("Content-Length", str(len(data))), ("Cache-Control", "public, max-age=86400")])
        return [b"" if environ["REQUEST_METHOD"] == "HEAD" else data]
    if environ.get("PATH_INFO") in BARE_PATHS:
        start_response("301 Moved Permanently", [("Location", environ.get("SCRIPT_NAME", "") + environ["PATH_INFO"] + "/")])
        return [b""]
    return by_path(environ, start_response)


if __name__ == "__main__":
    from werkzeug.serving import run_simple
    port = int(os.environ.get("PORT", 5050))
    print("\n  Farm apps are running.")
    print("  Playdate booking:   http://127.0.0.1:{}/book".format(port))
    print("  Playdate admin:     http://127.0.0.1:{}/admin   (password: {})".format(port, playdates.ADMIN_PASSWORD))
    print("  Farm shop:          http://127.0.0.1:{}/shop/   (admin: /shop/admin, same password)".format(port))
    print("  Mollie's bakery:    http://127.0.0.1:{}/bakery/".format(port))
    for friend in farm_stores.STORES:
        print("  {:<20}http://127.0.0.1:{}/{}/".format(friend["name"] + ":", port, friend["key"]))
    print("  Bakery admin:       http://127.0.0.1:{}/bakery/#admin\n".format(port))
    run_simple("0.0.0.0", port, application, use_reloader=True)
