"""Threaded Pastures check (Kelly's quilt shop): a shop that sells for itself, and its Shelf: materials, opening stock,
purchases, cutting fat quarters, recipes, costing and pricing. Also that none of it shows up in the farm's shop or in
Charlotte's Threads.

    python tests/shelf_test.py                    # SQLite, like the Mac
    DATABASE_URL=... python tests/shelf_test.py   # Postgres, like the live server
"""
import hashlib
import hmac
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import types
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
work = tempfile.mkdtemp(prefix="shelf-test-")
os.environ.update(PLAYDATE_DB=os.path.join(work, "playdates.db"), FARM_DATA_DIR=work, FARM_TEST_MODE="1", MAIL_PROVIDER="memory",
                  PLAYDATE_MAIL_FROM="Gooseberry Bridge Farm <hello@gooseberrybridge.com>", ADMIN_PASSWORD="playdate",
                  FARM_STRIPE_SECRET_KEY="sk_live_the_farms", FARM_STRIPE_WEBHOOK_SECRET="whsec_the_farms", BAKERY_PASSWORD="bakery")
for k in ("R2_BUCKET", "BAKERY_HOSTS", "FARM_URL", "THREADEDPASTURES_STRIPE_SECRET_KEY", "THREADEDPASTURES_STRIPE_WEBHOOK_SECRET"):
    os.environ.pop(k, None)
if os.environ.get("DATABASE_URL"):
    os.environ["FARM_DB_NAME"] = "sh_" + os.path.basename(work).replace("-", "_").lower()[-14:]
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "playdates"))


# ---------------------------------------------------------------- a stand-in for Stripe (like tests/store_test.py)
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


SESSIONS, CREATED = {}, []


def s_create(**kw):
    CREATED.append(kw)
    sid = "cs_test_{}".format(len(CREATED))
    SESSIONS[sid] = {"id": sid, "status": "open", "payment_status": "unpaid", "url": "https://checkout.stripe.test/" + sid,
                     "amount_total": sum(x["quantity"] * x["price_data"]["unit_amount"] for x in kw["line_items"]),
                     "payment_intent": None, "metadata": kw["metadata"], "client_reference_id": kw["client_reference_id"]}
    return Obj(SESSIONS[sid])


def construct_event(payload, header, secret):
    parts = dict(p.split("=", 1) for p in header.split(","))
    want = hmac.new(secret.encode(), "{}.{}".format(parts["t"], payload.decode()).encode(), hashlib.sha256).hexdigest()
    if want != parts["v1"]:
        raise RuntimeError("bad signature")
    return Obj(json.loads(payload))


fake = types.ModuleType("stripe")
fake.checkout = types.SimpleNamespace(Session=types.SimpleNamespace(create=s_create, retrieve=lambda sid, **k: Obj(SESSIONS[sid]),
                                                                    expire=lambda sid, **k: Obj(SESSIONS[sid])))
fake.PaymentIntent = types.SimpleNamespace(retrieve=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("not settled")))
fake.Webhook = types.SimpleNamespace(construct_event=construct_event)
sys.modules["stripe"] = fake

import dbcompat  # noqa: E402
import farm_stores  # noqa: E402
import wsgi  # noqa: E402
import shop as shop_mod  # noqa: E402
from shop import shelf  # noqa: E402
from werkzeug.test import Client  # noqa: E402

KEY, HOST = "threadedpastures", "threadedpastures.com"
EMILY, EMILY_HOST = "charlottesthreads", "charlottesthreads.gooseberrybridge.com"
FARM = "shop.gooseberrybridge.com"
U = shelf.UNIT
results, failures = [], []


def check(name, ok, detail=""):
    results.append(name)
    if not ok:
        failures.append("{}: {}".format(name, str(detail)[:700]))


class Person:
    def __init__(self, host, app=None):
        self.c, self.host = Client(app or wsgi.application), host

    def get(self, path):
        return self.c.get(path, base_url="https://" + self.host)

    def post(self, path, data=None, **kw):
        return self.c.post(path, data=data or {}, base_url="https://" + self.host, **kw)


def body(r):
    return r.get_data(as_text=True)


def loc(r):
    return r.headers.get("Location", "")


def text(r):
    """The page as a reader sees it: tags out, spaces squeezed."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body(r))).replace("&#39;", "'").replace("&amp;", "&")


def con_for(store=KEY):
    path = os.path.join(work, store + ".db") if store else os.environ["PLAYDATE_DB"]
    con = dbcompat.connect(path, store=store, isolation_level=None)
    con.row_factory = sqlite3.Row
    return con


def q(sql, *args, **kw):
    con = con_for(kw.get("store", KEY))
    out = [dict(r) for r in con.execute(sql, args)]
    con.close()
    return out


def run(sql, *args, **kw):
    con = con_for(kw.get("store", KEY))
    con.execute(sql, args)
    con.close()


def has_table(name, store):
    try:
        q("SELECT 1 FROM {} LIMIT 1".format(name), store=store)
        return True
    except Exception:  # noqa: BLE001
        return False


def stock(mid, form="yd"):
    r = q("SELECT * FROM shelf_stock WHERE material_id=? AND form=?", mid, form)
    return r[0] if r else {"qty": 0, "value": 0, "cost": "unknown"}


def mid_of(name):
    return q("SELECT id FROM shelf_materials WHERE name=? ORDER BY id DESC", name)[0]["id"]


# ---------------------------------------------------------------- exact numbers
Y = shelf.parse_yards
check("yards: decimals", Y("3.25") == 32500 and Y("0.625") == 6250 and Y(".5") == 5000 and Y("13.75") == 137500)
check("yards: quilters' fractions", Y("3 1/4") == 32500 and Y("3-1/4") == 32500 and Y("5/8") == 6250 and Y("3¼") == 32500 and Y("1/2 yd") == 5000 and Y("2 yards") == 20000)
check("yards: not a length", all(Y(x) is None for x in ("", "abc", "-2", "1/0", "3 1/4 5", "1e3")), [Y(x) for x in ("", "abc", "-2", "1/0", "3 1/4 5", "1e3")])
check("yards read back the way quilters write them", [shelf.yards(n) for n in (32500, 6250, 137500, 20000, 0, 4167, 68750)] == ["3¼", "⅝", "13¾", "2", "0", "0.4167", "6⅞"],
      [shelf.yards(n) for n in (32500, 6250, 137500, 20000, 0, 4167, 68750)])
M = shelf.parse_money
check("money is whole cents", M("$6.50") == 650 and M("6.5") == 650 and M("1,200") == 120000 and M("0") == 0 and M("") is None and M("six") is None and M("-1") is None)
check("money never goes through a float", M("0.1") + M("0.2") == 30 and M("1.005") == 101 and M("2.675") == 268)
check("halves round up", shelf.half_up(Fraction(47687, 10)) == 4769 and shelf.half_up(Fraction(5, 2)) == 3 and shelf.half_up(Fraction(9025, 10)) == 903)
check("dollars print exactly", shelf.usd(4769) == "$47.69" and shelf.usd(5) == "$0.05" and shelf.usd(123456) == "$1,234.56" and shelf.usd(-310) == "−$3.10")
check("a strip is counted across the width, rounded up", shelf.line_need({"cut": "strip", "qty": 6, "width": 250, "source": "yd"}, 0) == ("yd", 4167, False))
check("a fat quarter is a quarter yard, a fat eighth an eighth", shelf.line_need({"cut": "fq", "qty": 12, "source": "yd"}, 0)[1] == 30000
      and shelf.line_need({"cut": "f8", "qty": 3, "source": "yd"}, 0)[1] == 3750)
check("waste adds to fabric cuts", shelf.line_need({"cut": "yd", "qty": 32500, "source": "yd"}, 1000)[1] == 35750)
check("precut fat quarters come from their own count", shelf.line_need({"cut": "fq", "qty": 4, "source": "fq"}, 1000) == ("fq", 4, False))

# ---------------------------------------------------------------- people
jer = Person(FARM)
jer.post("/admin/login", {"password": "playdate"})
jer.post("/account/logins", {"action": "add", "name": "Jeremy", "email": "jeremy@example.com", "password": "owner-password-1", "can_bakery": "1"})
check("Logins lists Threaded Pastures", "Threaded Pastures" in body(jer.get("/account/logins")))
jer.post("/account/logins", {"action": "add", "name": "Kelly", "email": "kelly@example.com", "password": "temporary-pw-1", "can_" + KEY: "1"})
jer.post("/account/logins", {"action": "add", "name": "Amanda", "email": "amanda@example.com", "password": "temporary-pw-2", "can_" + KEY: "1"})
jer.post("/account/logins", {"action": "add", "name": "Emily", "email": "emily@example.com", "password": "temporary-pw-3", "can_" + EMILY: "1"})
kelly_row = q("SELECT * FROM farm_users WHERE email='kelly@example.com'", store="")[0]
check("Kelly has only her own box", kelly_row["can_" + KEY] == 1 and not any(kelly_row["can_" + k] for k in ("playdates", "shop", "bakery", "logins", EMILY)))


def sign_in(host, email, temp, own, app=None):
    p = Person(host, app)
    p.post("/account/login", {"email": email, "password": temp, "next": "/admin"})
    p.post("/account/password", {"password": own, "password2": own, "first": "1", "next": "/admin"})
    return p


# ---------------------------------------------------------------- her address, hidden to start
guest = Person(HOST)
r = guest.get("/")
check("her address shows her name and 'Opening soon'", r.status_code == 200 and "Opening soon" in body(r) and "threadedpastures-star.svg" in body(r), text(r)[:300])
check("...with a way for her to sign in, and nothing for sale yet", "Kelly, sign in to your shop" in text(r) and "Add to cart" not in text(r))
check("it's also at /threadedpastures/ on the farm's address", "Opening soon" in body(Person(FARM).get("/" + KEY + "/")))
check("and at the demo address", "Opening soon" in body(Person("demo.threadedpastures.com").get("/")))
check("her star, hills, icon, stylesheet and fonts load", all(guest.get("/static/" + f).status_code == 200 for f in (
    "stores/threadedpastures-star.svg", "stores/threadedpastures-hills.svg", "stores/threadedpastures.svg", "stores/threadedpastures-email.png",
    "stores/threadedpastures.css", "fonts/young-serif-latin-400-normal.woff2", "fonts/nunito-sans-latin-400-normal.woff2", "fonts/nunito-sans-latin-800-normal.woff2")))
soon = body(r)
check("a shopper's menu is The shop and Cart, with no Back room", "The shop" in text(r) and "Cart" in text(r) and "Back room" not in soon and "/admin/shelf" not in soon)
check("nothing says the farm takes her payments", "Gooseberry" not in text(r), text(r)[:400])
check("the farm's pages aren't on her address", guest.get("/book").status_code == 404 and guest.get("/shop/").status_code == 404)
check("Charlotte's Threads still shows its own plain closed page", "isn't open just yet" in text(Person(EMILY_HOST).get("/")) and "Opening soon" not in body(Person(EMILY_HOST).get("/")))
check("her Shelf asks for a login", "/admin/login" in loc(guest.get("/admin/shelf")) and "/admin/login" in loc(guest.get("/admin/kits")))

kelly = sign_in(HOST, "kelly@example.com", "temporary-pw-1", "kellys-own-words")
amanda = sign_in(HOST, "amanda@example.com", "temporary-pw-2", "amandas-own-words")
emily = sign_in(EMILY_HOST, "emily@example.com", "temporary-pw-3", "emilys-own-words")
jer = Person(FARM)
jer.post("/account/login", {"email": "jeremy@example.com", "password": "owner-password-1"})
home = text(kelly.get("/admin"))
check("Kelly's back room opens: Fabric shelf, Kits, Sales and More", kelly.get("/admin").status_code == 200 and "The back room" in home
      and all(w in home for w in ("Fabric shelf", "Kits", "Sales", "More")), home[:300])
check("...a Sales tax page of her own, and no Money page", "Sales tax" in home and "Money" not in home and "owes" not in home, home[:400])
front = body(kelly.get("/"))
check("signed in, her menu has the Back room", "Back room" in front and "/admin/shelf" in front)
check("her front page has the patchwork hills and her own words", "threadedpastures-hills.svg" in front and "Quilts, kits and fabric by the yard" in front)
check("her pages use her own look and fonts, not the farm's", "stores/threadedpastures.css" in front and 'class="tp front"' in front and "fonts.googleapis" not in front
      and 'class="tp back"' in body(kelly.get("/admin/shelf")))
check("none of the demo's extras came along", not any(w in front + body(kelly.get("/admin/shelf")) + body(kelly.get("/admin/kits")) + soon
                                                        for w in ("Demo shop", "Merry Christmas", "Four things to try", "pretend", "Pretend")))
for who, name, path in ((emily, "Charlotte's Threads", "/"), (emily, "Charlotte's Threads admin", "/admin"), (jer, "the farm shop", "/shop/"), (jer, "the farm shop admin", "/shop/admin")):
    b = body(who.get(path))
    check("her look isn't on " + name, "threadedpastures" not in b and "Back room" not in b and 'class="tp' not in b and "Young Serif" not in b and "fonts.googleapis" in b, b[:200])
check("Amanda gets in too", amanda.get("/admin/shelf").status_code == 200)
for path in ("/admin", "/admin/products", "/admin/orders", "/admin/settings", "/admin/emails", "/admin/reports/sales-tax", "/admin/shelf", "/admin/shelf/add",
             "/admin/shelf/purchases", "/admin/shelf/import", "/admin/shelf/template.csv", "/admin/kits", "/admin/kits/settings", "/admin/shelf/find?q=a"):
    check("her page opens: " + path, kelly.get(path).status_code == 200, kelly.get(path).status_code)
for path in ("/admin/money", "/admin/passes", "/admin/scan", "/admin/credits"):
    check("not in her shop: " + path, kelly.get(path).status_code == 404, kelly.get(path).status_code)
check("she can't record a payout either", kelly.post("/admin/money/paid", {"amount": "5", "paid_on": "2026-12-24"}).status_code == 404)
kf = Person(FARM)
kf.post("/account/login", {"email": "kelly@example.com", "password": "kellys-own-words"})
for path in ("/shop/admin", "/shop/admin/reports/sales-tax", "/admin", "/" + EMILY + "/admin", "/" + EMILY + "/admin/money"):
    r = kf.get(path)
    check("Kelly can't open " + path, r.status_code in (302, 303) and "login" in loc(r), (r.status_code, loc(r)))
check("Emily can't open Kelly's shop", "login" in loc(Person(FARM).get("/" + KEY + "/admin/shelf")) and emily.get("/admin").status_code == 200)
ef = Person(FARM)
ef.post("/account/login", {"email": "emily@example.com", "password": "emilys-own-words"})
check("...not even signed in at the farm's address", ef.get("/" + KEY + "/admin/shelf").status_code in (302, 303) and ef.get("/" + KEY + "/admin/kits").status_code in (302, 303))

# ---------------------------------------------------------------- the Shelf is hers alone
check("Charlotte's Threads has no Shelf", emily.get("/admin/shelf").status_code == 404 and emily.get("/admin/kits").status_code == 404 and "Shelf" not in text(emily.get("/admin")))
check("the farm shop has no Shelf", jer.get("/shop/admin/shelf").status_code == 404 and jer.get("/shop/admin/kits").status_code == 404 and "Shelf" not in text(jer.get("/shop/admin")))
check("the Shelf's tables are only in her database", has_table("shelf_materials", KEY) and not has_table("shelf_materials", "") and not has_table("shelf_materials", EMILY))
check("Emily still has her Money page, Kelly's switch didn't touch it", emily.get("/admin/money").status_code == 200 and "Money" in text(emily.get("/admin")))
check("Emily's shop still says the farm takes payments", "Payments are handled by Gooseberry Bridge Farm" in text(emily.get("/")))

# ---------------------------------------------------------------- practice time: sample things, start over, and ending it for good
jrow = q("SELECT * FROM farm_users WHERE email='jeremy@example.com'", store="")[0]
jer.post("/account/logins", dict({"action": "save", "id": str(jrow["id"])}, **{"can_" + k: "1" for k in ("playdates", "shop", "bakery", "logins", KEY, EMILY)}))
JK = "/" + KEY  # Jeremy uses her shop at the farm's address
# Signed in with a good password, but without her shop's box: a plain page says so (Jeremy's first try got the empty log-in form again).
r = ef.get(JK + "/admin/login?next=" + JK + "/admin")
check("a login without her shop's box is told so, not shown the log-in form again", r.status_code == 403 and "doesn't have the Threaded Pastures box ticked" in text(r)
      and "signed in as Emily" in text(r) and "Your password is fine" in text(r) and "Ask whoever manages logins" in text(r) and 'name="password"' not in body(r), text(r)[:400])
check("...and still can't see anything of hers", "Fabric shelf" not in text(r) and "/admin/shelf" not in body(r) and ef.get(JK + "/admin/shelf").status_code in (302, 303))
run("UPDATE farm_users SET can_threadedpastures=0 WHERE email='jeremy@example.com'", store="")
r = jer.get(JK + "/admin/login")
check("someone who manages logins is pointed to Logins to tick it", r.status_code == 403 and "tick it yourself" in text(r) and "/account/logins" in body(r), text(r)[:400])
run("UPDATE farm_users SET can_threadedpastures=1 WHERE email='jeremy@example.com'", store="")
check("...and with the box ticked the back room opens", jer.get(JK + "/admin").status_code == 200)
check("someone not signed in still gets the log-in form", "/account/login" in loc(Person(FARM).get(JK + "/admin/login")))
check("Kelly herself never sees that page", kelly.get("/admin/login").status_code in (302, 303) and kelly.get("/admin").status_code == 200)

# ---------------------------------------------------------------- the gift link: a QR code that signs Kelly in on Christmas morning
GP = JK + "/admin/practice"


def cookie(r):
    return "farm_login=" in "".join(r.headers.getlist("Set-Cookie"))


def gift_saved():
    rows_ = q("SELECT value FROM shop_settings WHERE key='gift_link'")
    return json.loads(rows_[0]["value"]) if rows_ else None


def make_link(who, days="3", land="front"):
    jer.post(GP + "/gift", {"user_id": str(who), "days": days, "land": land})
    page_ = jer.get(GP + "/gift")
    m = re.search(r'value="(https://[^"]+(/hello/([^"/]+)))"', body(page_))
    return (page_, m.group(1), m.group(3)) if m else (page_, "", "")


ku = q("SELECT id FROM farm_users WHERE email='kelly@example.com'", store="")[0]["id"]
au = q("SELECT id FROM farm_users WHERE email='amanda@example.com'", store="")[0]["id"]
eu = q("SELECT id FROM farm_users WHERE email='emily@example.com'", store="")[0]["id"]
t = text(jer.get(GP))
check("Jeremy can make a gift link, only for a login that opens her shop and nothing else", "A gift link" in t and "Kelly (kelly@example.com)" in t and "Amanda (amanda@example.com)" in t
      and "Jeremy (jeremy@example.com)" not in t and "Emily (" not in t, t[t.find("A gift link"):][:500])
check("Kelly doesn't see it and can't make one or switch one off", "A gift link" not in text(kelly.get("/admin/practice")) and kelly.post("/admin/practice/gift", {"user_id": str(ku), "days": "3"}).status_code == 403
      and kelly.post("/admin/practice/gift/off").status_code == 403 and "/admin/login" in loc(guest.post("/admin/practice/gift", {"user_id": str(ku), "days": "3"})))
for who, days, why in ((jrow["id"], "3", "Jeremy's own login"), (eu, "3", "Emily's login"), (ku, "30", "thirty days"), (999999, "3", "nobody")):
    jer.post(GP + "/gift", {"user_id": str(who), "days": days})
    check("no gift link for " + why, gift_saved() is None and "/hello/" not in body(jer.get(GP + "/gift")))
shown, link, token = make_link(ku)
saved = gift_saved()
check("making one shows the link and its QR code, to print", shown.status_code == 200 and link == "https://" + FARM + JK + "/hello/" + token and "<svg" in body(shown)
      and "Kelly, your shop is ready" in text(shown) and "shown only this once" in text(shown) and "no-store" in shown.headers.get("Cache-Control", ""), text(shown)[:400])
check("only the link's fingerprint is kept, never the link", len(token) >= 30 and token not in json.dumps(saved) and saved["hash"] == hashlib.sha256(token.encode()).hexdigest()
      and saved["user_id"] == ku and "password" not in link.lower() and "kelly" not in link.lower())
check("it's shown once: going back doesn't show it again", jer.get(GP + "/gift").status_code in (302, 303) and token not in body(jer.get(GP)) and "A gift link for Kelly is on until" in text(jer.get(GP))
      and "Not used yet." in text(jer.get(GP)))
stranger = Person(FARM)
r = stranger.get(JK + "/hello/" + token[:-3] + "abc")
check("a wrong code signs nobody in: it only goes to the shop's front door", r.status_code in (302, 303) and not cookie(r) and "Opening soon" in body(stranger.get(JK + "/"))
      and "login" in loc(stranger.get(JK + "/admin")) and gift_saved()["uses"] == 0)
phone = Person(FARM)
r = phone.get(JK + "/hello/" + token)
check("scanning it signs Kelly in and opens her shop's front page, with no password asked", r.status_code in (302, 303) and loc(r).endswith(JK + "/") and cookie(r)
      and "Back room" in body(phone.get(JK + "/")) and phone.get(JK + "/admin/shelf").status_code == 200 and "Signed in as Kelly" in text(phone.get(JK + "/admin")), (r.status_code, loc(r)))
check("...as Kelly and nothing more: the farm's admins and Emily's shop stay shut", all(phone.get(p).status_code in (302, 303) for p in ("/shop/admin", "/admin", "/" + EMILY + "/admin"))
      and "Not your page" in text(phone.get("/account/logins")) and "Add a person" not in text(phone.get("/account/logins")),
      [(p, phone.get(p).status_code) for p in ("/shop/admin", "/admin", "/" + EMILY + "/admin", "/account/logins")])
check("the link leaves no trail: not kept by the browser, not passed on to other sites", "no-store" in r.headers.get("Cache-Control", "") and r.headers.get("Referrer-Policy") == "no-referrer")
check("Jeremy can see it's been used", "Used 1 time, last on" in text(jer.get(GP)), text(jer.get(GP))[:300])
run("UPDATE shop_settings SET value=? WHERE key='gift_link'", json.dumps(dict(gift_saved(), expires="2026-12-01T09:00:00-06:00")))
late = Person(FARM)
r = late.get(JK + "/hello/" + token)
check("once it has run out it signs nobody in", not cookie(r) and "login" in loc(late.get(JK + "/admin")) and "ran out on" in text(jer.get(GP)))
check("...but Kelly's phone, already signed in, carries on", phone.get(JK + "/admin/shelf").status_code == 200)
shown, link, token = make_link(ku, "1", "back")
r = Person(FARM).get(JK + "/hello/" + token)
check("a new link can open straight into the Back room", cookie(r) and loc(r).endswith(JK + "/admin"))
run("UPDATE farm_users SET can_shop=1 WHERE id=?", ku, store="")
r = Person(FARM).get(JK + "/hello/" + token)
run("UPDATE farm_users SET can_shop=0 WHERE id=?", ku, store="")
check("if her login is ever given another box, the link stops working", not cookie(r))
run("UPDATE farm_users SET active=0 WHERE id=?", ku, store="")
r = Person(FARM).get(JK + "/hello/" + token)
run("UPDATE farm_users SET active=1 WHERE id=?", ku, store="")
check("...and if her login is turned off", not cookie(r))
old_token = token
shown, link, token = make_link(au, "7")
check("making a new link switches the old one off", not cookie(Person(FARM).get(JK + "/hello/" + old_token)) and cookie(Person(FARM).get(JK + "/hello/" + token))
      and gift_saved()["name"] == "Amanda")
jer.post(GP + "/gift/off")
check("Jeremy can switch it off", gift_saved() is None and not cookie(Person(FARM).get(JK + "/hello/" + token)) and "switched off" in text(jer.get(GP)))
check("there's no such link in Charlotte's Threads or the farm shop", Person(EMILY_HOST).get("/hello/" + token).status_code == 404 and Person(FARM).get("/shop/hello/" + token).status_code == 404
      and Person(FARM).get("/hello/" + token).status_code == 404)
shown, link, GIFT_LEFT_ON = make_link(ku, "7")
r = kf.get("/" + EMILY + "/admin/login")
check("Charlotte's Threads is unchanged: its log-in still hands over to the log-in form", r.status_code in (302, 303) and "/account/login" in loc(r), (r.status_code, loc(r)))
check("Jeremy can open her back room once his own box is ticked", jer.get(JK + "/admin/shelf").status_code == 200)
check("the back room says it's practice time", "Practice time: nothing here is real yet" in text(kelly.get("/admin/shelf")) and "Practice time" in text(kelly.get("/admin")))
pt = text(kelly.get("/admin/practice"))
check("Kelly's practice page: sample things and start over, but not ending it", "Fill the shop with sample things" in pt and "Start over" in pt and "End practice time" not in pt, pt[:400])
check("Jeremy's has End practice time too", "End practice time" in text(jer.get(JK + "/admin/practice")))
check("no other shop has practice time", emily.get("/admin/practice").status_code == 404 and jer.get("/shop/admin/practice").status_code == 404
      and emily.post("/admin/practice/start-over", {"sure": "1"}).status_code == 404 and jer.post("/shop/admin/practice/start-over", {"sure": "1"}).status_code == 404
      and "Practice time" not in text(emily.get("/admin")) and "Practice time" not in text(jer.get("/shop/admin")))
check("a shopper can't reach any of it", all("login" in loc(guest.post(path, {"sure": "1"})) for path in ("/admin/practice/samples", "/admin/practice/start-over", "/admin/practice/end")))
emily.post("/admin/products/new?kind=item", {"name": "Emily's hat", "price": "30", "can_ship": "1"})
kelly.post("/admin/settings/shipping", {"shipping_flat": "9", "ship_extra_item": "2", "free_ship_over": ""})
kelly.post("/admin/kits/settings", {"shelf_etsy_pct": "9.5", "shelf_etsy_fixed": "0.45", "shelf_site_pct": "2.9", "shelf_site_fixed": "0.30", "shelf_target": "45", "shelf_labor_rate": "15"})
r = kelly.post("/admin/practice/samples")
check("sample things fill the shelf and the shop", len(q("SELECT id FROM shelf_materials")) == 11 and len(q("SELECT id FROM shop_products")) == 5 and loc(r).endswith("/admin/shelf"))
kelly.post("/admin/practice/samples")
check("...only once", len(q("SELECT id FROM shelf_materials")) == 11 and len(q("SELECT id FROM shop_products")) == 5)
front = text(kelly.get("/"))
check("the front page shows them sorted: kits, quilts, crochet", all(w in front for w in ("Quilt kits", "Pasture Patchwork Quilt Kit $99", "Finished quilts", "Nine-Patch Baby Quilt $145",
                                                                                         "Crochet Made by Amanda.", "Crochet Dishcloths, set of 3 $16")), front[:700])
sk = q("SELECT id FROM shop_products WHERE name='Pasture Patchwork Quilt Kit'")[0]["id"]
t = text(kelly.get("/admin/kits/{}".format(sk)))
check("a sample kit has a recipe, a true cost and what she keeps", "True cost of a kit $56.16" in t and "You keep $32.98 $39.67" in t and "There's fabric for 2 more. Buttercream dots runs out first." in t, t[t.find("True cost"):][:700])
check("the samples have their pictures", all(kelly.get("/photos/" + m["thumb"]).status_code == 200 for m in q("SELECT thumb FROM shelf_materials WHERE thumb <> ''"))
      and all(kelly.get("/photos/" + p["photo"]).status_code == 200 for p in q("SELECT photo FROM shop_products")) and len(q("SELECT id FROM shelf_materials WHERE thumb <> ''")) == 8)
check("shoppers still can't see any of it", "Opening soon" in body(guest.get("/")) and "Pasture Patchwork" not in body(guest.get("/")))
check("the samples have a bundle, sorted under Fabric bundles and nowhere else", "Fabric bundles Fabrics that go together. Pasture Days Fat Quarter Bundle $24" in front
      and front.count("Pasture Days Fat Quarter Bundle") == 1, front[:900])
sb = q("SELECT id FROM shop_products WHERE name='Pasture Days Fat Quarter Bundle'")[0]["id"]
t = text(kelly.get("/admin/kits/{}".format(sb)))
check("a bundle is costed like a kit, in its own words", "What one bundle costs you" in t and "True cost of a bundle $16.88" in t and "Make bundles" in t and "The bundle" in t, t[:900])
lt = text(kelly.get("/admin/kits"))
check("the Kits page keeps kits and bundles apart", lt.index("Quilt kits") < lt.index("Pasture Patchwork Quilt Kit") < lt.index("Bundles") < lt.index("Pasture Days Fat Quarter Bundle")
      < lt.index("Everything else") < lt.index("Nine-Patch Baby Quilt"), lt[:900])
roll = q("SELECT * FROM shelf_materials WHERE name='Cotton batting, 90 inch roll'")[0]
panel = q("SELECT * FROM shelf_materials WHERE name='Red barn panel'")[0]
check("sample batting is on a roll, by the yard, and the panel is counted", roll["unit"] == "yd" and stock(roll["id"])["qty"] == 300000 and panel["unit"] == "pc" and stock(panel["id"], "pc")["qty"] == 8)
check("signed in, she sees the fabric she's switched on, with its prices", all(w in front for w in ("By the yard and by the fat quarter.", "Meadow gingham $12.50 a yard · $3.75 a fat quarter",
      "Red barn panel $14.00 each", "Wheat solid $8.99 a yard", "Only you and your helpers see what's off the shelf for now")), front[front.find("By the yard"):][:700])
check("...a price that isn't switched on stays off the shop", "Prairie floral $13.00 a yard" in front and "$4.00 a fat quarter" not in front and "Pattern sheet" not in front and "Sage leaves" not in front)
kelly.post("/cart/add", {"product_id": str(sk), "qty": "1"})
r = kelly.post("/checkout", {"name": "Kelly Practice", "email": "kelly@example.com", "phone": "4175550100", "how": "ship", "agree": "on",
                             "ship_line1": "1 Main", "ship_city": "Rogersville", "ship_state": "MO", "ship_zip": "65742"})
pcode = loc(r).rstrip("/").split("/")[-1]
kelly.post("/pay/" + pcode, {"card": "4242 4242 4242 4242"})
check("a pretend order with the practice card goes through, marked as a test", q("SELECT status, test FROM shop_orders WHERE code=?", pcode) == [{"status": "paid", "test": 1}])
kelly.post("/admin/visibility", {"which": "shop", "hidden": "0"})
check("the shop can't be opened to customers during practice time", "Opening soon" in body(guest.get("/")) and "can't open to customers during practice time" in text(kelly.get("/admin")))
kelly.post("/admin/practice/start-over")
check("Start over does nothing until the box is ticked", len(q("SELECT id FROM shelf_materials")) == 11 and "Tick the box first" in text(kelly.get("/admin/practice")))
run("INSERT INTO shop_orders(code, status, test, total) VALUES ('REALONE1', 'paid', 0, 10)")
kelly.post("/admin/practice/start-over", {"sure": "1"})
check("nothing is ever cleared while there's a real paid order", len(q("SELECT id FROM shelf_materials")) == 11 and "real paid order" in text(kelly.get("/admin/practice")))
jer.post(JK + "/admin/practice/end", {"sure": "1", "keep": "0"})
check("...and practice time can't be ended with a clearing either", len(q("SELECT id FROM shelf_materials")) == 11 and not q("SELECT 1 AS x FROM shop_settings WHERE key='practice_over'"))
run("DELETE FROM shop_orders WHERE code='REALONE1'")
users_before = len(q("SELECT id FROM farm_users", store=""))
kelly.post("/admin/practice/start-over", {"sure": "1"})
left = {tbl: len(q("SELECT * FROM " + tbl)) for tbl in ("shelf_materials", "shelf_stock", "shelf_pieces", "shelf_moves", "shelf_purchases", "shelf_recipes", "shelf_recipe_lines",
                                                         "shop_products", "shop_orders", "shop_order_lines", "outbox", "shop_visits")}
check("Start over clears every fabric, kit, product and pretend order", not any(left.values()), left)
sset = {x["key"]: json.loads(x["value"]) for x in q("SELECT * FROM shop_settings")}
check("...and keeps her shipping prices, fees and sign-ins", sset["shipping_flat"] == 9.0 and sset["shelf_target"] == "45" and kelly.get("/admin/shelf").status_code == 200
      and amanda.get("/admin/shelf").status_code == 200 and len(q("SELECT id FROM farm_users", store="")) == users_before)
check("...and touches nobody else's shop", [p["name"] for p in q("SELECT name FROM shop_products", store=EMILY)] == ["Emily's hat"] and emily.get("/admin").status_code == 200)
check("the samples can be put back in after starting over", kelly.post("/admin/practice/samples").status_code == 302 and len(q("SELECT id FROM shelf_materials")) == 11)
check("Kelly can't end practice time", kelly.post("/admin/practice/end", {"sure": "1"}).status_code == 403 and not q("SELECT 1 AS x FROM shop_settings WHERE key='practice_over'"))
jer.post(JK + "/admin/practice/end", {"keep": "0"})
check("Jeremy has to tick the box to end it", not q("SELECT 1 AS x FROM shop_settings WHERE key='practice_over'") and len(q("SELECT id FROM shelf_materials")) == 11)
jer.post(JK + "/admin/practice/end", {"sure": "1", "keep": "0"})
check("ending practice time with a clean start clears the shop", not q("SELECT id FROM shelf_materials") and not q("SELECT id FROM shop_products"))
check("...and practice time is gone for good: no page, no buttons, no note", kelly.get("/admin/practice").status_code == 404 and jer.get(JK + "/admin/practice").status_code == 404
      and kelly.post("/admin/practice/samples").status_code == 404 and kelly.post("/admin/practice/start-over", {"sure": "1"}).status_code == 404
      and jer.post(JK + "/admin/practice/end", {"sure": "1"}).status_code == 404 and "Practice time" not in text(kelly.get("/admin/shelf")) and "Practice time" not in text(kelly.get("/admin")))
run("DELETE FROM shop_settings WHERE key='practice_over'")  # (the rest of this check is done with practice time still on, as it will be at first)
kelly.post("/admin/kits/settings", {"shelf_etsy_pct": "9.5", "shelf_etsy_fixed": "0.45", "shelf_site_pct": "2.9", "shelf_site_fixed": "0.30", "shelf_target": "50", "shelf_labor_rate": "15"})
kelly.get("/admin")

# ---------------------------------------------------------------- opening stock: the phone screen
page = body(kelly.get("/admin/shelf/add"))
check("adding starts with What are you adding?: six big buttons and nothing to fill in yet", "What are you adding?" in page and 'name="qty"' not in page and "<select" not in page
      and all('/admin/shelf/add?kind={}"'.format(k) in page for k in ("fabric", "panel", "batting", "pattern", "notion", "packaging")) and "/admin/sell/new" in page, text(kelly.get("/admin/shelf/add"))[:400])
page = body(kelly.get("/admin/shelf/add?kind=fabric"))
check("the phone screen asks for a photo, name, yards and cost", all(w in page for w in ("Add fabric", "Add a photo", 'name="name"', 'name="qty"', "Yards you have", "What did you pay?", "For all of it",
                                                                                         "Or a yard", "Save and add the next one")))
check("...the type was chosen on the screen before, so there's no Type box halfway down", "<select" not in page and 'name="kind" value="fabric"' in page and "How do you measure it?" not in page)
check("...with her shop price beside the cost, and a switch for each way it sells", all(w in page for w in ("In your shop", "Selling price a yard", 'name="price_yd"', 'name="sell_yd"', "Sell it by the yard",
                                                                                                       "Selling price a fat quarter", 'name="sell_fq"', "Sell fat quarters", "data-costline", 'data-keep="fq"')))
check("the photo can be taken now or picked from the phone's pictures (the camera isn't forced)", 'type="file" accept="image/*"' in page and "capture" not in page)
pg = {k: body(kelly.get("/admin/shelf/add?kind=" + k)) for k in ("panel", "batting", "pattern", "notion", "packaging")}
check("a panel is counted, not measured, and sells by the piece", "Add a panel" in pg["panel"] and "How many you have" in pg["panel"] and "Yards you have" not in pg["panel"] and "Or each" in pg["panel"]
      and 'name="price_pc"' in pg["panel"] and "fat quarter" not in pg["panel"])
check("batting asks how it's measured, and starts by the yard (off a roll)", "How do you measure it?" in pg["batting"] and 'name="unit" value="yd" checked' in pg["batting"])
check("a notion asks too, and starts counted", 'name="unit" value="pc" checked' in pg["notion"] and "By the yard" in pg["notion"])
check("patterns and packaging are simply counted, and packaging has no shop price", "How do you measure it?" not in pg["pattern"] + pg["packaging"] and 'name="price_pc"' in pg["pattern"]
      and "In your shop" not in pg["packaging"])
check("an empty shelf offers to add, and has no made-up fabric", "Nothing on the shelf yet" in text(kelly.get("/admin/shelf")) and "Add to the shelf" in text(kelly.get("/admin/shelf"))
      and not q("SELECT id FROM shelf_materials") and not q("SELECT id FROM shop_products"))
r = kelly.post("/admin/shelf/add", {"name": "Blue floral", "kind": "fabric", "qty": "3 1/2", "cost": "known", "cost_each": "6.50", "color": "Blue",
                                    "designer": "Ruth Hollis", "collection": "Meadow Lane", "vendor": "Quilt Barn", "spot": "Shelf B2"})
blue = mid_of("Blue floral")
check("a fabric is saved and the screen is ready for the next fabric", loc(r).endswith("/admin/shelf/add?kind=fabric") and "Saved: Blue floral · 3½ yd" in text(kelly.get("/admin/shelf/add?kind=fabric")))
check("3 1/2 yards at $6.50 is 35,000 units worth $22.75", stock(blue)["qty"] == 35000 and stock(blue)["value"] == 2275 and stock(blue)["cost"] == "known", stock(blue))
check("it's one piece", [p["len"] for p in q("SELECT len FROM shelf_pieces WHERE material_id=?", blue)] == [35000])
page = body(kelly.get("/admin/shelf/add?kind=fabric"))
check("designer, collection, vendor and shelf spot stay filled in for the next one", 'value="Ruth Hollis"' in page and 'value="Meadow Lane"' in page and 'value="Quilt Barn"' in page
      and 'value="Shelf B2"' in page and 'value="Blue"' not in page)
check("designers and collections already used are offered as she types", '<datalist id="designers"><option value="Ruth Hollis">' in page and '<datalist id="collections"><option value="Meadow Lane">' in page)
check("it counts what's been added today", "1 added today" in page)
kelly.post("/admin/shelf/add", {"name": "Old red print", "kind": "fabric", "qty": "2.25", "cost": "unknown", "cost_each": "", "spot": "Bin 4"})
red = mid_of("Old red print")
check("Unknown cost is saved as unknown, not $0", stock(red)["cost"] == "unknown" and stock(red)["qty"] == 22500)
kelly.post("/admin/shelf/add", {"name": "Green dots", "kind": "fabric", "qty": "5", "fq": "8", "cost": "estimated", "cost_each": "6", "low_at": "6"})
green = mid_of("Green dots")
check("an estimate is kept as an estimate", stock(green)["cost"] == "estimated" and stock(green)["value"] == 3000)
check("precut fat quarters are their own count, at the same cost a yard", stock(green, "fq")["qty"] == 8 and stock(green, "fq")["value"] == 1200 and stock(green, "fq")["cost"] == "estimated")
kelly.post("/admin/shelf/add", {"name": "Kit box", "kind": "packaging", "qty": "10", "cost": "known", "cost_each": "1.00"})
box = mid_of("Kit box")
check("other things are kept by the piece", q("SELECT unit FROM shelf_materials WHERE id=?", box)[0]["unit"] == "pc" and stock(box, "pc")["qty"] == 10 and stock(box, "pc")["value"] == 1000)
n = len(q("SELECT id FROM shelf_materials"))
for bad, why in (({"name": "", "qty": "1", "cost": "unknown"}, "name"), ({"name": "X", "qty": "lots", "cost": "unknown"}, "3 1/2"),
                 ({"name": "X", "qty": "1", "cost": "known", "cost_each": ""}, "Don't know"), ({"name": "X", "kind": "notion", "qty": "1.5", "cost": "unknown"}, "whole number")):
    r = kelly.post("/admin/shelf/add", bad)
    check("the phone screen catches a slip: " + why, r.status_code == 200 and why in text(r), text(r)[:300])
check("...and saves nothing", len(q("SELECT id FROM shelf_materials")) == n)
tiny = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////wgALCAABAAEBAREA/8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPxA="
kelly.post("/admin/shelf/add", {"name": "Photo fabric", "qty": "1", "cost": "unknown", "photo_data": tiny, "thumb_data": tiny})
ph = q("SELECT photo, thumb FROM shelf_materials WHERE name='Photo fabric'")[0]
check("a photo and its small list picture are kept", ph["photo"] and ph["thumb"] and kelly.get("/photos/" + ph["thumb"]).status_code == 200, ph)

# ---------------------------------------------------------------- the shelf list
lst = text(kelly.get("/admin/shelf"))
check("the fabric shelf lists what's on hand", "Blue floral" in lst and "3½ yards" in lst and "Plus 8 fat quarters" in lst and "10 pieces" in lst, lst[:900])
check("in her words: Cost you so much a yard", "Blue floral Ruth Hollis · Meadow Lane Cost you $6.50 a yard" in lst and "Cost you $1.00 each" in lst, lst[:900])
check("it shows what was paid for what's here, and how much has no cost", "11¾ yards of 4 fabrics, and 8 fat quarters" in lst and "$74.75 paid for what's here" in lst and "2 with no cost yet" in lst, lst[:500])
check("low stock is marked", "Running low" in lst.split("matches")[1] and "Running low (1)" in lst)
check("guesses and missing costs are marked", "Cost you $6.00 a yard (a guess)" in lst and "Cost not known yet" in lst)
for find, yes, no in (("blue", "Blue floral", "Green dots"), ("bin 4", "Old red print", "Blue floral"), ("meadow", "Blue floral", "Kit box"), ("quilt barn b2", "Blue floral", "Old red print"),
                      ("hollis", "Blue floral", "Green dots")):
    t = text(kelly.get("/admin/shelf?q=" + find.replace(" ", "+"))).split("matches")[-1]
    check("search finds by name, color, designer, collection, vendor or spot: " + find, yes in t and no not in t, t[:300])


def order_of(query):
    """The fabric names on the shelf page, top to bottom."""
    return re.findall(r'<h3><a href="[^"]+">([^<]+)</a></h3>', body(kelly.get("/admin/shelf" + query)))


kelly.post("/admin/shelf/add", {"name": "Zinnia stripe", "qty": "9", "cost": "unknown", "designer": "Ada Winter", "collection": "Garden Gate"})
kelly.post("/admin/shelf/add", {"name": "Aster check", "qty": "1/2", "cost": "unknown", "designer": "Ruth Hollis", "collection": "Garden Gate"})
check("the shelf sorts by name unless asked", order_of("")[:2] == ["Aster check", "Blue floral"], order_of(""))
check("...by designer, with the ones that have none last", order_of("?sort=designer")[:3] == ["Zinnia stripe", "Aster check", "Blue floral"] and order_of("?sort=designer")[-1] not in ("Zinnia stripe", "Aster check", "Blue floral"), order_of("?sort=designer"))
check("...by collection", order_of("?sort=collection")[:3] == ["Aster check", "Zinnia stripe", "Blue floral"], order_of("?sort=collection"))
check("...by most or least on the shelf, or newest", order_of("?sort=most&kind=fabric")[0] == "Zinnia stripe" and order_of("?sort=least&kind=fabric")[0] == "Aster check" and order_of("?sort=newest")[0] == "Aster check",
      (order_of("?sort=most&kind=fabric"), order_of("?sort=least&kind=fabric"), order_of("?sort=newest")))
check("one designer's fabrics, or one collection's", order_of("?designer=Ruth+Hollis") == ["Aster check", "Blue floral"] and order_of("?collection=Garden+Gate") == ["Aster check", "Zinnia stripe"]
      and order_of("?designer=Ruth+Hollis&collection=Garden+Gate") == ["Aster check"], (order_of("?designer=Ruth+Hollis"), order_of("?collection=Garden+Gate")))
pick = body(kelly.get("/admin/shelf"))
check("the shelf offers each designer and collection to pick from", '<option value="Ada Winter"' in pick and '<option value="Ruth Hollis"' in pick and '<option value="Garden Gate"' in pick and '<option value="Meadow Lane"' in pick)
check("a sort that isn't one is ignored", order_of("?sort=;drop")[:1] == ["Aster check"])
for name in ("Zinnia stripe", "Aster check"):
    kelly.post("/admin/shelf/{}/remove".format(mid_of(name)))
kelly.get("/admin/shelf")
t = text(kelly.get("/admin/shelf?kind=packaging"))
check("filter by type", "Kit box" in t and "Blue floral" not in t)
t = text(kelly.get("/admin/shelf?only=low"))
check("filter: running low", "Green dots" in t and "Blue floral" not in t)
t = text(kelly.get("/admin/shelf?only=unknown"))
check("filter: cost unknown", "Old red print" in t and "Blue floral" not in t and "Use it for all of them" in t)
check("the recipe's fabric picker finds as she types", [m["name"] for m in kelly.get("/admin/shelf/find?q=blu").get_json()] == ["Blue floral"])

# ---------------------------------------------------------------- purchases and the average cost
r = kelly.post("/admin/shelf/{}/buy".format(blue), {"how": "yards", "amount": "6 1/2", "total": "52.00", "bought_on": "2026-12-20", "vendor": "Quilt Barn"})
check("a purchase adds to the count and what it cost", stock(blue)["qty"] == 100000 and stock(blue)["value"] == 7475, stock(blue))
check("the average cost follows by itself", "$7.48 a yard on average" in text(kelly.get("/admin/shelf/{}".format(blue))), text(kelly.get("/admin/shelf/{}".format(blue)))[:500])
check("it's a second piece, and the longest is known", sorted(p["len"] for p in q("SELECT len FROM shelf_pieces WHERE material_id=?", blue)) == [35000, 65000]
      and "Longest single piece: 6½ yd" in text(kelly.get("/admin/shelf/{}".format(blue))))
kelly.post("/admin/shelf/{}/buy".format(blue), {"how": "bolt", "count": "2", "amount": "15", "total": "195", "bought_on": "2026-12-21"})
check("two bolts of 15 yards are two 15-yard pieces", stock(blue)["qty"] == 400000 and stock(blue)["value"] == 26975
      and sorted(p["len"] for p in q("SELECT len FROM shelf_pieces WHERE material_id=?", blue))[-2:] == [150000, 150000])
kelly.post("/admin/shelf/{}/buy".format(blue), {"how": "fq", "amount": "6", "total": "21.00", "bought_on": "2026-12-21"})
kelly.post("/admin/shelf/{}/buy".format(blue), {"how": "bundle", "count": "2", "amount": "5", "total": "40.00", "bought_on": "2026-12-21"})
check("fat quarters and bundles go to the fat-quarter count", stock(blue, "fq")["qty"] == 16 and stock(blue, "fq")["value"] == 6100 and stock(blue)["qty"] == 400000)
kelly.post("/admin/shelf/{}/buy".format(box), {"how": "bundle", "count": "1", "amount": "50", "total": "40.00", "bought_on": "2026-12-21"})
kelly.post("/admin/shelf/{}/buy".format(box), {"how": "pieces", "amount": "5", "total": "7.50", "bought_on": "2026-12-21", "receipt_data": tiny})
check("packs and pieces for other things", stock(box, "pc")["qty"] == 65 and stock(box, "pc")["value"] == 5750)
check("a receipt photo is kept with the purchase", q("SELECT receipt FROM shelf_purchases ORDER BY id DESC LIMIT 1")[0]["receipt"] != "")
before = (stock(blue), len(q("SELECT id FROM shelf_purchases")))
for bad in ({"how": "yards", "amount": "", "total": "5", "bought_on": "2026-12-21"}, {"how": "yards", "amount": "2", "total": "", "bought_on": "2026-12-21"},
            {"how": "yards", "amount": "2", "total": "5", "bought_on": "soon"}, {"how": "pieces", "amount": "2", "total": "5", "bought_on": "2026-12-21"},
            {"how": "bolt", "count": "0", "amount": "15", "total": "5", "bought_on": "2026-12-21"}):
    kelly.post("/admin/shelf/{}/buy".format(blue), bad)
check("a purchase with something missing changes nothing", (stock(blue), len(q("SELECT id FROM shelf_purchases"))) == before)
kelly.post("/admin/shelf/{}/buy".format(red), {"how": "yards", "amount": "1", "total": "8.00", "bought_on": "2026-12-21"})
check("buying more of an Unknown fabric doesn't make the old yards known", stock(red)["cost"] == "unknown" and stock(red)["qty"] == 32500)
last = q("SELECT * FROM shelf_purchases WHERE material_id=? ORDER BY id DESC LIMIT 1", red)[0]
kelly.post("/admin/shelf/purchases/{}/undo".format(last["id"]))
check("a purchase can be taken back", stock(red)["qty"] == 22500 and q("SELECT undone_at FROM shelf_purchases WHERE id=?", last["id"])[0]["undone_at"] != "")
kelly.post("/admin/shelf/purchases/{}/undo".format(last["id"]))
check("...only once", stock(red)["qty"] == 22500)
plist = text(kelly.get("/admin/shelf/purchases"))
check("the purchases page lists them", "2 bolts of 15 yd" in plist and "$195.00" in plist and "Taken back" in plist, plist[:400])

# ---------------------------------------------------------------- cutting fat quarters, and pieces
kelly.post("/admin/shelf/{}/cut-fq".format(blue), {"count": "4"})
check("cutting 4 fat quarters moves 1 yard, and its cost, to the fat-quarter count", stock(blue)["qty"] == 390000 and stock(blue, "fq")["qty"] == 20
      and stock(blue)["value"] + stock(blue, "fq")["value"] == 26975 + 6100 and stock(blue, "fq")["value"] == 6100 + shelf.half_up(Fraction(26975, 40)), (stock(blue), stock(blue, "fq")))
check("the cut came off the shortest piece that's long enough", sorted(p["len"] for p in q("SELECT len FROM shelf_pieces WHERE material_id=?", blue)) == [25000, 65000, 150000, 150000])
was = (stock(green), stock(green, "fq"))
r = kelly.post("/admin/shelf/{}/cut-fq".format(green), {"count": "24"})
check("fat quarters can't be cut from yards that aren't there", (stock(green), stock(green, "fq")) == was and "there's 5 yd of yardage" in text(kelly.get("/admin/shelf/{}".format(green))))
check("pieces can't be cut into fat quarters", kelly.post("/admin/shelf/{}/cut-fq".format(box), {"count": "1"}).status_code == 404 and stock(box, "fq")["qty"] == 0)
con = con_for()
con.execute("BEGIN IMMEDIATE")
try:
    shelf.take(con, "2026-12-24T12:00:00", "check", "cut", blue, "yd", 160000, whole=True)
    short = None
except shelf.Short as e:
    short = (e.have, e.longest)
con.execute("ROLLBACK")
con.close()
check("a cut that must be one piece can't be longer than the longest piece", short == (390000, 150000) and stock(blue)["qty"] == 390000, short)

# ---------------------------------------------------------------- saying what something cost
kelly.post("/admin/shelf/{}/cost".format(red), {"form": "yd", "cost": "estimated", "cost_each": "5.00"})
check("an Unknown fabric can be given an estimate", stock(red)["cost"] == "estimated" and stock(red)["value"] == 1125)
kelly.post("/admin/shelf/{}/cost".format(red), {"form": "yd", "cost": "unknown"})
check("...or set back to Unknown", stock(red)["cost"] == "unknown" and stock(red)["value"] == 0)
kelly.post("/admin/shelf/add", {"name": "Mystery plaid", "qty": "4", "fq": "2", "cost": "unknown"})
plaid = mid_of("Mystery plaid")
r = kelly.post("/admin/shelf/estimate-unknown", {"cost_each": "6.00"})
check("all Unknown fabric can be estimated in one go", stock(red)["cost"] == "estimated" and stock(red)["value"] == 1350 and stock(plaid)["value"] == 2400
      and stock(plaid, "fq")["value"] == 300 and stock(plaid, "fq")["cost"] == "estimated")
check("...and what was Known stays Known", stock(blue)["cost"] == "known" and stock(box, "pc")["cost"] == "known")
kelly.post("/admin/shelf/{}/cost".format(red), {"form": "yd", "cost": "unknown"})

# ---------------------------------------------------------------- details, and taking something off the list
kelly.post("/admin/shelf/{}".format(green), {"name": "Green polka dots", "kind": "fabric", "color": "Green", "designer": "Ada Winter", "collection": "", "vendor": "", "spot": "Shelf A", "low_at": "2 1/2"})
g = q("SELECT * FROM shelf_materials WHERE id=?", green)[0]
check("details can be changed, the designer too", g["name"] == "Green polka dots" and g["low_at"] == 25000 and "shelf a" in g["search"] and g["designer"] == "Ada Winter"
      and order_of("?q=polka") == ["Green polka dots"] and order_of("?q=ada+winter") == ["Green polka dots"])
r = kelly.post("/admin/shelf/{}".format(green), {"name": "Green polka dots", "kind": "pattern"})
check("a fabric with a count can't turn into pieces", r.status_code == 200 and "can't switch" in text(r) and q("SELECT unit, kind FROM shelf_materials WHERE id=?", green)[0] == {"unit": "yd", "kind": "fabric"})
r = kelly.post("/admin/shelf/{}".format(green), {"name": "Green polka dots", "kind": "notion"})
check("...and one with precut fat quarters stays a fabric", r.status_code == 200 and "stays a fabric" in text(r) and q("SELECT kind FROM shelf_materials WHERE id=?", green)[0]["kind"] == "fabric")
kelly.post("/admin/shelf/{}/remove".format(mid_of("Photo fabric")))
kelly.get("/admin/shelf")
check("something can be taken off the list, history kept", "Photo fabric" not in text(kelly.get("/admin/shelf")) and q("SELECT COUNT(*) AS n FROM shelf_moves WHERE material_id=?", mid_of("Photo fabric"))[0]["n"] >= 1)

# ---------------------------------------------------------------- opening stock from a spreadsheet
tpl = body(kelly.get("/admin/shelf/template.csv"))
check("the template has the columns and example rows", "Name,Type,Color,Designer,Collection,Vendor,Shelf spot,Yards,Fat quarters,Pieces,Cost per yard or piece,Cost is,Low stock at" in tpl and "(example)" in tpl)


def upload(csv_text, name="stock.csv"):
    return kelly.post("/admin/shelf/import", {"sheet": (io.BytesIO(csv_text.encode("utf-8")), name)}, content_type="multipart/form-data")


n = len(q("SELECT id FROM shelf_materials"))
r = upload(tpl)
check("the template's example rows are skipped", "Added 0" in text(r) and len(q("SELECT id FROM shelf_materials")) == n, text(r)[:300])
sheet = ("\ufeffName,Type,Color,Designer,Collection,Vendor,Shelf spot,Yards,Fat quarters,Pieces,Cost per yard or piece,Cost is,Low stock at\r\n"
         "Sheet stripe,Fabric,Navy,Nell Okafor,Harbor,,C1,4 1/2,3,,7.00,Known,1\r\n"
         "Sheet solid,,White,,,,C1,12,,,5,estimated,\r\n"
         "Sheet scrap,fabric,,,,,,0.75,,,,,\r\n"
         "Sheet zippers,Notions,,,,,Drawer,,,24,0.50,Known,6\r\n"
         "Blue floral,Fabric,,,,,,9,,,1,Known,\r\n")
r = upload(sheet)
stripe_m, solid_m, scrap_m, zip_m = (mid_of(x) for x in ("Sheet stripe", "Sheet solid", "Sheet scrap", "Sheet zippers"))
check("a spreadsheet adds its rows", "Added 4" in text(r) and stock(stripe_m)["qty"] == 45000 and stock(stripe_m)["value"] == 3150 and stock(stripe_m, "fq")["value"] == 525
      and stock(solid_m)["cost"] == "estimated" and stock(zip_m, "pc")["qty"] == 24 and stock(zip_m, "pc")["value"] == 1200, text(r)[:300])
check("a blank cost in the sheet is Unknown, never $0", stock(scrap_m)["cost"] == "unknown" and stock(scrap_m)["qty"] == 7500)
check("the sheet's Designer column comes in, and is searchable", q("SELECT designer FROM shelf_materials WHERE id=?", stripe_m)[0]["designer"] == "Nell Okafor"
      and order_of("?q=okafor") == ["Sheet stripe"])
check("a name that's already on the shelf is skipped, not doubled", "Skipped 1" in text(r) and stock(blue)["qty"] == 390000)
n = len(q("SELECT id FROM shelf_materials"))
r = upload("Name,Type,Yards,Cost per yard or piece,Cost is\nGood one,Fabric,2,5,Known\nBad one,Fabric,two,5,Known\nWorse,Gadget,1,,\nNo cost,Fabric,1,,Known\n")
check("one bad row means nothing is added, and it says which rows", len(q("SELECT id FROM shelf_materials")) == n and "Nothing was added yet" in text(r)
      and "Row 3 (Bad one)" in text(r) and "Row 4" in text(r) and "Row 5 (No cost)" in text(r), text(r)[:500])
r = upload("PK\x03\x04 not really a spreadsheet", "stock.xlsx")
check("an Excel file is turned away with how to save it as CSV", "Save it as CSV" in text(r) and len(q("SELECT id FROM shelf_materials")) == n)

# ---------------------------------------------------------------- recipes and costing: Jeremy's test case
# One fabric at $6.50 a yard: 3.25 yd + 12 fat quarters cut from yardage + 0.625 yd, plus $3.00 of pieces, 0% waste.
kelly.post("/admin/shelf/add", {"name": "Test fabric", "qty": "", "cost": "unknown"})
tf = mid_of("Test fabric")
kelly.post("/admin/shelf/{}/buy".format(tf), {"how": "bolt", "count": "1", "amount": "20", "total": "130.00", "bought_on": "2026-12-22"})
kelly.post("/admin/shelf/add", {"name": "Test pattern", "kind": "pattern", "qty": "10", "cost": "known", "cost_each": "2.00"})
kelly.post("/admin/shelf/add", {"name": "Test label", "kind": "packaging", "qty": "10", "cost": "known", "cost_each": "1.00"})
tp, tl = mid_of("Test pattern"), mid_of("Test label")
check("the test fabric is $6.50 a yard", stock(tf)["qty"] == 200000 and stock(tf)["value"] == 13000 and stock(tf)["cost"] == "known")
kelly.post("/admin/products/new?kind=item", {"name": "Test kit", "price": "95", "can_ship": "1"})
kit = q("SELECT id FROM shop_products WHERE name='Test kit'")[0]["id"]
K = "/admin/kits/{}".format(kit)
t = text(kelly.get(K))
check("a product with no recipe shows its price after fees and nothing made up", "No recipe yet" in t and "After fees you'd have $85.52 on Etsy and $91.94 on your site" in t
      and "You keep ? ?" in t, t[t.find("Your price"):][:500])
kelly.post(K + "/lines", {"material_id": tf, "cut": "yd", "yards": "3.25"})
kelly.post(K + "/lines", {"material_id": tf, "cut": "fq", "count": "12", "source": "yd"})
kelly.post(K + "/lines", {"material_id": tf, "cut": "yd", "yards": "5/8"})
kelly.post(K + "/lines", {"material_id": tp, "count": "1"})
kelly.post(K + "/lines", {"material_id": tl, "count": "1"})
t = text(kelly.get(K))
check("TEST: labor off, the kit costs $47.69", "True cost of a kit $47.69" in t and "What one kit costs you" in t, t[:900])
check("each kit takes 6 7/8 yards", "Each one takes 6⅞ yards off the shelf" in t and "12 fat quarters, 3 yards at $6.50" in t and "3¼ yards at $6.50 $21.13" in t and "⅝ yard at $6.50 $4.06" in t, t[:900])
con = con_for()
check("TEST: making 2 uses 13.75 yards", shelf.yards_for(con, kit, 2) == 137500 and shelf.yards(shelf.yards_for(con, kit, 2)) == "13¾", shelf.yards_for(con, kit, 2))
c0 = dict(shelf.DEFAULTS)
check("...and the exact cost is $47.6875 before rounding", shelf.kit_cost(con, kit, c0)["total"] == Fraction(476875, 100))
con.close()
check("her time isn't counted to start with: the switch is off", "Count your own time too" in t and 'name="on" value="1"  onchange' in body(kelly.get(K))
      and 'type="hidden" name="labor_minutes"' in body(kelly.get(K)) and "Your time 45" not in t)
check("Etsy and her own site are side by side", "On Etsy Your site Price $95.00 $95.00 The kit −$47.69 −$47.69" in t, t[t.find("Your price"):][:400])
# $95: Etsy keeps 9.5% + 45 cents = $9.48. Her site 2.9% + 30 cents = $3.06.
check("what she keeps, in dollars", "Selling fees −$9.48 −$3.06 You keep $37.83 $44.25" in t, t[t.find("Your price"):][:500])
check("...and percent, and what her own site gains her", "That's $6.42 more from each one sold on your own site. You keep 39.8% on Etsy and 46.6% on your site." in t, t[t.find("You keep"):][:400])
check("the price that reaches her target margin", "To keep 50%, it would sell for $118.86 on Etsy or $101.89 on your site." in t, t[t.find("You keep"):][:500])
check("fabric for 2 more (the third 3 1/4 yard cut wouldn't fit), and what runs out first", "Make kits There's fabric for 2 more. Test fabric runs out first." in t, t[t.find("Make kits"):][:300])
lt = text(kelly.get("/admin/kits"))
check("the kits list: Costs you, Sells for, You keep", "Test kit Fabric for 2 more Costs you $47.69 Sells for $95.00 You keep $44.25" in lt, lt[:700])

r = kelly.post("/admin/kits/time", {"on": "1", "back": "/admin/kits/{}".format(kit)})
check("the 'Count your own time too' switch turns on and comes back to the kit", loc(r).endswith(K))
kelly.post(K, {"waste": "0", "labor_minutes": "45", "etsy_price": "", "flat_cost": "", "shelf_kind": "kit"})
t = text(kelly.get(K))
check("TEST: with 45 minutes at $15 an hour, $58.94", "True cost of a kit $58.94" in t and "Your time 45 minutes at $15.00 an hour $11.25" in t, t[:900])
check("the switch won't send her to another site", loc(kelly.post("/admin/kits/time", {"on": "1", "back": "//evil.example/"})).endswith("/admin/kits"))
kelly.post("/admin/kits/time", {"back": K})
check("turning her time back off goes back to $47.69", "True cost of a kit $47.69" in text(kelly.get(K)))
kelly.post(K + "/price", {"price": "96.50"})
check("the price can be typed on the kit page", q("SELECT price FROM shop_products WHERE id=?", kit)[0]["price"] == 96.5 and "$96.50" in text(kelly.get(K)))
kelly.post(K + "/price", {"price": "96.50", "step": "up"})
kelly.post(K + "/price", {"price": "97.50", "step": "down"})
kelly.post(K + "/price", {"price": "97.50", "step": "down"})
check("...or nudged a dollar at a time", q("SELECT price FROM shop_products WHERE id=?", kit)[0]["price"] == 96.5)
kelly.post(K + "/price", {"price": "free"})
kelly.post(K + "/price", {"price": "0"})
check("a price that isn't a price changes nothing", q("SELECT price FROM shop_products WHERE id=?", kit)[0]["price"] == 96.5)
kelly.post(K + "/price", {"price": "95"})

# An Unknown material: no clean margin.
kelly.post(K + "/lines", {"material_id": red, "cut": "f8", "count": "2"})
t = text(kelly.get(K))
price_part = t[t.find("Your price"):t.find("How the fees are figured")]
check("TEST: one Unknown material and no margin is shown", "True cost of a kit ?" in t and "You keep ? ?" in price_part and "You keep $" not in t and "%" not in price_part
      and "What you keep can't be worked out until every cost is in." in price_part, price_part)
check("...it names the material, and says it's never counted as free", "There's no cost yet for Old red print" in t and "never counted as free" in t)
check("...and the known part is shown as 'so far', not as the cost", "The rest comes to $47.69 so far" in t and "True cost of a kit $47" not in t)
lt = text(kelly.get("/admin/kits"))
check("the kits list shows no margin for it either", "Costs you ? Sells for $95.00 You keep ?" in lt and "no cost for Old red print" in lt and "$44.25" not in lt, lt[:700])
kelly.post("/admin/shelf/{}/cost".format(red), {"form": "yd", "cost": "estimated", "cost_each": "8.00"})
t = text(kelly.get(K))
check("with a best guess the margin comes back, marked as a guess, naming the material", "True cost of a kit $49.69" in t and "Part of this is a best guess: Old red print" in t
      and "You keep $35.83 $42.25" in t and "(a guess)" in t, t[:900])
line = q("SELECT id FROM shelf_recipe_lines WHERE product_id=? AND material_id=?", kit, red)[0]["id"]
kelly.post(K + "/lines/{}/remove".format(line))
check("a line can be taken out", "True cost of a kit $47.69" in text(kelly.get(K)) and "best guess" not in text(kelly.get(K)).split("Your price")[0])

# Waste, strips, precut fat quarters, a different Etsy price.
kelly.post(K, {"waste": "10", "labor_minutes": "0", "etsy_price": "105", "flat_cost": "", "shelf_kind": "kit"})
t = text(kelly.get(K))
check("10% waste adds a tenth to the fabric (6.875 -> 7.5625 yd, $52.16)", "Each one takes 7.5625 yards off the shelf (with 10% for waste)" in t and "True cost of a kit $52.16" in t, t[:900])
check("a different Etsy price is used for Etsy only", "Price $105.00 $95.00" in t and "Selling fees −$10.43 −$3.06" in t, t[t.find("Your price"):][:400])
kelly.post(K, {"waste": "0", "labor_minutes": "0", "etsy_price": "", "flat_cost": ""})
kelly.post(K + "/lines", {"material_id": blue, "cut": "strip", "count": "6", "width": "2 1/2"})
kelly.post(K + "/lines", {"material_id": blue, "cut": "fq", "count": "2", "source": "fq"})
con = con_for()
k = shelf.kit_cost(con, kit, c0)
con.close()
strip = [l for l in k["lines"] if l["cut"] == "strip"][0]
pre = [l for l in k["lines"] if l["cut"] == "fq" and l["source"] == "fq"][0]
check("6 strips of 2 1/2 inches take 0.4167 yd of yardage", strip["need"] == 4167 and strip["form"] == "yd" and strip["words"] == "6 strips × 2½″", strip)
check("precut fat quarters cost what the precuts cost, not what yardage costs", pre["form"] == "fq" and pre["cost"] == Fraction(stock(blue, "fq")["value"] * 2, stock(blue, "fq")["qty"]), pre)
n = len(q("SELECT id FROM shelf_recipe_lines WHERE product_id=?", kit))
for bad in ({"material_id": "", "cut": "yd", "yards": "1"}, {"material_id": tf, "cut": "yd", "yards": "0.3"}, {"material_id": tf, "cut": "strip", "count": "4", "width": ""},
            {"material_id": tf, "cut": "fq", "count": ""}, {"material_id": tp, "count": ""}, {"material_id": 999999, "cut": "yd", "yards": "1"}):
    kelly.post(K + "/lines", bad)
check("a recipe line with something missing isn't added (yards are in eighths)", len(q("SELECT id FROM shelf_recipe_lines WHERE product_id=?", kit)) == n)
r = kelly.post("/admin/shelf/{}/remove".format(tf))
check("a fabric that's in a recipe can't be taken off the shelf list", q("SELECT archived FROM shelf_materials WHERE id=?", tf)[0]["archived"] == 0)

# A product with no recipe (Amanda's crochet goods): an optional cost.
amanda.post("/admin/products/new?kind=item", {"name": "Crochet beanie", "price": "24", "can_ship": "1"})
hat = q("SELECT id FROM shop_products WHERE name='Crochet beanie'")[0]["id"]
amanda.post("/admin/kits/{}".format(hat), {"waste": "0", "labor_minutes": "0", "etsy_price": "", "flat_cost": "6.00"})
t = text(amanda.get("/admin/kits/{}".format(hat)))
check("a product with no recipe can have a typed-in cost", "You keep $15.27 $17.00" in t and "it uses the cost you typed in: $6.00" in t, t[t.find("On Etsy"):][:500])
amanda.post("/admin/kits/{}".format(hat), {"waste": "0", "labor_minutes": "0", "etsy_price": "", "flat_cost": "6.00", "shelf_kind": "crochet"})
kelly.get("/admin/kits")
lt = text(kelly.get("/admin/kits"))
check("things with no recipe are under Everything else", "Everything else C Crochet beanie Costs you $6.00, sells for $24.00 $17.00" in lt, lt[lt.find("Everything else"):][:300])
front = text(kelly.get("/"))
check("the front page sorts things the way she thinks of them", "Quilt kits Cut, counted and ready to sew. T Test kit $95" in front and "Crochet Made by Amanda. C Crochet beanie $24" in front
      and "Finished quilts" not in front, front[:900])
check("fee settings must be numbers", "should be a percent" in text(kelly.post("/admin/kits/settings", {"shelf_etsy_pct": "lots"}, follow_redirects=True)))
kelly.post("/admin/kits/settings", {"shelf_etsy_pct": "12", "shelf_etsy_fixed": "0.45", "shelf_site_pct": "2.9", "shelf_site_fixed": "0.30", "shelf_target": "40", "shelf_labor_rate": "15"})
t = text(amanda.get("/admin/kits/{}".format(hat)))
check("fees and the target margin are settings", "Selling fees −$3.33 −$1.00" in t and "To keep 40%" in t and "Etsy: 12% of the price, plus $0.45 a sale" in t, t[t.find("Your price"):][:800])
kelly.post("/admin/kits/settings", {"shelf_etsy_pct": "9.5", "shelf_etsy_fixed": "0.45", "shelf_site_pct": "2.9", "shelf_site_fixed": "0.30", "shelf_target": "50", "shelf_labor_rate": "15"})

# ---------------------------------------------------------------- the books always add up
bad = []
for s in q("SELECT * FROM shelf_stock"):
    m = q("SELECT COALESCE(SUM(qty), 0) AS q, COALESCE(SUM(value), 0) AS v FROM shelf_moves WHERE material_id=? AND form=?", s["material_id"], s["form"])[0]
    if (m["q"], m["v"]) != (s["qty"], s["value"]) or s["qty"] < 0 or s["value"] < 0:
        bad.append((s, m))
    if s["form"] == "yd":
        p = q("SELECT COALESCE(SUM(len), 0) AS n FROM shelf_pieces WHERE material_id=?", s["material_id"])[0]["n"]
        if p != s["qty"]:
            bad.append((s, "pieces", p))
check("every count and cost equals the sum of its history, and pieces add up to the yardage", not bad and len(q("SELECT * FROM shelf_stock")) > 10, bad[:3])
hist = text(kelly.get("/admin/shelf/{}".format(blue)))
check("a fabric's page shows its history", "Bought: 2 bolts of 15 yd for $195.00" in hist and "Cut into 4 fat quarters" in hist and "Already on the shelf" in hist and "Used in: Test kit" in hist, hist[-900:])

# ---------------------------------------------------------------- she sells for herself
s_page = text(kelly.get("/admin/settings"))
check("the farm's Stripe key isn't hers: card payments say not set up", "Card payments Not set up yet" in s_page and "THREADEDPASTURES_STRIPE_SECRET_KEY" in s_page, s_page[:600])
kelly.post("/admin/visibility", {"which": "shop", "hidden": "0"})
check("the shop still can't be opened during practice time", "Opening soon" in body(guest.get("/")) and "during practice time" in text(kelly.get("/admin")))
check("sales tax is the farm's rate (same place), hers to file", "6.475%" in s_page and "yours to file" in s_page and "The farm files it" not in s_page, s_page[-700:])
kelly.post("/cart/add", {"product_id": str(kit), "qty": "1"})
r = kelly.post("/checkout", {"name": "Kelly Test", "email": "kelly@example.com", "phone": "4175550100", "how": "ship", "agree": "on",
                             "ship_line1": "1 Main", "ship_city": "Rogersville", "ship_state": "MO", "ship_zip": "65742"})
code = loc(r).rstrip("/").split("/")[-1]
r = kelly.get("/pay/" + code)
check("signed in, her checkout uses the practice card page, never the farm's Stripe", r.status_code == 200 and "4242" in body(r) and not CREATED, (r.status_code, loc(r), CREATED))
kelly.post("/pay/" + code, {"card": "4242 4242 4242 4242"})
o = q("SELECT * FROM shop_orders WHERE code=?", code)[0]
check("the practice order is paid, with Missouri tax", o["status"] == "paid" and abs(o["tax"] - round(95 * 0.06475, 2)) < 0.011, o)
run("UPDATE shop_orders SET test=0 WHERE code=?", code)
period = o["paid_at"][:7]
mine = text(kelly.get("/admin/reports/sales-tax?period=" + period))
check("her own Sales tax page has the sale", "Threaded Pastures orders" in mine and "$95" in mine and "1 order" in mine, mine[:700])
farms = text(jer.get("/shop/admin/reports/sales-tax?period=" + period))
check("the farm's Sales tax tab does NOT", "Threaded Pastures" not in farms.split("Download spreadsheet")[1] and "$95" not in farms and "0 orders" in farms, farms[:700])
csv_mine = body(kelly.get("/admin/reports/sales-tax.csv?period=" + period))
check("her spreadsheet names her shop, not the farm's", "Threaded Pastures" in csv_mine and "Farm shop" not in csv_mine and "Kelly Test" in csv_mine)
check("the farm's spreadsheet doesn't have it", "Kelly Test" not in body(jer.get("/shop/admin/reports/sales-tax.csv?period=" + period)))
op = text(kelly.get("/admin/orders/" + code))
check("she marks her own refunds (it's her Stripe)", "Refunded this order?" in op and "Ask Jeremy" not in op)
kelly.post("/admin/orders/{}/refunded".format(code), {"amount": "10"})
check("...and can", q("SELECT refunded_amount FROM shop_orders WHERE code=?", code)[0]["refunded_amount"] == 10)
check("Emily still can't mark refunds on the farm's Stripe", emily.post("/admin/orders/NOPE/refunded").status_code in (403, 404))
check("her receipt doesn't say the farm takes the payment", "Payments by Gooseberry Bridge Farm" not in (q("SELECT email_html FROM outbox ORDER BY id DESC LIMIT 1")[0]["email_html"] or ""))
check("her shop has its own daily email limit", json.loads(q("SELECT value FROM shop_settings WHERE key='email_daily_limit'")[0]["value"]) == 15
      and json.loads(q("SELECT value FROM shop_settings WHERE key='email_daily_limit'", store=EMILY)[0]["value"]) == 20)
# Shipping prices are hers to set, the same way the farm sets its own.
kelly.post("/admin/settings/shipping", {"shipping_flat": "8", "ship_extra_item": "3", "free_ship_over": "150", "prof_name_new": "Quilt box", "prof_price_new": "14"})
sset = {x["key"]: json.loads(x["value"]) for x in q("SELECT * FROM shop_settings")}
prof = q("SELECT * FROM shop_ship_profiles")
check("she sets her own shipping: a standard charge, each extra item, free over an amount, and named charges", sset["shipping_flat"] == 8.0 and sset["ship_extra_item"] == 3.0
      and sset["free_ship_over"] == 150.0 and len(prof) == 1 and prof[0]["name"] == "Quilt box" and prof[0]["price"] == 14, (sset, prof))
check("...without touching the farm's or Emily's", "shipping_flat" not in {x["key"] for x in q("SELECT key FROM shop_settings", store="")}
      and "shipping_flat" not in {x["key"] for x in q("SELECT key FROM shop_settings", store=EMILY)} and not q("SELECT id FROM shop_ship_profiles", store=""))
check("a product can be given one of her named charges", "Quilt box ($14)" in text(kelly.get("/admin/products/{}".format(kit))))
check("it's on the Back room's More list", "Shipping (prices, profiles, fabric)" in text(kelly.get("/admin")) and '/admin/shipping"' in body(kelly.get("/admin")))

# ---- the Shipping page: the standard charge, shipping profiles, and fabric by the yard in steps she sets
SP = "/admin/shipping"
t, b = text(kelly.get(SP)), body(kelly.get(SP))
check("Shipping has a page of its own with everything on it", all(w in t for w in ("Standard shipping", "Shipping profiles", "Fabric by the yard", "How an order adds up", "Where you ship"))
      and "The back room" in t, t[:500])
check("...showing what's already set: her standard charge, the add-on, free shipping, and her profile", 'name="shipping_flat" inputmode="decimal" value="8"' in b
      and 'name="ship_extra_item" inputmode="decimal" value="3"' in b and 'name="free_ship_over" inputmode="decimal" value="150"' in b
      and 'value="Quilt box"' in b and "Not on any item yet" in t, t[:700])
r = kelly.post("/admin/settings/shipping", {"shipping_flat": "8", "ship_extra_item": "3", "free_ship_over": "150", "prof_id": str(prof[0]["id"]),
                                            "prof_name_" + str(prof[0]["id"]): "Quilt box", "prof_price_" + str(prof[0]["id"]): "14",
                                            "prof_name_new": "Media mail", "prof_price_new": "6"})
t = text(kelly.get(SP))
check("saving there comes back there, and a second profile is added (Media mail, $6)", loc(r).endswith(SP) and "Shipping saved." in t
      and [(p["name"], p["price"]) for p in q("SELECT name, price FROM shop_ship_profiles WHERE archived=0 ORDER BY id")] == [("Quilt box", 14.0), ("Media mail", 6.0)], t[:300])
check("her Shop settings page points to it instead of repeating it", "Open Shipping" in text(kelly.get("/admin/settings")) and "Save shipping" not in text(kelly.get("/admin/settings")))
check("Charlotte's Threads keeps shipping where it was, and has no Shipping page", "Save shipping" in text(emily.get("/admin/settings")) and emily.get(SP).status_code == 404
      and jer.get("/shop" + SP).status_code == 404 and "Shipping prices" not in text(emily.get("/admin")))


def same_shipping(person, path, store):
    """Saves a shop's shipping exactly as it stands, and says where the save lands."""
    have = {x["key"]: json.loads(x["value"]) for x in q("SELECT key, value FROM shop_settings", store=store)}
    free = have.get("free_ship_over")
    return loc(person.post(path, {"shipping_flat": str(have.get("shipping_flat", 6)), "ship_extra_item": str(have.get("ship_extra_item", 2)), "free_ship_over": "" if free is None else str(free)}))


check("...and saving shipping there still lands on their own Settings page", same_shipping(emily, "/admin/settings/shipping", EMILY).endswith("/admin/settings#shipping")
      and same_shipping(jer, "/shop/admin/settings/shipping", "").endswith("/shop/admin/settings#shipping"))
t = text(kelly.get(SP))
check("fabric starts with four steps she can change", "Up to 2 yards $7.00 Over 2, up to 6 yards $13.00 Over 6, up to 20 yards $21.00 Over 20, up to 30 yards $29.00" in t
      and "More than 30 yards goes in a second parcel, and the steps start again: 35 yards ships for $42.00." in t, t[t.find("What a shopper pays now"):][:400])
check("...and says plainly that shoppers can't buy fabric yet", "Shoppers can't buy fabric by the yard just yet" in t)
S4 = [(20000, 700), (60000, 1300), (200000, 2100), (300000, 2900)]
F = shelf.fabric_ship
check("the step sum: the first step a cut fits in", [F(u, S4) for u in (5000, 15000, 20000, 20001, 60000, 60001, 200000, 250000, 300000)] == [700, 700, 700, 1300, 1300, 2100, 2100, 2900, 2900])
check("...more than the last step starts the steps again in another parcel", F(350000, S4) == 2900 + 1300 and F(600000, S4) == 5800 and F(620000, S4) == 5800 + 700 and F(300001, S4) == 2900 + 700)
check("...nothing for no fabric, and no answer with no steps (the standard charge applies)", F(0, S4) == 0 and F(50000, []) is None and F(50000, [(20000, 700)]) == 2100)
check("what a cut counts as: yards, a fat quarter as a quarter yard, a panel as set, double when heavy or wide",
      shelf.ship_units({}, "yd", 32500, 10000) == 32500 and shelf.ship_units({}, "fq", 4, 10000) == 10000 and shelf.ship_units({}, "pc", 2, 7500) == 15000
      and shelf.ship_units({"ship_double": 1}, "yd", 30000, 10000) == 60000 and shelf.ship_units({"ship_double": 1}, "fq", 4, 10000) == 20000)
check("an order pays its highest charge in full plus the add-on for each other item, fabric counting as one", shelf.order_ship([900, 1300], 200) == 1500
      and shelf.order_ship([1300], 200) == 1300 and shelf.order_ship([900, 900, 700], 200) == 1300 and shelf.order_ship([], 200) == 0)
check("steps saved in a muddle are read back clean and in order", shelf.clean_steps([[60000, 1300], ["x", 1], [20000, 700], [0, 5], [20000, 800], None]) == [(20000, 800), (60000, 1300)]
      and shelf.clean_steps("nonsense") == [])
FAB = SP + "/fabric"
r = kelly.post(FAB, {"rows": "6", "upto_0": "3", "price_0": "7.50", "upto_1": "6", "price_1": "13", "upto_2": "20", "price_2": "21", "remove_2": "1",
                     "upto_3": "30", "price_3": "29", "upto_4": "1 1/2", "price_4": "$5", "upto_5": "", "price_5": "", "panel_yards": "2/3"})
t = text(kelly.get(SP))
check("she can change a step's yards and price, add one and remove one in a single save", loc(r).endswith(SP + "#fabric") and "Fabric shipping saved." in t
      and "Up to 1½ yards $5.00 Over 1½, up to 3 yards $7.50 Over 3, up to 6 yards $13.00 Over 6, up to 30 yards $29.00" in t and "up to 20 yards" not in t, t[t.find("What a shopper pays now"):][:400])
check("...and what a panel counts as", q("SELECT value FROM shop_settings WHERE key='ship_panel_yards'")[0]["value"] == "6667" and 'name="panel_yards" inputmode="decimal" value="0.6667"' in body(kelly.get(SP)))
saved = q("SELECT value FROM shop_settings WHERE key='ship_fabric_steps'")[0]["value"]
for bad, why in (({"rows": "2", "upto_0": "lots", "price_0": "7", "upto_1": "6", "price_1": "13"}, "should be a number of yards"),
                 ({"rows": "2", "upto_0": "2", "price_0": "", "upto_1": "6", "price_1": "13"}, "The price for up to 2 yards should be an amount"),
                 ({"rows": "2", "upto_0": "2", "price_0": "7", "upto_1": "2.0", "price_1": "13"}, "Two steps end at the same number of yards"),
                 ({"rows": "1", "upto_0": "2", "price_0": "7", "panel_yards": "big"}, "What a panel counts as")):
    kelly.post(FAB, bad)
    t = text(kelly.get(SP))
    check("the fabric steps catch a slip: " + why, why in t and "Nothing was changed." in t and q("SELECT value FROM shop_settings WHERE key='ship_fabric_steps'")[0]["value"] == saved, t[:400])
t = text(kelly.get(SP + "?try=5"))
check("Try it works a number of yards out, alone and with a kit", "5 yards of fabric ships for $13.00. With a kit at your standard charge: $16.00." in t, t[t.find("How an order adds up"):][:500])
check("...and the example is in her own numbers", "a kit at your standard charge ($8.00) with 3 yards of fabric ($7.50) ships for $11.00" in t and "plus $3.00 for each other item" in t
      and "Orders of $150 or more ship free." in t, t[t.find("How an order adds up"):][:500])
kelly.post(FAB, {"rows": "1", "upto_0": "", "price_0": ""})
t = text(kelly.get(SP + "?try=12"))
check("with every step taken away, fabric falls back to her standard charge", "There are no steps, so fabric ships at your standard charge of $8.00" in t and "12 yards of fabric ships for $8.00." in t
      and "With no steps, fabric ships at your standard charge." in t, t[t.find("Fabric by the yard"):][:600])
kelly.post(FAB, {"rows": "2", "upto_0": "2", "price_0": "9", "upto_1": "6", "price_1": "7"})
check("a bigger step that costs less is saved, with a nudge to check it", "One thing to check: a bigger step costs less than up to 2 yards." in text(kelly.get(SP)))
kelly.post(FAB, {"rows": "4", "upto_0": "2", "price_0": "7", "upto_1": "6", "price_1": "13", "upto_2": "20", "price_2": "21", "upto_3": "30", "price_3": "29", "panel_yards": "1"})
check("only someone signed in to her shop can change fabric shipping", "/admin/login" in loc(guest.post(FAB, {"rows": "1", "upto_0": "1", "price_0": "1"})) and "/admin/login" in loc(guest.get(SP))
      and json.loads(q("SELECT value FROM shop_settings WHERE key='ship_fabric_steps'")[0]["value"]) == [[20000, 700], [60000, 1300], [200000, 2100], [300000, 2900]])
check("the farm's and Emily's settings have no fabric steps", not q("SELECT 1 AS x FROM shop_settings WHERE key LIKE 'ship_fabric%' OR key = 'ship_panel_yards'", store="")
      and not q("SELECT 1 AS x FROM shop_settings WHERE key LIKE 'ship_fabric%' OR key = 'ship_panel_yards'", store=EMILY))
prof = q("SELECT * FROM shop_ship_profiles WHERE archived=0 ORDER BY id")
t = text(kelly.get("/admin/sell/new?what=other"))
check("the short Add something to sell screen has the same Shipping drop-down", "Shipping Standard shipping ($8) Quilt box ($14) Media mail ($6)" in t and "Add or change shipping profiles" in t
      and '/admin/shipping#profiles"' in body(kelly.get("/admin/sell/new?what=other"))
      and "Selling price" in t and "Your price" not in t, t[:700])
check("...and so does each kit's own page", "Shipping Standard shipping ($8) Quilt box ($14) Media mail ($6)" in text(kelly.get("/admin/kits/{}".format(kit))))
run("UPDATE shop_products SET ship_profile_id=? WHERE id=?", prof[0]["id"], kit)


def shipped(*items):
    for pid, n in items:
        kelly.post("/cart/add", {"product_id": str(pid), "qty": str(n)})
    r = kelly.post("/checkout", {"name": "Kelly Test", "email": "kelly@example.com", "phone": "4175550100", "how": "ship", "agree": "on",
                                 "ship_line1": "1 Main", "ship_city": "Rogersville", "ship_state": "MO", "ship_zip": "65742"})
    return q("SELECT shipping FROM shop_orders WHERE code=?", loc(r).rstrip("/").split("/")[-1])[0]["shipping"]


check("checkout charges her prices: the dearest item's charge, plus the add-on for the other", shipped((kit, 1), (hat, 1)) == 17, "expected $14 + $3")
check("...and nothing once the order passes her free-shipping amount", shipped((kit, 1)) == 0)
check("the farm's webhook doesn't know her shop", Client(wsgi.application).post("/threadedpastures/stripe/webhook", base_url="https://" + FARM).status_code == 400)

# With her own Stripe keys in place (a second start of her shop, as on the server after Jeremy adds them).
os.environ.update(THREADEDPASTURES_STRIPE_SECRET_KEY="sk_test_kellys_own", THREADEDPASTURES_STRIPE_WEBHOOK_SECRET="whsec_kellys_own")
store = farm_stores.by_key(KEY)
farm2 = shop_mod.create_app()
hers = shop_mod.create_app(store, farm=farm2)
k2 = Person(HOST, hers)
k2.post("/account/login", {"email": "kelly@example.com", "password": "kellys-own-words"})
check("with her keys: card payments show her own Stripe in test mode", "Card payments Stripe test mode" in text(k2.get("/admin/settings")), text(k2.get("/admin/settings"))[:500])
check("her shop still isn't on the farm's list of shops it sells for", [a.extensions["farm_shop"]["key"] for a in farm2.extensions["farm_shop"]["stores"]] == [])
k2.post("/admin/visibility", {"which": "shop", "hidden": "0"})
buyer = Person(HOST, hers)
check("even with her keys in, the shop can't open during practice time", "Opening soon" in body(buyer.get("/")))
n_before = (len(q("SELECT id FROM shelf_materials")), len(q("SELECT id FROM shop_products")), len(q("SELECT id FROM shop_orders")))
check("a gift link works right up to the end of practice time", cookie(Person(FARM).get(JK + "/hello/" + GIFT_LEFT_ON)))
jer.post(JK + "/admin/practice/end", {"sure": "1", "keep": "1"})
check("...and never after it: the link is gone with practice time", Person(FARM).get(JK + "/hello/" + GIFT_LEFT_ON).status_code == 404 and not cookie(Person(FARM).get(JK + "/hello/" + GIFT_LEFT_ON)))
check("Jeremy ends practice time keeping what's there", q("SELECT value FROM shop_settings WHERE key='practice_over'")[0]["value"] == "true"
      and (len(q("SELECT id FROM shelf_materials")), len(q("SELECT id FROM shop_products")), len(q("SELECT id FROM shop_orders"))) == n_before and n_before[0] > 5)
kelly.post("/admin/visibility", {"which": "shop", "hidden": "0"})
check("without her Stripe keys the shop still can't open (it would only take the practice card)", "Opening soon" in body(guest.get("/")) and "card payments aren't set up" in text(kelly.get("/admin")))
k2.post("/admin/visibility", {"which": "shop", "hidden": "0"})
check("with practice over and her keys in, the shop can open", "Test kit" in text(buyer.get("/")))
blue_name = q("SELECT name FROM shelf_materials WHERE id=?", blue)[0]["name"]
kelly.post("/admin/shelf/{}/shop".format(blue), {"price_yd": "12.50", "sell_yd": "1"})
bf = body(buyer.get("/"))
check("shoppers don't see fabric off the shelf until they can buy a cut, even with its switch on and the shop open",
      blue_name not in bf and "/fabric/" not in bf and "off the shelf" not in bf and buyer.get("/fabric/{}".format(blue)).status_code == 404)
kf, kp = text(k2.get("/")), k2.get("/fabric/{}".format(blue))
check("Kelly sees it on her front page with its price, and a preview of its page", blue_name + " $12.50 a yard" in kf and kp.status_code == 200 and "By the yard $12.50" in text(kp)
      and "A preview, for you and your helpers only" in text(kp) and "Add to cart" not in text(kp), text(kp)[:400])
check("a fabric that isn't switched on has no page in the shop", k2.get("/fabric/{}".format(red)).status_code == 404 and k2.get("/fabric/999999").status_code == 404)
buyer.post("/cart/add", {"product_id": str(kit), "qty": "1"})
r = buyer.post("/checkout", {"name": "Pat Buyer", "email": "pat@example.com", "phone": "4175550100", "how": "ship", "agree": "on",
                             "ship_line1": "1 Main", "ship_city": "Tulsa", "ship_state": "OK", "ship_zip": "74101"})
code2 = loc(r).rstrip("/").split("/")[-1]
r = buyer.get("/pay/" + code2)
kw = CREATED[-1] if CREATED else {}
check("checkout goes to Stripe with HER key, never the farm's", loc(r).startswith("https://checkout.stripe.test/") and kw.get("api_key") == "sk_test_kellys_own", (loc(r), kw.get("api_key")))
sid = list(SESSIONS)[-1]
SESSIONS[sid].update(status="complete", payment_status="paid", payment_intent="pi_kelly_1")


def stripe_says(app, secret):
    payload = json.dumps({"type": "checkout.session.completed", "data": {"object": SESSIONS[sid]}})
    ts = int(time.time())
    v1 = hmac.new(secret.encode(), "{}.{}".format(ts, payload).encode(), hashlib.sha256).hexdigest()
    return Client(app).post("/stripe/webhook", data=payload, base_url="https://" + HOST, headers={"Stripe-Signature": "t={},v1={}".format(ts, v1)},
                            content_type="application/json")


check("a message signed with the farm's secret is refused at her address", stripe_says(hers, "whsec_the_farms").status_code == 400
      and q("SELECT status FROM shop_orders WHERE code=?", code2)[0]["status"] == "pending")
check("Stripe's message with her own secret completes the order", stripe_says(hers, "whsec_kellys_own").status_code == 200
      and q("SELECT status FROM shop_orders WHERE code=?", code2)[0]["status"] == "paid")
check("no tax on an order shipped out of state", q("SELECT tax FROM shop_orders WHERE code=?", code2)[0]["tax"] == 0)
k2.post("/admin/visibility", {"which": "shop", "hidden": "1"})

# ---------------------------------------------------------------- 1,000 fabrics stay quick
con = con_for()
con.execute("BEGIN IMMEDIATE")
for i in range(1000):
    name = "Bulk fabric {:04d}".format(i)
    cur = con.execute("INSERT INTO shelf_materials(name, kind, unit, color, collection, spot, search, created_at) VALUES (?,?,?,?,?,?,?,?)",
                      (name, "fabric", "yd", ["Red", "Blue", "Green", "Gold"][i % 4], "Collection {}".format(i % 25), "Bin {}".format(i % 40),
                       "{} {} collection {} bin {}".format(name, ["red", "blue", "green", "gold"][i % 4], i % 25, i % 40).lower(), "2026-12-24T12:00:00-06:00"))
    shelf.put(con, "2026-12-24T12:00:00-06:00", "check", "open", cur.lastrowid, "yd", 10000 + (i % 9) * 2500, 650 + i, "known" if i % 3 else "unknown", "Already on the shelf")
con.execute("COMMIT")
con.close()
kelly.get("/admin/shelf")
t0 = time.time()
first = text(kelly.get("/admin/shelf"))
found = text(kelly.get("/admin/shelf?q=bulk+0777"))
page9 = text(kelly.get("/admin/shelf?page=9&kind=fabric"))
picker = kelly.get("/admin/shelf/find?q=bulk+fabric+09").get_json()
kits_page = kelly.get("/admin/kits")
took = time.time() - t0
check("with 1,000 fabrics the shelf comes in pages of 50", "page 1 of 21" in first and body(kelly.get("/admin/shelf")).count('class="more"') == 50, first[:300])
check("search still finds one fabric among 1,000", "Bulk fabric 0777" in found and "1 match" in found and "Bulk fabric 0776" not in found)
check("later pages work, and the picker gives a short list", "page 9 of" in page9 and len(picker) == 12 and kits_page.status_code == 200)
check("five pages with 1,000 fabrics take a few seconds at most", took < 8.0, "{:.2f}s".format(took))
sys.stderr.write("five pages with 1,000 fabrics: {:.2f}s\n".format(took))

# ---------------------------------------------------------------- starting up again keeps everything
before = (len(q("SELECT id FROM shelf_materials")), len(q("SELECT id FROM shelf_moves")), stock(blue))
shop_mod.create_app(store, farm=shop_mod.create_app())
check("starting again keeps the shelf as it was", (len(q("SELECT id FROM shelf_materials")), len(q("SELECT id FROM shelf_moves")), stock(blue)) == before)

# ---------------------------------------------------------------- bolt math, how a thing is measured, and her shop prices
kelly.post("/admin/kits/settings", {"shelf_etsy_pct": "9.5", "shelf_etsy_fixed": "0.45", "shelf_site_pct": "2.9", "shelf_site_fixed": "0.30", "shelf_target": "50", "shelf_labor_rate": "15"})
ADD = "/admin/shelf/add?kind="
n = len(q("SELECT id FROM shelf_materials"))
kelly.post(ADD + "fabric", {"name": "Bolt of sky", "kind": "fabric", "qty": "15", "cost": "known", "cost_total": "97.50", "cost_each": "6.50", "cost_by": "total",
                            "price_yd": "12.50", "sell_yd": "1", "price_fq": "3.75", "sell_fq": "1"})
sky = mid_of("Bolt of sky")
check("a bolt: 15 yards for $97.50 in all is $6.50 a yard", stock(sky)["qty"] == 150000 and stock(sky)["value"] == 9750 and stock(sky)["cost"] == "known", stock(sky))
t = text(kelly.get("/admin/shelf/{}".format(sky)))
check("its page shows the cost, her price and what she keeps: a yard, and a fat quarter", "In your shop" in t and "Costs you $6.50. You keep $5.64 a yard." in t
      and "Costs you $1.63. You keep $2.01 a fat quarter." in t, t[t.find("In your shop"):][:500])
check("the shelf list says what's in the shop", "In the shop: $12.50 a yard, $3.75 a fat quarter" in text(kelly.get("/admin/shelf?q=bolt+of+sky")))
kelly.post(ADD + "fabric", {"name": "Odd bolt", "qty": "15", "cost": "known", "cost_total": "100", "cost_each": "6.67", "cost_by": "total"})
check("the total she paid is kept to the cent, not rebuilt from a rounded cost a yard", stock(mid_of("Odd bolt"))["value"] == 10000)
kelly.post(ADD + "fabric", {"name": "Per yard bolt", "qty": "4", "cost": "estimated", "cost_total": "999", "cost_each": "7.25", "cost_by": "each"})
check("typing the cost a yard works too (the total box was only worked out for her)", stock(mid_of("Per yard bolt"))["value"] == 2900 and stock(mid_of("Per yard bolt"))["cost"] == "estimated")
kelly.post(ADD + "fabric", {"name": "Plain form bolt", "qty": "2", "cost": "known", "cost_total": "20", "cost_each": ""})
check("...and so does the total alone, with no help from the page's script", stock(mid_of("Plain form bolt"))["value"] == 2000)
n2 = len(q("SELECT id FROM shelf_materials"))
for bad, why in (({"name": "X", "qty": "", "cost": "known", "cost_total": "20"}, "type how many yards"), ({"name": "X", "qty": "1", "cost": "unknown", "sell_yd": "1"}, "Type a price a yard before switching it on"),
                 ({"name": "X", "qty": "1", "cost": "unknown", "price_yd": "lots"}, "should be an amount like 12.50"), ({"name": "X", "qty": "1", "cost": "known", "cost_total": "free"}, "amount like 97.50")):
    r = kelly.post(ADD + "fabric", bad)
    check("the bolt screen catches a slip: " + why, r.status_code == 200 and why in text(r) and len(q("SELECT id FROM shelf_materials")) == n2, text(r)[:300])
SHOP = "/admin/shelf/{}/shop".format(sky)
kelly.post(SHOP, {"price_yd": "13", "sell_yd": "1", "price_fq": "3.75"})
check("her price and its switch can be changed later", q("SELECT price_yd, sell_yd, price_fq, sell_fq FROM shelf_materials WHERE id=?", sky)[0] == {"price_yd": 1300, "sell_yd": 1, "price_fq": 375, "sell_fq": 0})
kelly.post(SHOP, {"price_yd": "", "sell_yd": "1", "price_fq": "3.75"})
check("a switch can't go on without a price", "Type a price a yard before switching it on" in text(kelly.get("/admin/shelf/{}".format(sky)))
      and q("SELECT price_yd, sell_yd FROM shelf_materials WHERE id=?", sky)[0] == {"price_yd": 1300, "sell_yd": 1})
kelly.post(SHOP, {"price_yd": "13", "sell_yd": "1", "price_fq": "3.75", "ship_double": "1"})
pv = text(kelly.get("/fabric/{}".format(sky)))
check("a fabric can be ticked Heavy or wide, and its preview tells the shopper the fabric steps", q("SELECT ship_double FROM shelf_materials WHERE id=?", sky)[0]["ship_double"] == 1
      and "Heavy or wide: counts double for shipping" in text(kelly.get("/admin/shelf/{}".format(sky)))
      and "Shipping in the lower 48 states: up to 2 yards $7.00, over 2, up to 6 yards $13.00" in pv and "each yard counts as two" in pv, pv[:600])
kelly.post(SHOP, {"price_yd": "13", "sell_yd": "1", "price_fq": "3.75"})
check("...and unticked again", q("SELECT ship_double FROM shelf_materials WHERE id=?", sky)[0]["ship_double"] == 0 and "counts as two" not in text(kelly.get("/fabric/{}".format(sky))))
check("a shopper can't change her prices", "/admin/login" in loc(guest.post(SHOP, {"price_yd": "1", "sell_yd": "1"})) and q("SELECT price_yd FROM shelf_materials WHERE id=?", sky)[0]["price_yd"] == 1300)
kelly.post(ADD + "fabric", {"name": "Mystery bolt", "qty": "3", "cost": "unknown", "price_yd": "10", "sell_yd": "1"})
t = text(kelly.get("/admin/shelf/{}".format(mid_of("Mystery bolt"))))
check("with no cost there's no You keep (Unknown is never $0)", "No cost yet, so there’s no telling what you keep." in t and "You keep $" not in t, t[t.find("In your shop"):][:400])
check("...in the sum itself too, not only on the page", shelf.sale(1000, None, "2.9")["keeps"] is None and shelf.sale(1000, Fraction(650), "2.9")["keeps"] == 321
      and shelf.sale(None, Fraction(650), "2.9")["keeps"] is None)

kelly.post(ADD + "panel", {"name": "Barn panel", "kind": "panel", "unit": "yd", "qty": "6", "cost": "known", "cost_total": "42", "cost_by": "total", "price_pc": "14", "sell_pc": "1"})
pan = mid_of("Barn panel")
t = text(kelly.get("/admin/shelf/{}".format(pan)))
check("a panel is counted by the piece, whatever the form says", q("SELECT kind, unit FROM shelf_materials WHERE id=?", pan)[0] == {"kind": "panel", "unit": "pc"}
      and stock(pan, "pc")["qty"] == 6 and stock(pan, "pc")["value"] == 4200)
check("...with its own price and what she keeps on each, and no fat quarters", "Costs you $7.00. You keep $6.59 each." in t and "fat quarter" not in t.lower() and "A pack" in t, t[:700])
kelly.post("/admin/shelf/{}/shop".format(pan), {"price_pc": "14", "sell_pc": "1", "ship_double": "1"})
check("counted things have no Heavy or wide tick", "Heavy or wide" not in t and q("SELECT ship_double FROM shelf_materials WHERE id=?", pan)[0]["ship_double"] == 0)


def head():
    m = re.search(r"([\d,½¼¾⅛⅜⅝⅞.]+) yards? of ([\d,]+) fabrics?", text(kelly.get("/admin/shelf")))
    return m.groups() if m else None


h0 = head()
kelly.post(ADD + "batting", {"name": "Roll batting", "kind": "batting", "unit": "yd", "qty": "30", "cost": "known", "cost_total": "135", "cost_by": "total"})
bat = mid_of("Roll batting")
t = text(kelly.get("/admin/shelf/{}".format(bat)))
check("batting off a roll is kept by the yard", q("SELECT unit FROM shelf_materials WHERE id=?", bat)[0]["unit"] == "yd" and stock(bat)["qty"] == 300000 and stock(bat)["value"] == 13500)
check("...bought by the roll, never as fat quarters", "A roll" in t and "fat quarter" not in t.lower() and kelly.post("/admin/shelf/{}/cut-fq".format(bat), {"count": "2"}).status_code == 404
      and stock(bat)["qty"] == 300000 and stock(bat, "fq")["qty"] == 0, t[:600])
kelly.post("/admin/shelf/{}/buy".format(bat), {"how": "fq", "amount": "4", "total": "10", "bought_on": "2026-12-20"})
kelly.post("/admin/shelf/{}/buy".format(bat), {"how": "bolt", "count": "1", "amount": "25", "total": "100", "bought_on": "2026-12-20"})
check("a roll adds its yards, and a fat-quarter purchase of batting is refused", stock(bat)["qty"] == 550000 and stock(bat)["value"] == 23500 and stock(bat, "fq")["qty"] == 0
      and "1 roll of 25 yd" in text(kelly.get("/admin/shelf/{}".format(bat))))
check("yards of fabric on the shelf's top line doesn't count the batting", head() == h0 and h0 is not None, (h0, head()))
kelly.post(ADD + "batting", {"name": "Bag batting", "kind": "batting", "unit": "pc", "qty": "4", "cost": "known", "cost_each": "14"})
check("packaged batting can be counted instead", q("SELECT unit FROM shelf_materials WHERE name='Bag batting'")[0]["unit"] == "pc" and stock(mid_of("Bag batting"), "pc")["value"] == 5600)
check("...and the screen remembers that for the next batting", 'name="unit" value="pc" checked' in body(kelly.get(ADD + "batting")) and 'name="unit" value="pc" checked' in body(kelly.get(ADD + "notion")))
kelly.post(ADD + "notion", {"name": "Lace trim", "kind": "notion", "unit": "yd", "qty": "10 1/2", "cost": "known", "cost_each": "2"})
kelly.post(ADD + "pattern", {"name": "Yard pattern", "kind": "pattern", "unit": "yd", "qty": "3", "cost": "unknown"})
check("lace can be by the yard, and a pattern never is", q("SELECT unit FROM shelf_materials WHERE name='Lace trim'")[0]["unit"] == "yd" and stock(mid_of("Lace trim"))["qty"] == 105000
      and q("SELECT unit FROM shelf_materials WHERE name='Yard pattern'")[0]["unit"] == "pc" and stock(mid_of("Yard pattern"), "pc")["qty"] == 3)
units = {m["name"]: m["unit"] for m in kelly.get("/admin/shelf/find?q=roll+batting").get_json() + kelly.get("/admin/shelf/find?q=bolt+of+sky").get_json()
         + kelly.get("/admin/shelf/find?q=barn+panel").get_json()}
check("a recipe offers the four cuts for fabric only: batting is just yards, a panel just a count", units == {"Roll batting": "len", "Bolt of sky": "yd", "Barn panel": "pc"}, units)

sheet2 = ("Name,Type,Color,Designer,Collection,Vendor,Shelf spot,Yards,Fat quarters,Pieces,Cost per yard or piece,Cost is,Low stock at\r\n"
          "Sheet panel,Panel,,,,,,,,5,7.00,Known,\r\nSheet roll,Batting,,,,,,20,,,4.50,Known,5\r\nSheet bag,Batting,,,,,,,,3,12.00,Known,\r\n")
r = upload(sheet2)
got = {m["name"]: (m["kind"], m["unit"]) for m in q("SELECT name, kind, unit FROM shelf_materials WHERE name LIKE 'Sheet %' AND name <> 'Sheet stripe'") if m["name"] in ("Sheet panel", "Sheet roll", "Sheet bag")}
check("a spreadsheet brings in panels, and batting by the yard or by the piece", got == {"Sheet panel": ("panel", "pc"), "Sheet roll": ("batting", "yd"), "Sheet bag": ("batting", "pc")}
      and stock(mid_of("Sheet roll"))["value"] == 9000 and stock(mid_of("Sheet panel"), "pc")["value"] == 3500, (got, text(r)[:300]))
r = upload(sheet2.split("\r\n")[0] + "\r\nYard panel,Panel,,,,,,2,,,7.00,Known,\r\nBoth batting,Batting,,,,,,2,,3,7.00,Known,\r\n")
check("...and says so when a panel is given in yards, or batting both ways", "Row 2 (Yard panel)" in text(r) and "a panel is counted" in text(r) and "Row 3 (Both batting)" in text(r)
      and not q("SELECT id FROM shelf_materials WHERE name IN ('Yard panel', 'Both batting')"), text(r)[:500])

# ---------------------------------------------------------------- something new to sell: a kit, a bundle, a quilt, crochet, stickers
SELL = "/admin/sell/new"
page = body(kelly.get(SELL))
check("Add something to sell asks what it is first", "What are you selling?" in page and all('{}?what={}"'.format(SELL, w) in page for w in ("kit", "bundle", "quilt", "crochet", "other")) and 'name="price"' not in page)
check("it's in plain sight: on the Kits page, the shelf's first step, and the Back room", all(SELL in body(kelly.get(p)) for p in ("/admin/kits", "/admin/shelf/add", "/admin"))
      and "Add something to sell" in text(kelly.get("/admin/kits")) and "Kits & more" in text(kelly.get("/admin/kits")))
np = len(q("SELECT id FROM shop_products"))
r = kelly.post(SELL + "?what=kit", {"name": "Star Throw Kit", "price": "89"})
star = q("SELECT * FROM shop_products WHERE name='Star Throw Kit'")[0]
check("a new kit is saved and goes straight to its recipe", loc(r).endswith("/admin/kits/{}#add".format(star["id"])) and (star["kind"], star["shelf_kind"], star["price"], star["hidden"], star["archived"]) == ("item", "kit", 89.0, 0, 0)
      and star["stock_limit"] is None, dict(star))
t = text(kelly.get("/admin/kits/{}".format(star["id"])))
lt = text(kelly.get("/admin/kits"))
check("it's listed with the kits before it has a recipe", "Star Throw Kit No recipe yet. Tap to list what goes in one" in lt and lt.index("Quilt kits") < lt.index("Star Throw Kit")
      and ("Everything else" not in lt or lt.index("Star Throw Kit") < lt.index("Everything else")) and "What one kit costs you" in t and "No recipe yet." in t, lt[:600])
kelly.post("/admin/kits/{}/lines".format(star["id"]), {"material_id": str(bat), "cut": "fq", "count": "4", "yards": "1 1/2"})
line = q("SELECT cut, qty FROM shelf_recipe_lines WHERE product_id=?", star["id"])
check("batting goes into a kit in yards, never as fat quarters", line == [{"cut": "yd", "qty": 15000}] and "Roll batting 1½ yards at" in text(kelly.get("/admin/kits/{}".format(star["id"]))), line)
r = kelly.post(SELL + "?what=bundle", {"name": "Sky Fat Quarter Bundle", "price": "24", "ready": "5"})
bun = q("SELECT * FROM shop_products WHERE name='Sky Fat Quarter Bundle'")[0]
kelly.post("/admin/kits/{}/lines".format(bun["id"]), {"material_id": str(sky), "cut": "fq", "count": "4", "source": "yd"})
t, lt = text(kelly.get("/admin/kits/{}".format(bun["id"]))), text(kelly.get("/admin/kits"))
check("a bundle is its own kind of thing, costed from the shelf like a kit", (bun["shelf_kind"], bun["stock_limit"]) == ("bundle", 5) and "What one bundle costs you" in t and "True cost of a bundle $6.50" in t
      and "Make bundles" in t and lt.index("Bundles") < lt.index("Sky Fat Quarter Bundle"), t[:700])
check("...and has its own place on the front page", "Fabric bundles Fabrics that go together. S Sky Fat Quarter Bundle $24" in text(kelly.get("/")), text(kelly.get("/"))[:700])
kelly.post(SELL + "?what=quilt", {"name": "Log Cabin Quilt", "price": "220", "ready": "9", "flat_cost": "60"})
lc = q("SELECT * FROM shop_products WHERE name='Log Cabin Quilt'")[0]
check("a finished quilt is one of a kind", (lc["shelf_kind"], lc["one_of_a_kind"], lc["stock_limit"], lc["per_order_limit"]) == ("quilt", 1, 1, 1)
      and q("SELECT flat_cost FROM shelf_recipes WHERE product_id=?", lc["id"])[0]["flat_cost"] == 6000)
kelly.get("/admin/kits")
r = kelly.post(SELL + "?what=other", {"name": "Barn stickers", "price": "4", "ready": "20", "flat_cost": "0.50", "hidden": "1", "description": "Six to a sheet."})
st, lt = q("SELECT * FROM shop_products WHERE name='Barn stickers'")[0], text(kelly.get("/admin/kits"))
check("stickers: anything else she sells, with a count and what one costs her", loc(r).endswith("/admin/kits") and (st["shelf_kind"], st["stock_limit"], st["hidden"], st["description"]) == ("", 20, 1, "Six to a sheet.")
      and "Barn stickers Costs you $0.50, sells for $4.00" in lt and "hidden from shoppers for now" in lt, lt[:500])
kelly.post(SELL + "?what=crochet", {"name": "Market bag", "price": "18"})
mb = q("SELECT id, shelf_kind FROM shop_products WHERE name='Market bag'")[0]
check("crochet sits under Crochet on the front page, and can be bought like anything else", mb["shelf_kind"] == "crochet" and "Market bag $18" in text(kelly.get("/"))
      and kelly.post("/cart/add", {"product_id": str(mb["id"]), "qty": "1"}).status_code in (302, 303) and "Market bag" in text(kelly.get("/cart")))
np2 = len(q("SELECT id FROM shop_products"))
r = kelly.post(SELL + "?what=crochet", {"name": "", "price": "", "ready": "a few"})
check("the screen catches a missing name or price", r.status_code == 200 and "Give it a name" in text(r) and "Type the price" in text(r) and "whole number" in text(r) and len(q("SELECT id FROM shop_products")) == np2 == np + 5)
QB = q("SELECT id FROM shop_ship_profiles WHERE name='Quilt box'")[0]["id"]
kelly.post(SELL + "?what=other", {"name": "Boxed thing", "price": "30", "ship_profile_id": str(QB)})
kelly.post(SELL + "?what=other", {"name": "Odd shipping", "price": "30", "ship_profile_id": "999999"})
boxed = q("SELECT id, ship_profile_id FROM shop_products WHERE name='Boxed thing'")[0]
check("a shipping profile can be picked as a thing is added, and a made-up one is ignored", boxed["ship_profile_id"] == QB
      and q("SELECT ship_profile_id FROM shop_products WHERE name='Odd shipping'")[0]["ship_profile_id"] is None)
check("...and the shopper is charged that profile's price", "Shipping is $14 in the lower 48 states" in text(kelly.get("/p/{}".format(boxed["id"])))
      and "Shipping is $8 in the lower 48 states" in text(kelly.get("/p/{}".format(mb["id"]))), text(kelly.get("/p/{}".format(boxed["id"])))[:500])
kelly.post("/admin/kits/{}".format(mb["id"]), {"shelf_kind": "crochet", "waste": "0", "labor_minutes": "0", "ship_profile_id": str(QB)})
back = q("SELECT ship_profile_id, shelf_kind FROM shop_products WHERE id=?", mb["id"])[0]
kelly.post("/admin/kits/{}".format(mb["id"]), {"shelf_kind": "crochet", "waste": "0", "labor_minutes": "0", "ship_profile_id": ""})
check("it can be changed on the item's own page, and set back to standard", back == {"ship_profile_id": QB, "shelf_kind": "crochet"}
      and q("SELECT ship_profile_id FROM shop_products WHERE id=?", mb["id"])[0]["ship_profile_id"] is None)
kelly.post("/admin/kits/{}".format(boxed["id"]), {"shelf_kind": "", "waste": "0", "labor_minutes": "0"})
check("saving a page without the drop-down leaves the shipping alone", q("SELECT ship_profile_id FROM shop_products WHERE id=?", boxed["id"])[0]["ship_profile_id"] == QB)
np2 = len(q("SELECT id FROM shop_products"))
check("only someone signed in to her shop can add things to sell", "/admin/login" in loc(guest.post(SELL + "?what=kit", {"name": "Sneaky", "price": "1"})) and kelly.post(SELL + "?what=cake", {"name": "X", "price": "1"}).status_code == 400
      and len(q("SELECT id FROM shop_products")) == np2)
check("none of this is in Charlotte's Threads or the farm shop", emily.get(SELL).status_code == 404 and emily.get("/fabric/1").status_code == 404 and jer.get("/shop" + SELL).status_code == 404
      and jer.get("/shop/fabric/1").status_code == 404 and "Add something to sell" not in text(emily.get("/admin")) and "New product" in text(emily.get("/admin")))

print(json.dumps({"database": "postgres" if os.environ.get("DATABASE_URL") else "sqlite", "passed": len(results) - len(failures),
                  "total": len(results), "failures": failures}, indent=1))
sys.exit(1 if failures else 0)
