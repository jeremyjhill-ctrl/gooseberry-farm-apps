"""Friends' shops check (Charlotte's Threads): its own address, login and data; selling through the farm's Stripe;
who can see and do what; the friend's money; and the farm's sales-tax report.

    python tests/store_test.py                    # SQLite, like the Mac (no Stripe library needed)
    DATABASE_URL=... python tests/store_test.py   # Postgres, like the live server
"""
import hashlib
import hmac
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
work = tempfile.mkdtemp(prefix="store-test-")
SECRET = "whsec_store_test"
os.environ.update(PLAYDATE_DB=os.path.join(work, "playdates.db"), FARM_DATA_DIR=work, FARM_TEST_MODE="1", MAIL_PROVIDER="memory",
                  PLAYDATE_MAIL_FROM="Gooseberry Bridge Farm <hello@gooseberrybridge.com>", ADMIN_PASSWORD="playdate",
                  FARM_STRIPE_SECRET_KEY="sk_live_stand_in", FARM_STRIPE_WEBHOOK_SECRET=SECRET, BAKERY_PASSWORD="bakery")
for k in ("R2_BUCKET", "BAKERY_HOSTS", "FARM_URL"):
    os.environ.pop(k, None)
if os.environ.get("DATABASE_URL"):
    os.environ["FARM_DB_NAME"] = "st_" + os.path.basename(work).replace("-", "_").lower()[-14:]
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "playdates"))


# ---------------------------------------------------------------- a stand-in for Stripe (like tests/stripe_test.py)
class Obj:
    def __init__(self, d):
        self._d = d

    def __getitem__(self, k):
        v = self._d[k]
        return Obj(v) if isinstance(v, dict) else v

    def get(self, *a):
        raise AttributeError("a Stripe object is not a dict")

    def to_dict(self):
        return json.loads(json.dumps(self._d))


SESSIONS, CREATED, FEES = {}, [], {}


def s_create(**kw):
    CREATED.append(kw)
    sid = "cs_live_{}".format(len(CREATED))
    SESSIONS[sid] = {"id": sid, "status": "open", "payment_status": "unpaid", "url": "https://checkout.stripe.test/" + sid,
                     "amount_total": sum(x["quantity"] * x["price_data"]["unit_amount"] for x in kw["line_items"]),
                     "payment_intent": None, "metadata": kw["metadata"], "client_reference_id": kw["client_reference_id"]}
    return Obj(SESSIONS[sid])


def pi_retrieve(pid, api_key=None, expand=None):
    if pid not in FEES:
        raise RuntimeError("Stripe hasn't settled it yet")
    return Obj({"id": pid, "latest_charge": {"balance_transaction": {"fee": FEES[pid]}}})


def construct_event(payload, header, secret):
    parts = dict(p.split("=", 1) for p in header.split(","))
    want = hmac.new(secret.encode(), "{}.{}".format(parts["t"], payload.decode()).encode(), hashlib.sha256).hexdigest()
    if want != parts["v1"]:
        raise RuntimeError("bad signature")
    return Obj(json.loads(payload))


fake = types.ModuleType("stripe")
fake.checkout = types.SimpleNamespace(Session=types.SimpleNamespace(create=s_create, retrieve=lambda sid, **k: Obj(SESSIONS[sid]),
                                                                    expire=lambda sid, **k: Obj(SESSIONS[sid])))
fake.PaymentIntent = types.SimpleNamespace(retrieve=pi_retrieve)
fake.Webhook = types.SimpleNamespace(construct_event=construct_event)
sys.modules["stripe"] = fake

import dbcompat  # noqa: E402
import farm_mail  # noqa: E402
import farm_stores  # noqa: E402
import mailer  # noqa: E402
import wsgi  # noqa: E402
from werkzeug.test import Client  # noqa: E402

KEY = "charlottesthreads"
HOST = "charlottesthreads.gooseberrybridge.com"
FARM = "shop.gooseberrybridge.com"
results, failures = [], []


def check(name, ok, detail=""):
    results.append(name)
    if not ok:
        failures.append("{}: {}".format(name, str(detail)[:600]))


class Person:
    """Someone with a browser. Each web address keeps its own cookies, like a real one."""

    def __init__(self, host):
        self.c, self.host = Client(wsgi.application), host

    def get(self, path):
        return self.c.get(path, base_url="https://" + self.host)

    def post(self, path, data=None, **kw):
        return self.c.post(path, data=data or {}, base_url="https://" + self.host, **kw)


def body(r):
    return r.get_data(as_text=True)


def loc(r):
    return r.headers.get("Location", "")


def con_for(store=""):
    path = os.path.join(work, KEY + ".db") if store else os.environ["PLAYDATE_DB"]
    con = dbcompat.connect(path, store=store, isolation_level=None)
    con.row_factory = sqlite3.Row
    return con


def q(sql, *args, store=KEY):
    con = con_for(store)
    out = [dict(r) for r in con.execute(sql, args)]
    con.close()
    return out


def run(sql, *args, store=KEY):
    con = con_for(store)
    con.execute(sql, args)
    con.close()


def stripe_says(sid, kind="checkout.session.completed", secret=SECRET):
    """Stripe's message to the farm's one webhook address."""
    payload = json.dumps({"type": kind, "data": {"object": SESSIONS[sid]}})
    t = int(time.time())
    v1 = hmac.new(secret.encode(), "{}.{}".format(t, payload).encode(), hashlib.sha256).hexdigest()
    return Client(wsgi.application).post("/shop/stripe/webhook", data=payload, base_url="https://" + FARM,
                                         headers={"Stripe-Signature": "t={},v1={}".format(t, v1)}, content_type="application/json")


# ---------------------------------------------------------------- people
jer = Person(FARM)
jer.post("/admin/login", {"password": "playdate"})
jer.post("/account/logins", {"action": "add", "name": "Jeremy", "email": "jeremy@example.com", "password": "owner-password-1", "can_bakery": "1"})
check("Logins lists the friend's shop", "Charlotte&#39;s Threads" in body(jer.get("/account/logins")))
page = body(jer.get("/account/logins"))
add_form = page[page.find("Add a person"):page.find("<h2>People")]
check("a new person starts with no boxes ticked", "checked" not in add_form, add_form[:400])
jer.post("/account/logins", {"action": "add", "name": "Emily", "email": "emily@example.com", "password": "temporary-pw-1", "can_" + KEY: "1"})
jer.post("/account/logins", {"action": "add", "name": "Staci", "email": "staci@example.com", "password": "temporary-pw-2", "can_playdates": "1", "can_shop": "1"})
emily_row = q("SELECT * FROM farm_users WHERE email='emily@example.com'", store="")[0]
check("Emily has only her own box", emily_row["can_" + KEY] == 1 and not any(emily_row["can_" + k] for k in ("playdates", "shop", "bakery", "logins")))

# ---------------------------------------------------------------- the address, and hidden to start
guest = Person(HOST)
r = guest.get("/")
check("her address opens her shop, hidden to start", r.status_code == 200 and "isn&#39;t open just yet" in body(r), body(r)[:300])
check("it's also at /charlottesthreads/ on the farm's address", "isn&#39;t open just yet" in body(Person(FARM).get("/" + KEY + "/")))
check("no slash on the end still works", loc(Person(FARM).get("/" + KEY)).endswith("/" + KEY + "/"))
check("the farm's address still opens the farm", "Charlotte" not in body(Person(FARM).get("/shop/")))
check("the farm's pages aren't on her address", guest.get("/book").status_code == 404 and guest.get("/shop/").status_code == 404 and guest.get("/bakery/").status_code == 404)

# ---------------------------------------------------------------- logging in
em = Person(HOST)
r = em.get("/admin")
check("her admin asks for a login", "/admin/login" in loc(r))
check("...the personal one, never a shared password", "/account/login" in loc(em.get("/admin/login")))
em.post("/admin/login", {"password": "playdate"})
check("the farm's shared password doesn't open it", em.get("/admin").status_code == 302)
check("the login page is in her name, not the farm's", "Charlotte&#39;s Threads" in body(em.get("/account/login")) and "Gooseberry" not in body(em.get("/account/login")))
r = em.post("/account/login", {"email": "emily@example.com", "password": "temporary-pw-1", "next": "/admin"})
check("first login: choose her own password", "/account/password" in loc(r), loc(r))
r = em.post("/account/password", {"password": "emilys-own-words", "password2": "emilys-own-words", "first": "1", "next": "/admin"})
check("then on to her admin", loc(r).endswith("/admin") and em.get("/admin").status_code == 200, loc(r))
home = body(em.get("/admin"))
check("her admin has no farm things in it", not any(w in home for w in ("Passes", "Scan", "Credits", "Sales tax", "Playdate", "Farm shop")), [w for w in ("Passes", "Scan", "Credits", "Sales tax", "Playdate", "Farm shop") if w in home])
for path in ("/admin/credits", "/admin/passes", "/admin/passes/new", "/admin/scan", "/admin/reports/sales-tax", "/admin/reports/sales-tax.csv",
             "/admin/gift-card-sample", "/pass/ABCDEFGH", "/pass/ABCDEFGH/card"):
    check("not in a friend's shop: " + path, em.get(path).status_code == 404)
check("Stripe's messages don't come in on her address", em.post("/stripe/webhook").status_code in (400, 404))
for path in ("/admin", "/admin/products", "/admin/products/new", "/admin/pages?edit=new", "/admin/orders", "/admin/orders?status=due", "/admin/money",
             "/admin/emails", "/admin/settings", "/admin/receipt-sample", "/admin/orders.csv", "/account/password"):
    check("her admin page opens: " + path, em.get(path).status_code == 200, em.get(path).status_code)

# Her login on the farm's address opens nothing of the farm's.
ef = Person(FARM)
r = ef.post("/account/login", {"email": "emily@example.com", "password": "emilys-own-words"})
check("logging in at the farm's address takes her to her own shop", loc(r).endswith("/" + KEY + "/admin"), loc(r))
check("...which works there too", ef.get("/" + KEY + "/admin").status_code == 200)
for path in ("/admin", "/shop/admin", "/shop/admin/orders", "/shop/admin/settings", "/shop/admin/orders.csv", "/shop/admin/reports/sales-tax", "/admin/bookings", "/admin/reports"):
    r = ef.get(path)
    check("she can't open the farm's " + path, r.status_code in (302, 303) and "login" in loc(r), (r.status_code, loc(r)))
check("she can't open Logins", "Not your page" in body(ef.get("/account/logins")))
ef.post("/account/logins", {"action": "save", "id": str(emily_row["id"]), "can_shop": "1", "can_logins": "1"})
check("she can't give herself the farm", not q("SELECT can_shop, can_logins FROM farm_users WHERE id=?", emily_row["id"], store="")[0]["can_shop"])
check("she can't read the bakery's orders", ef.get("/bakery/api/admin/orders").status_code in (401, 403, 404))

# Someone from the farm without her box.
st = Person(FARM)
st.post("/account/login", {"email": "staci@example.com", "password": "temporary-pw-2"})
st.post("/account/password", {"password": "stacis-own-words", "password2": "stacis-own-words", "first": "1"})
check("Staci can open the farm shop", st.get("/shop/admin").status_code == 200)
check("Staci can't open the friend's shop without its box", "login" in loc(st.get("/" + KEY + "/admin")))
me = q("SELECT id FROM farm_users WHERE email='jeremy@example.com'", store="")[0]["id"]
check("the owner needs the box too", "login" in loc(jer.get("/" + KEY + "/admin")))
jer.post("/account/logins", {"action": "save", "id": str(me), "can_playdates": "1", "can_shop": "1", "can_bakery": "1", "can_" + KEY: "1", "can_logins": "1"})
check("ticking it lets him in", jer.get("/" + KEY + "/admin").status_code == 200)
bar = body(jer.get("/shop/admin"))
check("the farm's bar links to it", "/{}/admin".format(KEY) in bar)
jh = Person(HOST)
jh.post("/account/login", {"email": "jeremy@example.com", "password": "owner-password-1"})
bar = body(jh.get("/admin"))
check("on her address, his bar's farm links go back to the farm", "https://shop.gooseberrybridge.com/shop/admin" in bar and "https://shop.gooseberrybridge.com/account/logins" in bar, bar[:1500])
check("Emily's bar shows only her shop", "/shop/admin" not in body(em.get("/admin")) and "account/logins" not in body(em.get("/admin")))

# ---------------------------------------------------------------- products and settings
em.post("/admin/products/new?kind=pass", {"name": "Green beanie", "price": "30", "can_ship": "1", "can_pickup": "1", "stock_limit": "5", "fmo": "1"},
        content_type="multipart/form-data")
hat = q("SELECT * FROM shop_products WHERE name='Green beanie'")[0]
check("only ordinary products, always taxed, no market pickup", hat["kind"] == "item" and hat["taxable"] == 1 and not hat["fmo"] and hat["fulfillment"] == "both", hat)
check("it's in her database only", not q("SELECT id FROM shop_products WHERE name='Green beanie'", store=""))
new = body(em.get("/admin/products/new"))
check("a new product starts as ship or local pickup", re.search(r'name="can_ship" value="1" checked', new) and re.search(r'name="can_pickup" value="1" checked', new))
check("the form has no tax box, market or package size", not any(x in new for x in ('name="taxable"', 'name="fmo"', 'name="box_l"', "book covers")))
r = em.post("/admin/settings/shipping", {"shipping_flat": "7", "ship_extra_item": "1", "free_ship_over": "", "prof_name_new": "Blanket", "prof_price_new": "14"})
s = {x["key"]: json.loads(x["value"]) for x in q("SELECT * FROM shop_settings")}
check("she sets shipping", s["shipping_flat"] == 7.0 and q("SELECT price FROM shop_ship_profiles WHERE name='Blanket'")[0]["price"] == 14)
farm_s = {x["key"] for x in q("SELECT * FROM shop_settings", store="")}
check("...without touching the farm's", "shipping_flat" not in farm_s)
form = {"shop_name": "Charlotte's Threads", "intro": "Handmade", "terms": "All sales are final.", "pickup_note": "Emily will be in touch.",
        "shop_hidden_message": "Soon", "contact_email": "emily@example.com", "tax_rate": "0"}
em.post("/admin/settings", form)
s = {x["key"]: json.loads(x["value"]) for x in q("SELECT * FROM shop_settings")}
check("she can't change the sales tax rate", "tax_rate" not in s and s["contact_email"] == "emily@example.com")
em.post("/admin/settings", dict(form, contact_email="not an email"))
check("a bad email isn't saved", json.loads(q("SELECT value FROM shop_settings WHERE key='contact_email'")[0]["value"]) == "emily@example.com")
em.post("/admin/settings/email", {"receipt_thanks": "Thanks!", "email_signoff": "Emily", "order_alerts": "1", "email_daily_limit": "100"})
s = {x["key"]: json.loads(x["value"]) for x in q("SELECT * FROM shop_settings")}
check("her emails stay on, within her share of the daily limit", s["shop_emails"] is True and s["email_daily_limit"] == 20, s)
em.post("/admin/visibility", {"which": "booking", "hidden": "1", "message": "x"})
check("she can't hide the farm's booking page", not [x for x in q("SELECT value FROM settings WHERE key='booking_hidden'", store="") if json.loads(x["value"])])
em.post("/admin/products/{}/toggle".format(hat["id"])) if hat["hidden"] else None
em.post("/admin/visibility", {"which": "shop", "hidden": "0"})
check("she opens her shop", "Green beanie" in body(guest.get("/")))
check("the farm's shop is still hidden", "shop is closed" in body(Person(FARM).get("/shop/")))

# ---------------------------------------------------------------- About me
PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
sett = body(em.get("/admin/settings"))
check("Settings has an About me section, off to start", 'id="about"' in sett and not re.search(r'name="about_on" value="1" checked', sett))
check("no About me on her shop until she turns it on", 'class="card about"' not in body(guest.get("/")))
about = {"about_heading_on": "1", "about_heading": "Meet the maker", "about_photo_on": "1", "photo_data": PNG,
         "about_name_on": "1", "about_name": "Emily Guske", "about_text_on": "1",
         "about_text": "I crochet every evening.\r\n\r\nEach hat is made to keep someone warm.", "about_ig_on": "1", "about_where": "below"}
r = em.post("/admin/settings/about", about)
check("saving without Show it on my shop keeps it off", 'class="card about"' not in body(guest.get("/")) and "Emily Guske" in body(em.get("/admin/settings")))
em.post("/admin/settings/about", dict(about, about_on="1", photo_data=""))
home = body(guest.get("/"))
pic = json.loads(q("SELECT value FROM shop_settings WHERE key='about_photo'")[0]["value"])
check("then it shows: heading, photo, name, story in paragraphs, Instagram button", 'class="card about"' in home and "Meet the maker" in home
      and "/photos/" + pic in home and "Emily Guske" in home and "<p>I crochet every evening.</p>" in home
      and "<p>Each hat is made to keep someone warm.</p>" in home and "Follow along on Instagram" in home, home[home.find('class="card about"'):][:900])
check("the photo is kept when she saves without choosing a new one", pic and guest.get("/photos/" + pic).status_code == 200)
check("below her items to start", home.find('class="card about"') > home.find("Green beanie"))
em.post("/admin/settings/about", dict(about, about_on="1", photo_data="", about_where="above", about_photo_shape="circle",
                                      about_name_on="", about_ig_on="", about_text="<script>x</script>"))
home = body(guest.get("/"))
check("above her items when she picks that, photo in a circle", -1 < home.find('class="card about"') < home.find("Green beanie") and 'aboutpic circle' in home)
check("unticked parts are left off but kept", "Emily Guske" not in home and "Follow along on Instagram" not in home
      and "Emily Guske" in body(em.get("/admin/settings")))
check("her story can't add code to the page", "<script>x</script>" not in home and "&lt;script&gt;" in home)
em.post("/admin/settings/about", dict(about, about_on="1", photo_data="", remove_photo="1", about_heading_on="", about_name_on="", about_text_on="", about_ig_on=""))
check("with nothing ticked, there's no empty box", 'class="card about"' not in body(guest.get("/")))
check("removing the photo", json.loads(q("SELECT value FROM shop_settings WHERE key='about_photo'")[0]["value"]) == "")
check("the farm's shop has no About me", Person(FARM).post("/shop/admin/settings/about", about).status_code in (302, 404)
      and not [x for x in q("SELECT key FROM shop_settings WHERE key LIKE 'about%'", store="")])
em.post("/admin/settings/about", dict(about, about_on="1", photo_data=""))

# ---------------------------------------------------------------- shipping notice
NOTE = "Orders placed through Thursday will ship starting Friday."
sett = body(em.get("/admin/settings"))
check("Settings has a shipping notice, off to start", 'id="notice"' in sett and 'name="ship_notice_until"' in sett and "shipnotice" not in body(guest.get("/")))
em.post("/admin/settings/notice", {"ship_notice": NOTE, "ship_notice_until": ""})
check("written but not ticked: not shown", NOTE not in body(guest.get("/")))
em.post("/admin/settings/notice", {"ship_notice_on": "1", "ship_notice": NOTE, "ship_notice_until": "2099-12-31"})
shopper = Person(HOST)
shopper.post("/cart/add", {"product_id": str(hat["id"]), "qty": "1"})
pages = {"shop": "/", "item": "/p/{}".format(hat["id"]), "cart": "/cart", "checkout": "/checkout"}
seen = {k: NOTE in body(shopper.get(v)) for k, v in pages.items()}
check("ticked: across the shop, each item, the cart and checkout", all(seen.values()), seen)
check("...not on her admin pages", 'class="shipnotice"' not in body(em.get("/admin")) and "Showing" in body(em.get("/admin/settings")))
check("...and in the sample receipt", NOTE in body(em.get("/admin/receipt-sample")))
em.post("/admin/settings/notice", {"ship_notice_on": "1", "ship_notice": NOTE, "ship_notice_until": "2020-01-01"})
check("after its show-until date it's gone by itself", NOTE not in body(guest.get("/")) and NOTE not in body(em.get("/admin/receipt-sample")))
r = em.post("/admin/settings/notice", {"ship_notice_on": "1", "ship_notice": NOTE, "ship_notice_until": "next week"})
check("a date that isn't a date isn't saved", json.loads(q("SELECT value FROM shop_settings WHERE key='ship_notice_until'")[0]["value"]) == "2020-01-01")
em.post("/admin/settings/notice", {"ship_notice_on": "1", "ship_notice": "<b>x</b>", "ship_notice_until": ""})
check("the notice can't add code to the page", "<b>x</b>" not in body(guest.get("/")) and "&lt;b&gt;x" in body(guest.get("/")))
check("the farm's shop doesn't show her notice", NOTE not in body(Person(FARM).get("/shop/")) and not q("SELECT key FROM shop_settings WHERE key LIKE 'ship_notice%'", store=""))
em.post("/admin/settings/notice", {"ship_notice_on": "1", "ship_notice": NOTE, "ship_notice_until": "2099-12-31"})  # on for the receipts below

# ---------------------------------------------------------------- what customers see
home, prod = body(guest.get("/")), body(guest.get("/p/{}".format(hat["id"])))
check("logo, Instagram, and whose name is on the card statement", "charlottesthreads-logo.png" in home and "instagram.com/charlottesthreads90" in home and "card statement" in home)
check("her email isn't on the public pages", "emily@example.com" not in home + prod and "mailto:" not in home + prod, "")
check("local pickup, lower 48, no farm wording", "Local pickup" in home and "lower 48 states" in prod and "$7" in prod
      and not any(w in home + prod for w in ("Farm pickup", "at the farm", "playdate", "Playdate", "Book a")))
check("the logo and icon load", guest.get("/static/stores/charlottesthreads-logo.png").status_code == 200 and guest.get("/static/stores/charlottesthreads.svg").status_code == 200)


def order(qty=1, how="ship", state="MO", who="Pat Buyer", **extra):
    g = Person(HOST)
    g.post("/cart/add", {"product_id": hat["id"], "qty": qty})
    data = {"name": who, "email": "pat@example.com", "phone": "4175550100", "how": how, "agree": "on"}
    if how == "ship":
        data.update(ship_line1="1 Main", ship_city="Town", ship_state=state, ship_zip="65807")
    data.update(extra)
    r = g.post("/checkout", data)
    return g, r, loc(r).rstrip("/").split("/")[-1]


g, r, _ = order(state="HI")
check("no shipping outside the lower 48", r.status_code == 200 and "lower 48" in body(r) and not q("SELECT id FROM shop_orders"), body(r)[:200])
g, r, _ = order(how="pickup", phone="")
check("local pickup needs a phone number", "Emily can arrange your pickup" in body(r) and r.status_code == 200)
g.post("/cart/add", {"product_id": hat["id"]})
co = body(g.get("/checkout"))
check("checkout: the two choices, and states to pick from", "Arrange local pickup" in co and "Ship it to me" in co and "<option >TX</option>" in co and "<option >HI</option>" not in co and "<option >AK</option>" not in co)

# ---------------------------------------------------------------- paying through the farm's Stripe
M = farm_mail.get_mailer()[0]
g, r, code = order()
o = q("SELECT * FROM shop_orders WHERE code=?", code)[0]
check("Missouri: tax on the hat at the farm's rate, not on shipping", o["tax"] == round(30 * 0.06475, 2) and o["shipping"] == 7 and o["total"] == round(37 + o["tax"], 2), o)
check("it's a real order (not a test)", o["test"] == 0)
r = g.get("/pay/" + code)
kw = CREATED[-1]
sid = "cs_live_{}".format(len(CREATED))
check("off to Stripe's page, with the farm's key", loc(r).startswith("https://checkout.stripe.test/") and kw["api_key"] == "sk_live_stand_in")
check("the payment is tagged as hers", kw["metadata"]["app"] == "store:" + KEY and kw["metadata"]["site"] == "https://" + HOST + "/", kw["metadata"])
check("and comes back to her address", kw["success_url"].startswith("https://{}/order/".format(HOST)) and kw["cancel_url"].startswith("https://" + HOST))
SESSIONS[sid].update(status="complete", payment_status="paid", payment_intent="pi_A")
check("a forged message is refused", stripe_says(sid, secret="whsec_wrong").status_code == 400 and q("SELECT status FROM shop_orders WHERE code=?", code)[0]["status"] == "pending")
M.sent.clear()
r = stripe_says(sid)
check("Stripe's message to the farm finishes her order", r.status_code == 200 and q("SELECT status FROM shop_orders WHERE code=?", code)[0]["status"] == "paid", (r.status_code, body(r)[:200]))
check("nothing lands in the farm's orders", not q("SELECT id FROM shop_orders", store=""))
receipt = [m for m in M.sent if m["to"] == "pat@example.com"]
alert = [m for m in M.sent if m["to"] == "emily@example.com"]
check("the buyer gets one receipt, from Charlotte's Threads, replies to Emily", len(receipt) == 1 and receipt[0]["name"] == "Charlotte's Threads" and receipt[0]["reply_to"] == "emily@example.com", receipt[:1])
check("the receipt's links go to her address", "https://{}/order/{}".format(HOST, code) in receipt[0]["text"] and FARM not in receipt[0]["text"] + receipt[0]["html"])
check("the receipt carries the shipping notice", NOTE in receipt[0]["text"] and NOTE in receipt[0]["html"])
check("the receipt looks like hers", "charlottesthreads-email.png" in receipt[0]["html"] and "email-logo.png" not in receipt[0]["html"] and "#2F5D3A" not in receipt[0]["html"] and "family farm" not in receipt[0]["text"])
check("Emily hears about the order; the farm's inbox doesn't", len(alert) == 1 and "https://{}/admin/orders/".format(HOST) in alert[0]["text"] and not [m for m in M.sent if "gooseberrybridge.com" in m["to"]])
n = len(M.sent)
stripe_says(sid)
g.get("/order/{}?session_id={}".format(code, sid))
check("told twice, finished once", len(M.sent) == n)
check("the thank-you page shows", "Thank you, Pat" in body(g.get("/order/" + code)))
SESSIONS["cs_other"] = dict(SESSIONS[sid], metadata={"order": code, "app": "store:someoneelse"})
check("a message for a shop that isn't here is ignored", "not a shop on this server" in body(stripe_says("cs_other")))
SESSIONS["cs_farm"] = dict(SESSIONS[sid], metadata={"order": "ZZZZZZZZ", "app": "farm-shop"}, client_reference_id="ZZZZZZZZ")
check("the farm's own messages still go to the farm", "not a farm shop order" in body(stripe_says("cs_farm")))
check("the sender's name is swapped in, keeping the farm's address", mailer.named_sender("Gooseberry Bridge Farm <hello@gooseberrybridge.com>", "Charlotte's Threads") == "Charlotte's Threads <hello@gooseberrybridge.com>"
      and mailer.named_sender("hello@x.com", 'A, "B" <c>') == "A B c <hello@x.com>" and mailer.named_sender("hello@x.com", None) == "hello@x.com")

g, r, code2 = order(qty=2, state="TX", who="Tex Buyer")
o2 = q("SELECT * FROM shop_orders WHERE code=?", code2)[0]
check("out of state: no tax; the extra hat adds its $1", o2["tax"] == 0 and o2["shipping"] == 8 and o2["total"] == 68, o2)
g.get("/pay/" + code2)
sid2 = "cs_live_{}".format(len(CREATED))
SESSIONS[sid2].update(status="complete", payment_status="paid", payment_intent="pi_B")
g.get("/order/{}?session_id={}".format(code2, sid2))
check("coming back from Stripe finishes it too, without the message", q("SELECT status FROM shop_orders WHERE code=?", code2)[0]["status"] == "paid")

g, r, code3 = order(how="pickup", who="Local Buyer")
o3 = q("SELECT * FROM shop_orders WHERE code=?", code3)[0]
check("local pickup: no shipping, tax on it", o3["shipping"] == 0 and o3["tax"] == round(30 * 0.06475, 2))
g.get("/pay/" + code3)
sid3 = "cs_live_{}".format(len(CREATED))
SESSIONS[sid3].update(status="complete", payment_status="paid", payment_intent="pi_C")
M.sent.clear()
stripe_says(sid3)
check("the pickup receipt says Emily will be in touch", "Emily will be in touch." in M.sent[0]["text"], M.sent[:1])
check("her stock counts down (5 made, 4 sold)", "Only 1 left" in body(guest.get("/p/{}".format(hat["id"]))))
con = con_for(KEY)
left = con.execute("SELECT COUNT(*) FROM shop_orders WHERE status='paid'").fetchone()[0]
con.close()
check("three paid orders", left == 3, left)

# the farm's rate is the one that counts, live
run("INSERT OR REPLACE INTO shop_settings(key, value) VALUES ('tax_rate', '8.0')", store="")
check("if the farm's rate changes, hers follows", "8.0%" in body(em.get("/admin/settings")))
run("DELETE FROM shop_settings WHERE key='tax_rate'", store="")

# ---------------------------------------------------------------- shipping it herself
op = body(em.get("/admin/orders/" + code))
check("her order page: tracking box, no Shippo, no Stripe dashboard, no refund button", 'name="tracking"' in op and "Print a shipping label" not in op and "dashboard.stripe.com" not in op and 'name="amount"' not in op)
M.sent.clear()
em.post("/admin/orders/{}/fulfilled".format(code), {"tell": "1", "tracking": "9400 1000"})
check("marking it shipped emails the tracking number", len(M.sent) == 1 and "9400 1000" in M.sent[0]["text"] and "farm" not in M.sent[0]["text"].lower() and M.sent[0]["reply_to"] == "emily@example.com", M.sent)
check("and the buyer's order page shows it", "9400 1000" in body(guest.get("/order/" + code)))
M.sent.clear()
em.post("/admin/orders/{}/fulfilled".format(code3), {"tell": "1"})
check("a pickup's 'ready' email has no farm wording", len(M.sent) == 1 and "ready to pick up" in M.sent[0]["text"] and "at the farm" not in M.sent[0]["text"])

# ---------------------------------------------------------------- the money
FEES.update(pi_A=145, pi_B=230)  # Stripe hasn't settled pi_C yet
m = body(em.get("/admin/money"))
feeC = round((30 + o3["tax"]) * 0.029 + 0.30, 2)
owed = round((37 - 1.45) + (68 - 2.30) + (30 - feeC), 2)
check("Stripe's real fees are fetched and kept", {x["stripe_fee"] for x in q("SELECT stripe_fee FROM shop_orders WHERE status='paid'")} == {145, 230, None})
check("owed: items + shipping, minus fees, tax left out", "${:,.2f}".format(owed) in m and "Estimated" in m, (owed, re.findall(r"\$[\d.,]+", m)[:8]))
check("Emily sees the tally but can't record payments", "Record a payment" not in m and em.post("/admin/money/paid", {"amount": "50", "paid_on": "2026-12-08"}).status_code == 403 and not q("SELECT id FROM store_payouts"))
check("Emily can't mark refunds", em.post("/admin/orders/{}/refunded".format(code), {"amount": "5"}).status_code == 403 and q("SELECT refunded_amount FROM shop_orders WHERE code=?", code)[0]["refunded_amount"] is None)
check("Jeremy can do both", "Record a payment" in body(jh.get("/admin/money")) and 'name="amount"' in body(jh.get("/admin/orders/" + code)) and "dashboard.stripe.com" in body(jh.get("/admin/orders/" + code)))
jh.post("/admin/money/paid", {"amount": "$50.00", "paid_on": "2026-12-08", "how": "Venmo"})
jh.post("/admin/money/paid", {"amount": "-5", "paid_on": "2026-12-08"})
jh.post("/admin/money/paid", {"amount": "abc", "paid_on": "2026-12-08"})
check("a payment is recorded (nonsense isn't)", [x["amount"] for x in q("SELECT amount FROM store_payouts")] == [50.0])
check("and comes off what's owed", "${:,.2f}".format(round(owed - 50, 2)) in body(em.get("/admin/money")))
pid = q("SELECT id FROM store_payouts")[0]["id"]
check("Emily can't remove it", em.post("/admin/money/{}/remove".format(pid)).status_code == 403)
jh.post("/admin/money/{}/remove".format(pid))
check("Jeremy can", not q("SELECT id FROM store_payouts"))
jh.post("/admin/orders/{}/refunded".format(code2), {"amount": "68"})
FEES["pi_C"] = 123
m = body(em.get("/admin/money"))
owed2 = round((37 - 1.45) + (0 - 2.30) + (30 - 1.23), 2)
check("a refunded order costs only Stripe's fee; the estimate becomes exact", "${:,.2f}".format(owed2) in m and "Estimated" not in m, (owed2, re.findall(r"\$[\d.,]+", m)[:8]))
check("Emily's refunded order shows it, without a button", "Refunded $68" in body(em.get("/admin/orders/" + code2)) and "Remove the refund mark" not in body(em.get("/admin/orders/" + code2)))

# ---------------------------------------------------------------- the farm's sales-tax report
for c_ in (code, code2, code3):
    run("UPDATE shop_orders SET paid_at='2025-02-10T10:00:00-06:00' WHERE code=?", c_)
rep = body(jer.get("/shop/admin/reports/sales-tax?period=2025-Q1"))
check("her sales are on the farm's return", "<b>$67</b>" in rep and "<b>$60</b>" in rep and "<b>${:,.2f}</b>".format(round(o["tax"] + o3["tax"], 2)) in rep, re.findall(r"\$[\d.,]+", rep)[:12])
check("split out by shop, with links to her orders", "By shop" in rep and "Charlotte&#39;s Threads" in rep and "/{}/admin/orders/{}".format(KEY, code) in rep)
check("the period list includes her months", 'value="2025-02"' in rep)
lines = jer.get("/shop/admin/reports/sales-tax.csv?period=2025-Q1").get_data(as_text=True).strip().splitlines()
check("and in the spreadsheet", len(lines) == 5 and sum("Charlotte's Threads" in x for x in lines) == 3, lines)

# ---------------------------------------------------------------- emails that have to wait
M.refuse_with = ("retry", "busy")
em.post("/admin/orders/{}/fulfilled".format(code3), {"undo": "1"})
em.post("/admin/orders/{}/fulfilled".format(code3), {"tell": "1"})
M.refuse_with = None
check("a held-up email waits", [x["email_status"] for x in q("SELECT email_status FROM outbox ORDER BY id DESC LIMIT 1")] == ["waiting"])
run("UPDATE outbox SET email_next_try='2020-01-01T00:00:00+00:00' WHERE email_status='waiting'")
M.sent.clear()
farm_mail._retry_now()
check("and goes out later, still in her name", len(M.sent) == 1 and M.sent[0]["name"] == "Charlotte's Threads" and M.sent[0]["reply_to"] == "emily@example.com", M.sent)
check("her emails aren't on the farm's Emails page", "pat@example.com" not in body(jer.get("/shop/admin/emails")) and "pat@example.com" in body(em.get("/admin/emails")))

# ---------------------------------------------------------------- turning her off; starting up again
jer.post("/account/logins", {"action": "off", "id": str(emily_row["id"])})
check("turning her login off locks her out right away", em.get("/admin").status_code == 302)
before = q("SELECT COUNT(*) AS n FROM shop_orders")[0]["n"]
import shop as shop_mod  # noqa: E402
shop_mod.create_app(farm_stores.STORES[0], farm=shop_mod.create_app())
check("starting again keeps everything", q("SELECT COUNT(*) AS n FROM shop_orders")[0]["n"] == before and json.loads(q("SELECT value FROM shop_settings WHERE key='shop_hidden'")[0]["value"]) is False)

print(json.dumps({"database": "postgres" if os.environ.get("DATABASE_URL") else "sqlite", "passed": len(results) - len(failures),
                  "total": len(results), "failures": failures}, indent=1))
sys.exit(1 if failures else 0)
