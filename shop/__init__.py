"""Gooseberry Bridge Farm shop: passes, bundles and products that Staci sets up herself.

Runs beside the playdate booking app (see wsgi.py) and shares its database, so a pass bought
here can pay for a playdate booking there (playdates/farm_passes.py holds the shared rules).
It does not share anything with Mollie's bakery.

Customer pages: shop home, sale pages, product pages, cart, checkout (Stripe Checkout when the farm's
Stripe key is set, otherwise a TEST card stand-in), order confirmation, and each pass's own page with a QR.
Admin (/admin, same password as the playdate admin): storefront switches, products and bundles,
credit types, sale pages, orders, passes and hand-made codes, settings.

Settings (environment variables):
  ADMIN_PASSWORD        same password as the playdate admin
  SECRET_KEY            signs the login cookie (the shop uses its own cookie name)
  PLAYDATE_DB           on the Mac: the playdate database file (the shop's tables live in it)
  DATABASE_URL          on Render: the Postgres server (farm_apps database)
  R2_*                  Cloudflare R2 for product photos (same bucket as the bakery, "shop/" folder)
  FARM_STRIPE_SECRET_KEY      the farm's Stripe secret key (sk_test_... first, sk_live_... for real sales).
                              Blank = the test card stand-in (how it runs on the Mac).
  FARM_STRIPE_WEBHOOK_SECRET  from the farm's Stripe webhook for <site>/shop/stripe/webhook (whsec_...)
  SHIPPO_API_KEY              shipping labels through Shippo (shippo_test_... practice, shippo_live_... real postage)
"""
import base64
from decimal import ROUND_HALF_UP, Decimal
import struct
import zlib
import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
import secrets
import sqlite3
import sys
import time
from functools import wraps

from flask import (Flask, Response, abort, flash, g, redirect, render_template, request, send_from_directory,
                   session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "playdates"))
import dbcompat  # noqa: E402
import farm_mail  # noqa: E402  (real email when the shop's switch is on; records sent / waiting / not sent)
import farm_auth as fa  # noqa: E402  (personal logins)
import farm_build  # noqa: E402  (the "Build 1a2b3c4" line at the bottom of each page)
import farm_passes as fp  # noqa: E402
import farm_shippo  # noqa: E402  (shipping labels)
import farm_stores  # noqa: E402  (shops the farm hosts for friends)

try:
    import qrcode
    import qrcode.image.svg
except ImportError:  # pragma: no cover
    qrcode = None

TEST_CARD_OK = "4242424242424242"
TEST_CARD_DECLINE = "4000000000000002"
HOLD_MINUTES = 30
STRIPE_PAGE_MINUTES = 35   # how long Stripe's payment page stays open (Stripe allows 30 minutes to 24 hours)
STRIPE_GRACE_MINUTES = 10  # items stay held this much longer, so a payment made at the last moment still finds its order
STRIPE_EVENTS = ("checkout.session.completed", "checkout.session.expired",
                 "checkout.session.async_payment_succeeded", "checkout.session.async_payment_failed")
PROCESSING_DAYS = 14       # a bank payment that's still clearing keeps its items held this long
MAX_PENDING_PER_VISITOR = 3
MAX_MORE_PHOTOS = 14   # photos on a product besides its main one
MAX_CHOICES = 30       # colors (or sizes) a product can come in
MAX_QUESTIONS = 3      # questions for the buyer per product (e.g. how to inscribe a book)
MAX_ANSWER = 500       # characters per answer
CUSTOM_PHOTO_MAX = 10 * 1024 * 1024  # a buyer's reference photo (shrunk to about 3000 px on their phone first)
CAPACITY_WEEKS = 52    # how far ahead the shop looks for a week with room
MARKET_HOURS = ("09:00", "13:00")    # a new market day's hours unless changed
METHOD_ORDER = ("ship", "pickup", "fmo")

DEFAULT_SETTINGS = {
    # A note across the top of the shop, cart and checkout, and in receipts, for a delay (Dec 14, 2026). Off until turned on;
    # with a date it switches itself off after that day.
    "ship_notice_on": False, "ship_notice": "", "ship_notice_until": "",
    "shop_name": "Gooseberry Bridge Farm Shop",
    "intro": "Passes, bundles and goodies from our little farm in Rogersville, Missouri.",
    "shop_hidden": True,       # starts hidden: customers see it only after Staci opens it (it's on the test card for now)
    "shop_hidden_message": "Our shop is closed for now. Check back soon, or follow us on Facebook and Instagram for the next sale.",
    "terms": ("All sales are final. Passes are good during the season shown on the pass and can't be exchanged for cash. "
              "Seasonal items like flower picking depend on the weather and may end early, so please use your credits accordingly. "
              "Playdates still need an arrival time: book online with your pass code when dates are released."),
    "tax_rate": None,          # blank = use the playdate app's sales tax rate
    "shipping_flat": 6.0,      # shipping for an item with no shipping profile (see Settings > Shipping)
    "ship_extra_item": 2.0,    # each extra item shipped in the same order adds this (the highest item's charge counts in full)
    "free_ship_over": None,    # free shipping when the shipped items total at least this ($); blank = never
    "pickup_note": "We'll email you when your order is ready to pick up at the farm.",
    "home_state": "MO",
    "gift_card_photo": "",     # Staci's photo for the front of printable gift cards ("" = the drawn lamb)
    "shop_emails": False,      # send shop emails (receipts with pass links) for real; off = they only show in Messages
    "email_daily_limit": farm_mail.DEFAULT_DAILY_LIMIT,  # leaves room in Resend's free 100 a day for Pasture Keeper
    "order_alerts": True,      # email the farm about each new order (with the shop emails, so only while those are on)
    "order_alert_to": "",      # where those go ("" = the farm's own address, hello@)
    "ship_from": {"name": "Gooseberry Bridge Farm", "street1": "", "street2": "", "city": "Rogersville", "state": "MO",
                  "zip": "", "phone": "", "email": ""},  # the return address on shipping labels (email: Shippo requires one)
    "label_size": "PDF_4x6",   # PDF_4x6 for a 4x6 label printer, PDF for plain 8.5x11 paper
    # Market pickup (Nov 29, 2026): the days the farm will be at the market, and when each day's orders close.
    "market_name": "Farmers Market of the Ozarks",
    "market_where": "",        # where to find the farm at the market (shown with the pickup day)
    "market_dates": [],        # [{"date": "2026-12-05", "start": "09:00", "end": "13:00", "off": false}]
    "market_cutoff_days": 1,   # orders for a market day close this many days before it...
    "market_cutoff_time": "08:00",  # ...at this time (the van gets loaded the day before)
    # The personal part of customer emails (Nov 29, 2026): a thank-you near the top of the receipt, and a sign-off.
    "receipt_thanks": ("We're so grateful for your order! We're a family farm in Rogersville, Missouri, and every order "
                       "helps support our family's small business. It truly means the world to us."),
    "email_signoff": "With thanks from our family to yours,\nThe Gooseberry Bridge Farm family",
}
ORDER_ALERT_SPARE = 10   # a new-order email never uses the day's last 10 emails: customers' receipts come first

# ---------------------------------------------------------------- friends' shops (Dec 8, 2026; see playdates/farm_stores.py)
STORE_SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  booking_id INTEGER,
  channel TEXT NOT NULL, recipient TEXT, subject TEXT, body TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS store_payouts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  paid_on TEXT NOT NULL,               -- the day the farm paid the friend
  amount REAL NOT NULL,
  how TEXT DEFAULT '',                 -- "Venmo", "check 1204"
  created_at TEXT, created_by TEXT
)
"""
LOWER_48 = ("AL AZ AR CA CO CT DE DC FL GA ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX "
            "UT VT VA WA WV WI WY").split()  # where friends' shops ship (and Washington, DC)
STORE_EMAILS_PER_DAY = 20  # out of Resend's free 100 a day, which the farm (40) and Pasture Keeper share
STRIPE_FEE_GUESS = (0.029, 0.30)  # until Stripe says what it actually charged
# Parts of the farm shop a friend's shop doesn't have. (The sales-tax report and refunds are the farm's job.)
STORE_OFF = {"pass_page", "pass_print", "pass_qr", "pass_card", "pass_card_style", "pass_use", "pass_undo", "pass_adjust", "pass_edit",
             "gift_card_sample", "admin_credits", "admin_credit_season", "admin_credit_remove", "admin_passes", "admin_pass_new",
             "admin_scan", "admin_label", "admin_label_buy", "admin_label_print", "admin_label_void", "admin_settings_labels",
             "admin_settings_market", "admin_settings_gift_card", "admin_sales_tax", "admin_sales_tax_csv", "stripe_webhook"}
OWN_ON = {"admin_sales_tax", "admin_sales_tax_csv", "stripe_webhook"}  # ...except in a shop that sells for itself (its own Stripe and tax report)


def store_defaults(store):
    """A friend's shop starts with these settings; they change them on their Settings page."""
    return {
        "shop_name": store["name"],
        "intro": store["intro"],
        "shop_hidden_message": "{} isn't open just yet. Please check back soon!".format(store["name"]),
        "terms": "All sales are final.",
        "pickup_note": "{} will be in touch to arrange your local pickup.".format(store["owner"]),
        "contact_email": store.get("email", ""),   # where customers' questions, replies and new-order emails go
        "receipt_thanks": "Thank you so much for your order! Each piece is made by hand, and your support means the world to me.",
        "email_signoff": "With thanks,\n" + store["owner"],
        "shop_emails": True,
        "email_daily_limit": store.get("emails_per_day", STORE_EMAILS_PER_DAY),
        # "About me" on the shop page (Dec 9, 2026): off until she turns it on. Each part has its own Show box,
        # so something can be written and kept without showing.
        "about_on": False, "about_where": "below",
        "about_heading": "Meet the maker", "about_heading_on": True,
        "about_photo": "", "about_photo_on": True, "about_photo_shape": "rounded",
        "about_name": "", "about_name_on": True,
        "about_text": "", "about_text_on": True,
        "about_ig_on": False,
    }


NOTICE_PAGES = {"home", "page", "product", "cart_view", "checkout"}  # where shoppers see the shipping notice
ABOUT_LIMITS = {"about_heading": 80, "about_name": 80, "about_text": 3000}


LABEL_SIZES = {"PDF_4x6": "4×6 label printer", "PDF": "Plain paper (8.5×11)"}


def money(x):
    x = float(x or 0)
    return "${:,.2f}".format(x) if round(x, 2) != int(round(x, 2)) else "${:,.0f}".format(x)


def create_app(store=None, farm=None):
    """The farm's shop; or, with `store` (an entry in farm_stores.STORES), a friend's shop: the same code with its own
    database, photos, look and login, selling through the farm (`farm`, the farm's own shop app)."""
    defaults = dict(DEFAULT_SETTINGS, **store_defaults(store)) if store else DEFAULT_SETTINGS
    store_key = store["key"] if store else ""
    # Who sells. A friend's shop is "hosted": the farm takes the cards and files the sales tax (Charlotte's Threads).
    # A shop that sells for itself ("seller": "own" in farm_stores.py; Threaded Pastures, Dec 24, 2026) has its own
    # Stripe account and its own sales-tax report, and stays out of the farm's Sales tax tab and Money page.
    own = bool(store) and store.get("seller") == "own"
    hosted = bool(store) and not own
    photo_dir = "stores/{}/".format(store_key) if store else "shop/"  # in the R2 bucket
    # Words that differ: where a pickup happens, and who "us" is.
    W = {"pickup_tag": "Local pickup", "at": "locally", "who": store["owner"], "pickup": "Arrange local pickup",
         "phone": "(so {} can arrange your pickup)".format(store["owner"])} if store else \
        {"pickup_tag": "Farm pickup", "at": "at the farm", "who": "the farm", "pickup": "Pick it up at the farm",
         "phone": "(so we can text you when it's ready)"}
    data_dir = os.environ.get("FARM_DATA_DIR") or os.path.join(os.path.dirname(HERE), "data")
    uploads = os.path.join(data_dir, store_key + "_uploads" if store else "shop_uploads")
    os.makedirs(uploads, exist_ok=True)
    db_path = os.path.join(data_dir, store_key + ".db") if store else (os.environ.get("PLAYDATE_DB") or os.path.join(data_dir, "playdates.db"))
    password = os.environ.get("ADMIN_PASSWORD", "playdate")
    r2 = None
    r2_bucket = os.environ.get("R2_BUCKET", "")
    if r2_bucket:
        import boto3
        endpoint = os.environ.get("R2_ENDPOINT") or "https://{}.r2.cloudflarestorage.com".format(os.environ["R2_ACCOUNT_ID"])
        r2 = boto3.client("s3", endpoint_url=endpoint, region_name="auto",
                          aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
                          aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"])

    stripe_env = store_key.upper() if own else "FARM"  # e.g. THREADEDPASTURES_STRIPE_SECRET_KEY: never the farm's account
    stripe_key = os.environ.get(stripe_env + "_STRIPE_SECRET_KEY", "").strip()
    webhook_secret = os.environ.get(stripe_env + "_STRIPE_WEBHOOK_SECRET", "").strip()
    stripe = None
    if stripe_key:
        import stripe as stripe_lib  # only needed once real payments are on
        stripe = stripe_lib
    stripe_mode = "off" if not stripe_key else ("live" if "_live_" in stripe_key else "test")

    app = Flask(__name__, static_folder="static", static_url_path="/static", template_folder="templates")
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    app.secret_key = (os.environ.get("SECRET_KEY") or "local-test-only-change-me") + ":" + (store_key or "shop")
    app.config.update(SESSION_COOKIE_NAME=(store_key or "shop") + "_session", SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      PERMANENT_SESSION_LIFETIME=dt.timedelta(days=30), MAX_CONTENT_LENGTH=12 * 1024 * 1024,
                      # Photos arrive as text inside the form; Flask 3.1 otherwise refuses form fields over 500 KB.
                      MAX_FORM_MEMORY_SIZE=12 * 1024 * 1024,
                      TEMPLATES_AUTO_RELOAD=True)

    @app.errorhandler(413)
    def too_big(e):
        return render_template("message.html", title="That was too big to save",
                               body="Usually that's a very large photo. Try a smaller picture (or a screenshot of it) and "
                                    "save again. Nothing was changed."), 413
    login_tries = {}

    # ------------------------------------------------------------ database
    def connect():
        con = dbcompat.connect(db_path, store=store_key, timeout=15, isolation_level=None)
        con.row_factory = sqlite3.Row
        return con

    con = connect()
    if store:
        con.executescript(STORE_SCHEMA)
    fp.ensure_schema(con)
    if store:
        fp.add_column(con, "shop_orders", "stripe_fee", "INTEGER")  # cents Stripe kept, for the Money page
        fp.add_column(con, "shop_orders", "tracking", "TEXT DEFAULT ''")  # friends ship from home and type the tracking number in
        for k in ("shop_emails", "email_daily_limit"):  # the email code reads these two straight from the database
            con.execute("INSERT OR IGNORE INTO shop_settings(key, value) VALUES (?, ?)", (k, json.dumps(defaults[k])))
    if stripe_mode != "live" and not con.execute("SELECT 1 FROM shop_settings WHERE key='orders_tagged_test'").fetchone():
        # Everything ordered before the shop took real money was a test: tag it once (Nov 21, 2026).
        con.execute("UPDATE shop_orders SET test=1")
        con.execute("INSERT OR REPLACE INTO shop_settings(key, value) VALUES ('orders_tagged_test', 'true')")
        if hasattr(con, "commit"):
            con.commit()
    con.close()
    fa.ensure_schema()

    def db():
        if "db" not in g:
            g.db = connect()
        return g.db

    @app.teardown_appcontext
    def close_db(exc):
        c = g.pop("db", None)
        if c is not None:
            c.close()

    def rows(sql, *args):
        return [dict(r) for r in db().execute(sql, args)]

    def row(sql, *args):
        r = db().execute(sql, args).fetchone()
        return dict(r) if r else None

    def now():
        return dt.datetime.now(fp.TZ).replace(microsecond=0)

    def settings():
        s = dict(defaults)
        for r in db().execute("SELECT key, value FROM shop_settings"):
            try:
                s[r["key"]] = json.loads(r["value"])
            except ValueError:
                s[r["key"]] = r["value"]
        if hosted:
            s["tax_rate"] = farm_tax_rate()  # the farm is the seller, so it's always the farm's rate
        elif own:
            if s.get("tax_rate") in (None, ""):  # same place, same rate as the farm, until they set their own
                s["tax_rate"] = farm_tax_rate()
        elif s.get("tax_rate") in (None, ""):
            pd = playdate_settings()
            s["tax_rate"] = float(pd.get("tax_rate", 6.475))
        return s

    def save_setting(key, value):
        db().execute("INSERT OR REPLACE INTO shop_settings(key, value) VALUES (?, ?)", (key, json.dumps(value)))

    def farm_tax_rate():
        if "_farm_tax_rate" not in g:
            with farm.app_context():
                rate = farm.extensions["farm_shop"]["settings"]()["tax_rate"]
            g._farm_tax_rate = rate
        return g._farm_tax_rate

    def farm_staff():
        """Someone from the farm (they can open the farm's own shop admin)."""
        return fa.can(fa.current_user(request), "shop")

    def identity(con):
        """Who a friend's emails are from, and where replies go. None for the farm: its emails are simply its own."""
        if not store:
            return None
        return {"name": farm_mail.shop_setting(con, "shop_name", defaults["shop_name"]),
                "reply_to": farm_mail.shop_setting(con, "contact_email", defaults["contact_email"]) or None}

    def playdate_settings():
        if store:
            return {"booking_hidden": True}  # no playdates here
        out = {}
        for r in db().execute("SELECT key, value FROM settings"):
            try:
                out[r["key"]] = json.loads(r["value"])
            except ValueError:
                pass
        return out

    def save_playdate_setting(key, value):
        db().execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)", (key, json.dumps(value)))

    # ------------------------------------------------------------ helpers
    def is_admin():
        if store:
            return fa.can(fa.current_user(request), store_key)  # personal logins only, never a shared password
        if fa.accounts_for("shop"):
            return fa.can(fa.current_user(request), "shop")
        return session.get("shop_admin") is True  # shared password, until someone has a personal login for the shop

    def admin_required(view):
        @wraps(view)
        def wrapped(*a, **kw):
            if not is_admin():
                return redirect(url_for("admin_login", next=request.script_root + request.full_path.rstrip("?")))
            return view(*a, **kw)
        return wrapped

    def booking_url(path="/book"):
        return request.host_url.rstrip("/") + path  # booking lives on the same address as the shop

    def qr_svg(data):
        if not qrcode:
            return None
        img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
        return img.to_string(encoding="unicode").replace("<svg ", '<svg role="img" aria-label="Pass QR code" ', 1)

    def parse_when(text):
        """'2026-11-27T06:00' from a datetime-local box -> aware datetime (farm time)."""
        if not text:
            return None
        try:
            d = dt.datetime.fromisoformat(text)
        except ValueError:
            return None
        return d if d.tzinfo else d.replace(tzinfo=fp.TZ)

    def nice_when(text):
        d = parse_when(text)
        if not d:
            return ""
        return d.strftime("%a %b ") + str(d.day) + ", " + d.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")

    def page_state(p):
        """'open' | 'upcoming' | 'ended' | 'hidden' for a sale page."""
        if not p:
            return "open"
        if p["hidden"] or p["archived"]:
            return "hidden"
        t = now()
        start, end = parse_when(p["starts_at"]), parse_when(p["ends_at"])
        if start and t < start:
            return "upcoming"
        if end and t >= end:
            return "ended"
        return "open"

    def product_credits(pid):
        return rows("""SELECT pc.credit_type_id, pc.qty, ct.name, ct.value, ct.booking_role, ct.at_farm, ct.available, ct.unavailable_note
                       FROM shop_product_credits pc JOIN shop_credit_types ct ON ct.id = pc.credit_type_id
                       WHERE pc.product_id = ? ORDER BY pc.id""", pid)

    def committed(pid):
        """Sold (paid) plus in someone's checkout right now."""
        r = db().execute("""SELECT COALESCE(SUM(l.qty), 0) FROM shop_order_lines l JOIN shop_orders o ON o.id = l.order_id
                            WHERE l.product_id = ? AND (o.status = 'paid' OR (o.status = 'pending' AND o.hold_expires > ?))""",
                         (pid, now().isoformat())).fetchone()
        return int(r[0] or 0)

    def sold(pid):
        r = db().execute("""SELECT COALESCE(SUM(l.qty), 0) FROM shop_order_lines l JOIN shop_orders o ON o.id = l.order_id
                            WHERE l.product_id = ? AND o.status = 'paid'""", (pid,)).fetchone()
        return int(r[0] or 0)

    def committed_by_choice(pid, paid_only=False):
        """{choice id: how many are sold (or in someone's checkout right now)}."""
        return {r["choice"]: int(r["n"]) for r in rows(
            """SELECT l.choice, SUM(l.qty) AS n FROM shop_order_lines l JOIN shop_orders o ON o.id = l.order_id
               WHERE l.product_id = ? AND l.choice <> '' AND (o.status = 'paid' OR (o.status = 'pending' AND o.hold_expires > ?))
               GROUP BY l.choice""", pid, "9999" if paid_only else now().isoformat())}

    def choices_of(p):
        """The colors (or sizes) a product comes in: {"label": "Color", "items": [{id, name, qty}]}. qty None: no limit."""
        try:
            got = json.loads((p.get("choices") if hasattr(p, "get") else "") or "{}")
            return {"label": str(got.get("label") or "Color"),
                    "items": [{"id": str(x["id"]), "name": str(x["name"]), "qty": x.get("qty")} for x in got.get("items", [])][:MAX_CHOICES]}
        except (ValueError, TypeError, AttributeError, KeyError):
            return {"label": "Color", "items": []}

    def choices_from_form(f, errors):
        """The colors typed on the product form. A color keeps its id when it's renamed, so what's sold still counts."""
        items, seen = [], set()
        for cid, name, qty in zip(f.getlist("ch_id"), f.getlist("ch_name"), f.getlist("ch_qty")):
            name, qty = name.strip()[:60], qty.strip()
            if not name:
                continue
            if name.lower() in seen:
                errors.append("{} is listed twice.".format(name))
            seen.add(name.lower())
            n = int(qty) if re.fullmatch(r"\d{1,5}", qty) else None
            if qty and n is None:
                errors.append("How many {} to sell should be a number.".format(name))
            if not re.fullmatch(r"[0-9a-f]{6}", cid) or cid in {x["id"] for x in items}:
                cid = secrets.token_hex(3)
            items.append({"id": cid, "name": name, "qty": n})
        if len(items) > MAX_CHOICES:
            errors.append("That's more than {} choices. Please split it into two products.".format(MAX_CHOICES))
        return json.dumps({"label": f.get("ch_label", "").strip()[:30] or "Color", "items": items}) if items else ""

    PHOTO_NAME = re.compile(r"^[a-f0-9]+\.(jpg|png|webp)$")

    def photos_of(p):
        """A product's photos besides the main one, and which color each shows: {"main": color, "more": [{f, c}]}."""
        try:
            got = json.loads((p.get("photos") if hasattr(p, "get") else "") or "{}")
            return {"main": str(got.get("main") or ""), "more": [{"f": x["f"], "c": str(x.get("c") or "")} for x in got.get("more", [])
                                                                 if PHOTO_NAME.match(str(x.get("f", "")))][:MAX_MORE_PHOTOS]}
        except (ValueError, TypeError, AttributeError, KeyError):
            return {"main": "", "more": []}

    def photos_from_form(f, choices):
        """The form says which color by name (a color typed just now has no id yet)."""
        ids = {x["name"].lower(): x["id"] for x in choices_of({"choices": choices})["items"]}
        more = [{"f": name, "c": ids.get(color.strip().lower(), "")} for name, color in zip(f.getlist("mp_name"), f.getlist("mp_color"))
                if PHOTO_NAME.match(name)][:MAX_MORE_PHOTOS]
        main = ids.get(f.get("mp_main", "").strip().lower(), "")
        return {"main": main, "more": more}

    def gallery(p):
        """Every photo of a product, main one first: [{f, c (color id), name (the color)}]. Empty without more than one."""
        ph = photos_of(p)
        if not p["photo"] or not ph["more"]:
            return []
        names = {x["id"]: x["name"] for x in choices_of(p)["items"]}
        return [dict(x, name=names.get(x["c"], "")) for x in [{"f": p["photo"], "c": ph["main"]}] + ph["more"]]

    def choice_in(answers):
        """Which color a cart line is (its id), or ''."""
        return next((a["choice"] for a in answers if a.get("choice")), "")

    def decorate(p):
        p = dict(p)
        p["credits"] = product_credits(p["id"]) if p["kind"] == "pass" else []
        p["left"] = None if p["stock_limit"] in (None, "") else max(0, int(p["stock_limit"]) - committed(p["id"]))
        ch = choices_of(p)
        p["options_label"], p["options"] = ch["label"], ch["items"]
        if p["options"]:  # each color has its own count, instead of one for the whole product
            taken = committed_by_choice(p["id"])
            for x in p["options"]:
                x["left"] = None if x["qty"] is None else max(0, x["qty"] - taken.get(x["id"], 0))
            p["left"] = None if any(x["left"] is None for x in p["options"]) else sum(x["left"] for x in p["options"])
        p["page"] = row("SELECT * FROM shop_pages WHERE id=?", p["page_id"]) if p["page_id"] else None
        p["state"] = page_state(p["page"])
        p["buyable"] = (not p["hidden"] and not p["archived"] and p["state"] == "open" and (p["left"] is None or p["left"] > 0)
                        and (not settings()["shop_hidden"] or is_admin()))  # staff can test-buy while it's hidden
        p["ship_profile"] = ship_profile(p.get("ship_profile_id"))
        p["ship_charge"] = ship_charge(p)
        p["methods"] = methods(p)
        p["lead_days"] = int(p.get("lead_days") or 0)
        return p

    def ship_profiles(include_archived=False):
        return rows("SELECT * FROM shop_ship_profiles" + ("" if include_archived else " WHERE archived=0") + " ORDER BY sort, id")

    def ship_profile(pid):
        if not pid:
            return None
        cache = g.setdefault("_ship_profiles", {})
        if pid not in cache:
            cache[pid] = row("SELECT * FROM shop_ship_profiles WHERE id=? AND archived=0", pid)
        return cache[pid]

    def ship_charge(p):
        """What shipping one of this product costs the buyer: its profile's price, or the standard charge."""
        prof = ship_profile(p.get("ship_profile_id")) if hasattr(p, "get") else None
        return round(float(prof["price"] if prof else (settings()["shipping_flat"] or 0)), 2)

    def visible_products(page_id=None, include_upcoming=False):
        q = "SELECT * FROM shop_products WHERE archived = 0 AND hidden = 0 AND "
        q += "page_id = ?" if page_id else "(page_id IS NULL OR page_id = 0)"
        q += " ORDER BY sort, id"
        out = [decorate(p) for p in rows(q, *([page_id] if page_id else []))]
        return [p for p in out if include_upcoming or p["state"] in ("open", "ended")]

    CART_KEY = re.compile(r"^\d+(:[0-9a-f]{8})?$")  # "12", or "12:1a2b3c4d" when the buyer answered the item's questions

    def cart():
        c = session.get("cart") or {}
        return {str(k): int(v) for k, v in c.items() if CART_KEY.match(str(k)) and int(v) > 0}

    def cart_answers():
        return session.get("cart_answers") or {}

    def cart_owners():
        """Who each pass in the cart is for: {key: {"gift": bool, "name": "The Miller family"}}."""
        return session.get("cart_owners") or {}

    def pid_of(key):
        return int(str(key).split(":")[0])

    def cart_lines():
        lines = []
        answers, owners = cart_answers(), cart_owners()
        for key, qty in cart().items():
            p = row("SELECT * FROM shop_products WHERE id=?", pid_of(key))
            if not p:
                continue
            p = decorate(p)
            if p["kind"] == "pass":
                qty = 1  # each pass is its own line, with its own owner (Nov 26, 2026)
            owner = owners.get(key) or {"gift": None, "name": ""}  # gift None: not chosen yet (asked at checkout)
            lines.append({"key": key, "product": p, "qty": qty, "amount": round(float(p["price"]) * qty, 2),
                          "answers": answers.get(key, []), "owner": owner})
        return lines

    def questions(p):
        """The product's questions for the buyer: [{label, long, required}], at most 3."""
        try:
            got = json.loads((p.get("custom_fields") if hasattr(p, "get") else "") or "[]")
            return [{"label": str(x.get("label", ""))[:200], "long": bool(x.get("long")), "required": bool(x.get("required")),
                     "photo": bool(x.get("photo"))}
                    for x in got if str(x.get("label", "")).strip()][:MAX_QUESTIONS]
        except (ValueError, TypeError, AttributeError):
            return []

    def questions_from_form(f):
        qs = []
        for i in range(MAX_QUESTIONS):
            label = f.get("q_label_{}".format(i), "").strip()[:200]
            if label:
                kind = f.get("q_long_{}".format(i), "0")
                qs.append({"label": label, "long": kind == "1", "photo": kind == "photo", "required": bool(f.get("q_req_{}".format(i)))})
        return json.dumps(qs) if qs else ""

    def answers_of(l):
        """A cart line's or order line's answers: [{q, a}]."""
        a = l.get("answers") if hasattr(l, "get") else None
        if isinstance(a, list):
            return a
        try:
            return json.loads(a or "[]")
        except (ValueError, TypeError):
            return []

    def how_for(p, how):
        """How this item gets to the buyer. One way: that way. Several: the buyer's choice, or shipping when it can't go
        the chosen way (a hat that only ships, in an order picked up at the market)."""
        m = methods(p)
        if not m:
            return p["fulfillment"]  # a pass, or electronic delivery
        if len(m) == 1:
            return m[0]
        if how in m:
            return how
        if how in METHOD_ORDER and "ship" in m:
            return "ship"
        return ""

    def totals(lines, ship_state="", how=""):
        s = settings()
        sub = round(sum(l["amount"] for l in lines), 2)
        flexible = [l for l in lines if len(methods(l["product"])) > 1]
        options = [h for h in METHOD_ORDER if any(h in methods(l["product"]) for l in flexible)]
        choice = bool(flexible)
        ship_always = any(methods(l["product"]) == ["ship"] for l in lines)
        hows = {how_for(l["product"], how) for l in lines}
        ships = any(how_for(l["product"], how) == "ship" for l in lines)
        shipping = shipping_for(lines, how) if ships else 0.0
        state = (ship_state or "").strip().upper()
        home = (s.get("home_state") or "MO").upper()
        taxable = 0.0
        for l in lines:
            p = l["product"]
            if not p["taxable"]:
                continue
            if how_for(p, how) == "ship" and state and state != home:
                continue  # shipped out of state: no Missouri tax (mirrors how Square handled it)
            taxable += l["amount"]
        tax = round(taxable * float(s["tax_rate"]) / 100.0, 2)
        return {"sub": sub, "shipping": shipping, "tax": tax, "total": round(sub + shipping + tax, 2), "ships": ships,
                "choice": choice, "options": options, "ship_always": ship_always, "how": how if choice else "",
                "market": "fmo" in hows, "farm": "pickup" in hows,
                "market_always": any(methods(l["product"]) == ["fmo"] for l in lines),
                "flat": shipping_for(lines, "ship"), "free_over": s.get("free_ship_over")}

    def shipping_for(lines, how):
        """The buyer's shipping: the highest item's charge in full, plus the add-on for every other item shipped,
        and nothing once the shipped items reach the free-shipping amount."""
        s = settings()
        charges, value = [], 0.0
        for l in lines:
            if how_for(l["product"], how) == "ship":
                charges += [l["product"]["ship_charge"]] * int(l["qty"])
                value += l["amount"]
        if not charges:
            return 0.0
        free = s.get("free_ship_over")
        if free not in (None, "") and value >= float(free):
            return 0.0
        return round(max(charges) + float(s.get("ship_extra_item") or 0) * (len(charges) - 1), 2)

    # ------------------------------------------------------------ made to order, market pickup, weekly capacity (Nov 29, 2026)
    def methods(p):
        """The ways an item can get to the buyer, in a fixed order: ship, farm pickup, market pickup."""
        if p["kind"] == "pass":
            return []
        f = p["fulfillment"]
        m = [x for x in ("ship", "pickup") if f in (x, "both")]
        if p.get("fmo"):
            m.append("fmo")
        return m

    def method_label(how, s=None):
        s = s or settings()
        return {"ship": "Ship it to me", "pickup": W["pickup"], "fmo": "Pick it up at the " + s["market_name"]}.get(how, "")

    def clock(hhmm):
        """'09:00' -> '9am', '13:30' -> '1:30pm'."""
        try:
            h, m = (int(x) for x in str(hhmm).split(":"))
        except ValueError:
            return str(hhmm or "")
        return "{}{}{}".format(h % 12 or 12, ":{:02d}".format(m) if m else "", "am" if h < 12 else "pm")

    def short_day(d):
        return "{:%a}, {:%b} {}".format(d, d, d.day)

    def market_days(s=None):
        """Every market day on the list (switched-off ones included), soonest first."""
        s = s or settings()
        out = []
        for x in s.get("market_dates") or []:
            try:
                d = dt.date.fromisoformat(str(x.get("date", ""))[:10])
            except ValueError:
                continue
            start, end = x.get("start") or MARKET_HOURS[0], x.get("end") or MARKET_HOURS[1]
            out.append({"date": d, "iso": d.isoformat(), "start": start, "end": end, "off": bool(x.get("off")),
                        "label": "{}, {}–{}".format(short_day(d), clock(start), clock(end))})
        return sorted(out, key=lambda x: x["iso"])

    def market_closes(day, s=None):
        """When orders for a market day stop: cutoff days before, at the cutoff time (farm time)."""
        s = s or settings()
        try:
            h, m = (int(x) for x in str(s.get("market_cutoff_time") or "08:00").split(":"))
        except ValueError:
            h, m = 8, 0
        d = day - dt.timedelta(days=int(s.get("market_cutoff_days") or 0))
        return dt.datetime(d.year, d.month, d.day, h, m, tzinfo=fp.TZ)

    def lead_of(lines):
        return max([int(l["product"].get("lead_days") or 0) for l in lines if methods(l["product"])] or [0])

    def week_of(d):
        monday = d - dt.timedelta(days=d.weekday())
        return monday, monday + dt.timedelta(days=6)

    def booked(pid, day, con=None):
        """How many of a product are due in the week of `day`: paid orders, and checkouts still holding theirs."""
        a, b = week_of(day)
        r = (con or db()).execute("""SELECT COALESCE(SUM(l.qty), 0) FROM shop_order_lines l JOIN shop_orders o ON o.id = l.order_id
                     WHERE l.product_id = ? AND o.ready_on BETWEEN ? AND ?
                       AND (o.status = 'paid' OR (o.status = 'pending' AND o.hold_expires > ?))""",
                                  (pid, a.isoformat(), b.isoformat(), now().isoformat())).fetchone()
        return int(r[0] or 0)

    def has_room(lines, day, con=None):
        """Whether every item with a most-per-week still fits in the week of `day` with this order added."""
        want = {}
        for l in lines:
            p = l["product"]
            if methods(p) and p.get("week_cap") not in (None, ""):
                want[p["id"]] = (want.get(p["id"], (0, p))[0] + int(l["qty"]), p)
        return all(booked(pid, day, con) + n <= int(p["week_cap"]) for pid, (n, p) in want.items())

    def scheduled(lines):
        """Whether an order needs a due day: something takes days to make or has a most-per-week."""
        return any(methods(l["product"]) and (int(l["product"].get("lead_days") or 0) or l["product"].get("week_cap") not in (None, ""))
                   for l in lines)

    def market_choices(lines, con=None):
        """The market days this order can be picked up on: still taking orders, far enough out for anything made to
        order, and with room that week for anything with a most-per-week."""
        s = settings()
        earliest = now().date() + dt.timedelta(days=lead_of(lines))
        return [x for x in market_days(s) if not x["off"] and x["date"] >= earliest and market_closes(x["date"], s) > now()
                and has_room(lines, x["date"], con)]

    def ready_day(lines, con=None):
        """For shipping or farm pickup: the first day, past the time it takes to make, in a week with room."""
        d = now().date() + dt.timedelta(days=lead_of(lines))
        for _ in range(CAPACITY_WEEKS):
            if has_room(lines, d, con):
                return d
            d = week_of(d)[1] + dt.timedelta(days=1)  # the next Monday
        return None

    def housekeeping():
        db().execute("UPDATE shop_orders SET status='expired' WHERE status='pending' AND hold_expires < ?", (now().isoformat(),))

    def send_email(to, subject, body, spare=0, html=""):
        """A copy on the shop's Emails page, and a real email while Settings > Email > Send shop emails for real is on.
        spare: see farm_mail.deliver (the farm's own notices give way to customers' emails). html: the formatted version,
        sent along with the plain text (each email app shows the one it can)."""
        if not to:
            return
        cur = db().execute("""INSERT INTO outbox(booking_id, channel, recipient, subject, body, created_at, email_html)
                              VALUES (NULL, 'email', ?, ?, ?, ?, ?)""", (to, subject, body, now().isoformat(), html or ""))
        farm_mail.deliver(db(), cur.lastrowid, "shop", spare=spare, identity=identity(db()))  # records sent / waiting / not sent on the message

    def save_photo(data_url):
        m = re.match(r"^data:image/(jpeg|png|webp);base64,(.+)$", data_url or "", re.S)
        if not m:
            return None
        name = secrets.token_hex(6) + "." + ("jpg" if m.group(1) == "jpeg" else m.group(1))
        data = base64.b64decode(m.group(2))
        if r2:
            r2.put_object(Bucket=r2_bucket, Key=photo_dir + name, Body=data, ContentType="image/" + m.group(1))
        else:
            with open(os.path.join(uploads, name), "wb") as f:
                f.write(data)
        return name

    IMAGE_KINDS = {b"\xff\xd8\xff": "jpg", b"\x89PNG": "png", b"RIFF": "webp"}

    def save_custom_photo(data):
        """A buyer's reference photo (a pet to paint, say). Kept apart from product photos under a long random name,
        so only the buyer and the farm, who have the link, can see it. Returns the name, or None if it isn't a photo."""
        kind = next((k for sig, k in IMAGE_KINDS.items() if data[:len(sig)] == sig), None)
        if not kind or (kind == "webp" and data[8:12] != b"WEBP") or len(data) > CUSTOM_PHOTO_MAX:
            return None
        name = secrets.token_hex(16) + "." + kind
        ctype = "image/" + ("jpeg" if kind == "jpg" else kind)
        if r2:
            r2.put_object(Bucket=r2_bucket, Key=photo_dir + "custom/" + name, Body=data, ContentType=ctype)
        else:
            os.makedirs(os.path.join(uploads, "custom"), exist_ok=True)
            with open(os.path.join(uploads, "custom", name), "wb") as fh:
                fh.write(data)
        return name

    def custom_photo_from_form(i):
        """The photo for question i: shrunk on the buyer's phone (photo_i, a data: address), or the file itself."""
        text = request.form.get("photo_{}".format(i), "")
        m = re.match(r"^data:image/(jpeg|png|webp);base64,(.+)$", text, re.S)
        if m:
            try:
                return save_custom_photo(base64.b64decode(m.group(2)))
            except (ValueError, TypeError):
                return None
        up = request.files.get("file_{}".format(i))
        if up and up.filename:
            return save_custom_photo(up.read(CUSTOM_PHOTO_MAX + 1))
        return None

    def photo_view(p):
        """How a product photo sits in its box: fit 'fill' (cover, drag + zoom) or 'whole' (nothing cut off)."""
        v = {"fit": "fill", "x": 50.0, "y": 50.0, "zoom": 1.0}
        try:
            got = json.loads((p.get("photo_view") if hasattr(p, "get") else "") or "{}")
            if got.get("fit") in ("fill", "whole"):
                v["fit"] = got["fit"]
            v["x"] = min(100.0, max(0.0, float(got.get("x", 50))))
            v["y"] = min(100.0, max(0.0, float(got.get("y", 50))))
            v["zoom"] = min(4.0, max(1.0, float(got.get("zoom", 1))))
        except (ValueError, TypeError, AttributeError):
            pass
        return v

    def photo_view_from_form(f):
        def n(k, lo, hi, d):
            try:
                return round(min(hi, max(lo, float(f.get(k, d)))), 2)
            except (TypeError, ValueError):
                return d
        return json.dumps({"fit": "whole" if f.get("photo_fit") == "whole" else "fill",
                           "x": n("photo_x", 0, 100, 50), "y": n("photo_y", 0, 100, 50), "zoom": n("photo_zoom", 1, 4, 1)})

    def plain(x):
        """120.0 -> 120, 12.5 -> 12.50, for number boxes in the admin."""
        from jinja2 import Undefined
        if x is None or isinstance(x, Undefined) or x == "":
            return ""  # blank on a brand-new product
        try:
            x = float(x)
        except (TypeError, ValueError):
            return ""
        return str(int(x)) if x == int(x) else "{:.2f}".format(x)

    app.jinja_env.filters["plain"] = plain
    def due_text(o):
        """What an order's buyer (and the farm) should know about when: the market pickup, or when it'll be ready."""
        hows = {l["fulfillment"] for l in o["lines"]}
        out = []
        if "fmo" in hows and o.get("pickup_when"):
            out.append("Pick up: " + o["pickup_when"] + (". " + settings().get("market_where") if settings().get("market_where") else "") + ".")
        if o.get("ready_on") and "fmo" not in hows:
            d = dt.date.fromisoformat(o["ready_on"][:10])
            if "pickup" in hows:
                out.append("Ready around {}. We'll {} when it is.".format(short_day(d), "be in touch" if store else "text you"))
            if "ship" in hows:
                out.append("Ships around {}.".format(short_day(d)))
        return out

    def answer_text(a, external=False):
        """One answer in words: a photo's answer is its link."""
        if a.get("photo"):
            return url_for("custom_photo", name=a["photo"], _external=external)
        return a.get("a", "")

    app.jinja_env.globals.update(money=money, nice_day=fp.nice_day, nice_when=nice_when, pretty_code=fp.pretty_code,
                                 booking_url=booking_url, is_admin=is_admin, photo_view=photo_view,
                                 questions=questions, choices_of=choices_of, photos_of=photos_of, gallery=gallery, MAX_MORE_PHOTOS=MAX_MORE_PHOTOS, answers_of=answers_of, short_day=short_day, due_text=due_text,
                                 method_label=method_label, W=W, STORE=store, SITE=store["name"] if store else "Gooseberry Bridge Farm",
                                 ACCENT=store["colors"]["main"] if store else "#2F5D3A",
                                 ACCENT_TINT=store["colors"]["tint"] if store else "#E8F0DD",
                                 farm_staff=farm_staff, LOWER_48=LOWER_48, HOSTED=hosted, OWN=own, SHELF=bool(store and store.get("shelf")), THEME=(store or {}).get("theme", ""),
                                 # A friend's customers see a plain page; the friend sees the build number in the admin.
                                 build_footer=(lambda: farm_build.footer() if "/admin" in request.path else "") if store else farm_build.footer)

    @app.before_request
    def not_in_a_friends_shop():
        if store and request.endpoint in (STORE_OFF - OWN_ON if own else STORE_OFF):
            abort(404)

    def ship_notice():
        """The shipping notice, if it's on, has words, and its last day hasn't passed ("" otherwise)."""
        s = settings()
        if not s.get("ship_notice_on") or not (s.get("ship_notice") or "").strip():
            return ""
        until = s.get("ship_notice_until") or ""
        if until and now().date().isoformat() > until:
            return ""
        return s["ship_notice"].strip()

    @app.context_processor
    def inject():
        return {"SS": settings(), "cart_count": sum(cart().values()),
                "SHIP_NOTICE": ship_notice() if request.endpoint in NOTICE_PAGES else "", "ship_notice": ship_notice}

    @app.before_request
    def before():
        housekeeping()
        public = request.endpoint in {"home", "page", "product", "cart_view", "cart_add", "cart_update", "checkout"}
        if public and settings()["shop_hidden"] and not is_admin():
            s = settings()
            if store and store.get("soon_page"):  # a shop that's still being set up: its name and look, and where to sign in
                return render_template("store/soon.html", body=s["shop_hidden_message"]), 200
            return render_template("message.html", title="The shop is closed", body=s["shop_hidden_message"]), 200

    # ------------------------------------------------------------ customer pages
    @app.get("/")
    def home():
        pages = [dict(p, state=page_state(p)) for p in rows("SELECT * FROM shop_pages WHERE archived = 0 AND hidden = 0 ORDER BY sort, id")]
        pages = [p for p in pages if p["state"] in ("open", "upcoming")]
        for p in pages:
            p["products"] = visible_products(p["id"], include_upcoming=True)
        if store and store.get("theme"):  # a shop with a look of its own has its own front page (templates/store/home_<theme>.html)
            # Fabric switched on to sell from the Shelf. Only her and her helpers see it until a shopper can buy a cut (shop/shelf.py).
            fabrics = app.extensions["shelf"]["listed"]() if store.get("shelf") and is_admin() else []
            return render_template("store/home_{}.html".format(store["theme"]), pages=pages, products=visible_products(), fabrics=fabrics)
        return render_template("home.html", pages=pages, products=visible_products(),
                               booking_open=not playdate_settings().get("booking_hidden"))

    @app.get("/s/<slug>")
    def page(slug):
        p = row("SELECT * FROM shop_pages WHERE slug=? AND archived = 0", slug)
        if not p or (p["hidden"] and not is_admin()):
            abort(404)
        p["state"] = page_state(p) if not p["hidden"] else "hidden"
        products = [decorate(x) for x in rows("SELECT * FROM shop_products WHERE page_id=? AND archived=0 AND (hidden=0 OR ?=1) ORDER BY sort, id",
                                                p["id"], 1 if is_admin() else 0)]
        return render_template("page.html", p=p, products=products)

    @app.get("/p/<int:pid>")
    def product(pid):
        p = row("SELECT * FROM shop_products WHERE id=? AND archived=0", pid)
        if not p or (p["hidden"] and not is_admin()):
            abort(404)
        p = decorate(p)
        if p["state"] == "hidden" and not is_admin():
            abort(404)
        return render_template("product.html", p=p)

    @app.get("/photos/<name>")
    def photo(name):
        if not re.match(r"^[a-f0-9]+\.(jpg|png|webp)$", name):
            abort(404)
        if not r2:
            return send_from_directory(uploads, name, max_age=30 * 24 * 3600)
        try:
            obj = r2.get_object(Bucket=r2_bucket, Key=photo_dir + name)
        except Exception:  # noqa: BLE001
            abort(404)
        return Response(obj["Body"].read(), mimetype=obj.get("ContentType") or "image/jpeg",
                        headers={"Cache-Control": "public, max-age=2592000"})

    @app.get("/custom-photo/<name>")
    def custom_photo(name):
        if not re.match(r"^[a-f0-9]{32}\.(jpg|png|webp)$", name):
            abort(404)
        headers = {"Cache-Control": "private, max-age=86400", "X-Robots-Tag": "noindex"}
        if not r2:
            resp = send_from_directory(os.path.join(uploads, "custom"), name, max_age=86400)
            resp.headers.update(headers)
            resp.cache_control.public = False
            return resp
        try:
            obj = r2.get_object(Bucket=r2_bucket, Key=photo_dir + "custom/" + name)
        except Exception:  # noqa: BLE001
            abort(404)
        return Response(obj["Body"].read(), mimetype=obj.get("ContentType") or "image/jpeg", headers=headers)

    @app.post("/cart/add")
    def cart_add():
        pid = request.form.get("product_id", type=int)
        qty = max(1, min(20, request.form.get("qty", 1, type=int) or 1))
        p = row("SELECT * FROM shop_products WHERE id=?", pid)
        if not p:
            abort(404)
        p = decorate(p)
        if not p["buyable"]:
            flash("Sorry, {} isn't available right now.".format(p["name"]))
            return redirect(url_for("product", pid=pid))
        owner = None
        if p["kind"] == "pass":
            # Passes go in one at a time, each its own line; who each one is for is asked once, at checkout.
            qty = 1
            owner = {"gift": None, "name": ""}
        answers, missing = [], []
        chosen = None
        if p["options"]:
            chosen = next((x for x in p["options"] if x["id"] == request.form.get("choice")), None)
            if not chosen:
                flash("Please choose a {}.".format(p["options_label"].lower()))
                return redirect(url_for("product", pid=pid))
            if chosen["left"] == 0:
                flash("Sorry, {} is sold out.".format(chosen["name"]))
                return redirect(url_for("product", pid=pid))
            answers.append({"q": p["options_label"], "a": chosen["name"], "choice": chosen["id"]})
        bad_photo = False
        for i, q in enumerate(questions(p)):
            if q["photo"]:
                sent = request.form.get("photo_{}".format(i)) or (request.files.get("file_{}".format(i)) and request.files["file_{}".format(i)].filename)
                name = custom_photo_from_form(i) if sent else None
                if sent and not name:
                    bad_photo = True
                elif name:
                    answers.append({"q": q["label"], "a": "Photo", "photo": name})
                elif q["required"]:
                    missing.append(q["label"])
                continue
            a = request.form.get("answer_{}".format(i), "").strip()[:MAX_ANSWER]
            if q["required"] and not a:
                missing.append(q["label"])
            if a:
                answers.append({"q": q["label"], "a": a})
        if bad_photo:
            flash("That photo didn't come through. Please try a JPEG or PNG photo (a screenshot of it works too).")
            return redirect(url_for("product", pid=pid))
        if missing:
            flash("Please answer: {}".format("; ".join(missing)))
            return redirect(url_for("product", pid=pid))
        # The same item with different answers (say, two books inscribed differently) is its own cart line,
        # and so is every pass.
        if owner is not None:
            key = "{}:{}".format(pid, secrets.token_hex(4))
        else:
            key = str(pid) if not answers else "{}:{}".format(
                pid, hashlib.sha1(json.dumps(answers, sort_keys=True).encode()).hexdigest()[:8])
        c = cart()
        others = sum(n for k, n in c.items() if pid_of(k) == pid and k != key)
        want = c.get(key, 0) + qty
        if p["per_order_limit"]:
            want = min(want, int(p["per_order_limit"]) - others)
        if p["left"] is not None:
            want = min(want, p["left"] - others)
        if chosen and chosen["left"] is not None:
            ca = cart_answers()
            same = sum(n for k, n in c.items() if pid_of(k) == pid and k != key and choice_in(ca.get(k, [])) == chosen["id"])
            want = min(want, chosen["left"] - same)
        if want <= 0:
            flash("You already have as many {} in your cart as you can buy.".format("{} ({})".format(p["name"], chosen["name"]) if chosen else p["name"]))
            return redirect(url_for("cart_view"))
        c[key] = want
        session["cart"] = c
        if answers:
            saved = cart_answers()
            saved[key] = answers
            session["cart_answers"] = saved
        if owner is not None:
            owners = cart_owners()
            owners[key] = owner
            session["cart_owners"] = owners
            flash("Added {} to your cart.".format(p["name"]))
            return redirect(url_for("cart_view"))
        flash("Added {} to your cart.".format(p["name"]))
        return redirect(url_for("cart_view"))

    @app.post("/cart/update")
    def cart_update():
        c = cart()
        for key in list(c):
            v = request.form.get("qty_" + key, type=int)
            if v is not None:
                p = row("SELECT per_order_limit, kind FROM shop_products WHERE id=?", pid_of(key))
                most = 1 if p and p["kind"] == "pass" else (int(p["per_order_limit"]) if p and p["per_order_limit"] else 20)
                c[key] = max(0, min(most, v))
        session["cart"] = {k: v for k, v in c.items() if v > 0}
        session["cart_answers"] = {k: v for k, v in cart_answers().items() if k in session["cart"]}
        session["cart_owners"] = {k: v for k, v in cart_owners().items() if k in session["cart"]}
        return redirect(url_for("cart_view"))

    @app.get("/cart")
    def cart_view():
        lines = cart_lines()
        return render_template("cart.html", lines=lines, t=totals(lines))

    @app.route("/checkout", methods=["GET", "POST"])
    def checkout():
        lines = cart_lines()
        if not lines:
            return redirect(url_for("cart_view"))
        s = settings()
        f = request.form
        errors = []
        if request.method == "POST":
            name, email, phone = f.get("name", "").strip(), f.get("email", "").strip(), f.get("phone", "").strip()
            ship = {k: f.get("ship_" + k, "").strip() for k in ("name", "line1", "line2", "city", "state", "zip")}
            how = f.get("how", "")
            t = totals(lines, ship["state"], how)
            if t["choice"] and how not in t["options"]:
                errors.append("Please choose how you'd like to get your order.")
            elif t["market"] and t["farm"]:
                errors.append("{} can only be picked up at the farm, so please choose farm pickup (or shipping) for this order.".format(
                    ", ".join(l["product"]["name"] for l in lines if how_for(l["product"], how) == "pickup")))
            market_day = f.get("market_date", "") if t["market"] else ""
            if t["market"] and not market_day:
                errors.append("Please choose the market day you'll pick up your order.")
            if (t["market"] or t["farm"]) and not phone:
                errors.append("Please add a mobile number so {} can arrange your pickup.".format(store["owner"]) if store else
                              "Please add a mobile number so we can text you when it's ready.")
            if not t["ships"]:
                ship = {k: "" for k in ship}  # picking up: don't keep an address they may have started typing
            if not name:
                errors.append("Please enter your name.")
            if "@" not in email:
                errors.append("Please enter a valid email so we can send your order.")
            if t["ships"] and not (ship["line1"] and ship["city"] and ship["state"] and ship["zip"]):
                errors.append("Please fill in the shipping address.")
            elif t["ships"] and store and ship["state"].upper() not in LOWER_48:
                errors.append("Sorry, we only ship to the lower 48 states." + (" You can choose local pickup instead." if "pickup" in t["options"] else ""))
            if not f.get("agree"):
                errors.append("Please agree to the terms.")
            # Who each pass is for (set on the pass page; can be changed here).
            owners = cart_owners()
            for l in lines:
                if l["product"]["kind"] != "pass":
                    continue
                who = f.get("owner_" + l["key"], "")
                gname = f.get("gift_" + l["key"], l["owner"]["name"]).strip()[:80]
                l["owner"] = owners[l["key"]] = {"gift": {"me": False, "gift": True}.get(who), "name": gname if who == "gift" else ""}
                if who not in ("me", "gift"):
                    errors.append("Please choose who the {} is for.".format(l["product"]["name"]))
                elif who == "gift" and not gname:
                    errors.append("Please add the name of the person getting the {}.".format(l["product"]["name"]))
            session["cart_owners"] = owners
            ip = request.remote_addr or ""
            con = db()
            if not errors:
                con.execute("BEGIN IMMEDIATE")
                try:
                    pending = con.execute("SELECT COUNT(*) FROM shop_orders WHERE status='pending' AND hold_ip=? AND hold_expires > ?",
                                          (ip, now().isoformat())).fetchone()[0]
                    if pending >= MAX_PENDING_PER_VISITOR:
                        errors.append("You have several checkouts open. Please finish one or wait a few minutes.")
                    wanted = {}
                    for l in lines:
                        wanted[l["product"]["id"]] = wanted.get(l["product"]["id"], 0) + l["qty"]
                    for pid, n in wanted.items():
                        p = decorate(row("SELECT * FROM shop_products WHERE id=?", pid))
                        if not p["buyable"] or (p["left"] is not None and p["left"] < n):
                            errors.append("Sorry, {} just sold out or isn't on sale anymore.".format(p["name"]) if p["left"] == 0 or not p["buyable"]
                                          else "Only {} {} left.".format(p["left"], p["name"]))
                        elif p["per_order_limit"] and n > int(p["per_order_limit"]):
                            errors.append("You can buy up to {} {} per order.".format(p["per_order_limit"], p["name"]))
                        if p["options"] and p["buyable"]:  # enough of each color?
                            mine = {}
                            for l in lines:
                                if l["product"]["id"] == pid:
                                    cid = choice_in(l["answers"])
                                    mine[cid] = mine.get(cid, 0) + l["qty"]
                            have = {x["id"]: x for x in p["options"]}
                            for cid, k in mine.items():
                                x = have.get(cid)
                                if not x:
                                    errors.append("Please choose a {} for {}: take it out of your cart and add it again.".format(p["options_label"].lower(), p["name"]))
                                elif x["left"] is not None and x["left"] < k:
                                    errors.append("Sorry, {} in {} just sold out.".format(p["name"], x["name"]) if x["left"] == 0
                                                  else "Only {} {} left in {}.".format(x["left"], p["name"], x["name"]))
                    ready_on, pickup_when = "", ""
                    if not errors and t["market"]:
                        pick = next((x for x in market_choices(lines, con) if x["iso"] == market_day), None)
                        if pick:
                            ready_on = pick["iso"]
                            pickup_when = "{} at the {}".format(pick["label"], s["market_name"])
                        else:
                            errors.append("Sorry, that market day just filled up or closed. Please choose another day.")
                    elif not errors and scheduled(lines):
                        d = ready_day(lines, con)
                        if d:
                            ready_on = d.isoformat()
                        else:
                            errors.append("Sorry, we're booked up on custom orders for now. Please check back soon.")
                    if errors:
                        con.execute("ROLLBACK")
                    else:
                        code = fp.new_code(con, "shop_orders")
                        terms = terms_for(lines, s)
                        cur = con.execute("""INSERT INTO shop_orders(code, status, name, email, phone, ship_name, ship_line1, ship_line2,
                                ship_city, ship_state, ship_zip, subtotal, shipping, tax, total, agreed_terms, agreed_at, created_at,
                                hold_expires, hold_ip, test, ready_on, pickup_when) VALUES (?, 'pending', ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                                          (code, name, email, phone, ship["name"] or name, ship["line1"], ship["line2"], ship["city"],
                                           ship["state"].upper(), ship["zip"], t["sub"], t["shipping"], t["tax"], t["total"],
                                           terms, now().isoformat(), now().isoformat(),
                                           (now() + dt.timedelta(minutes=HOLD_MINUTES)).isoformat(), ip,
                                           0 if stripe_mode == "live" else 1,  # no real money yet: a test order
                                           ready_on, pickup_when))
                        oid = cur.lastrowid
                        for l in lines:
                            p = l["product"]
                            gifts = [l["owner"]["name"]] if p["kind"] == "pass" else []
                            con.execute("""INSERT INTO shop_order_lines(order_id, product_id, kind, name, unit_price, qty, fulfillment, taxable, gift_for,
                                           answers, choice) VALUES (?,?,?,?,?,?,?,?,?,?,?)""", (oid, p["id"], p["kind"], p["name"], p["price"], l["qty"],
                                                                         how_for(p, how), p["taxable"], json.dumps(gifts),
                                                                         json.dumps(l["answers"]) if l["answers"] else "", choice_in(l["answers"])))
                        con.execute("COMMIT")
                        return redirect(url_for("pay", code=code))
                except Exception:
                    con.execute("ROLLBACK")
                    raise
        state = f.get("ship_state", "")
        t = totals(lines, state, f.get("how", ""))
        both_ways = {h: totals(lines, state, h) for h in t["options"]} if t["choice"] else {}
        choosers = [l["product"]["name"] for l in lines if len(methods(l["product"])) > 1]
        markets = market_choices(lines) if ("fmo" in t["options"] or t["market_always"]) else []
        ready = ready_day(lines) if scheduled(lines) else None
        made = [l["product"] for l in lines if methods(l["product"]) and l["product"]["lead_days"]]
        return render_template("checkout.html", lines=lines, t=t, both_ways=both_ways, choosers=choosers, errors=errors, f=f,
                               terms=terms_for(lines, s).split("\n\n"), markets=markets, ready=ready, made=made,
                               market_name=s["market_name"], market_where=s.get("market_where") or "",
                               labels={h: method_label(h, s) for h in METHOD_ORDER})

    def terms_for(lines, s):
        parts, seen = [s["terms"]], set()
        for l in lines:
            p = l["product"]
            if p["id"] in seen:
                continue  # two of the same pass: its terms once
            seen.add(p["id"])
            if p["kind"] == "pass" and (p["season_label"] or p["valid_until"]):
                bit = "{}: {}".format(p["name"], p["season_label"] or "")
                if p["valid_until"]:
                    bit += " (credits can be used through {})".format(fp.nice_day(p["valid_until"]))
                parts.append(bit.strip())
            if p["terms"]:
                parts.append("{}: {}".format(p["name"], p["terms"]))
        return "\n\n".join(x for x in parts if x)

    def order_by_code(code):
        o = row("SELECT * FROM shop_orders WHERE code=?", fp.clean_code(code))
        if not o:
            abort(404)
        o["lines"] = rows("SELECT * FROM shop_order_lines WHERE order_id=? ORDER BY id", o["id"])
        o["passes"] = rows("SELECT * FROM shop_passes WHERE order_id=? ORDER BY id", o["id"])
        return o

    # ------------------------------------------------------------ paying
    app_tag = "store:" + store_key if store else "farm-shop"  # on every Stripe payment, so the two can be told apart

    def cents(x):
        return int(round(float(x or 0) * 100))

    def sdict(obj):
        """Stripe's library hands back its own objects (not dicts, so .get() fails on them); this makes plain dicts."""
        return obj.to_dict() if hasattr(obj, "to_dict") else obj

    def finish_order(oid, method, payment="", amount=None):
        """Marks an order paid, makes its passes and emails the receipt: exactly once, however many times it's called
        (Stripe's message and the buyer's return can arrive together). Returns True only for the call that did it."""
        con = db()
        con.execute("BEGIN IMMEDIATE")
        try:
            fresh = dict(con.execute("SELECT * FROM shop_orders WHERE id=?", (oid,)).fetchone())
            if fresh["status"] == "paid":
                con.execute("ROLLBACK")
                return False
            notes = []
            if method == "test_card" and (fresh["status"] != "pending" or (fresh["hold_expires"] or "") < now().isoformat()):
                con.execute("ROLLBACK")
                return False
            if fresh["status"] != "pending":
                # Money was taken, so the order stands, but its items may have gone back on sale in the meantime.
                notes.append("Paid after the checkout hold ran out: check that the items are still in stock.")
            if amount is not None and int(amount) != cents(fresh["total"]):
                notes.append("Stripe charged {} but the order total is {}.".format(money(int(amount) / 100.0), money(fresh["total"])))
            con.execute("""UPDATE shop_orders SET status='paid', paid_at=?, method=?, hold_expires=NULL, stripe_payment=?,
                           amount_paid=?, pay_note=? WHERE id=?""",
                        (now().isoformat(), method, payment or "", amount, " ".join(notes), oid))
            for l in [dict(r) for r in con.execute("SELECT * FROM shop_order_lines WHERE order_id=? ORDER BY id", (oid,))]:
                if l["kind"] != "pass":
                    continue
                p = row("SELECT * FROM shop_products WHERE id=?", l["product_id"]) or {}
                credit_rows = [(c["credit_type_id"], c["qty"]) for c in rows(
                    "SELECT credit_type_id, qty FROM shop_product_credits WHERE product_id=? ORDER BY id", l["product_id"])]
                gifts = json.loads(l["gift_for"] or "[]")
                for i in range(int(l["qty"])):
                    fp.create_pass(con, l["name"], credit_rows, holder=fresh["name"], gift_for=(gifts[i] if i < len(gifts) else ""),
                                   email=fresh["email"], season_label=p.get("season_label", ""), valid_until=p.get("valid_until", ""),
                                   source="sale", order_id=oid, product_id=l["product_id"], by_whom="shop")
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        o = order_by_code(fresh["code"])
        email_order(o)
        try:
            email_new_order(o)
        except Exception:  # noqa: BLE001  a notice to the farm must never get in the way of an order
            app.logger.exception("New-order email failed for order %s", o["code"])
        return True

    def settle_with_stripe(o):
        """Asks Stripe about the order's payment page and finishes the order if it's been paid.
        Returns Stripe's session (a dict) or None if there isn't one or Stripe couldn't be reached."""
        sid = o.get("stripe_session") or ""
        if not stripe or not sid.startswith("cs_") or o["status"] == "paid":
            return None
        try:
            cs = sdict(stripe.checkout.Session.retrieve(sid, api_key=stripe_key))
        except Exception:  # noqa: BLE001
            app.logger.exception("Stripe lookup failed for order %s", o["code"])
            return None
        if cs.get("payment_status") == "paid":
            finish_order(o["id"], "stripe", cs.get("payment_intent") or "", cs.get("amount_total"))
        elif cs.get("status") == "complete":
            note_processing(o["id"])
        return cs

    def note_processing(oid):
        """The buyer finished Stripe's page with a payment that takes days to clear (a bank payment): keep their items
        held while it clears. Stripe's async_payment_succeeded message then finishes the order."""
        db().execute("UPDATE shop_orders SET hold_expires=?, pay_note=? WHERE id=? AND status='pending'",
                     ((now() + dt.timedelta(days=PROCESSING_DAYS)).isoformat(),
                      "Payment is still clearing (a bank payment). The passes and receipt go out when Stripe confirms it.", oid))

    def processing_page(o):
        return render_template("message.html", title="Your payment is processing",
                               body="Thanks, {}! Your bank payment is on its way, which can take a few business days. "
                                    "We'll email your receipt{} as soon as it clears.".format(
                                        o["name"].split(" ")[0], " and passes" if any(l["kind"] == "pass" for l in o["lines"]) else ""))

    def stripe_lines(o):
        items = []
        for l in o["lines"]:
            product = {"name": l["name"]}
            said = "; ".join("{}: {}".format(x["q"], x["a"]) for x in answers_of(l))
            if l.get("kind") == "pass":
                try:
                    gift = (json.loads(l.get("gift_for") or "[]") or [""])[0]
                except (ValueError, TypeError):
                    gift = ""
                said = ("A gift for " + gift if gift else "For you") + ("; " + said if said else "")
            if said:
                product["description"] = said[:400]
            items.append({"quantity": int(l["qty"]), "price_data": {"currency": "usd", "unit_amount": cents(l["unit_price"]),
                                                                    "product_data": product}})
        if o["shipping"]:
            items.append({"quantity": 1, "price_data": {"currency": "usd", "unit_amount": cents(o["shipping"]),
                                                        "product_data": {"name": "Shipping"}}})
        if o["tax"]:
            items.append({"quantity": 1, "price_data": {"currency": "usd", "unit_amount": cents(o["tax"]),
                                                        "product_data": {"name": "Sales tax"}}})
        if sum(x["quantity"] * x["price_data"]["unit_amount"] for x in items) != cents(o["total"]):
            # Rounding never should, but if the pieces don't add up exactly, charge the order total as one line.
            items = [{"quantity": 1, "price_data": {"currency": "usd", "unit_amount": cents(o["total"]),
                                                    "product_data": {"name": "Order {}".format(fp.pretty_code(o["code"]))}}}]
        return items

    def pay_with_stripe(o):
        cs = settle_with_stripe(o)
        o = order_by_code(o["code"])
        if o["status"] == "paid":
            return redirect(url_for("order", code=o["code"]))
        if cs and cs.get("status") == "open" and cs.get("url"):
            return redirect(cs["url"])  # their payment page is still open: back to it, never a second one
        if cs and cs.get("status") == "complete" and o["status"] == "pending":
            return processing_page(o)  # paid with something that takes days to clear: never a second payment page
        if o["status"] != "pending":
            return timed_out(o)
        if (o.get("stripe_session") or "").startswith("cs_") and cs is None:
            return could_not_start(o)  # couldn't ask Stripe about their open page: never risk a second one
        if cents(o["total"]) == 0:
            finish_order(o["id"], "free")
            return redirect(url_for("order", code=o["code"]))
        if cents(o["total"]) < 50:
            return render_template("message.html", title="That's too small to pay by card",
                                   body="Card payments need to be at least 50¢. Please add something to your order.",
                                   link=url_for("cart_view"), link_text="Back to my cart")
        # Claim the order so two clicks (or two tabs) can't open two payment pages for it. A claim older than
        # 30 seconds belonged to a request that died part way, so it's fair game.
        old = o.get("stripe_session") or ""
        if old.startswith("starting:") and time.time() - float(old.split(":")[1] or 0) < 30:
            for _ in range(15):  # another click is opening it right now: wait for it, then follow it
                time.sleep(0.3)
                sid = (row("SELECT stripe_session FROM shop_orders WHERE id=?", o["id"]) or {}).get("stripe_session") or ""
                if sid.startswith("cs_"):
                    return redirect(url_for("pay", code=o["code"]))
            return could_not_start(o)
        mine = "starting:{:.3f}".format(time.time())
        if db().execute("UPDATE shop_orders SET stripe_session=? WHERE id=? AND status='pending' AND COALESCE(stripe_session, '')=?",
                        (mine, o["id"], old)).rowcount != 1:
            return redirect(url_for("pay", code=o["code"]))  # someone else just claimed it: start over and follow theirs
        page_ends = now() + dt.timedelta(minutes=STRIPE_PAGE_MINUTES)
        try:
            cs = sdict(stripe.checkout.Session.create(
                api_key=stripe_key,
                mode="payment",
                customer_email=o["email"],
                client_reference_id=o["code"],
                line_items=stripe_lines(o),
                metadata=dict({"order": o["code"], "app": app_tag}, **({"site": request.url_root} if store else {})),
                payment_intent_data={"description": "{} order {}: {}".format(settings()["shop_name"], fp.pretty_code(o["code"]), o["name"]),
                                     "metadata": {"order": o["code"], "app": app_tag}},
                expires_at=int(page_ends.timestamp()),
                success_url=url_for("order", code=o["code"], _external=True) + "?session_id={CHECKOUT_SESSION_ID}",
                cancel_url=url_for("pay_cancelled", code=o["code"], _external=True),
            ))
        except Exception as e:  # noqa: BLE001
            app.logger.exception("Stripe checkout failed for order %s", o["code"])
            db().execute("UPDATE shop_orders SET stripe_session=? WHERE id=? AND stripe_session=?", (old, o["id"], mine))
            return could_not_start(o, getattr(e, "user_message", None) or str(e))
        held = (page_ends + dt.timedelta(minutes=STRIPE_GRACE_MINUTES)).isoformat()
        db().execute("UPDATE shop_orders SET stripe_session=?, hold_expires=? WHERE id=?", (cs["id"], held, o["id"]))
        return redirect(cs["url"])

    def event_page(o):
        """A private event's payment (playdates/private_events.py) goes back to the customer's event page, not a cart."""
        for l in o.get("lines") or []:
            if l.get("kind") == "event":
                for a in answers_of(l):
                    if a.get("link") and str(a.get("a", "")).startswith(("https://", "http://")):
                        return a["a"]
        return ""

    def timed_out(o=None):
        if o and event_page(o):
            return render_template("message.html", title="This payment page timed out",
                                   body="Nothing was charged. Go back to your event page to try again.",
                                   link=event_page(o), link_text="Back to my event")
        return render_template("message.html", title="This checkout timed out",
                               body="We held your items for {} minutes and they've been put back. You weren't charged.".format(HOLD_MINUTES),
                               link=url_for("cart_view"), link_text="Back to my cart")

    def could_not_start(o, reason=""):
        body = "Nothing was charged. Please try again in a minute."
        if reason and is_admin():  # staff see Stripe's own reason; customers don't
            body += "\n\nFor staff, Stripe said: " + str(reason)[:600]
        return render_template("message.html", title="We couldn't open the payment page", body=body,
                               link=url_for("pay", code=o["code"]), link_text="Try again")

    @app.route("/pay/<code>", methods=["GET", "POST"])
    def pay(code):
        """Stripe Checkout when the farm's key is set; otherwise the TEST card stand-in."""
        o = order_by_code(code)
        if o["status"] == "paid":
            return redirect(url_for("order", code=o["code"]))
        if o["status"] == "pending" and cents(o["total"]) == 0 and (o.get("hold_expires") or "") > now().isoformat():
            finish_order(o["id"], "free")  # nothing to pay (a private event booked with no deposit): the receipt still goes out
            return redirect(url_for("order", code=o["code"]))
        if stripe:
            return pay_with_stripe(o)
        if o["status"] != "pending":
            return timed_out(o)
        error = None
        if request.method == "POST":
            card = "".join(ch for ch in request.form.get("card", "") if ch.isdigit())
            if card == TEST_CARD_DECLINE:
                error = "Your card was declined. (Test decline card.) Try 4242 4242 4242 4242."
            elif card != TEST_CARD_OK:
                error = "Test mode: use card 4242 4242 4242 4242 (any future date, any 3 digits)."
            else:
                finish_order(o["id"], "test_card")
                session.pop("cart", None)
                session.pop("cart_answers", None)
                return redirect(url_for("order", code=o["code"]))
        return render_template("pay.html", o=o, error=error)

    @app.get("/pay/<code>/cancelled")
    def pay_cancelled(code):
        """The buyer backed out of Stripe's page: close it and put the items back on sale. Their cart is still here."""
        o = order_by_code(code)
        if stripe and o["status"] == "pending" and (o.get("stripe_session") or "").startswith("cs_"):
            try:
                stripe.checkout.Session.expire(o["stripe_session"], api_key=stripe_key)
                db().execute("UPDATE shop_orders SET status='cancelled', hold_expires=NULL WHERE id=? AND status='pending'", (o["id"],))
            except Exception:  # noqa: BLE001  already paid or already closed: ask Stripe which
                settle_with_stripe(o)
            if order_by_code(code)["status"] == "paid":
                return redirect(url_for("order", code=o["code"]))
        if event_page(o):
            return redirect(event_page(o))  # a private event's payment: back to their event page
        flash("No payment was made. Your cart is just as you left it.")
        return redirect(url_for("cart_view"))

    @app.post("/stripe/webhook")
    def stripe_webhook():
        """Stripe's messages about the farm's payment pages. Set it up in Stripe for the four STRIPE_EVENTS."""
        if not stripe or not webhook_secret:
            return "Stripe isn't set up on this server.", 400
        try:
            event = sdict(stripe.Webhook.construct_event(request.get_data(), request.headers.get("Stripe-Signature", ""), webhook_secret))
        except Exception:  # noqa: BLE001  not really from Stripe (or the secret is wrong)
            return "Signature check failed.", 400
        tag = (((event.get("data") or {}).get("object") or {}).get("metadata") or {}).get("app") or ""
        for friend in app.extensions["farm_shop"]["stores"]:  # one Stripe account, one webhook: pass on a friend's messages
            if tag == friend.extensions["farm_shop"]["tag"]:
                return friend.extensions["farm_shop"]["stripe_event"](event)
        if tag.startswith("store:") and tag != app_tag:  # (a shop that sells for itself gets its own messages at its own address)
            return {"received": True, "note": "not a shop on this server"}
        return stripe_event(event)

    def stripe_event_from_farm(event):
        """A message about this friend's shop that came in through the farm's webhook. Links in the emails it sends need
        the friend's own address, which was saved with the payment when the buyer checked out."""
        meta = (((event.get("data") or {}).get("object") or {}).get("metadata") or {})
        with app.test_request_context(base_url=meta.get("site") or "https://{}/".format(store["hosts"][0])):
            return stripe_event(event)

    def stripe_event(event):
        cs = (event.get("data") or {}).get("object") or {}
        code = (cs.get("metadata") or {}).get("order") or cs.get("client_reference_id") or ""
        o = row("SELECT * FROM shop_orders WHERE code=?", code) if code else None
        if not o:
            return {"received": True, "note": "not a farm shop order"}
        kind = event.get("type")
        if kind in ("checkout.session.completed", "checkout.session.async_payment_succeeded") and cs.get("payment_status") == "paid":
            finish_order(o["id"], "stripe", cs.get("payment_intent") or "", cs.get("amount_total"))
        elif kind == "checkout.session.completed":
            note_processing(o["id"])
        elif kind == "checkout.session.async_payment_failed" and o["status"] == "pending":
            db().execute("UPDATE shop_orders SET status='cancelled', hold_expires=NULL, pay_note=? WHERE id=? AND status='pending'",
                         ("The buyer's bank payment didn't go through, so nothing was paid and the items went back on sale.", o["id"]))
        elif event.get("type") == "checkout.session.expired" and o["status"] == "pending" and o.get("stripe_session") == cs.get("id"):
            db().execute("UPDATE shop_orders SET status='expired', hold_expires=NULL WHERE id=? AND status='pending'", (o["id"],))
        return {"received": True}

    def email_frame(subject, preview):
        """What every customer email's frame needs: the logo, links home, the farm's address, the sign-off."""
        s = settings()
        shop_url = url_for("home", _external=True)
        return {"subject": subject, "preview": preview, "shop_url": shop_url, "shop_host": request.host,
                "logo_url": url_for("static", filename="email-logo.png", _external=True) + "?v=1",
                "farm_email": farm_email(), "shop_name": s["shop_name"], "signoff": [x for x in (s.get("email_signoff") or "").split("\n") if x.strip()]}

    def first_name(o):
        return (o["name"] or "").strip().split(" ")[0] or "there"

    def agreed_when(o):
        try:
            d = dt.datetime.fromisoformat(o["agreed_at"])
        except (TypeError, ValueError):
            return ""
        return "{:%b} {}, {} at {}".format(d, d.day, d.year, clock(d.strftime("%H:%M")))

    def email_order(o):
        """The receipt (made friendlier Nov 29, 2026): a thank-you, the order, passes with their QR codes, pickup or
        shipping, a sign-off, and the exact terms they agreed to. Sent as plain text and as a formatted email."""
        s = settings()
        subject = "Thank you for your order from {}".format(s["shop_name"])
        thanks = [x.strip() for x in (s.get("receipt_thanks") or "").split("\n\n") if x.strip()]
        code = fp.pretty_code(o["code"])
        items = []
        for l in o["lines"]:
            gifts = json.loads(l["gift_for"] or "[]") if l["kind"] == "pass" else []
            items.append({"qty": l["qty"], "name": l["name"], "amount": money(l["unit_price"] * l["qty"]),
                          "note": "; ".join(("A gift for " + g) if g else "For you" for g in gifts),
                          "answers": [{"q": a["q"], "a": a.get("a", ""), "label": a.get("label", ""),
                                       "img": a["img"] if a.get("link") and str(a.get("img", "")).startswith(("https://", "http://")) else "",
                                       "url": answer_text(a, True) if a.get("photo") else (a.get("a", "") if a.get("link") else "")}
                                      for a in answers_of(l)]})
        passes = [{"title": p["title"], "gift_for": p["gift_for"], "code": fp.pretty_code(p["code"]),
                   "url": url_for("pass_page", code=p["code"], _external=True), "qr": url_for("pass_qr", code=p["code"], _external=True),
                   "card": url_for("pass_card", code=p["code"], _external=True)} for p in o["passes"]]
        hidden = playdate_settings().get("booking_hidden")
        booking_text = ("Playdate booking opens soon. When it does, pick a time on our booking page and enter your pass code at checkout."
                        if hidden else "To book a playdate, pick a time on our booking page and enter your pass code at checkout.")
        ship_to = []
        if any(l["fulfillment"] == "ship" for l in o["lines"]):
            ship_to = [x for x in (o["ship_name"], o["ship_line1"], o["ship_line2"],
                                   "{}, {} {}".format(o["ship_city"] or "", o["ship_state"] or "", o["ship_zip"] or "").strip(" ,")) if x]
        pickup_note = s["pickup_note"] if any(l["fulfillment"] == "pickup" for l in o["lines"]) and not o.get("ready_on") else ""
        terms = [x for x in (o.get("agreed_terms") or "").split("\n\n") if x.strip()]
        order_url = url_for("order", code=o["code"], _external=True)
        frame = email_frame(subject, "Thank you for your order! Order {} · {}".format(code, money(o["total"])))

        # Plain text: the same things, in the same order.
        lines = ["Hi {}!".format(first_name(o)), ""] + sum(([t, ""] for t in thanks), [])
        lines.append("YOUR ORDER  {}".format(code))
        for it in items:
            lines.append("  {} × {}  {}".format(it["qty"], it["name"], it["amount"]))
            if it["note"]:
                lines.append("      " + it["note"])
            for a in it["answers"]:
                lines.append("      {}: {}".format(a["q"], a["url"] or a["a"]))
        if float(o["shipping"] or 0):
            lines.append("Shipping: {}".format(money(o["shipping"])))
        lines += ["Sales tax: {}".format(money(o["tax"])), "Total paid: {}".format(money(o["total"]))]
        for d in due_text(o):
            lines += ["", d]
        if ship_notice():
            lines += ["", ship_notice()]
        if pickup_note:
            lines += ["", pickup_note]
        if ship_to:
            lines += ["", "We'll ship to: " + ", ".join(ship_to)]
        if passes:
            lines += ["", "YOUR PASS{}  (show the QR code at the farm: on your phone is fine)".format("ES" if len(passes) > 1 else "")]
            for p in passes:
                lines.append("  {}{}  ·  code {}".format(p["title"], " (a gift for {})".format(p["gift_for"]) if p["gift_for"] else "", p["code"]))
                lines.append("  " + p["url"])
                if p["gift_for"]:
                    lines.append("  Print a gift card for {}: {}".format(p["gift_for"], p["card"]))
            lines += ["", booking_text, "  " + booking_url()]
        lines += ["", "See your order anytime: " + order_url, ""]
        lines += frame["signoff"]
        lines += ["", "Questions? Just reply to this email."]
        if terms:
            lines += ["", "----", "TERMS YOU AGREED TO" + (" ({})".format(agreed_when(o)) if agreed_when(o) else "")]
            for t in terms:
                lines += ["", t]
        html = render_template("email/receipt.html", first=first_name(o), thanks=thanks, notice=ship_notice(), code=code, items=items,
                               shipping=money(o["shipping"]) if float(o["shipping"] or 0) else "", tax=money(o["tax"]),
                               total=money(o["total"]), due=due_text(o), pickup_note=pickup_note, ship_to=ship_to, passes=passes,
                               booking_text=booking_text,
                               booking_link_text="Our booking page:", booking_url=booking_url(),
                               booking_host=booking_url().split("//", 1)[-1], order_url=order_url, terms=terms,
                               agreed_when=agreed_when(o), **frame)
        send_email(o["email"], subject, "\n".join(lines), html=html)

    def email_notice(o, subject, heading, paras, highlight=()):
        """A short, friendly customer email (shipped, ready to pick up) in the same look as the receipt."""
        frame = email_frame(subject, paras[0] if paras else heading)
        order_url = url_for("order", code=o["code"], _external=True)
        text = ["Hi {}!".format(first_name(o)), ""] + sum(([x, ""] for x in paras), [])
        text += list(highlight) + ([""] if highlight else []) + ["Your order: " + order_url, ""] + frame["signoff"]
        text += ["", "Questions? Just reply to this email."]
        html = render_template("email/notice.html", heading=heading, paras=paras, highlight=list(highlight), order_url=order_url, **frame)
        send_email(o["email"], subject, "\n".join(text), html=html)

    def order_alert_to():
        s = settings()
        return (s.get("order_alert_to") or "").strip() or farm_email()

    def email_new_order(o):
        """The farm's own heads-up about a paid order (Nov 26, 2026): who, what, how much, and how it goes out."""
        s = settings()
        if not s.get("order_alerts"):
            return
        first = o["lines"][0]["name"] if o["lines"] else "an order"
        more = len(o["lines"]) - 1
        subject = "New order {} · {} · {}{}".format(money(o["total"]), o["name"], first, " + {} more".format(more) if more > 0 else "")
        how_paid = {"stripe": "by card through Stripe", "test_card": "with the TEST card (no real money)",
                    "free": "nothing (nothing was due)"}.get(o["method"], o["method"] or "")
        lines = ["New order {}, paid {}.".format(fp.pretty_code(o["code"]), how_paid), ""]
        lines += ["Customer: {}".format(o["name"]), "Email: {}".format(o["email"])]
        if o.get("phone"):
            lines.append("Phone: {}".format(o["phone"]))
        lines += ["", "What they bought:"]
        for l in o["lines"]:
            how = {"ship": "ships", "pickup": W["pickup_tag"].lower(), "fmo": "market pickup", "pass": "emailed pass"}.get(l["fulfillment"], "")
            lines.append("  {} × {}  {}{}".format(l["qty"], l["name"], money(l["unit_price"] * l["qty"]), "  ({})".format(how) if how else ""))
            for a in answers_of(l):
                lines.append("      {}: {}".format(a["q"], answer_text(a, True)))
            if l["kind"] == "pass":
                for g in json.loads(l["gift_for"] or "[]"):
                    lines.append("      " + ("A gift for {}".format(g) if g else "For the buyer"))
        lines.append("")
        if float(o["shipping"] or 0):
            lines.append("Shipping: {}".format(money(o["shipping"])))
        if float(o["tax"] or 0):
            lines.append("Sales tax: {}".format(money(o["tax"])))
        lines.append("Total: {}".format(money(o["total"])))
        if any(l["fulfillment"] == "ship" for l in o["lines"]):
            addr = ", ".join(x for x in (o["ship_name"] or o["name"], o["ship_line1"], o["ship_line2"], o["ship_city"]) if x)
            lines += ["", "Ship to: {} {} {}".format(addr, o["ship_state"] or "", o["ship_zip"] or "").strip()]
        if any(l["fulfillment"] == "pickup" for l in o["lines"]):
            lines += ["", "Picking up " + W["at"] + ": text them when it's ready" + (" (due around {})".format(
                short_day(dt.date.fromisoformat(o["ready_on"][:10]))) if o.get("ready_on") else "") + "."]
        if any(l["fulfillment"] == "fmo" for l in o["lines"]):
            lines += ["", "Market pickup: {}.".format(o.get("pickup_when") or "")]
        elif o.get("ready_on") and any(l["fulfillment"] == "ship" for l in o["lines"]):
            lines += ["", "Due to ship around {}.".format(short_day(dt.date.fromisoformat(o["ready_on"][:10])))]
        if o.get("pay_note"):
            lines += ["", "Check: " + o["pay_note"]]
        lines += ["", "The order: " + url_for("admin_order", code=o["code"], _external=True)]
        send_email(order_alert_to(), subject, "\n".join(lines), spare=ORDER_ALERT_SPARE)

    @app.get("/order/<code>")
    def order(code):
        o = order_by_code(code)
        if o["status"] != "paid":
            settle_with_stripe(o)  # back from Stripe's page: don't wait for Stripe's message
            o = order_by_code(code)
        if o["status"] != "paid":
            return redirect(url_for("pay", code=o["code"]))
        if request.args.get("session_id") and request.args.get("session_id") == o.get("stripe_session"):
            session.pop("cart", None)  # this buyer just paid: empty their cart
            session.pop("cart_answers", None)
        return render_template("order.html", o=o)

    # ------------------------------------------------------------ a pass
    def pass_or_404(code):
        p = fp.find_pass(db(), code)
        if not p:
            abort(404)
        return p

    @app.get("/pass/<code>")
    def pass_page(code):
        p = pass_or_404(code)
        if fp.clean_code(code) != code:
            return redirect(url_for("pass_page", code=p["code"]))
        con = db()
        cr = fp.credits(con, p["id"])
        can_book = any(c["booking_role"] and c["left"] > 0 and c["available"] for c in cr)
        return render_template("pass.html", p=p, credits=cr, history=fp.history(con, p["id"]) if is_admin() else [],
                               all_types=credit_types() if is_admin() else [],
                               problem=fp.pass_problem(p), can_book=can_book,
                               booking_open=not playdate_settings().get("booking_hidden"),
                               qr=qr_svg(url_for("pass_page", code=p["code"], _external=True)))

    @app.get("/pass/<code>/print")
    def pass_print(code):
        p = pass_or_404(code)
        return render_template("pass_print.html", p=p, credits=fp.credits(db(), p["id"]),
                               qr=qr_svg(url_for("pass_page", code=p["code"], _external=True)))

    @app.get("/admin/receipt-sample")
    @admin_required
    def admin_receipt_sample():
        """What a receipt email looks like with the current thank-you note and sign-off (made-up order; nothing is sent)."""
        s = settings()
        thanks = [x.strip() for x in (s.get("receipt_thanks") or "").split("\n\n") if x.strip()]
        qr = "data:image/png;base64," + base64.b64encode(qr_png("https://example.com/sample")).decode() if qrcode else ""
        frame = email_frame("Thank you for your order from " + s["shop_name"], "Sample receipt")
        return render_template("email/receipt.html", first="Sarah", thanks=thanks, notice=ship_notice(), code="SAMP-LE12",
                               items=[{"qty": 1, "name": "Cable-knit hat", "amount": "$30", "note": "", "answers": [{"q": "Color", "a": "Oatmeal", "url": ""}]}] if store else
                                     [{"qty": 1, "name": "Farm Sampler Bundle", "amount": "$115", "note": "A gift for The Miller family", "answers": []},
                                      {"qty": 1, "name": "Custom Painted Pet Ornament", "amount": "$45", "note": "",
                                       "answers": [{"q": "A photo of your pet", "a": "Photo", "url": "#"}, {"q": "Your pet's name", "a": "Biscuit", "url": ""}]}],
                               shipping="$6" if store else "", tax="$1.94" if store else "$10.36", total="$37.94" if store else "$170.36",
                               due=[] if store else ["Pick up: Sat, Dec 12, 9am–1pm at the {}.".format(s["market_name"])], pickup_note="",
                               ship_to=["Sarah Miller", "123 Main Street", "Springfield, MO 65807"] if store else [],
                               passes=[] if store else [{"title": "Farm Sampler Bundle", "gift_for": "The Miller family", "code": "SAMP-LE12", "url": "#", "qr": qr, "card": "#"}],
                               booking_text="To book a playdate, pick a time on our booking page and enter your pass code at checkout.",
                               booking_link_text="Our booking page:", booking_url="#", booking_host=request.host + "/book", order_url="#",
                               terms=[x for x in s["terms"].split("\n\n") if x.strip()], agreed_when="Nov 29, 2026 at 2:14pm", **frame)

    @app.get("/admin/gift-card-sample")
    @admin_required
    def gift_card_sample():
        """What a printed gift card looks like with the current picture (made-up pass details)."""
        fake = {"code": "SAMPLE00", "title": "Spring Family Pass", "gift_for": "The Miller family", "holder": "Ann Buyer",
                "season_label": "Good during the 2027 season", "valid_until": ""}
        return render_template("gift_card.html", p=fake, sample=True,
                               credits=[{"qty": 2, "name": "Playdate"}], to="The Miller family", frm="Ann Buyer",
                               site=request.host + request.script_root, qr=qr_svg("https://example.com/sample"))

    def qr_png(data, scale=8):
        """The pass QR code as a PNG picture, for emails (Gmail and others won't show the pass page's SVG drawing).
        Written out by hand (a grey-scale PNG is a few lines with zlib), so the server needs nothing extra installed."""
        qr = qrcode.QRCode(border=2, box_size=1)
        qr.add_data(data)
        qr.make(fit=True)
        matrix = qr.get_matrix()
        size = len(matrix) * scale
        raw = b"".join(b"\x00" + bytes(0 if matrix[y // scale][x // scale] else 255 for x in range(size)) for y in range(size))

        def chunk(kind, body):
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))

    @app.get("/pass/<code>/qr.png")
    def pass_qr(code):
        p = pass_or_404(code)
        if not qrcode:
            abort(404)
        return Response(qr_png(url_for("pass_page", code=p["code"], _external=True)), mimetype="image/png",
                        headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/pass/<code>/card")
    def pass_card(code):
        """A printable gift card for under the tree: one card on the top half of a letter sheet, cut out along the line.
        To, From and a short note are typed on the page before printing; nothing typed there is saved."""
        p = pass_or_404(code)
        if fp.clean_code(code) != code:
            return redirect(url_for("pass_card", code=p["code"]))
        credits = [c for c in fp.credits(db(), p["id"]) if c["qty"]]
        return render_template("gift_card.html", p=p, credits=credits,
                               to=p["gift_for"] or p["holder"] or "", frm=p["holder"] if p["gift_for"] else "",
                               site=request.host + request.script_root,
                               qr=qr_svg(url_for("pass_page", code=p["code"], _external=True)))

    @app.get("/pass/<code>/card/<style>")
    def pass_card_style(code, style):
        # There used to be a folded card and a flat one (Nov 26, 2026); links to either open the one card now.
        if style not in ("folded", "flat"):
            abort(404)
        return redirect(url_for("pass_card", code=code))

    @app.post("/pass/<code>/use")
    @admin_required
    def pass_use(code):
        p = pass_or_404(code)
        con = db()
        con.execute("BEGIN IMMEDIATE")
        err = fp.use_at_farm(con, p, request.form.get("credit_type_id", type=int), request.form.get("qty", 1, type=int) or 1,
                             session.get("shop_name_used") or "staff")
        con.execute("ROLLBACK" if err else "COMMIT")
        flash(err or "Ticked off. {}".format(request.form.get("label", "")).strip())
        return redirect(url_for("pass_page", code=p["code"]))

    @app.post("/pass/<code>/undo/<int:use_id>")
    @admin_required
    def pass_undo(code, use_id):
        p = pass_or_404(code)
        con = db()
        con.execute("BEGIN IMMEDIATE")
        err = fp.undo_use(con, p, use_id, "staff")
        con.execute("ROLLBACK" if err else "COMMIT")
        flash(err or "Undone: the credit is back on the pass.")
        return redirect(url_for("pass_page", code=p["code"]))

    def staff_name():
        u = fa.current_user(request)
        return ((u.get("name") or u.get("email")) if u else "") or "staff"

    @app.post("/pass/<code>/adjust")
    @admin_required
    def pass_adjust(code):
        """Set any credit's count on a pass (a playdate booked by phone, a mistake, a goodwill extra), logged with who and why."""
        p = pass_or_404(code)
        f = request.form
        wanted = {}
        for c in fp.credits(db(), p["id"]):
            v = f.get("left_{}".format(c["credit_type_id"]), "").strip()
            if v != "":
                try:
                    wanted[c["credit_type_id"]] = int(v)
                except ValueError:
                    flash("Counts should be whole numbers.")
                    return redirect(url_for("pass_page", code=p["code"]) + "#adjust")
        con = db()
        con.execute("BEGIN IMMEDIATE")
        try:
            changed, err = fp.adjust_credits(con, p, wanted, f.get("reason", ""), staff_name(),
                                             add_type=f.get("add_type", type=int), add_qty=f.get("add_qty", 0, type=int) or 0)
            con.execute("ROLLBACK" if err or not changed else "COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        flash(err or ("Saved: " + "; ".join(changed) + "." if changed else "Nothing changed."))
        return redirect(url_for("pass_page", code=p["code"]) + ("#adjust" if err else ""))

    @app.post("/pass/<code>/edit")
    @admin_required
    def pass_edit(code):
        p = pass_or_404(code)
        f = request.form
        void = 1 if f.get("void") else 0
        db().execute("UPDATE shop_passes SET holder=?, gift_for=?, note=?, valid_until=?, season_label=?, void=? WHERE id=?",
                     (f.get("holder", "").strip(), f.get("gift_for", "").strip(), f.get("note", "").strip(),
                      f.get("valid_until", "").strip(), f.get("season_label", "").strip(), void, p["id"]))
        flash("Pass saved." + (" It's turned off and can't be used." if void else ""))
        return redirect(url_for("pass_page", code=p["code"]))

    # ------------------------------------------------------------ admin
    @app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        if store:
            me = fa.current_user(request)
            if me and store.get("theme") and not is_admin():
                # Signed in with a good password, but this shop's box isn't ticked for that login. Say so, instead of showing the
                # empty log-in form again (Dec 24, 2026: that silent bounce is what Jeremy got on his first try). Only in a shop
                # with its own look, which is Kelly's: Charlotte's Threads and the farm's admins behave as before until Jeremy says.
                return render_template("store/no_box.html", me=me, logins_url=logins_page() if fa.can(me, "logins") else ""), 403
            return redirect(url_for("account_login", next=request.args.get("next") or url_for("admin_home")))
        if fa.accounts_for("shop"):
            return redirect(url_for("account_login", next=request.args.get("next") or url_for("admin_home")))
        if request.method == "POST":
            ip = request.remote_addr or ""
            recent = [t for t in login_tries.get(ip, []) if (now() - t).total_seconds() < 600]
            if len(recent) >= 5:
                flash("Too many wrong passwords. Please wait 10 minutes and try again.")
                return render_template("admin/login.html")
            if secrets.compare_digest(request.form.get("password", ""), password):
                login_tries.pop(ip, None)
                session.permanent = True
                session["shop_admin"] = True
                nxt = request.args.get("next") or ""
                return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("admin_home"))
            login_tries[ip] = recent + [now()]
            flash("That password didn't work.")
        return render_template("admin/login.html")

    @app.get("/admin/logout")
    def admin_logout():
        session.pop("shop_admin", None)
        if request.cookies.get(fa.COOKIE):
            return redirect(url_for("account_logout"))
        return redirect(url_for("home"))

    def legacy_admin():
        return session.get("shop_admin") is True and not fa.accounts_for("shop")

    if store:
        fa.add_pages(app, brand=store["name"], color=store["colors"]["main"], farm=False, default_next="/admin", here=store_key)
        logins_page = lambda: (farm_stores.FARM_URL.rstrip("/") if farm_stores.by_host(request.host.split(":")[0].lower()) else "") + "/account/logins"  # noqa: E731
        app.jinja_env.globals["farm_bar"] = lambda: fa.admin_bar(request, store_key, logins_page(), url_for("account_password"), url_for("account_logout"))
    else:
        fa.add_pages(app, default_next="/admin", legacy_admin=legacy_admin, legacy_login_endpoint="admin_login", here="shop")
        app.jinja_env.globals["farm_bar"] = lambda: fa.admin_bar(request, "shop", url_for("account_logins"), url_for("account_password"),
                                                                 url_for("account_logout"), legacy=legacy_admin())

    @app.get("/admin")
    @admin_required
    def admin_home():
        pd = playdate_settings()
        paid = rows("SELECT * FROM shop_orders WHERE status='paid' AND test=0 ORDER BY id DESC")
        if store:
            return render_template("store/home.html", recent=paid[:8], orders_count=len(paid), visits=visit_stats(),
                                   owed=money_owed()["owed"] if hosted else None, stripe_mode=stripe_mode,
                                   shelf_count=row("SELECT COUNT(*) AS n FROM shelf_materials WHERE archived=0")["n"] if store.get("shelf") else None,
                                   products_shown=row("SELECT COUNT(*) AS n FROM shop_products WHERE archived=0 AND hidden=0")["n"],
                                   to_ship=row("""SELECT COUNT(DISTINCT o.id) AS n FROM shop_orders o JOIN shop_order_lines l ON l.order_id=o.id
                                                  WHERE o.status='paid' AND o.test=0 AND o.fulfilled_at IS NULL AND l.fulfillment IN ('ship','pickup')""")["n"])
        return render_template("admin/home.html", pd=pd, recent=paid[:8], orders_count=len(paid), visits=visit_stats(),
                               revenue=round(sum(o["subtotal"] for o in paid), 2),
                               passes_sold=row("SELECT COUNT(*) AS n FROM shop_passes WHERE source='sale' AND COALESCE(order_id, 0) NOT IN "
                                               "(SELECT id FROM shop_orders WHERE test=1)")["n"],
                               passes_made=row("SELECT COUNT(*) AS n FROM shop_passes WHERE source='made'")["n"],
                               outstanding=fp.outstanding(db()),
                               to_ship=row("""SELECT COUNT(DISTINCT o.id) AS n FROM shop_orders o JOIN shop_order_lines l ON l.order_id=o.id
                                              WHERE o.status='paid' AND o.test=0 AND o.fulfilled_at IS NULL AND l.fulfillment IN ('ship','pickup','fmo')""")["n"],
                               booking_hidden_default=fp.BOOKING_HIDDEN_MESSAGE)

    @app.post("/admin/visibility")
    @admin_required
    def admin_visibility():
        f = request.form
        which = f.get("which")
        hide = f.get("hidden") == "1"
        if which == "shop" and not hide and app.extensions.get("practicing", lambda: False)():
            flash("The shop can't open to customers during practice time. End practice time first (Back room > More > Practice time).")
        elif which == "shop" and own and not hide and stripe_mode == "off":
            # Without her own Stripe keys the checkout is only the practice card, which anyone could "pay" with.
            flash("The shop can't open to customers yet: card payments aren't set up for it. It stays hidden for now.")
        elif which == "shop":
            save_setting("shop_hidden", hide)
            if f.get("message", "").strip():
                save_setting("shop_hidden_message", f["message"].strip())
            flash("The shop is hidden from customers (you can still see it while logged in)." if hide else "The shop is open to customers.")
        elif which == "booking" and not store:
            save_playdate_setting("booking_hidden", hide)
            if f.get("message", "").strip():
                save_playdate_setting("booking_hidden_message", f["message"].strip())
            flash("The playdate booking page is hidden from guests." if hide else "The playdate booking page is visible to guests.")
        return redirect(url_for("admin_home"))

    # ---- products
    @app.get("/admin/products")
    @admin_required
    def admin_products():
        items = [decorate(p) for p in rows("SELECT * FROM shop_products WHERE archived=0 ORDER BY page_id, sort, id")]
        for p in items:
            p["sold"] = sold(p["id"])
        pages = {p["id"]: p for p in rows("SELECT * FROM shop_pages WHERE archived=0")}
        return render_template("admin/products.html", items=items, pages=pages)

    def credit_types(include_archived=False):
        q = "SELECT * FROM shop_credit_types" + ("" if include_archived else " WHERE archived=0") + " ORDER BY sort, id"
        return rows(q)

    @app.route("/admin/products/new", methods=["GET", "POST"])
    @app.route("/admin/products/<int:pid>", methods=["GET", "POST"])
    @admin_required
    def admin_product(pid=None):
        p = row("SELECT * FROM shop_products WHERE id=?", pid) if pid else None
        if pid and not p:
            abort(404)
        kind = (p or {}).get("kind") or (request.args.get("kind") if request.args.get("kind") in ("pass", "item") else "pass")
        if store:
            kind = "item"
        errors = []
        if request.method == "POST":
            f = request.form

            def num(name, cast=float):
                v = f.get(name, "").strip().replace("$", "").replace(",", "")
                if v == "":
                    return None
                try:
                    return cast(v)
                except ValueError:
                    errors.append("{} should be a number.".format(name.replace("_", " ").capitalize()))
                    return None
            name = f.get("name", "").strip()
            price = num("price")
            if not name:
                errors.append("Please give it a name.")
            if price is None or price < 0:
                errors.append("Please enter a price.")
            credit_rows = []
            if kind == "pass":
                for i in range(8):
                    ct, q = f.get("ct_{}".format(i), type=int), f.get("cq_{}".format(i), type=int)
                    if ct and q and q > 0:
                        credit_rows.append((ct, q))
                if not credit_rows:
                    errors.append("A pass needs at least one credit (for example 2 × Playdate).")
            fields = {
                "kind": kind, "name": name, "description": f.get("description", "").strip(), "price": price or 0,
                "value_price": num("value_price"), "stock_limit": num("stock_limit", int), "per_order_limit": num("per_order_limit", int),
                "one_of_a_kind": 1 if f.get("one_of_a_kind") and kind != "pass" else 0,
                "hidden": 1 if f.get("hidden") else 0, "page_id": f.get("page_id", type=int) or None,
                "fulfillment": "pass" if kind == "pass" else {(True, True): "both", (True, False): "ship", (False, True): "pickup",
                                                              (False, False): "none"}[(bool(f.get("can_ship")), bool(f.get("can_pickup")))],
                "taxable": 1 if f.get("taxable") or store else 0, "season_label": f.get("season_label", "").strip(),
                "valid_until": f.get("valid_until", "").strip(), "terms": f.get("terms", "").strip(),
                "sort": num("sort", int) or 0, "photo_view": photo_view_from_form(f), "custom_fields": questions_from_form(f),
                "fmo": 1 if f.get("fmo") and kind != "pass" and not store else 0,
                "hide_left": 1 if f.get("hide_left") else 0,
                "lead_days": max(0, min(365, num("lead_days", int) or 0)) if kind != "pass" else 0,
                "week_cap": (num("week_cap", int) if kind != "pass" and num("week_cap", int) not in (None, 0) else None),
            }
            if fields["week_cap"] is not None and fields["week_cap"] < 0:
                errors.append("Most per week can't be less than zero.")
            if kind != "pass":
                lb, oz = num("ship_lb"), num("ship_oz")
                fields["ship_weight_oz"] = round((lb or 0) * 16 + (oz or 0), 2) if (lb or oz) else None
                dims = [num("box_" + d) for d in "lwh"]
                if any(dims) and not all(d and d > 0 for d in dims):
                    errors.append("Please fill in all three box measurements (length, width, height), or leave them all blank.")
                fields["ship_box"] = "x".join("{:g}".format(d) for d in dims) if all(dims) else ""
                fields["ship_profile_id"] = f.get("ship_profile_id", type=int) or None
            fields["choices"] = choices_from_form(f, errors) if kind != "pass" and not fields["one_of_a_kind"] else ""
            if fields["choices"]:
                fields["stock_limit"] = None  # each color has its own count
            if fields["one_of_a_kind"]:
                fields["stock_limit"], fields["per_order_limit"] = 1, 1  # just the one
            if f.get("photo_data", "").startswith("data:"):
                saved = save_photo(f["photo_data"])
                if saved:
                    fields["photo"] = saved
            elif f.get("remove_photo"):
                fields["photo"] = ""
            pics = photos_from_form(f, fields["choices"])
            if pics["more"] and not fields.get("photo", (p or {}).get("photo")):  # no main photo: the first of the others is it
                first = pics["more"].pop(0)
                fields["photo"], pics["main"], fields["photo_view"] = first["f"], first["c"], json.dumps({"fit": "fill"})
            fields["photos"] = json.dumps(pics) if pics["more"] or pics["main"] else ""
            if not errors:
                if p:
                    sets = ", ".join("{}=?".format(k) for k in fields)
                    db().execute("UPDATE shop_products SET {} WHERE id=?".format(sets), list(fields.values()) + [p["id"]])
                    pid = p["id"]
                else:
                    fields["created_at"] = now().isoformat()
                    cur = db().execute("INSERT INTO shop_products({}) VALUES ({})".format(", ".join(fields), ", ".join("?" * len(fields))),
                                       list(fields.values()))
                    pid = cur.lastrowid
                db().execute("DELETE FROM shop_product_credits WHERE product_id=?", (pid,))
                for ct, q in credit_rows:
                    db().execute("INSERT INTO shop_product_credits(product_id, credit_type_id, qty) VALUES (?,?,?)", (pid, ct, q))
                flash("Saved {}.".format(name) + (" It's hidden from customers." if fields["hidden"] else ""))
                return redirect(url_for("admin_products"))
            p = dict(p or {}, **{k: v for k, v in fields.items()})
            p["credits"] = [{"credit_type_id": ct, "qty": q} for ct, q in credit_rows]
        else:
            p = dict(p) if p else {"kind": kind, "taxable": 1, "hidden": 1, "fulfillment": "pass" if kind == "pass" else ("both" if store else "pickup"),
                                   "season_label": "Good during the {} season".format(now().year + 1) if kind == "pass" else "",
                                   "valid_until": "{}-12-31".format(now().year + 1) if kind == "pass" else ""}
            p["credits"] = product_credits(p["id"]) if p.get("id") else []
        return render_template("admin/product.html", p=p, kind=kind, errors=errors, types=credit_types(), profiles=ship_profiles(),
                               pages=rows("SELECT * FROM shop_pages WHERE archived=0 ORDER BY sort, id"),
                               sold_count=sold(p["id"]) if p.get("id") else 0,
                               sold_choices=committed_by_choice(p["id"], paid_only=True) if p.get("id") else {})

    @app.post("/admin/products/photo")
    @admin_required
    def admin_product_photo():
        """One of a product's extra photos, uploaded as soon as it's picked. It's part of the product once the form is saved."""
        name = save_photo(request.form.get("photo_data", ""))
        if not name:
            return {"error": "not a photo"}, 400
        return {"name": name}

    @app.post("/admin/products/<int:pid>/toggle")
    @admin_required
    def admin_product_toggle(pid):
        p = row("SELECT * FROM shop_products WHERE id=?", pid) or abort(404)
        db().execute("UPDATE shop_products SET hidden=? WHERE id=?", (0 if p["hidden"] else 1, pid))
        flash("{} is now {}.".format(p["name"], "visible to customers" if p["hidden"] else "hidden"))
        return redirect(request.form.get("next") or url_for("admin_products"))

    @app.post("/admin/products/<int:pid>/copy")
    @admin_required
    def admin_product_copy(pid):
        p = row("SELECT * FROM shop_products WHERE id=?", pid) or abort(404)
        fields = {k: v for k, v in p.items() if k not in ("id",)}
        fields.update(name="Copy of " + p["name"], hidden=1, created_at=now().isoformat())
        cur = db().execute("INSERT INTO shop_products({}) VALUES ({})".format(", ".join(fields), ", ".join("?" * len(fields))), list(fields.values()))
        for c in rows("SELECT credit_type_id, qty FROM shop_product_credits WHERE product_id=?", pid):
            db().execute("INSERT INTO shop_product_credits(product_id, credit_type_id, qty) VALUES (?,?,?)", (cur.lastrowid, c["credit_type_id"], c["qty"]))
        flash("Made a hidden copy. Change what you need, then un-hide it.")
        return redirect(url_for("admin_product", pid=cur.lastrowid))

    @app.post("/admin/products/<int:pid>/remove")
    @admin_required
    def admin_product_remove(pid):
        p = row("SELECT * FROM shop_products WHERE id=?", pid) or abort(404)
        if sold(pid):
            db().execute("UPDATE shop_products SET archived=1, hidden=1 WHERE id=?", (pid,))
        else:
            db().execute("DELETE FROM shop_product_credits WHERE product_id=?", (pid,))
            db().execute("DELETE FROM shop_products WHERE id=?", (pid,))
        flash("Removed {}. Orders and passes already sold aren't affected.".format(p["name"]))
        return redirect(url_for("admin_products"))

    # ---- credit types
    @app.route("/admin/credits", methods=["GET", "POST"])
    @admin_required
    def admin_credits():
        if request.method == "POST":
            f = request.form
            cid = f.get("id", type=int)
            name = f.get("name", "").strip()
            if not name:
                flash("Please give the credit a name.")
                return redirect(url_for("admin_credits", edit=cid or "new"))
            try:
                value = float((f.get("value") or "0").replace("$", ""))
            except ValueError:
                value = 0.0
            role = f.get("booking_role") if f.get("booking_role") in ("package", "person") else ""
            vals = (name, value, role, 1 if f.get("at_farm") else 0, 1 if f.get("available") else 0, f.get("unavailable_note", "").strip())
            if cid:
                db().execute("UPDATE shop_credit_types SET name=?, value=?, booking_role=?, at_farm=?, available=?, unavailable_note=? WHERE id=?",
                             vals + (cid,))
            else:
                db().execute("INSERT INTO shop_credit_types(name, value, booking_role, at_farm, available, unavailable_note, sort, created_at) "
                             "VALUES (?,?,?,?,?,?,?,?)", vals + (99, now().isoformat()))
            flash("Saved {}.".format(name))
            return redirect(url_for("admin_credits"))
        types = credit_types()
        for t in types:
            t["on_passes"] = row("SELECT COUNT(DISTINCT pass_id) AS n FROM shop_pass_credits WHERE credit_type_id=?", t["id"])["n"]
        edit = request.args.get("edit")
        current = None
        if edit and edit != "new":
            current = next((t for t in types if str(t["id"]) == edit), None)
        return render_template("admin/credits.html", types=types, edit=edit, current=current,
                               outstanding={o["id"]: o for o in fp.outstanding(db())})

    @app.post("/admin/credits/<int:cid>/season")
    @admin_required
    def admin_credit_season(cid):
        t = row("SELECT * FROM shop_credit_types WHERE id=?", cid) or abort(404)
        db().execute("UPDATE shop_credit_types SET available=? WHERE id=?", (0 if t["available"] else 1, cid))
        flash("{}: {}".format(t["name"], "back in season" if not t["available"] else "marked out of season. Passes show it, but it can't be used."))
        return redirect(url_for("admin_credits"))

    @app.post("/admin/credits/<int:cid>/remove")
    @admin_required
    def admin_credit_remove(cid):
        t = row("SELECT * FROM shop_credit_types WHERE id=?", cid) or abort(404)
        db().execute("UPDATE shop_credit_types SET archived=1 WHERE id=?", (cid,))
        flash("{} won't be offered for new bundles. Passes that already have it keep it.".format(t["name"]))
        return redirect(url_for("admin_credits"))

    # ---- sale pages
    def slugify(text):
        s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
        return s[:60] or "sale"

    @app.route("/admin/pages", methods=["GET", "POST"])
    @admin_required
    def admin_pages():
        if request.method == "POST":
            f = request.form
            pid = f.get("id", type=int)
            title = f.get("title", "").strip()
            if not title:
                flash("Please give the page a title.")
                return redirect(url_for("admin_pages", edit=pid or "new"))
            slug = slugify(f.get("slug") or title)
            clash = row("SELECT id FROM shop_pages WHERE slug=? AND id != ? AND archived=0", slug, pid or 0)
            if clash:
                slug = slug + "-" + secrets.token_hex(2)
            vals = (title, slug, f.get("intro", "").strip(), f.get("starts_at", "").strip(), f.get("ends_at", "").strip(),
                    1 if f.get("hidden") else 0, f.get("sort", type=int) or 0)
            if pid:
                db().execute("UPDATE shop_pages SET title=?, slug=?, intro=?, starts_at=?, ends_at=?, hidden=?, sort=? WHERE id=?", vals + (pid,))
            else:
                db().execute("INSERT INTO shop_pages(title, slug, intro, starts_at, ends_at, hidden, sort, created_at) VALUES (?,?,?,?,?,?,?,?)",
                             vals + (now().isoformat(),))
            flash("Saved {}.".format(title))
            return redirect(url_for("admin_pages"))
        pages = [dict(p, state=page_state(p) if not p["hidden"] else "hidden",
                      count=row("SELECT COUNT(*) AS n FROM shop_products WHERE page_id=? AND archived=0", p["id"])["n"])
                 for p in rows("SELECT * FROM shop_pages WHERE archived=0 ORDER BY sort, id")]
        edit = request.args.get("edit")
        current = next((p for p in pages if str(p["id"]) == edit), None) if edit and edit != "new" else None
        return render_template("admin/pages.html", pages=pages, edit=edit, current=current)

    @app.post("/admin/pages/<int:pid>/toggle")
    @admin_required
    def admin_page_toggle(pid):
        p = row("SELECT * FROM shop_pages WHERE id=?", pid) or abort(404)
        db().execute("UPDATE shop_pages SET hidden=? WHERE id=?", (0 if p["hidden"] else 1, pid))
        flash("{} is now {}.".format(p["title"], "visible" if p["hidden"] else "hidden"))
        return redirect(url_for("admin_pages"))

    @app.post("/admin/pages/<int:pid>/remove")
    @admin_required
    def admin_page_remove(pid):
        p = row("SELECT * FROM shop_pages WHERE id=?", pid) or abort(404)
        db().execute("UPDATE shop_pages SET archived=1, hidden=1 WHERE id=?", (pid,))
        db().execute("UPDATE shop_products SET page_id=NULL WHERE page_id=?", (pid,))
        flash("Removed the page {}. Its products are still in your product list (now on the main shop page).".format(p["title"]))
        return redirect(url_for("admin_pages"))

    # ---- orders
    @app.get("/admin/orders")
    @admin_required
    def admin_orders():
        status = request.args.get("status", "paid")
        if status == "test":
            orders = rows("SELECT * FROM shop_orders WHERE test=1 ORDER BY id DESC LIMIT 300")
        elif status == "due":  # made-to-order and market pickups still to hand over, soonest first (Nov 29, 2026)
            orders = rows("""SELECT * FROM shop_orders WHERE test=0 AND status='paid' AND fulfilled_at IS NULL
                             AND COALESCE(ready_on, '') <> '' ORDER BY ready_on, id LIMIT 300""")
        else:
            q = "SELECT * FROM shop_orders WHERE test=0" + ("" if status == "all" else " AND status=?") + " ORDER BY id DESC LIMIT 300"
            orders = rows(q, *([] if status == "all" else [status]))
        for o in orders:
            o["lines"] = rows("SELECT * FROM shop_order_lines WHERE order_id=?", o["id"])
            o["needs"] = sorted({l["fulfillment"] for l in o["lines"] if l["fulfillment"] in ("ship", "pickup", "fmo")})
            o["due"] = short_day(dt.date.fromisoformat(o["ready_on"][:10])) if o.get("ready_on") else ""
        due_count = row("""SELECT COUNT(*) AS n FROM shop_orders WHERE test=0 AND status='paid' AND fulfilled_at IS NULL
                           AND COALESCE(ready_on, '') <> ''""")["n"]
        return render_template("admin/orders.html", orders=orders, status=status, due_count=due_count,
                               tests=row("SELECT COUNT(*) AS n FROM shop_orders WHERE test=1")["n"])

    def delete_orders(where, *args):
        """Removes orders for good, with their lines, passes (and those passes' credits and history) and labels.
        Only ever called for test orders."""
        ids = [r["id"] for r in rows("SELECT id FROM shop_orders WHERE test=1 AND " + where, *args)]
        con = db()
        con.execute("BEGIN IMMEDIATE")
        try:
            for oid in ids:
                for p in rows("SELECT id FROM shop_passes WHERE order_id=?", oid):
                    for t in ("shop_pass_credits", "shop_pass_uses", "shop_pass_holds"):
                        con.execute("DELETE FROM {} WHERE pass_id=?".format(t), (p["id"],))
                    con.execute("DELETE FROM shop_passes WHERE id=?", (p["id"],))
                for t in ("shop_order_lines", "shop_labels"):
                    con.execute("DELETE FROM {} WHERE order_id=?".format(t), (oid,))
                con.execute("DELETE FROM shop_orders WHERE id=? AND test=1", (oid,))
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        return len(ids)

    @app.post("/admin/orders/delete-tests")
    @admin_required
    def admin_orders_delete_tests():
        n = delete_orders("1=1")
        flash("Deleted {} test order{}.".format(n, "" if n == 1 else "s") if n else "There were no test orders.")
        return redirect(url_for("admin_orders"))

    @app.post("/admin/orders/<code>/delete")
    @admin_required
    def admin_order_delete(code):
        o = order_by_code(code)
        if not o.get("test"):
            flash("Only test orders can be deleted. Refund a real order in Stripe instead.")
            return redirect(url_for("admin_order", code=o["code"]))
        delete_orders("id=?", o["id"])
        flash("Deleted test order {}.".format(fp.pretty_code(o["code"])))
        return redirect(url_for("admin_orders", status="test"))

    @app.get("/admin/orders/<code>")
    @admin_required
    def admin_order(code):
        o = order_by_code(code)
        if o["status"] != "paid" and settle_with_stripe(o):
            o = order_by_code(code)
        dash = ""
        if (o.get("stripe_payment") or "").startswith("pi_") and (not hosted or farm_staff()):  # the farm's Stripe is the farm's
            dash = "https://dashboard.stripe.com/{}payments/{}".format("test/" if stripe_mode == "test" else "", o["stripe_payment"])
        return render_template("admin/order.html", o=o, stripe_link=dash, labels=order_labels(o), label_problem=label_ready(o),
                               label_mode=farm_shippo.mode())

    @app.post("/admin/orders/<code>/fulfilled")
    @admin_required
    def admin_order_fulfilled(code):
        o = order_by_code(code)
        undo = request.form.get("undo") == "1"
        db().execute("UPDATE shop_orders SET fulfilled_at=?, fulfilled_by=? WHERE id=?", (None if undo else now().isoformat(), "staff", o["id"]))
        tracking = request.form.get("tracking", "").strip()[:200] if store else ""
        if store and not undo:
            db().execute("UPDATE shop_orders SET tracking=? WHERE id=?", (tracking, o["id"]))
        if not undo and request.form.get("tell") == "1":
            ships = any(l["fulfillment"] == "ship" for l in o["lines"])
            market = any(l["fulfillment"] == "fmo" for l in o["lines"])
            where = ("is ready to pick up at the market: {}".format(o.get("pickup_when")) if market and o.get("pickup_when")
                     else "is ready to pick up at the farm")
            code = fp.pretty_code(o["code"])
            if store:
                if ships:
                    email_notice(o, "Your {} order has shipped".format(settings()["shop_name"]), "Your order is on its way!",
                                 ["Good news: your order {} is in the mail and headed your way. Thank you again!".format(code)],
                                 [tracking if tracking.startswith("http") else "Tracking number: " + tracking] if tracking else [])
                else:
                    email_notice(o, "Your {} order is ready".format(settings()["shop_name"]), "Your order is ready!",
                                 ["Good news: your order {} is ready to pick up.".format(code), settings()["pickup_note"]])
            elif ships:
                email_notice(o, "Your {} order has shipped".format(settings()["shop_name"]), "Your order is on its way!",
                             ["Good news: your order {} just left the farm and is headed your way. "
                              "Thank you again for supporting our family's small farm.".format(code)])
            else:
                email_notice(o, "Your {} order is ready".format(settings()["shop_name"]), "Your order is ready!",
                             ["Good news: your order {} {}.".format(code, where),
                              "We can't wait to see you. Thank you again for supporting our family's small farm."])
        flash("Marked {}.".format("not done yet" if undo else "done"))
        return redirect(url_for("admin_order", code=o["code"]))

    @app.post("/admin/orders/<code>/refunded")
    @admin_required
    def admin_order_refunded(code):
        """Mark a refund made in Stripe (or in cash), so the sales-tax report leaves it out (Nov 29, 2026)."""
        o = order_by_code(code)
        if hosted and not farm_staff():  # the farm's Stripe account, so the farm makes the refund and marks it
            abort(403)
        if request.form.get("undo") == "1":
            db().execute("UPDATE shop_orders SET refunded_amount=NULL, refunded_at='' WHERE id=?", (o["id"],))
            flash("Refund mark removed.")
            return redirect(url_for("admin_order", code=o["code"]))
        try:
            amt = round(float((request.form.get("amount") or "").replace("$", "").replace(",", "") or o["total"]), 2)
        except ValueError:
            amt = -1
        if not 0 < amt <= float(o["total"]):
            flash("The refund should be more than $0 and no more than the order total ({}).".format(money(o["total"])))
            return redirect(url_for("admin_order", code=o["code"]) + "#refund")
        db().execute("UPDATE shop_orders SET refunded_amount=?, refunded_at=? WHERE id=?", (amt, now().isoformat(), o["id"]))
        flash("Marked {} refunded. The sales-tax report leaves it out.".format(money(amt)))
        return redirect(url_for("admin_order", code=o["code"]))

    # ---- sales-tax report (Nov 29, 2026)
    def tax_months():
        return [r["d"] for r in rows("SELECT DISTINCT SUBSTR(paid_at, 1, 7) AS d FROM shop_orders WHERE status='paid' AND test=0 AND paid_at IS NOT NULL")]

    def tax_rows_all(a, b):
        """The farm's orders and its friends' shops' together: the farm sells for them, so it's all on the farm's return."""
        out = [dict(r, shop="", link=url_for("admin_order", code=r["raw_code"])) for r in tax_rows(a, b)]
        for friend in app.extensions["farm_shop"]["stores"]:
            x = friend.extensions["farm_shop"]
            with friend.app_context():
                theirs = x["tax_rows"](a, b)
            out += [dict(r, shop=x["name"], link="/{}/admin/orders/{}".format(x["key"], r["raw_code"])) for r in theirs]
        return sorted(out, key=lambda r: r["paid"])

    def tax_periods():
        """Quarters and months that have paid orders, newest first: [(key, label)]."""
        days = tax_months()
        for friend in app.extensions["farm_shop"]["stores"]:
            with friend.app_context():
                days += friend.extensions["farm_shop"]["tax_months"]()
        months = sorted({d for d in days if d}, reverse=True)
        quarters = sorted({"{}-Q{}".format(m[:4], (int(m[5:7]) - 1) // 3 + 1) for m in months}, reverse=True)
        this_q = "{}-Q{}".format(now().year, (now().month - 1) // 3 + 1)
        if this_q not in quarters:
            quarters.insert(0, this_q)
        return quarters, months

    def period_range(key):
        """'2026-Q4' or '2026-11' -> (first day, last day, label)."""
        m = re.fullmatch(r"(\d{4})-Q([1-4])", key or "")
        if m:
            y, qn = int(m.group(1)), int(m.group(2))
            a = dt.date(y, 3 * qn - 2, 1)
            b = (dt.date(y + (qn == 4), 1 if qn == 4 else 3 * qn + 1, 1) - dt.timedelta(days=1))
            return a, b, "{} quarter {} ({:%b} 1 – {:%b} {})".format(y, qn, a, b, b.day)
        m = re.fullmatch(r"(\d{4})-(\d{2})", key or "")
        if m and 1 <= int(m.group(2)) <= 12:
            a = dt.date(int(m.group(1)), int(m.group(2)), 1)
            b = (a.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
            return a, b, "{:%B %Y}".format(a)
        return None

    def tax_rows(a, b):
        """Each real paid order in the period, split the way a sales-tax return asks: items Missouri taxes, items shipped
        out of state, items that aren't taxable, shipping (not taxed), and the tax collected. A refund marked on the order
        takes off its share of each part (a full refund takes off the whole order)."""
        home = (settings().get("home_state") or "MO").upper()
        out = []
        for o in rows("""SELECT * FROM shop_orders WHERE status='paid' AND test=0 AND SUBSTR(paid_at, 1, 10) BETWEEN ? AND ?
                         ORDER BY paid_at, id""", a.isoformat(), b.isoformat()):
            taxable = out_of_state = not_taxable = 0.0
            for l in rows("SELECT * FROM shop_order_lines WHERE order_id=?", o["id"]):
                amt = float(l["unit_price"] or 0) * int(l["qty"] or 0)
                if l["fulfillment"] == "ship" and (o["ship_state"] or "").upper() not in ("", home):
                    out_of_state += amt
                elif l["taxable"]:
                    taxable += amt
                else:
                    not_taxable += amt
            total = float(o["total"] or 0)
            share = 1.0 - min(1.0, float(o["refunded_amount"] or 0) / total) if total else 1.0
            r = {"code": fp.pretty_code(o["code"]), "raw_code": o["code"], "paid": (o["paid_at"] or "")[:10], "name": o["name"],
                 "state": (o["ship_state"] or "").upper(), "refunded": float(o["refunded_amount"] or 0),
                 "taxable": cents_up(taxable * share), "out_of_state": cents_up(out_of_state * share),
                 "not_taxable": cents_up(not_taxable * share), "shipping": cents_up(float(o["shipping"] or 0) * share),
                 "tax": cents_up(float(o["tax"] or 0) * share)}
            r["gross"] = r["taxable"] + r["out_of_state"] + r["not_taxable"] + r["shipping"]
            out.append(r)
        return out

    def cents_up(x):
        """To the cent, half a cent rounding up (how people round money; Python's round() can go either way)."""
        return float(Decimal(repr(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    def tax_totals(rs):
        keys = ("gross", "shipping", "out_of_state", "not_taxable", "taxable", "tax", "refunded")
        return {k: round(sum(r[k] for r in rs), 2) for k in keys}

    @app.get("/admin/reports/sales-tax")
    @admin_required
    def admin_sales_tax():
        quarters, months = tax_periods()
        key = request.args.get("period") or quarters[0]
        rng = period_range(key)
        if not rng:
            abort(404)
        a, b, label = rng
        rs = tax_rows_all(a, b)
        by_shop = [(name or settings()["shop_name"], tax_totals([r for r in rs if r["shop"] == name])) for name in sorted({r["shop"] for r in rs})]
        by_month = []
        if key in quarters:
            m = a
            while m <= b:
                mb = (m.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
                by_month.append(("{:%B}".format(m), tax_totals([r for r in rs if m.isoformat() <= r["paid"] <= mb.isoformat()])))
                m = mb + dt.timedelta(days=1)
        return render_template("admin/sales_tax.html", key=key, label=label, rows=rs, t=tax_totals(rs), quarters=quarters, months=months,
                               by_month=by_month, by_shop=by_shop if any(r["shop"] for r in rs) else [], rate=settings()["tax_rate"], home=(settings().get("home_state") or "MO").upper())

    @app.get("/admin/reports/sales-tax.csv")
    @admin_required
    def admin_sales_tax_csv():
        rng = period_range(request.args.get("period", ""))
        if not rng:
            abort(404)
        a, b, label = rng
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["Paid", "Order", "Customer", "Ship-to state", "Gross sales (items + shipping)", "Shipping (not taxed)",
                    "Items shipped out of state (not taxed)", "Items not taxable", "Taxable sales", "Sales tax collected", "Refund marked", "Shop"])
        rs = tax_rows_all(a, b)
        for r in rs:
            w.writerow([r["paid"], r["code"], r["name"], r["state"], "{:.2f}".format(r["gross"]), "{:.2f}".format(r["shipping"]),
                        "{:.2f}".format(r["out_of_state"]), "{:.2f}".format(r["not_taxable"]), "{:.2f}".format(r["taxable"]),
                        "{:.2f}".format(r["tax"]), "{:.2f}".format(r["refunded"]) if r["refunded"] else "", r["shop"] or (store["name"] if store else "Farm shop")])
        t = tax_totals(rs)
        w.writerow(["Total", "", "", "", "{:.2f}".format(t["gross"]), "{:.2f}".format(t["shipping"]), "{:.2f}".format(t["out_of_state"]),
                    "{:.2f}".format(t["not_taxable"]), "{:.2f}".format(t["taxable"]), "{:.2f}".format(t["tax"]),
                    "{:.2f}".format(t["refunded"]) if t["refunded"] else "", ""])
        name = "{} sales tax {}.csv".format(re.sub(r"[^A-Za-z0-9 ]", "", store["name"]) if store else "farm shop", request.args.get("period"))
        return Response(out.getvalue(), mimetype="text/csv", headers={"Content-Disposition": 'attachment; filename="{}"'.format(name)})

    # ---- shipping labels (Shippo)
    def parse_box(text):
        try:
            dims = [float(x) for x in str(text or "").lower().replace("×", "x").split("x")]
            return tuple(dims) if len(dims) == 3 and all(d > 0 for d in dims) else None
        except ValueError:
            return None

    def num_or_none(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def order_labels(o):
        return rows("SELECT * FROM shop_labels WHERE order_id=? ORDER BY id", o["id"])

    def shipping_lines(o):
        return [l for l in o["lines"] if l["fulfillment"] == "ship"]

    def parcel_guess(o):
        """The package for this order from its products: weights add up; the biggest box wins (the product's own box,
        else its shipping profile's box or USPS flat-rate box). Returns dict: weight (oz or None), box (L,W,H or None),
        template ('' or a USPS flat-rate token), prefer (a preferred label service or ''), missing (names of items with no
        weight), nobox (names of items with no box)."""
        out = {"weight": 0.0, "box": None, "template": "", "prefer": "", "missing": [], "nobox": [], "profiles": []}
        biggest = 0.0
        services = set()
        for l in shipping_lines(o):
            p = row("SELECT name, ship_weight_oz, ship_box, ship_profile_id FROM shop_products WHERE id=?", l["product_id"]) or {}
            prof = ship_profile(p.get("ship_profile_id"))
            services.add((prof or {}).get("service") or "")
            name = "{}: {}".format(l["name"], prof["name"] if prof else "standard shipping (no profile)")
            if name not in out["profiles"]:
                out["profiles"].append(name)
            if not p.get("ship_weight_oz"):
                out["missing"].append(l["name"])
            out["weight"] += float(p.get("ship_weight_oz") or 0) * int(l["qty"])
            own = parse_box(p.get("ship_box"))
            if own:
                box, template = own, ""
            elif prof and prof.get("template") in farm_shippo.TEMPLATES:
                box, template = farm_shippo.TEMPLATES[prof["template"]][1:], prof["template"]
            else:
                box, template = (parse_box(prof.get("box")) if prof else None), ""
            if not box:
                out["nobox"].append(l["name"])
                continue
            size = box[0] * box[1] * box[2]
            if size > biggest:
                biggest = size
                out.update(box=box, template=template)
        # A preferred service only counts when every item in the package prefers it: Media Mail is only allowed when
        # everything in the box is a book or other media, so a book shipped with a hat must not suggest it.
        out["prefer"] = services.pop() if len(services) == 1 else ""
        out["weight"] = round(out["weight"], 2) or None
        return out

    def ship_to(o):
        a = {"name": o["ship_name"] or o["name"], "street1": o["ship_line1"], "street2": o["ship_line2"] or "",
             "city": o["ship_city"], "state": o["ship_state"], "zip": o["ship_zip"], "country": "US"}
        if o.get("phone"):
            a["phone"] = o["phone"]
        return a

    def farm_email():
        """The farm's own email address, from the email setup (PLAYDATE_MAIL_FROM, e.g. "Farm <hello@...>"); in a friend's
        shop, the friend's."""
        if store and settings().get("contact_email"):
            return settings()["contact_email"]
        m = re.search(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", os.environ.get("PLAYDATE_MAIL_FROM", ""))
        return m.group(0) if m else ""

    def ship_from():
        s = settings()["ship_from"] or {}
        out = dict({k: (s.get(k) or "") for k in ("name", "street1", "street2", "city", "state", "zip", "phone", "email")}, country="US")
        out["email"] = out["email"] or farm_email()  # Shippo won't buy a label without the sender's email
        return out

    def ship_from_problem():
        s = ship_from()
        if not (s["street1"] and s["city"] and s["state"] and s["zip"]):
            return "Add the farm's return address in Settings > Shipping labels first."
        if not s["email"]:
            return "Add the farm's email to the return address in Settings > Shipping labels first (Shippo requires one)."
        return ""

    def label_ready(o):
        """Why this order can't have a label right now ('' when it can)."""
        if farm_shippo.mode() == "off":
            return "Shipping labels aren't set up yet (Settings > Shipping labels)."
        if o["status"] != "paid":
            return "Only paid orders get labels."
        if not shipping_lines(o) or not o["ship_line1"]:
            return "Nothing in this order is being shipped."
        return ship_from_problem()

    @app.route("/admin/orders/<code>/label", methods=["GET", "POST"])
    @admin_required
    def admin_label(code):
        """Prices for this order's package (preferred service first, then cheapest); one tap buys the label."""
        o = order_by_code(code)
        problem = label_ready(o)
        guess = parcel_guess(o)
        f = request.values
        weight = guess["weight"]
        if f.get("lb") or f.get("oz"):  # staff changed the weight on this page
            try:
                weight = round(float(f.get("lb") or 0) * 16 + float(f.get("oz") or 0), 2) or None
            except ValueError:
                weight = None
        template, box = guess["template"], guess["box"]
        if "template" in f or f.get("box"):  # staff picked a flat-rate box, or typed their own box, on this page
            template = f.get("template") if f.get("template") in farm_shippo.TEMPLATES else ""
            box = farm_shippo.TEMPLATES[template][1:] if template else parse_box(f.get("box"))
        rates, error, notes, missing_service = [], "", "", ""
        if not problem and weight and box:
            try:
                _, rates, notes = farm_shippo.rates(ship_from(), ship_to(o), weight, box, template=template, prefer=guess["prefer"])
            except farm_shippo.ShippoError as e:
                error = str(e)
            # The profile's service (say Media Mail) wasn't among Shippo's prices: say so instead of quietly showing the rest.
            if rates and guess["prefer"] and not any(r["preferred"] for r in rates):
                missing_service = farm_shippo.SERVICES.get(guess["prefer"], guess["prefer"])
        return render_template("admin/label.html", o=o, problem=problem, rates=rates, error=error, weight=weight, box=box,
                               notes=notes, missing_service=missing_service,
                               template=template, templates=farm_shippo.TEMPLATES, missing=guess["missing"], nobox=guess["nobox"],
                               profiles=guess["profiles"],
                               labels=[x for x in order_labels(o) if x["status"] == "bought"],
                               box_text="x".join("{:g}".format(d) for d in box) if box and not template else "",
                               label_mode=farm_shippo.mode(), label_size=LABEL_SIZES.get(settings()["label_size"], ""))

    @app.post("/admin/orders/<code>/label/buy")
    @admin_required
    def admin_label_buy(code):
        o = order_by_code(code)
        problem = label_ready(o)
        if problem:
            flash(problem)
            return redirect(url_for("admin_order", code=o["code"]))
        f = request.form.to_dict()
        if f.get("pick", "").isdigit():  # the label page: one form, a Buy button per price
            rid, amount, carrier, service = (f.get("rate_" + f["pick"], "").split("|", 3) + ["", "", "", ""])[:4]
            f.update(rate=rid, cost=amount, carrier=carrier, service=service)
        if any(x["status"] == "bought" for x in order_labels(o)) and f.get("another") != "1":
            flash("This order already has a label. Print that one, or void it first.")
            return redirect(url_for("admin_order", code=o["code"]))
        # One purchase at a time per order, so a double-tap can't buy (and pay for) two labels.
        mine = "buying:{:.3f}".format(time.time())
        stale = "buying:{:.3f}".format(time.time() - 90)
        con = db()
        if con.execute("UPDATE shop_orders SET label_claim=? WHERE id=? AND (COALESCE(label_claim, '')='' OR label_claim < ?)",
                       (mine, o["id"], stale)).rowcount != 1:
            flash("A label for this order is being bought right now. Give it a moment, then check below.")
            return redirect(url_for("admin_order", code=o["code"]))
        try:
            try:
                got = farm_shippo.buy(f.get("rate", ""), settings()["label_size"], fp.pretty_code(o["code"]))
            except farm_shippo.ShippoError as e:
                flash("No label was bought: {}".format(e))
                return redirect(url_for("admin_label", code=o["code"]))
            try:
                cost = float(f.get("cost") or 0)
            except ValueError:
                cost = None
            con.execute("""INSERT INTO shop_labels(order_id, shippo_id, carrier, service, cost, tracking, tracking_url, weight_oz, box,
                           status, test, created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?, 'bought', ?, ?, ?)""",
                        (o["id"], got["id"], f.get("carrier", "")[:40], f.get("service", "")[:80], cost, got["tracking"], got["tracking_url"],
                         num_or_none(f.get("weight_oz")), f.get("box", "")[:40], 1 if farm_shippo.mode() == "test" else 0,
                         now().isoformat(), "staff"))
            pickup_too = any(l["fulfillment"] in ("pickup", "fmo") for l in o["lines"])
            if not o["fulfilled_at"] and not pickup_too:
                con.execute("UPDATE shop_orders SET fulfilled_at=?, fulfilled_by=? WHERE id=?", (now().isoformat(), "label", o["id"]))
            if f.get("tell") == "1":
                track = []
                if got["tracking"]:
                    track.append("{} tracking number: {}".format(f.get("carrier") or "Tracking", got["tracking"]))
                if got["tracking_url"]:
                    track.append(got["tracking_url"])
                email_notice(o, "Your {} order has shipped".format(settings()["shop_name"]), "Your order is on its way!",
                             ["Good news: your order {} just left the farm and is headed your way. "
                              "Thank you again for supporting our family's small farm.".format(fp.pretty_code(o["code"]))], track)
        finally:
            con.execute("UPDATE shop_orders SET label_claim='' WHERE id=? AND label_claim=?", (o["id"], mine))
        flash("Label bought{}. Tap Print label.".format(" (practice label: no real postage)" if farm_shippo.mode() == "test" else ""))
        return redirect(url_for("admin_order", code=o["code"]))

    def label_or_404(code, lid):
        o = order_by_code(code)
        lab = row("SELECT * FROM shop_labels WHERE id=? AND order_id=?", lid, o["id"])
        if not lab:
            abort(404)
        return o, lab

    @app.get("/admin/orders/<code>/labels/<int:lid>/print")
    @admin_required
    def admin_label_print(code, lid):
        o, lab = label_or_404(code, lid)
        try:
            return redirect(farm_shippo.label_link(lab["shippo_id"]))  # Shippo's links expire, so ask for a fresh one each time
        except farm_shippo.ShippoError as e:
            flash("Couldn't open the label: {}".format(e))
            return redirect(url_for("admin_order", code=o["code"]))

    @app.post("/admin/orders/<code>/labels/<int:lid>/void")
    @admin_required
    def admin_label_void(code, lid):
        o, lab = label_or_404(code, lid)
        if lab["status"] != "bought":
            return redirect(url_for("admin_order", code=o["code"]))
        try:
            farm_shippo.void(lab["shippo_id"])
        except farm_shippo.ShippoError as e:
            flash("The label wasn't voided: {}".format(e))
            return redirect(url_for("admin_order", code=o["code"]))
        db().execute("UPDATE shop_labels SET status='voided', voided_at=? WHERE id=?", (now().isoformat(), lab["id"]))
        if o["fulfilled_by"] == "label" and not any(x["status"] == "bought" for x in order_labels(o)):
            db().execute("UPDATE shop_orders SET fulfilled_at=NULL, fulfilled_by=NULL WHERE id=?", (o["id"],))
        flash("Label voided. Shippo returns the postage once the carrier confirms it wasn't used (usually within a few weeks). "
              "Don't use that label.")
        return redirect(url_for("admin_order", code=o["code"]))

    def shipping_page():
        """Where shipping is set: a page of its own in a shop with a Shelf (shop/shelf.py), otherwise a section of Settings."""
        return url_for("shelf_shipping") if store and store.get("shelf") else url_for("admin_settings") + "#shipping"
    app.jinja_env.globals["shipping_page"] = shipping_page

    @app.post("/admin/settings/shipping")
    @admin_required
    def admin_settings_shipping():
        """What buyers pay for shipping: the standard charge, the add-on per extra item, free shipping, and the profiles."""
        f = request.form

        def money_in(k, blank=None):
            v = f.get(k, "").strip().replace("$", "")
            if not v:
                return blank
            try:
                return max(0.0, round(float(v), 2))
            except ValueError:
                return "bad"
        vals = {"shipping_flat": money_in("shipping_flat", 0.0), "ship_extra_item": money_in("ship_extra_item", 0.0),
                "free_ship_over": money_in("free_ship_over", None)}
        if "bad" in vals.values():
            flash("Shipping amounts should be numbers, like 6 or 2.50.")
            return redirect(shipping_page())
        for k, v in vals.items():
            save_setting(k, v)
        problems = []
        ids = [x for x in f.getlist("prof_id")]
        for i, pid in enumerate(ids + ["new"]):
            key = "new" if pid == "new" else pid
            name = f.get("prof_name_" + key, "").strip()[:80]
            if pid == "new" and not name:
                continue
            if pid != "new" and f.get("prof_remove_" + key):
                db().execute("UPDATE shop_ship_profiles SET archived=1 WHERE id=?", (int(pid),))
                db().execute("UPDATE shop_products SET ship_profile_id=NULL WHERE ship_profile_id=?", (int(pid),))
                continue
            price = money_in("prof_price_" + key, None)
            template = f.get("prof_template_" + key, "")
            template = template if template in farm_shippo.TEMPLATES else ""
            box = parse_box(f.get("prof_box_" + key, "")) if not template else None
            service = f.get("prof_service_" + key, "")
            service = service if service in farm_shippo.SERVICES else ""
            if not name or price in (None, "bad"):
                problems.append("{}: needs a name and a price".format(name or "A new profile"))
                continue
            if not template and f.get("prof_box_" + key, "").strip() and not box:
                problems.append("{}: write the box size like 10x8x4".format(name))
                continue
            box_text = "x".join("{:g}".format(d) for d in box) if box else ""
            if pid == "new":
                db().execute("INSERT INTO shop_ship_profiles(name, price, template, box, service, sort, created_at) VALUES (?,?,?,?,?,?,?)",
                             (name, price, template, box_text, service, len(ids), now().isoformat()))
            else:
                db().execute("UPDATE shop_ship_profiles SET name=?, price=?, template=?, box=?, service=? WHERE id=?",
                             (name, price, template, box_text, service, int(pid)))
        flash("Shipping saved." if not problems else "Saved, except: " + "; ".join(problems) + ".")
        return redirect(shipping_page())

    @app.post("/admin/settings/labels")
    @admin_required
    def admin_settings_labels():
        f = request.form
        save_setting("ship_from", {k: f.get("from_" + k, "").strip()[:100] for k in ("name", "street1", "street2", "city", "state", "zip", "phone", "email")})
        if f.get("label_size") in LABEL_SIZES:
            save_setting("label_size", f["label_size"])
        flash("Shipping label settings saved.")
        return redirect(url_for("admin_settings") + "#labels")

    @app.get("/admin/orders.csv")
    @admin_required
    def admin_orders_csv():
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["Order", "Paid", "Name", "Email", "Phone", "Item", "Qty", "Each", "Buyer's answers", "Fulfillment", "Ship to",
                    "Order subtotal", "Shipping", "Tax", "Total", "Done", "Due / pickup day"])
        for o in rows("SELECT * FROM shop_orders WHERE status='paid' AND test=0 ORDER BY id"):
            ship_to = ", ".join(x for x in [o["ship_name"], o["ship_line1"], o["ship_line2"], o["ship_city"], o["ship_state"], o["ship_zip"]] if x) \
                if o["ship_line1"] else ""
            for l in rows("SELECT * FROM shop_order_lines WHERE order_id=?", o["id"]):
                w.writerow([fp.pretty_code(o["code"]), (o["paid_at"] or "")[:16].replace("T", " "), o["name"], o["email"], o["phone"],
                            l["name"], l["qty"], l["unit_price"], " | ".join("{}: {}".format(a["q"], answer_text(a, True)) for a in answers_of(l)),
                            l["fulfillment"], ship_to, o["subtotal"], o["shipping"], o["tax"],
                            o["total"], "yes" if o["fulfilled_at"] else "", o.get("ready_on") or ""])
        return Response(out.getvalue(), mimetype="text/csv", headers={"Content-Disposition": 'attachment; filename="{} orders.csv"'.format(
            re.sub(r"[^A-Za-z0-9 ]", "", store["name"]) if store else "farm shop")})

    # ---- passes and hand-made codes
    @app.get("/admin/passes")
    @admin_required
    def admin_passes():
        q = request.args.get("q", "").strip()
        sql = "SELECT * FROM shop_passes"
        args = []
        if q:
            like = "%" + q + "%"
            sql += " WHERE code LIKE ? OR holder LIKE ? OR gift_for LIKE ? OR email LIKE ? OR note LIKE ? OR title LIKE ?"
            args = [like.replace("-", "")] + [like] * 5
        sql += " ORDER BY id DESC LIMIT 300"
        passes = rows(sql, *args)
        for p in passes:
            p["credits"] = fp.credits(db(), p["id"])
            p["problem"] = fp.pass_problem(p)
        return render_template("admin/passes.html", passes=passes, q=q)

    @app.route("/admin/passes/new", methods=["GET", "POST"])
    @admin_required
    def admin_pass_new():
        types = credit_types()
        if request.method == "POST":
            f = request.form
            credit_rows = []
            for i in range(8):
                ct, q = f.get("ct_{}".format(i), type=int), f.get("cq_{}".format(i), type=int)
                if ct and q and q > 0:
                    credit_rows.append((ct, q))
            title = f.get("title", "").strip() or "Gift pass"
            if not credit_rows:
                flash("Add at least one credit (for example 1 × Playdate).")
                return render_template("admin/pass_new.html", types=types, f=f)
            con = db()
            con.execute("BEGIN IMMEDIATE")
            p = fp.create_pass(con, title, credit_rows, holder=f.get("holder", "").strip(), gift_for=f.get("gift_for", "").strip(),
                               email=f.get("email", "").strip(), season_label=f.get("season_label", "").strip(),
                               valid_until=f.get("valid_until", "").strip(), note=f.get("note", "").strip(), source="made", by_whom="staff")
            con.execute("COMMIT")
            flash("Code {} is ready. Print the certificate or send the link.".format(fp.pretty_code(p["code"])))
            return redirect(url_for("pass_page", code=p["code"]))
        return render_template("admin/pass_new.html", types=types,
                               f={"season_label": "Good during the {} season".format(now().year + 1), "valid_until": "{}-12-31".format(now().year + 1),
                                  "ct_0": str(types[0]["id"]) if types else "", "cq_0": "1"})

    @app.route("/admin/scan", methods=["GET", "POST"])
    @admin_required
    def admin_scan():
        code = fp.clean_code(request.values.get("code", ""))
        if code:
            if fp.find_pass(db(), code):
                return redirect(url_for("pass_page", code=code))
            if row("SELECT 1 AS x FROM bookings WHERE code=?", code):
                return redirect(booking_url("/admin/checkin/" + code))
            flash("No pass or playdate ticket has the code {}.".format(fp.pretty_code(code)))
        return render_template("admin/scan.html")

    @app.route("/admin/settings", methods=["GET", "POST"])
    @admin_required
    def admin_settings():
        if request.method == "POST":
            f = request.form
            for k in ("shop_name", "intro", "terms", "pickup_note", "shop_hidden_message"):
                save_setting(k, f.get(k, "").strip() or defaults[k])
            if store:
                contact = f.get("contact_email", "").strip()
                if contact and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", contact):
                    flash("That email address doesn't look right, so it wasn't saved.")
                else:
                    save_setting("contact_email", contact)
            for k in [k for k in ("shipping_flat", "tax_rate") if k in f and not store]:
                v = f.get(k, "").strip().replace("$", "").replace("%", "")
                try:
                    save_setting(k, float(v) if v else (None if k == "tax_rate" else 0.0))
                except ValueError:
                    flash("{} should be a number.".format(k.replace("_", " ").capitalize()))
            flash("Shop settings saved.")
            return redirect(url_for("admin_settings"))
        if store:
            return render_template("store/settings.html", profiles=ship_profiles(), farm_email=farm_email(), stripe_mode=stripe_mode,
                                   stripe_webhook_set=bool(webhook_secret), stripe_env=stripe_env,
                                   webhook_url="https://{}/stripe/webhook".format(store["hosts"][0]))
        upcoming = [x for x in market_days() if x["date"] >= now().date()]
        for x in upcoming:
            x["orders"] = row("""SELECT COUNT(DISTINCT o.id) AS n FROM shop_orders o JOIN shop_order_lines l ON l.order_id = o.id
                                 WHERE l.fulfillment='fmo' AND o.ready_on=? AND o.status='paid' AND o.test=0""", x["iso"])["n"]
            x["closes"] = market_closes(x["date"])
            x["closed"] = x["closes"] <= now()
        return render_template("admin/settings.html", market_upcoming=upcoming, MARKET_HOURS=MARKET_HOURS,
                               nice_close=lambda d: "{} at {}".format(short_day(d.date()), clock(d.strftime("%H:%M"))),
                               pd_tax=playdate_settings().get("tax_rate", 6.475),
                               own_tax=row("SELECT value FROM shop_settings WHERE key='tax_rate'"),
                               stripe_mode=stripe_mode, stripe_webhook_set=bool(webhook_secret), stripe_events=STRIPE_EVENTS,
                               webhook_url=url_for("stripe_webhook", _external=True),
                               label_mode=farm_shippo.mode(), label_sizes=LABEL_SIZES, profiles=ship_profiles(),
                               templates=farm_shippo.TEMPLATES, services=farm_shippo.SERVICES, farm_email=farm_email(),
                               ORDER_ALERT_SPARE=ORDER_ALERT_SPARE)

    @app.post("/admin/settings/gift-card")
    @admin_required
    def admin_settings_gift_card():
        """The picture on the front of printable gift cards. Removing it brings back the drawn lamb."""
        f = request.form
        if f.get("remove") == "1":
            save_setting("gift_card_photo", "")
            flash("Gift cards are back to the drawn lamb.")
        else:
            saved = save_photo(f.get("photo_data", "")) if f.get("photo_data", "").startswith("data:") else None
            if not saved:
                flash("Choose a photo first (JPG, PNG or WebP).")
                return redirect(url_for("admin_settings") + "#giftcard")
            save_setting("gift_card_photo", saved)
            flash("Gift card picture saved.")
        return redirect(url_for("admin_settings") + "#giftcard")

    @app.post("/admin/settings/market")
    @admin_required
    def admin_settings_market():
        """Market pickup (Nov 29, 2026): the market's name, where to find the farm there, when each day's orders close,
        and the market days themselves (add one, add every Saturday through a date, change hours, switch off, remove)."""
        f = request.form
        s = settings()
        save_setting("market_name", f.get("market_name", "").strip()[:80] or defaults["market_name"])
        save_setting("market_where", f.get("market_where", "").strip()[:200])
        try:
            save_setting("market_cutoff_days", max(0, min(14, int(f.get("market_cutoff_days", "1") or 0))))
        except ValueError:
            flash("Orders close: the number of days should be a whole number.")
            return redirect(url_for("admin_settings") + "#market")
        cut = f.get("market_cutoff_time", "08:00").strip()
        save_setting("market_cutoff_time", cut if re.fullmatch(r"\d{1,2}:\d{2}", cut) else "08:00")

        def hhmm(v, default):
            v = (v or "").strip()
            return v if re.fullmatch(r"\d{1,2}:\d{2}", v) else default

        today = now().date()
        days = {}
        for x in s.get("market_dates") or []:  # earlier days stay on file (orders point at them); the form shows upcoming ones
            if str(x.get("date", "")) < today.isoformat():
                days[x["date"]] = x
        i = 0
        while "d_date_{}".format(i) in f:
            d = f.get("d_date_{}".format(i), "").strip()
            if d and not f.get("d_remove_{}".format(i)):
                days[d] = {"date": d, "start": hhmm(f.get("d_start_{}".format(i)), MARKET_HOURS[0]),
                           "end": hhmm(f.get("d_end_{}".format(i)), MARKET_HOURS[1]), "off": not f.get("d_open_{}".format(i))}
            i += 1
        start, end = hhmm(f.get("new_start"), MARKET_HOURS[0]), hhmm(f.get("new_end"), MARKET_HOURS[1])
        added = 0
        try:
            if f.get("new_date"):
                d = dt.date.fromisoformat(f["new_date"])
                if d.isoformat() not in days:
                    days[d.isoformat()] = {"date": d.isoformat(), "start": start, "end": end, "off": False}
                    added += 1
            if f.get("saturdays_until"):
                until = dt.date.fromisoformat(f["saturdays_until"])
                d = today + dt.timedelta(days=(5 - today.weekday()) % 7)
                n = 0
                while d <= until and n < 60:
                    if d.isoformat() not in days:
                        days[d.isoformat()] = {"date": d.isoformat(), "start": start, "end": end, "off": False}
                        added += 1
                    d += dt.timedelta(days=7)
                    n += 1
        except ValueError:
            flash("That date didn't look right.")
            return redirect(url_for("admin_settings") + "#market")
        save_setting("market_dates", [days[k] for k in sorted(days)])
        flash("Saved market pickup." + (" Added {} market day{}.".format(added, "" if added == 1 else "s") if added else ""))
        return redirect(url_for("admin_settings") + "#market")

    @app.post("/admin/settings/notice")
    @admin_required
    def admin_settings_notice():
        """The shipping notice: on or off, its words, and (optionally) the last day it shows."""
        f = request.form
        until = f.get("ship_notice_until", "").strip()
        try:
            until = dt.date.fromisoformat(until).isoformat() if until else ""
        except ValueError:
            flash("Pick the show-until date from the calendar, or leave it blank.")
            return redirect(url_for("admin_settings") + "#notice")
        text = f.get("ship_notice", "").replace("\r\n", "\n").strip()[:400]
        on = f.get("ship_notice_on") == "1"
        save_setting("ship_notice", text)
        save_setting("ship_notice_until", until)
        save_setting("ship_notice_on", on)
        if on and not text:
            flash("Write the notice first: there's nothing to show yet.")
        elif on and until and until < now().date().isoformat():
            flash("Saved, but that date has already passed, so it isn't showing.")
        else:
            flash("The shipping notice is showing on the shop." if on else "The shipping notice is off.")
        return redirect(url_for("admin_settings") + "#notice")

    @app.post("/admin/settings/about")
    @admin_required
    def admin_settings_about():
        """A friend's "About me" section on her shop page: a heading, photo, name, her story and an Instagram button,
        each with its own Show box, plus whether it sits above or below the products."""
        if not store:
            abort(404)
        f = request.form
        for k, most in ABOUT_LIMITS.items():
            save_setting(k, f.get(k, "").replace("\r\n", "\n").strip()[:most])
        for k in ("about_on", "about_heading_on", "about_photo_on", "about_name_on", "about_text_on", "about_ig_on"):
            save_setting(k, f.get(k) == "1")
        save_setting("about_where", "above" if f.get("about_where") == "above" else "below")
        save_setting("about_photo_shape", "circle" if f.get("about_photo_shape") == "circle" else "rounded")
        if f.get("photo_data", "").startswith("data:"):
            saved = save_photo(f["photo_data"])
            if saved:
                save_setting("about_photo", saved)
            else:
                flash("That photo couldn't be saved. Try a JPG or PNG.")
        elif f.get("remove_photo") == "1":
            save_setting("about_photo", "")
        flash("About me saved." if f.get("about_on") == "1" else "About me saved. It's not on your shop until you tick Show it on my shop.")
        return redirect(url_for("admin_settings") + "#about")

    @app.post("/admin/settings/email")
    @admin_required
    def admin_settings_email():
        f = request.form
        if not store:  # a friend's shop always sends its emails
            save_setting("shop_emails", f.get("shop_emails") == "1")
        alert_to = f.get("order_alert_to", "").strip()
        if alert_to and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", alert_to):
            flash("That new-order email address doesn't look right.")
            return redirect(url_for("admin_settings") + "#email")
        save_setting("order_alerts", f.get("order_alerts") == "1")
        save_setting("order_alert_to", alert_to)
        if "receipt_thanks" in f:
            save_setting("receipt_thanks", f.get("receipt_thanks", "").strip()[:1500])
        if "email_signoff" in f:
            save_setting("email_signoff", f.get("email_signoff", "").strip()[:300])
        if store:
            flash("Email settings saved.")
            return redirect(url_for("admin_settings") + "#email")
        try:
            save_setting("email_daily_limit", max(0, min(100, int(f.get("email_daily_limit", "").strip() or farm_mail.DEFAULT_DAILY_LIMIT))))
        except ValueError:
            flash("The daily limit should be a whole number.")
            return redirect(url_for("admin_settings") + "#email")
        flash("Shop emails are now sent for real." if f.get("shop_emails") == "1" else "Shop emails are switched off: they only show on the Emails page.")
        return redirect(url_for("admin_settings") + "#email")

    def shop_emails(statuses=None):
        sql = "SELECT * FROM outbox WHERE booking_id IS NULL AND channel='email'"
        if statuses:
            sql += " AND email_status IN ({})".format(",".join("?" * len(statuses)))
        return rows(sql + " ORDER BY id DESC LIMIT 200", *(statuses or ()))

    @app.get("/admin/emails")
    @admin_required
    def admin_emails():
        return render_template("admin/emails.html", emails=shop_emails())

    @app.post("/admin/emails/<int:oid>/send-again")
    @admin_required
    def admin_email_send_again(oid):
        if not row("SELECT id FROM outbox WHERE id=? AND booking_id IS NULL", oid):
            abort(404)
        result = farm_mail.deliver(db(), oid, "shop", by_hand=True, identity=identity(db()))
        flash({"sent": "Sent.", "waiting": "Not sent yet: it's waiting and will go out by itself (see the note on it).",
               "console": "No email service is connected here, so it only shows on this page."}.get(result, "It still couldn't be sent. See the note on it."))
        return redirect(url_for("admin_emails"))

    # ------------------------------------------------------------ a friend's money (Dec 8, 2026)
    # Cards go through the farm's Stripe, so the farm owes the friend: items + shipping, minus Stripe's fee. The sales tax
    # stays with the farm, which files it. Stripe keeps its fee on a refund, so a refunded order still costs the fee.
    def stripe_fees(limit=10):
        """Asks Stripe what it kept on orders we don't know yet (a few at a time; until then the fee is an estimate)."""
        if not stripe:
            return
        missed = 0
        for o in rows("""SELECT id, code, stripe_payment FROM shop_orders WHERE status='paid' AND test=0 AND method='stripe' AND stripe_fee IS NULL
                         AND stripe_payment LIKE 'pi_%' ORDER BY id DESC LIMIT ?""", limit):
            try:
                pi = sdict(stripe.PaymentIntent.retrieve(o["stripe_payment"], expand=["latest_charge.balance_transaction"], api_key=stripe_key))
                fee = sdict(sdict(pi["latest_charge"])["balance_transaction"])["fee"]
                db().execute("UPDATE shop_orders SET stripe_fee=? WHERE id=?", (int(fee), o["id"]))
            except Exception:  # noqa: BLE001  Stripe's unreachable, or hasn't settled it yet: keep estimating
                app.logger.warning("Couldn't get Stripe's fee for order %s yet", o["code"])
                missed += 1
                if missed >= 3:  # Stripe's probably down: don't keep the page waiting
                    return

    def money_owed():
        out = {"orders": [], "earned": 0.0, "estimated": False}
        for o in rows("SELECT * FROM shop_orders WHERE status='paid' AND test=0 ORDER BY paid_at DESC, id DESC"):
            total = float(o["total"] or 0)
            left = 1.0 - min(1.0, float(o["refunded_amount"] or 0) / total) if total else 1.0
            sales = cents_up((float(o["subtotal"] or 0) + float(o["shipping"] or 0)) * left)
            guess = False
            if o["method"] != "stripe":
                fee = 0.0
            elif o["stripe_fee"] is not None:
                fee = int(o["stripe_fee"]) / 100.0
            else:
                fee, guess = cents_up(total * STRIPE_FEE_GUESS[0] + STRIPE_FEE_GUESS[1]), True
            share = round(sales - fee, 2)
            out["orders"].append({"code": o["code"], "name": o["name"], "paid": (o["paid_at"] or "")[:10], "sales": sales, "fee": fee, "guess": guess,
                                  "tax": cents_up(float(o["tax"] or 0) * left), "refunded": float(o["refunded_amount"] or 0), "share": share})
            out["earned"] = round(out["earned"] + share, 2)
            out["estimated"] = out["estimated"] or guess
        out["payouts"] = rows("SELECT * FROM store_payouts ORDER BY paid_on DESC, id DESC")
        out["paid"] = round(sum(float(x["amount"]) for x in out["payouts"]), 2)
        out["owed"] = round(out["earned"] - out["paid"], 2)
        return out

    if hosted:
        @app.get("/admin/money")
        @admin_required
        def admin_money():
            stripe_fees()
            return render_template("store/money.html", m=money_owed(), today=now().date().isoformat())

        @app.post("/admin/money/paid")
        @admin_required
        def admin_money_paid():
            """The farm records paying the friend."""
            if not farm_staff():
                abort(403)
            f = request.form
            try:
                amount = round(float(f.get("amount", "").replace("$", "").replace(",", "")), 2)
                day = dt.date.fromisoformat(f.get("paid_on", "")).isoformat()
            except ValueError:
                amount, day = 0, ""
            if not amount > 0 or not day:
                flash("Please enter an amount and the day it was paid.")
            else:
                u = fa.current_user(request)
                db().execute("INSERT INTO store_payouts(paid_on, amount, how, created_at, created_by) VALUES (?,?,?,?,?)",
                             (day, amount, f.get("how", "").strip()[:80], now().isoformat(), u["name"] if u else ""))
                flash("Recorded {} paid to {}.".format(money(amount), store["owner"]))
            return redirect(url_for("admin_money"))

        @app.post("/admin/money/<int:pid>/remove")
        @admin_required
        def admin_money_remove(pid):
            if not farm_staff():
                abort(403)
            db().execute("DELETE FROM store_payouts WHERE id=?", (pid,))
            flash("Removed that payment from the list.")
            return redirect(url_for("admin_money"))

    @app.errorhandler(403)
    def not_yours(e):
        return render_template("message.html", title="That's for the farm to do", body="Only someone from Gooseberry Bridge Farm can change that.",
                               link=url_for("admin_home"), link_text="Back to admin"), 403

    # What the farm's shop and its friends' shops need from each other.
    app.extensions["farm_shop"] = {"key": store_key, "name": store["name"] if store else "", "tag": app_tag, "settings": settings,
                                   "tax_rows": tax_rows, "tax_months": tax_months, "stripe_event": stripe_event_from_farm, "stores": []}
    if hosted:  # only these are on the farm's Sales tax tab and get their Stripe messages through the farm's webhook
        farm.extensions["farm_shop"]["stores"].append(app)
    if store:
        farm_mail.EXTRA[store_key] = (connect, identity)  # its waiting emails get retried too
    if store and store.get("shelf"):  # the Shelf (materials, recipes, costing): only where it's switched on
        from . import shelf
        shelf.register(app, {"db": db, "rows": rows, "row": row, "now": now, "settings": settings, "save_setting": save_setting,
                             "admin_required": admin_required, "save_photo": save_photo, "staff_name": staff_name, "connect": connect,
                             "add_column": fp.add_column, "is_admin": is_admin, "ship_profiles": ship_profiles})
    app.jinja_env.globals["PRACTICE"] = lambda: False
    if store and store.get("practice"):  # practice time: sample things and "Start over", until someone from the farm ends it (shop/practice.py)
        from . import practice
        practice.register(app, {"db": db, "rows": rows, "row": row, "now": now, "settings": settings, "save_setting": save_setting,
                                "admin_required": admin_required, "save_photo": save_photo, "farm_staff": farm_staff, "has_shelf": bool(store.get("shelf")),
                                "fa": fa, "qr_svg": qr_svg, "key": store_key})

    # ------------------------------------------------------------ visitor counts (Nov 27, 2026)
    # Our own quiet counter: no outside script, no cookies. A "visitor" is one device on one farm day, kept only as a
    # scramble that changes each day, so nobody can be followed from one day to the next. Staff and robots aren't counted.
    COUNTED = {"home", "page", "product", "cart_view", "checkout", "pay", "order", "pass_page"}
    ROBOTS = re.compile(r"bot|crawl|spider|slurp|preview|facebookexternalhit|embedly|whatsapp|curl|wget|python|httpx|"
                        r"go-http|java/|headless|lighthouse|monitor|uptime|render", re.I)
    VISIT_DAYS_KEPT = 400

    def visitor_id(day):
        ip = request.remote_addr or ""
        ua = request.headers.get("User-Agent", "")
        return hashlib.sha256("{}|{}|{}|{}".format(app.secret_key, day, ip, ua).encode()).hexdigest()[:16]

    app.extensions["visitor_id"] = visitor_id  # for the checks

    def count_visit(resp):
        ua = request.headers.get("User-Agent", "")
        if not ua or ROBOTS.search(ua) or is_admin():
            return
        if "prefetch" in (request.headers.get("Sec-Purpose", "") + request.headers.get("Purpose", "")).lower():
            return
        kinds = []
        pid = None
        if request.method == "POST" and request.endpoint == "cart_add" and resp.status_code in (200, 302, 303):
            kinds, pid = ["cart"], request.form.get("product_id", type=int)
        elif request.method == "GET" and request.endpoint in COUNTED and resp.status_code == 200 and resp.mimetype == "text/html":
            kinds = ["view"] + (["checkout"] if request.endpoint == "checkout" else [])
            pid = (request.view_args or {}).get("pid") if request.endpoint == "product" else None
        if not kinds:
            return
        t = now()
        day = t.date().isoformat()
        who = visitor_id(day)
        for k in kinds:
            db().execute("INSERT INTO shop_visits(day, at, visitor, kind, product_id) VALUES (?, ?, ?, ?, ?)",
                         (day, t.isoformat(), who, k, pid))
        if t.minute == 0 and t.second < 30:  # now and then, let very old counts go
            db().execute("DELETE FROM shop_visits WHERE day < ?", ((t.date() - dt.timedelta(days=VISIT_DAYS_KEPT)).isoformat(),))

    @app.after_request
    def counting(resp):
        try:
            count_visit(resp)
        except Exception:  # noqa: BLE001  counting must never get in the way of a page
            app.logger.exception("Couldn't count a visit")
        return resp

    def visit_stats():
        t = now()
        today = t.date()
        spans = {"today": (today, today), "yesterday": (today - dt.timedelta(days=1),) * 2,
                 "week": (today - dt.timedelta(days=6), today)}
        out = {}
        for name, (a, b) in spans.items():
            a, b = a.isoformat(), b.isoformat()

            def n(sql, *args):
                return row(sql, *args)["n"] or 0
            out[name] = {
                "visitors": n("SELECT COUNT(DISTINCT day || visitor) AS n FROM shop_visits WHERE day BETWEEN ? AND ?", a, b),
                "views": n("SELECT COUNT(*) AS n FROM shop_visits WHERE kind='view' AND day BETWEEN ? AND ?", a, b),
                "cart": n("SELECT COUNT(DISTINCT day || visitor) AS n FROM shop_visits WHERE kind='cart' AND day BETWEEN ? AND ?", a, b),
                "checkout": n("SELECT COUNT(DISTINCT day || visitor) AS n FROM shop_visits WHERE kind='checkout' AND day BETWEEN ? AND ?", a, b),
                "ordered": n("SELECT COUNT(*) AS n FROM shop_orders WHERE status='paid' AND test=0 AND SUBSTR(paid_at, 1, 10) BETWEEN ? AND ?", a, b),
            }
        out["now"] = row("SELECT COUNT(DISTINCT visitor) AS n FROM shop_visits WHERE day=? AND at >= ?", today.isoformat(),
                         (t - dt.timedelta(minutes=5)).isoformat())["n"] or 0
        out["top"] = rows("""SELECT p.name, COUNT(*) AS n FROM shop_visits v JOIN shop_products p ON p.id = v.product_id
                             WHERE v.kind='view' AND v.day=? GROUP BY p.id, p.name ORDER BY n DESC, p.name LIMIT 5""", today.isoformat())
        first = (row("SELECT MIN(day) AS d FROM shop_visits") or {}).get("d")
        out["since"] = "{:%b} {}, {}".format(dt.date.fromisoformat(first), int(first[8:]), first[:4]) if first else ""
        return out

    @app.before_request
    def send_waiting_emails():
        farm_mail.kick()  # at most every 5 minutes, in the background

    app.jinja_env.globals.update(email_state=farm_mail.describe, email_service=farm_mail.service_status,
                                 emails_sent_today=lambda: farm_mail.sent_today(db()),
                                 emails_needing_attention=lambda: len(shop_emails(["waiting", "sending", "failed"])))

    @app.errorhandler(404)
    def not_found(e):
        return render_template("message.html", title="We couldn't find that", body="That page isn't here. It may have been taken down.",
                               link=url_for("home"), link_text="Go to the shop"), 404

    return app
