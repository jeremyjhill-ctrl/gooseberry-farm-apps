"""Farm shop check: builds a catalog the way Staci would, sells a pass bundle, then uses the pass
to book playdates (online) and for walk-ins (at the gate), and checks every guard rail.

    python tests/shop_test.py            # SQLite, like the Mac
    DATABASE_URL=... python tests/shop_test.py   # Postgres, like the live server

Uses a brand-new throwaway database every run.
"""
import datetime as dt
import json
import os
import re
import sqlite3
import sys
import tempfile
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
os.environ["FARM_TEST_MODE"] = "1"
work = tempfile.mkdtemp(prefix="shop-test-")
os.environ["PLAYDATE_DB"] = os.path.join(work, "playdates.db")
os.environ["FARM_DATA_DIR"] = work
os.environ.setdefault("ADMIN_PASSWORD", "playdate")
if os.environ.get("DATABASE_URL"):
    os.environ["FARM_DB_NAME"] = "shoptest_" + os.path.basename(work).replace("-", "_").lower()
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "playdates"))

import wsgi  # noqa: E402
import dbcompat  # noqa: E402
from werkzeug.test import Client  # noqa: E402

c = Client(wsgi.application)          # the farm (logged in to both admins)
guest = Client(wsgi.application)      # a customer
results, failures = [], []


def real_orders():
    """Treat every order so far as real (as if paid with a live Stripe key)."""
    c_ = dbcompat.connect(os.environ["PLAYDATE_DB"], isolation_level=None)
    c_.execute("UPDATE shop_orders SET test=0")
    c_.close()


def check(name, ok, detail=""):
    results.append({"step": name, "ok": bool(ok)})
    if not ok:
        failures.append("{}: {}".format(name, detail))


def q(sql, *args):
    con = dbcompat.connect(os.environ["PLAYDATE_DB"])
    con.row_factory = sqlite3.Row
    out = [dict(r) for r in con.execute(sql, args)]
    con.close()
    return out


def body(r):
    return r.get_data(as_text=True)


def loc(r):
    return r.headers.get("Location", "")


def left(pass_code, credit_type_id):
    pid = q("SELECT id FROM shop_passes WHERE code=?", pass_code)[0]["id"]
    issued = sum(x["qty"] for x in q("SELECT qty FROM shop_pass_credits WHERE pass_id=? AND credit_type_id=?", pid, credit_type_id))
    used = sum(x["qty"] for x in q("SELECT qty FROM shop_pass_uses WHERE pass_id=? AND credit_type_id=?", pid, credit_type_id))
    return issued - used


def open_slot(client, tickets):
    html = body(client.get("/book?tickets={}".format(tickets)))
    for m in re.finditer(r'name="date" value="([^"]+)"><input type="hidden" name="start" value="([^"]+)">.*?<button class="slot"([^>]*)>', html, re.S):
        if "disabled" not in m.group(3):
            return m.group(1), m.group(2)
    return None, None


def hold(client, tickets, used=set()):
    """Hold the first free arrival time (skipping ones this test already used)."""
    html = body(client.get("/book?tickets={}".format(tickets)))
    for m in re.finditer(r'name="date" value="([^"]+)"><input type="hidden" name="start" value="([^"]+)">.*?<button class="slot"([^>]*)>', html, re.S):
        if "disabled" in m.group(3) or (m.group(1), m.group(2)) in used:
            continue
        used.add((m.group(1), m.group(2)))
        r = client.post("/book/hold", data={"date": m.group(1), "start": m.group(2), "tickets": tickets, "under2": 0})
        if "/checkout/" in loc(r):
            return loc(r).rstrip("/").split("/")[-1]
    return None


def details(client, code):
    return client.post("/checkout/" + code, data={"name": "Pass Family", "email": "pass@example.com", "phone": "4175550100", "agree": "on"})


# ---------------------------------------------------------------- Staci logs in and builds the catalog
r = c.get("/shop/admin")
check("admin needs a login", r.status_code == 302 and "/shop/admin/login" in loc(r), loc(r))
r = c.post("/shop/admin/login?next=/shop/admin/products", data={"password": "nope"})
check("wrong password refused", "That password didn" in body(r))
r = c.post("/shop/admin/login?next=/shop/admin/products", data={"password": "playdate"})
check("login returns to the shop page asked for", loc(r).endswith("/shop/admin/products"), loc(r))
c.post("/admin/login", data={"password": "playdate"})  # playdate admin too (to cancel a booking later)
check("a new shop starts hidden from customers", "The shop is closed" in body(guest.get("/shop/")))
c.post("/shop/admin/visibility", data={"which": "shop", "hidden": "0"})
check("Staci opens the shop", "The shop is closed" not in body(guest.get("/shop/")))

types = q("SELECT * FROM shop_credit_types ORDER BY id")
check("starter credit types exist", [t["booking_role"] for t in types] == ["package", "person"], types)
PLAY, EXTRA = types[0]["id"], types[1]["id"]
c.post("/shop/admin/credits", data={"name": "Flower picking (1 bucket)", "value": "15", "booking_role": "", "at_farm": "on",
                                    "available": "on", "unavailable_note": "Flower season is over"})
FLOWER = q("SELECT id FROM shop_credit_types WHERE name LIKE 'Flower%'")[0]["id"]
check("new credit type saved", FLOWER > 0)

c.post("/shop/admin/pages", data={"title": "Black Friday 2026", "intro": "Pre-buy next spring and save.", "starts_at": "", "ends_at": "", "hidden": "on"})
page = q("SELECT * FROM shop_pages")[0]
check("sale page starts hidden", page["hidden"] == 1 and page["slug"] == "black-friday-2026", page)
r = guest.get("/shop/s/black-friday-2026")
check("hidden sale page not public", r.status_code == 404)
c.post("/shop/admin/pages/{}/toggle".format(page["id"]))
check("sale page shown", q("SELECT hidden FROM shop_pages")[0]["hidden"] == 0)

r = c.post("/shop/admin/products/new?kind=pass", data={
    "name": "Spring Family Pass", "price": "120", "value_price": "150", "stock_limit": "3", "page_id": str(page["id"]),
    "cq_0": "2", "ct_0": str(PLAY), "cq_1": "10", "ct_1": str(EXTRA), "cq_2": "1", "ct_2": str(FLOWER),
    "season_label": "Good during the 2027 season", "valid_until": "2027-12-31", "taxable": "on",
    "terms": "Flower picking depends on the weather.", "hidden": "on", "photo_data": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="})
check("pass bundle saved", r.status_code == 302, body(r)[-400:])
bundle = q("SELECT * FROM shop_products WHERE name='Spring Family Pass'")[0]
check("bundle credits saved", sorted((x["credit_type_id"], x["qty"]) for x in q("SELECT * FROM shop_product_credits WHERE product_id=?", bundle["id"]))
      == sorted([(PLAY, 2), (EXTRA, 10), (FLOWER, 1)]))
check("photo saved", bool(bundle["photo"]) and guest.get("/shop/photos/" + bundle["photo"]).status_code == 200, bundle["photo"])
r = c.post("/shop/admin/products/new?kind=pass", data={"name": "Empty pass", "price": "10"})
check("pass without credits refused", r.status_code == 200 and "at least one credit" in body(r))
c.post("/shop/admin/products/new?kind=item", data={"name": "The Preserver's Garden", "price": "30", "can_ship": "1", "taxable": "on", "hidden": "on"})
book = q("SELECT * FROM shop_products WHERE name LIKE 'The Preserver%'")[0]
check("new products start hidden", book["hidden"] == 1)
r = guest.get("/shop/p/{}".format(book["id"]))
check("hidden product not public", r.status_code == 404)
for pid in (bundle["id"], book["id"]):
    if q("SELECT hidden FROM shop_products WHERE id=?", pid)[0]["hidden"]:
        c.post("/shop/admin/products/{}/toggle".format(pid))
r = guest.get("/shop/")
check("shop home lists the sale page and the book", "Black Friday 2026" in body(r) and "Preserver" in body(r))
r = guest.get("/shop/p/{}".format(bundle["id"]))
check("bundle page shows what's included and the value", "2 × Playdate" in body(r) and "$150 value" in body(r) and "Add to cart" in body(r))

# ---------------------------------------------------------------- a customer buys
def add_pass(client, pid, **kw):
    """Passes go in the cart one at a time (Nov 26, 2026); who each is for is asked at checkout."""
    data = {"product_id": pid}
    data.update(kw)
    return client.post("/shop/cart/add", data=data)


def owners(client, gifts=()):
    """Checkout fields saying who each pass in the cart is for: the names in `gifts` in cart order, then "me"."""
    keys = re.findall(r'name="qty_(\d+:[0-9a-f]{8})"', body(client.get("/shop/cart")))
    out = {}
    for i, k in enumerate(keys):
        g = gifts[i] if i < len(gifts) else ""
        out.update({"owner_" + k: "gift" if g else "me", "gift_" + k: g})
    return out


h = body(guest.get("/shop/p/{}".format(bundle["id"])))
check("pass page is just Add to cart: no 'How many', no who-it's-for (asked once, at checkout)",
      'name="qty"' not in h and 'name="owner"' not in h and "Who is this pass for" not in h and "Add it to your cart once for each pass" in h
      and "Choose “Someone else” at checkout" in h)
add_pass(guest, bundle["id"])
guest.post("/shop/cart/add", data={"product_id": book["id"], "qty": 1})
check("the cart doesn't claim who a pass is for before checkout", "For you" not in body(guest.get("/shop/cart")))
r = guest.get("/shop/checkout")
check("checkout is one order form: buyer, who the pass is for, shipping, order, terms",
      [x in body(r) for x in ("Your information", "Who the pass is for", "Someone else (a gift)", "Ship to", "Your order", "Terms")] == [True] * 6
      and body(r).index("Your information") < body(r).index("Who the pass is for") < body(r).index("Terms"))
check("checkout asks for the gift name exactly as it should appear", "Type it exactly as it should appear on the pass and gift card" in body(r))
check("checkout says passes go to the buyer, not the gift recipient", "emailed to you (not to the person you" in body(r))
check("neither Me nor Someone else is picked for you", not re.search(r'name="owner_[^"]+" value="(me|gift)" required checked', body(r)))
r = guest.post("/shop/checkout", data={"phone": "4175550100", "name": "Ann Buyer", "email": "ann@example.com"})
check("terms, address and who the pass is for are required", "agree to the terms" in body(r) and "shipping address" in body(r)
      and "choose who the Spring Family Pass is for" in body(r))
r = guest.post("/shop/checkout", data={"phone": "4175550100", "name": "Ann Buyer", "email": "ann@example.com", "agree": "on",
                                       **owners(guest, ["The Miller family"]),
                                       "ship_line1": "1 Main St", "ship_city": "Topeka", "ship_state": "ks", "ship_zip": "66601"})
check("order created", "/shop/pay/" in loc(r), loc(r))
ocode = loc(r).rstrip("/").split("/")[-1]
o = q("SELECT * FROM shop_orders WHERE code=?", ocode)[0]
rate = json.loads(q("SELECT value FROM settings WHERE key='tax_rate'")[0]["value"])
check("out-of-state book not taxed; pass taxed; flat shipping", o["subtotal"] == 150 and o["shipping"] == 6 and o["tax"] == round(120 * rate / 100, 2), o)
check("terms saved with the order", "2027 season" in (o["agreed_terms"] or "") and "weather" in (o["agreed_terms"] or ""))
r = guest.post("/shop/pay/" + ocode, data={"card": "4000 0000 0000 0002"})
check("declined card refused", "declined" in body(r) and q("SELECT status FROM shop_orders WHERE code=?", ocode)[0]["status"] == "pending")
r = guest.post("/shop/pay/" + ocode, data={"card": "4242 4242 4242 4242"})
check("payment goes through", "/shop/order/" in loc(r), loc(r))
passes = q("SELECT * FROM shop_passes WHERE order_id=?", o["id"])
check("one pass made", len(passes) == 1 and passes[0]["gift_for"] == "The Miller family" and passes[0]["valid_until"] == "2027-12-31", passes)
P = passes[0]["code"]
check("pass has the bundle's credits", left(P, PLAY) == 2 and left(P, EXTRA) == 10 and left(P, FLOWER) == 1)
check("receipt email queued with the pass link", any("/shop/pass/" + P in x["body"] for x in q("SELECT body FROM outbox WHERE recipient='ann@example.com'")))
r = guest.get("/shop/order/" + ocode)
check("order page links the pass", "/shop/pass/" + P in body(r))
r = guest.get("/shop/pass/" + P)
check("pass page shows QR and credits", "<svg" in body(r) and "Playdate" in body(r) and "Book a playdate with this pass" in body(r))
check("guests don't see staff buttons", "Farm use" not in body(r))
check("printable certificate", guest.get("/shop/pass/{}/print".format(P)).status_code == 200)
check("pass link works with the dash", guest.get("/shop/pass/{}-{}".format(P[:4], P[4:])).status_code == 302)

# ---------------------------------------------------------------- gift cards to print (Nov 26, 2026)
CARD = "/shop/pass/{}/card".format(P)
h = body(guest.get("/shop/order/" + ocode))
check("order page offers one gift card for a gift pass", "Print a gift card for The Miller family" in h and 'href="{}"'.format(CARD) in h
      and "/card/folded" not in h and "Folded" not in h)
h = body(guest.get(CARD))
check("gift card: To and From filled in, real QR and code, what's included",
      'data-fill="to" value="The Miller family"' in h and 'data-fill="from" value="Ann Buyer"' in h and "<svg" in h
      and P[:4] in h and "2 × Playdate" in h and "A gift for you" in h and "cut along the dashed line" in h)
check("only the flat card now (the folded one was dropped)", "Fold it in half" not in h and "Folded card" not in h and 'class="sheet flat"' in h)
check("gift card has no greeting printed (Jeremy's choice)", "Merry Christmas" not in h)
check("old folded and flat card links open the one card", all(loc(guest.get("/shop/pass/{}/card/{}".format(P, st))).endswith(CARD) for st in ("folded", "flat")))
check("an unknown card style is not found", guest.get("/shop/pass/{}/card/poster".format(P)).status_code == 404)
check("pass page links the gift card", 'href="{}"'.format(CARD) in body(guest.get("/shop/pass/" + P)))
mail = " ".join(x["body"] for x in q("SELECT body FROM outbox WHERE recipient='ann@example.com'"))
check("receipt links the gift card for each gift pass", "Print a gift card for The Miller family: " in mail and CARD + "\n" in mail + "\n", mail[:1500])


# Staci's own picture on the front (Nov 26, 2026)
PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
LAMB = 'viewBox="0 0 220 170"'
check("cards start with the drawn lamb", body(guest.get(CARD)).count(LAMB) == 1)
guest.post("/shop/admin/settings/gift-card", data={"photo_data": PNG})
check("only staff can change the gift card picture", not q("SELECT value FROM shop_settings WHERE key='gift_card_photo'")
      or json.loads(q("SELECT value FROM shop_settings WHERE key='gift_card_photo'")[0]["value"]) == "")
check("staff see a sample card; customers don't", "Sample card" in body(c.get("/shop/admin/gift-card-sample"))
      and "Sample card" not in body(guest.get("/shop/admin/gift-card-sample")))
c.post("/shop/admin/settings/gift-card", data={"photo_data": PNG})
pic = json.loads(q("SELECT value FROM shop_settings WHERE key='gift_card_photo'")[0]["value"])
hl = body(guest.get(CARD))
check("Staci's picture replaces the lamb on the gift card", pic and 'class="coverphoto" src="/shop/photos/{}"'.format(pic) in hl
      and hl.count(LAMB) == 0, (pic, hl.count(LAMB)))
check("the picture is served", guest.get("/shop/photos/" + pic).status_code == 200)
check("settings page shows the current picture", "/shop/photos/" + pic in body(c.get("/shop/admin/settings")))
# The shipping notice (Dec 14, 2026)
FNOTE = "Holiday orders ship after January 2."
check("the farm's Settings has the shipping notice", 'id="notice"' in body(c.get("/shop/admin/settings")))
c.post("/shop/admin/settings/notice", data={"ship_notice_on": "1", "ship_notice": FNOTE, "ship_notice_until": "2099-01-01"})
check("it shows on the farm's shop and its sample receipt", FNOTE in body(c.get("/shop/")) and FNOTE in body(c.get("/shop/admin/receipt-sample")))
check("not on the booking page", FNOTE not in body(c.get("/book")))
c.post("/shop/admin/settings/notice", data={"ship_notice": FNOTE, "ship_notice_until": "2099-01-01"})
check("and unticking it takes it off", FNOTE not in body(c.get("/shop/")))
r = c.post("/shop/admin/settings/gift-card", data={"photo_data": ""}, follow_redirects=True)
check("saving with no photo chosen says so and keeps the picture", "Choose a photo first" in body(r)
      and json.loads(q("SELECT value FROM shop_settings WHERE key='gift_card_photo'")[0]["value"]) == pic)
c.post("/shop/admin/settings/gift-card", data={"remove": "1"})
check("going back to the lamb", body(guest.get(CARD)).count(LAMB) == 1
      and 'class="coverphoto"' not in body(guest.get(CARD)))
# ---------------------------------------------------------------- two passes, two people, one checkout
c.post("/shop/admin/products/new?kind=pass", data={"name": "Duo pass", "price": "20", "cq_0": "1", "ct_0": str(PLAY),
                                                   "season_label": "Good in 2027"})
DUO = q("SELECT id FROM shop_products WHERE name='Duo pass'")[0]["id"]
rem = Client(wsgi.application)
add_pass(rem, DUO)
k = re.findall(r'name="qty_({}:[0-9a-f]{{8}})"'.format(DUO), body(rem.get("/shop/cart")))[0]
rem.post("/shop/cart/update", data={"qty_" + k: "3"})
check("a pass line can't be turned into several", body(rem.get("/shop/cart")).count(">Remove</button>") == 1
      and "$20" in body(rem.get("/shop/cart")) and "$60" not in body(rem.get("/shop/cart")))
rem.post("/shop/cart/update", data={"qty_" + k: "0"})
check("Remove takes a pass out of the cart", "Your cart is empty" in body(rem.get("/shop/cart")))
duo = Client(wsgi.application)
add_pass(duo, DUO)
add_pass(duo, DUO)
h = body(duo.get("/shop/cart"))
keys = re.findall(r'name="qty_({}:[0-9a-f]{{8}})"'.format(DUO), h)
check("each pass is its own cart line with a Remove button", len(keys) == 2 and h.count(">Remove</button>") == 2, keys)
r = duo.post("/shop/checkout", data={"phone": "4175550100", "name": "Dee Duo", "email": "dee@example.com", "agree": "on",
                                     "owner_" + keys[0]: "gift", "gift_" + keys[0]: "",
                                     "owner_" + keys[1]: "gift", "gift_" + keys[1]: "Uncle Ray"})
check("a gift left without a name at checkout is caught", "name of the person getting" in body(r) and "/shop/pay/" not in loc(r))
check("two of the same pass: its terms show once", body(r).count("Duo pass: Good in 2027") == 1, body(r).count("Duo pass: Good in 2027"))
r = duo.post("/shop/checkout", data={"phone": "4175550100", "name": "Dee Duo", "email": "dee@example.com", "agree": "on",
                                     "owner_" + keys[0]: "me", "gift_" + keys[0]: "",
                                     "owner_" + keys[1]: "gift", "gift_" + keys[1]: "Uncle Ray"})
dcode = loc(r).rstrip("/").split("/")[-1]
duo.post("/shop/pay/" + dcode, data={"card": "4242 4242 4242 4242"})
made = q("SELECT p.gift_for, p.holder FROM shop_passes p JOIN shop_orders o ON o.id = p.order_id WHERE o.code=? ORDER BY p.id", dcode)
check("owners changed at checkout are what the passes get", sorted(m["gift_for"] for m in made) == ["", "Uncle Ray"]
      and all(m["holder"] == "Dee Duo" for m in made), made)

# stock limit: 3 bundles; one sold
guest2 = Client(wsgi.application)
for _ in range(3):
    add_pass(guest2, bundle["id"], qty=5)
r = guest2.get("/shop/cart")
check("passes go in one per line, capped at what's left", body(r).count(">Remove</button>") == 2 and 'name="qty_{}"'.format(bundle["id"]) not in body(r),
      body(r).count("For you"))

# ---------------------------------------------------------------- an item the buyer can have shipped or pick up
check("bundle page says electronic delivery", "Electronic delivery" in body(guest.get("/shop/p/{}".format(bundle["id"]))))
c.post("/shop/admin/products/new?kind=item", data={"name": "Signed copy", "price": "35", "can_ship": "1", "can_pickup": "1", "taxable": "on"})
signed = q("SELECT * FROM shop_products WHERE name='Signed copy'")[0]
check("ship + pick up boxes save as 'both'", signed["fulfillment"] == "both", signed["fulfillment"])
r = c.get("/shop/admin/products/{}".format(signed["id"]))
check("edit form shows both boxes ticked", body(r).count("checked>") >= 2 and 'name="can_ship" value="1" checked' in body(r)
      and 'name="can_pickup" value="1" checked' in body(r))
check("products list says ships or pick up", "Ships or pick up" in body(c.get("/shop/admin/products")))
check("product page offers both", "pick it up at the farm for free" in body(guest.get("/shop/p/{}".format(signed["id"]))))


def card_of(page, pid):
    """The product's card on a shop page (from its link to the end of the card)."""
    start = page.find('href="/shop/p/{}"'.format(pid))
    return page[start:page.find("</a>", start)] if start >= 0 else ""


home = body(c.get("/shop/"))
check("card tags an item that ships or picks up", "Shipping available" in card_of(home, signed["id"]) and "Farm pickup" in card_of(home, signed["id"]),
      card_of(home, signed["id"])[-400:])
check("card tags a pass as neither", "Shipping available" not in card_of(home, bundle["id"]) and "Farm pickup" not in card_of(home, bundle["id"])
      and "Electronic delivery" in card_of(home, bundle["id"]))
g3 = Client(wsgi.application)
g3.post("/shop/cart/add", data={"product_id": signed["id"], "qty": 1})
check("cart explains the choice", "or free if you pick it up" in body(g3.get("/shop/cart")))
r = g3.get("/shop/checkout")
check("checkout asks ship or pick up", 'name="how" value="ship"' in body(r) and 'name="how" value="pickup"' in body(r) and 'id="shipto"' in body(r))
r = g3.post("/shop/checkout", data={"phone": "4175550100", "name": "Pat Pickup", "email": "pat@example.com", "agree": "on"})
check("the choice is required", "how you&#39;d like to get your order" in body(r), body(r)[:500])
r = g3.post("/shop/checkout", data={"name": "Pat Pickup", "email": "pat@example.com", "agree": "on", "how": "pickup", "ship_line1": "half typed"})
check("picking up needs a mobile number (we text when it's ready)", "/shop/pay/" not in loc(r) and "text you when it" in body(r), body(r)[:300])
r = g3.post("/shop/checkout", data={"name": "Pat Pickup", "email": "pat@example.com", "phone": "417-555-0144", "agree": "on", "how": "pickup",
                                    "ship_line1": "half typed"})
check("pickup order needs no address", "/shop/pay/" in loc(r), body(r)[:300])
po = q("SELECT * FROM shop_orders WHERE code=?", loc(r).rstrip("/").split("/")[-1])[0]
check("pickup: no shipping, Missouri tax, no address kept", po["shipping"] == 0 and po["tax"] == round(35 * rate / 100, 2) and not po["ship_line1"], po)
check("pickup: line marked pick up", q("SELECT fulfillment FROM shop_order_lines WHERE order_id=?", po["id"])[0]["fulfillment"] == "pickup")
g3.post("/shop/pay/" + po["code"], data={"card": "4242 4242 4242 4242"})
g4 = Client(wsgi.application)
g4.post("/shop/cart/add", data={"product_id": signed["id"], "qty": 1})
r = g4.post("/shop/checkout", data={"phone": "4175550100", "name": "Sam Ship", "email": "sam@example.com", "agree": "on", "how": "ship"})
check("ship choice needs the address", "shipping address" in body(r) and 'value="ship" required checked' in body(r))
r = g4.post("/shop/checkout", data={"phone": "4175550100", "name": "Sam Ship", "email": "sam@example.com", "agree": "on", "how": "ship",
                                    "ship_line1": "2 Elm", "ship_city": "Tulsa", "ship_state": "OK", "ship_zip": "74101"})
so = q("SELECT * FROM shop_orders WHERE code=?", loc(r).rstrip("/").split("/")[-1])[0]
check("ship: flat shipping, no tax out of state", so["shipping"] == 6 and so["tax"] == 0 and so["ship_state"] == "OK", so)
check("ship: line marked ship", q("SELECT fulfillment FROM shop_order_lines WHERE order_id=?", so["id"])[0]["fulfillment"] == "ship")
g4.post("/shop/pay/" + so["code"], data={"card": "4242 4242 4242 4242"})
# ---------------------------------------------------------------- questions for the buyer (e.g. how to inscribe a book)
c.post("/shop/admin/products/new?kind=item", data={"name": "Inscribed book", "price": "30", "can_pickup": "1", "per_order_limit": "3",
       "q_label_0": "How would you like it inscribed?", "q_long_0": "1", "q_req_0": "1",
       "q_label_1": "Anything else we should know?", "q_long_1": "0", "q_label_2": ""}, content_type="multipart/form-data")
ib = q("SELECT * FROM shop_products WHERE name='Inscribed book'")[0]
ibcard = card_of(body(c.get("/shop/")), ib["id"])
check("card tags a pickup-only item as farm pickup only", "Farm pickup" in ibcard and "Shipping available" not in ibcard, ibcard[-300:])
qs = json.loads(ib["custom_fields"])
check("questions save", [x["label"] for x in qs] == ["How would you like it inscribed?", "Anything else we should know?"]
      and qs[0]["long"] and qs[0]["required"] and not qs[1]["long"] and not qs[1]["required"], qs)
h = body(c.get("/shop/admin/products/{}".format(ib["id"])))
check("product form shows the saved questions", 'value="How would you like it inscribed?"' in h and 'name="q_label_2"' in h)
h = body(guest.get("/shop/p/{}".format(ib["id"])))
check("product page asks the questions", "How would you like it inscribed?" in h and '<textarea name="answer_0" rows="3" maxlength="500" required>' in h
      and "<span>Anything else we should know? <span class=\"muted\"" in h)
g5 = Client(wsgi.application)
r = g5.post("/shop/cart/add", data={"product_id": ib["id"], "qty": 1, "answer_0": "  "})
check("a required answer can't be skipped", "/shop/p/{}".format(ib["id"]) in loc(r) and not q("SELECT 1 AS x FROM shop_order_lines WHERE name='Inscribed book'"))
g5.post("/shop/cart/add", data={"product_id": ib["id"], "qty": 1, "answer_0": "To Sam,\nHappy canning! - Jeremy"})
g5.post("/shop/cart/add", data={"product_id": ib["id"], "qty": 2, "answer_0": "To Pat", "answer_1": "It's a gift"})
h = body(g5.get("/shop/cart"))
check("different answers are separate cart lines", h.count('name="qty_{}:'.format(ib["id"])) == 2 and "Happy canning!" in h and "To Pat" in h and "It&#39;s a gift" in h)
r = g5.post("/shop/cart/add", data={"product_id": ib["id"], "qty": 1, "answer_0": "To Lee"})
check("per-order limit counts every line of the item", "as many Inscribed book" in body(g5.get(loc(r))) and "To Lee" not in body(g5.get("/shop/cart")))
g5.post("/shop/cart/add", data={"product_id": ib["id"], "qty": 1, "answer_0": "To Pat", "answer_1": "It's a gift"})
check("same answers add to the same line", body(g5.get("/shop/cart")).count("To Pat") == 1)
r = g5.post("/shop/checkout", data={"phone": "4175550100", "name": "Ann Answers", "email": "ann@example.com", "agree": "on"})
oc = loc(r).rstrip("/").split("/")[-1]
ol = q("SELECT l.* FROM shop_order_lines l JOIN shop_orders o ON o.id=l.order_id WHERE o.code=? ORDER BY l.id", oc)
by_qty = {x["qty"]: json.loads(x["answers"]) for x in ol}
check("each line keeps its answers on the order", len(ol) == 2 and [answer["a"] for answer in by_qty.get(1, [])] == ["To Sam,\nHappy canning! - Jeremy"]
      and by_qty.get(2) == [{"q": "How would you like it inscribed?", "a": "To Pat"}, {"q": "Anything else we should know?", "a": "It's a gift"}], ol)
g5.post("/shop/pay/" + oc, data={"card": "4242 4242 4242 4242"})
h = body(g5.get("/shop/order/" + oc))
check("receipt page shows the answers", "Happy canning!" in h and "To Pat" in h)
mail = q("SELECT body FROM outbox WHERE recipient='ann@example.com' ORDER BY id DESC")
check("receipt email shows the answers", mail and "How would you like it inscribed?: To Pat" in mail[0]["body"], mail[:1])
oid = q("SELECT id FROM shop_orders WHERE code=?", oc)[0]["id"]
check("admin order page shows the answers", "Happy canning!" in body(c.get("/shop/admin/orders/" + oc)))
real_orders()  # (these checks are about real orders; with no live Stripe key every order is a test)
check("orders spreadsheet has the answers", "How would you like it inscribed?: To Pat | Anything else we should know?: It's a gift" in body(c.get("/shop/admin/orders.csv")))
c.post("/shop/admin/products/{}".format(ib["id"]), data={"name": "Inscribed book", "price": "30", "can_pickup": "1", "q_label_0": ""},
       content_type="multipart/form-data")
check("questions can be turned off", q("SELECT custom_fields FROM shop_products WHERE id=?", ib["id"])[0]["custom_fields"] == ""
      and "answer_0" not in body(guest.get("/shop/p/{}".format(ib["id"]))))

# ---------------------------------------------------------------- one of a kind (e.g. a custom embroidered hat)
c.post("/shop/admin/products/new?kind=item", data={"name": "Embroidered hat", "price": "40", "can_pickup": "1", "one_of_a_kind": "1",
       "stock_limit": "5", "per_order_limit": "3"}, content_type="multipart/form-data")
hat = q("SELECT * FROM shop_products WHERE name='Embroidered hat'")[0]
check("one of a kind means exactly one, one per order", hat["one_of_a_kind"] == 1 and hat["stock_limit"] == 1 and hat["per_order_limit"] == 1, hat)
h = body(guest.get("/shop/"))
card = h[h.find("Embroidered hat") - 1500:h.find("Embroidered hat") + 800]
check("card says One of a kind, not Only 1 left", "One of a kind" in card and "Only 1 left" not in card)
h = body(guest.get("/shop/p/{}".format(hat["id"])))
check("product page: no quantity box, the tag, and a note", '<input type="hidden" name="qty" value="1">' in h and 'name="qty">' not in h
      and "One of a kind" in h and "Once it's sold, it's gone." in h)
check("product form shows it ticked", 'id="one_of_a_kind" checked' in body(c.get("/shop/admin/products/{}".format(hat["id"]))))
check("products list tags it", "One of a kind" in body(c.get("/shop/admin/products")))
g6 = Client(wsgi.application)
g6.post("/shop/cart/add", data={"product_id": hat["id"], "qty": 3})
h = body(g6.get("/shop/cart"))
check("can only put one in the cart", '<option value="1" selected>1</option>' in h and '<option value="2"' not in h)
g6.post("/shop/cart/update", data={"qty_{}".format(hat["id"]): "4"})
check("cart can't be bumped past one", "<option value=\"1\" selected>1</option>" in body(g6.get("/shop/cart")))
r = g6.post("/shop/checkout", data={"phone": "4175550100", "name": "Hat Fan", "email": "hat@example.com", "agree": "on"})
g6.post("/shop/pay/" + loc(r).rstrip("/").split("/")[-1], data={"card": "4242 4242 4242 4242"})
h = body(guest.get("/shop/"))
card = h[h.find("Embroidered hat") - 1500:h.find("Embroidered hat") + 800]
check("once bought, the card says Sold", ">Sold<" in card and "Sold out" not in card)
check("once bought, the page says it's been sold", "This one has been sold." in body(guest.get("/shop/p/{}".format(hat["id"]))))
c.post("/shop/admin/products/new?kind=pass", data={"name": "Unique pass test", "price": "5", "one_of_a_kind": "1", "cq_0": "1", "ct_0": str(PLAY)}, content_type="multipart/form-data")
check("passes ignore one of a kind", q("SELECT one_of_a_kind FROM shop_products WHERE name='Unique pass test'")[0]["one_of_a_kind"] == 0)

import farm_build
check("build number at the bottom of shop pages", "Build {}".format(farm_build.build()) in body(guest.get("/shop/")) and "buildtag" in body(c.get("/shop/admin")))
check("build number at the bottom of playdate pages", "buildtag" in body(Client(wsgi.application).get("/book")) and "buildtag" in body(Client(wsgi.application).get("/account/login")))
os.environ["RENDER_GIT_COMMIT"] = "300a131f0e9d8c7b6a5"
check("on Render it shows the deployed commit", "Build 300a131<" in body(guest.get("/shop/")))
os.environ.pop("RENDER_GIT_COMMIT")
import base64 as _b64
big_photo = "data:image/jpeg;base64," + _b64.b64encode(os.urandom(1200000)).decode()  # a 1.6 MB photo, bigger than the old 500 KB limit
r = c.post("/shop/admin/products/new?kind=item", data={"name": "Big photo book", "price": "30", "can_ship": "1", "photo_data": big_photo}, content_type="multipart/form-data")
big = q("SELECT * FROM shop_products WHERE name='Big photo book'")
check("product with a full-size photo saves", r.status_code == 302 and big and big[0]["photo"], (r.status_code, body(r)[:200]))
bid = big[0]["id"] if big else 0
bigcard = card_of(body(c.get("/shop/")), bid)
check("card tags a ship-only item as shipping only", "Shipping available" in bigcard and "Farm pickup" not in bigcard, bigcard[-300:])
r = c.post("/shop/admin/products/{}".format(bid), data={"name": "Big photo book", "price": "30", "can_ship": "1",
           "photo_fit": "whole", "photo_x": "20", "photo_y": "80", "photo_zoom": "2"}, content_type="multipart/form-data")
pv = json.loads(q("SELECT photo_view FROM shop_products WHERE id=?", bid)[0]["photo_view"] or "{}")
check("photo settings save", pv == {"fit": "whole", "x": 20.0, "y": 80.0, "zoom": 2.0}, pv)
check("photo kept when only settings change", q("SELECT photo FROM shop_products WHERE id=?", bid)[0]["photo"] == big[0]["photo"])
h = body(guest.get("/shop/p/{}".format(bid)))
check("whole photo shows uncropped on the product page", "object-fit:contain" in h and 'class="ph whole"' in h)
c.post("/shop/admin/products/{}".format(bid), data={"name": "Big photo book", "price": "30", "can_ship": "1",
       "photo_fit": "fill", "photo_x": "-40", "photo_y": "300", "photo_zoom": "9"}, content_type="multipart/form-data")
pv = json.loads(q("SELECT photo_view FROM shop_products WHERE id=?", bid)[0]["photo_view"])
check("photo settings kept in range", pv == {"fit": "fill", "x": 0.0, "y": 100.0, "zoom": 4.0}, pv)
h = body(guest.get("/shop/"))
check("shop cards use the photo settings", "object-position:0.0% 100.0%" in h and "scale(4.0)" in h)
h = body(c.get("/shop/admin/products/{}".format(bid)))
check("photo editor shows on the product form", 'id="photo_box"' in h and 'name="photo_zoom"' in h and 'id="photo_rotate"' in h)
r = c.post("/shop/admin/products/new?kind=item", data={"name": "Huge", "price": "1", "photo_data": "x" * (13 * 1024 * 1024)}, content_type="multipart/form-data")
check("an over-the-limit save gets a friendly message", r.status_code == 413 and "too big to save" in body(r) and not q("SELECT 1 AS x FROM shop_products WHERE name='Huge'"))
c.post("/shop/admin/products/new?kind=item", data={"name": "Farm sponsorship", "price": "25"})
spon = q("SELECT * FROM shop_products WHERE name='Farm sponsorship'")[0]
check("no boxes = electronic delivery", spon["fulfillment"] == "none" and "Electronic delivery" in body(guest.get("/shop/p/{}".format(spon["id"]))))

# ---------------------------------------------------------------- the pass books a playdate online (7 people)
b1 = hold(guest, 7)
check("held a time for 7", bool(b1))
r = guest.post("/checkout/{}/pass".format(b1), data={"pass_code": P[:4].lower() + "-" + P[4:].lower()})
r = guest.get("/checkout/" + b1)
check("checkout shows the pass covering it all", "Pass {}-{}".format(P[:4], P[4:]) in body(r) and "−$90" in body(r), re.findall(r"−\$[\d.]+", body(r)))
details(guest, b1)
r = guest.get("/pay/" + b1)
check("nothing to pay: no card asked", "Confirm my booking" in body(r) and 'name="card"' not in body(r))
r = guest.post("/pay/" + b1, data={})
check("booked with the pass", "/done/" in loc(r), loc(r))
bk1 = q("SELECT * FROM bookings WHERE code=?", b1)[0]
pay1 = q("SELECT * FROM payments WHERE booking_id=?", bk1["id"])
check("$0 payment recorded as pass", bk1["status"] == "paid" and pay1[0]["total"] == 0 and pay1[0]["method"] == "pass", pay1)
check("1 playdate + 2 extra people used", left(P, PLAY) == 1 and left(P, EXTRA) == 8)
r = guest.get("/done/" + b1)
check("confirmation names the pass", "from pass" in body(r))

# second booking, 6 people: guest chooses to pay for the extra person instead of using a credit
b2 = hold(guest, 6)
guest.post("/checkout/{}/pass".format(b2), data={"pass_code": P})
guest.post("/checkout/{}/pass/adjust".format(b2), data={"use_{}".format(PLAY): "1", "use_{}".format(EXTRA): "0"})
details(guest, b2)
r = guest.get("/pay/" + b2)
check("pays just the extra person", ">$10<" in body(r).replace(" ", "") or "$10" in body(r), re.findall(r"\$[\d.]+", body(r))[:6])
r = guest.post("/pay/" + b2, data={"card": "4242424242424242"})
pay2 = q("SELECT p.* FROM payments p JOIN bookings b ON b.id=p.booking_id WHERE b.code=?", b2)
check("card charged for the difference", "/done/" in loc(r) and pay2[0]["subtotal"] == 10 and pay2[0]["method"] == "test_card", pay2)
check("playdates used up, extras kept", left(P, PLAY) == 0 and left(P, EXTRA) == 8)

# third booking, 3 people: no playdate left and extras don't apply to a small group
b3 = hold(guest, 3)
r = guest.post("/checkout/{}/pass".format(b3), data={"pass_code": P}, follow_redirects=True)
check("pass with nothing usable is turned away politely", "have any credits that work" in body(r))

# ---------------------------------------------------------------- at the gate (summer walk-in)
r = guest.post("/shop/pass/{}/use".format(P), data={"credit_type_id": EXTRA, "qty": 3})
check("guests can't tick off credits", r.status_code == 302 and "/admin/login" in loc(r) and left(P, EXTRA) == 8)
r = c.get("/shop/pass/" + P)
check("staff see farm-use buttons", "Farm use" in body(r))
c.post("/shop/pass/{}/use".format(P), data={"credit_type_id": EXTRA, "qty": 3})
check("3 walk-in admissions ticked off", left(P, EXTRA) == 5)
r = c.post("/shop/pass/{}/use".format(P), data={"credit_type_id": PLAY, "qty": 1}, follow_redirects=True)
check("booking-only credit can't be used at the gate", "used when booking online" in body(r))
r = c.post("/shop/pass/{}/use".format(P), data={"credit_type_id": EXTRA, "qty": 9}, follow_redirects=True)
check("can't use more than is left", "Only 5" in body(r) and left(P, EXTRA) == 5)
use_id = q("SELECT id FROM shop_pass_uses WHERE where_used='farm' ORDER BY id DESC")[0]["id"]
c.post("/shop/pass/{}/undo/{}".format(P, use_id))
check("undo puts them back", left(P, EXTRA) == 8)
r = c.post("/shop/pass/{}/undo/{}".format(P, use_id), follow_redirects=True)
check("undo only once", "already undone" in body(r) and left(P, EXTRA) == 8)

# seasonal switch
c.post("/shop/admin/credits/{}/season".format(FLOWER))
r = c.post("/shop/pass/{}/use".format(P), data={"credit_type_id": FLOWER, "qty": 1}, follow_redirects=True)
check("out-of-season credit can't be used", "Flower season is over" in body(r) and left(P, FLOWER) == 1)
r = guest.get("/shop/pass/" + P)
check("pass page says it's out of season", "Flower season is over" in body(r))
c.post("/shop/admin/credits/{}/season".format(FLOWER))
c.post("/shop/pass/{}/use".format(P), data={"credit_type_id": FLOWER, "qty": 1})
check("back in season: used", left(P, FLOWER) == 0)

# ---------------------------------------------------------------- the farm cancels a booking: credits come back
c.post("/admin/bookings/{}/cancel".format(bk1["id"]))
check("cancelled booking's credits returned", left(P, PLAY) == 1 and left(P, EXTRA) == 10,
      (left(P, PLAY), left(P, EXTRA)))

# ---------------------------------------------------------------- codes made by hand (donation)
r = c.post("/shop/admin/passes/new", data={"title": "Gift playdate", "gift_for": "Auction winner", "cq_0": "1", "ct_0": str(PLAY),
                                           "season_label": "Good during the 2027 season", "valid_until": "2027-12-31",
                                           "note": "Rogersville Elementary auction"})
made = q("SELECT * FROM shop_passes WHERE source='made'")
check("made a code", len(made) == 1 and made[0]["note"] == "Rogersville Elementary auction" and "/shop/pass/" in loc(r))
M = made[0]["code"]
b4 = hold(guest, 4)
guest.post("/checkout/{}/pass".format(b4), data={"pass_code": M})
details(guest, b4)
r = guest.post("/pay/" + b4, data={})
check("donated code books a playdate for free", "/done/" in loc(r) and left(M, PLAY) == 0, loc(r))
b5 = hold(guest, 4)
r = guest.post("/checkout/{}/pass".format(b5), data={"pass_code": M}, follow_redirects=True)
check("used-up code can't be used again", "have any credits" in body(r))

# expired and turned-off passes
con = dbcompat.connect(os.environ["PLAYDATE_DB"])
con.execute("UPDATE shop_passes SET valid_until='2020-01-01' WHERE code=?", (M,))
con.commit()
con.close()
r = guest.post("/checkout/{}/pass".format(b5), data={"pass_code": M}, follow_redirects=True)
check("expired pass refused", "was good through" in body(r), (b5, re.findall(r'class="flash"[^>]*>([^<]+)', body(r))))
c.post("/shop/pass/{}/edit".format(P), data={"holder": "Ann Buyer", "gift_for": "The Miller family", "valid_until": "2027-12-31",
                                             "season_label": "Good during the 2027 season", "void": "on"})
r = guest.post("/checkout/{}/pass".format(b5), data={"pass_code": P}, follow_redirects=True)
check("turned-off pass refused", "no longer active" in body(r))

# guessing codes
g3 = Client(wsgi.application)
b6 = hold(g3, 4)
for i in range(8):
    g3.post("/checkout/{}/pass".format(b6), data={"pass_code": "ZZZZZZZ{}".format(i % 8 + 2)})
r = g3.post("/checkout/{}/pass".format(b6), data={"pass_code": P}, follow_redirects=True)
check("too many wrong codes blocks guessing", "Too many codes" in body(r))

# ---------------------------------------------------------------- hiding things
c.post("/shop/admin/visibility", data={"which": "booking", "hidden": "1", "message": "Booking opens March 1!"})
r = guest.get("/book")
check("hidden booking page shows the message", "Booking opens March 1!" in body(r) and 'class="slot"' not in body(r))
r = guest.post("/book/hold", data={"date": "2027-03-20", "start": "10:00", "tickets": 4})
check("hidden booking page can't be booked", "/checkout/" not in loc(r))
r = c.get("/book")
check("farm still sees the booking page, with a banner", "hidden from guests" in body(r) and "Pick a day" in body(r))
check("tickets still open while hidden", guest.get("/t/" + b2).status_code == 200)
c.post("/shop/admin/visibility", data={"which": "booking", "hidden": "0"})
check("booking page back", "Pick a day" in body(guest.get("/book")))

c.post("/shop/admin/visibility", data={"which": "shop", "hidden": "1", "message": "Back on Black Friday!"})
r = guest.get("/shop/")
check("hidden shop shows the message", "Back on Black Friday!" in body(r))
r = guest.post("/shop/cart/add", data={"product_id": book["id"], "qty": 1})
check("hidden shop can't sell", "Back on Black Friday!" in body(r))
check("farm still sees the hidden shop", "Black Friday 2026" in body(c.get("/shop/")))
check("pass pages still work while the shop is hidden", guest.get("/shop/pass/" + P).status_code == 200)
c.post("/shop/admin/visibility", data={"which": "shop", "hidden": "0"})

# ---------------------------------------------------------------- one farm address: shop + booking together
FARM = "https://shop.gooseberrybridge.com"
visitor = Client(wsgi.application)
c.post("/shop/admin/visibility", data={"which": "shop", "hidden": "1"})
r = visitor.get("/", base_url=FARM, follow_redirects=True)
check("front page is the booking page while the shop is hidden", r.status_code == 200 and "Pick a day" in body(r), r.status_code)
c.post("/shop/admin/visibility", data={"which": "shop", "hidden": "0"})
r = visitor.get("/", base_url=FARM)
check("front page is the shop while it's open", r.status_code == 302 and loc(r).endswith("/shop/"), (r.status_code, loc(r)))
h = body(visitor.get("/shop/", base_url=FARM))
check("shop front page has a Book a playdate tile on the same address", 'class="card bookplay" href="{}/book"'.format(FARM) in h, h[:300])
check("booking works on the farm address", "Pick a day" in body(visitor.get("/book", base_url=FARM)))
check("pass pages work on the farm address", visitor.get("/shop/pass/" + P, base_url=FARM).status_code == 200)
check("staff admins live on the farm address", "/admin/login" in loc(visitor.get("/admin", base_url=FARM))
      and "/shop/admin/login" in loc(visitor.get("/shop/admin", base_url=FARM)))
c.post("/shop/admin/visibility", data={"which": "booking", "hidden": "1"})
check("no Book a playdate tile while booking is hidden", "bookplay" not in body(visitor.get("/shop/", base_url=FARM)))
# Nov 26, 2026: the hidden booking page showed a blank button that just reloaded it, and pass pages and receipts
# still sent pass buyers to that page.
h = body(visitor.get("/book", base_url=FARM))
check("hidden booking page sends visitors to the open shop", 'href="/shop/">Visit our farm shop</a>' in h, h[-400:])
check("...and never shows an empty button", not re.search(r'<a class="btn" href="[^"]*">\s*</a>', h))
c.post("/shop/admin/visibility", data={"which": "shop", "hidden": "1"})
h = body(visitor.get("/book", base_url=FARM))
check("with the shop hidden too, the booking message has no button at all", "Visit our farm shop" not in h
      and not re.search(r'<a class="btn" href="[^"]*">\s*</a>', h) and "isn" in h, h[-400:])
c.post("/shop/admin/visibility", data={"which": "shop", "hidden": "0"})
bea = Client(wsgi.application)
add_pass(bea, bundle["id"])
r = bea.post("/shop/checkout", data={"phone": "4175550100", "name": "Bea Buyer", "email": "bea@example.com", "agree": "on", **owners(bea)})
bcode = loc(r).rstrip("/").split("/")[-1]
bea.post("/shop/pay/" + bcode, data={"card": "4242 4242 4242 4242"})
mail = " ".join(x["body"] for x in q("SELECT body FROM outbox WHERE recipient='bea@example.com'"))
check("receipt says booking opens soon while it's hidden", "Playdate booking opens soon" in mail and "/shop/pass/" in mail, mail[-400:])
BP = q("SELECT p.code FROM shop_passes p JOIN shop_orders o ON o.id = p.order_id WHERE o.code=?", bcode)[0]["code"]
h = body(visitor.get("/shop/pass/" + BP, base_url=FARM))
check("pass page doesn't send people to the hidden booking page", "Book a playdate with this pass" not in h and "booking isn't open yet" in h)
c.post("/shop/admin/visibility", data={"which": "booking", "hidden": "0"})
check("pass page offers booking again once it's open", "Book a playdate with this pass" in body(visitor.get("/shop/pass/" + BP, base_url=FARM)))
staff = Client(wsgi.application)
staff.post("/shop/admin/login", data={"password": "playdate"}, base_url=FARM)
c.post("/shop/admin/visibility", data={"which": "shop", "hidden": "1"})
h = body(staff.get("/shop/", base_url=FARM))
check("staff see the hidden shop on the farm address, with a banner", "hidden from customers" in h and "bookplay" in h, h[:300])
check("customers see the closed message there", "hidden from customers" not in body(visitor.get("/shop/", base_url=FARM))
      and visitor.get("/shop/cart", base_url=FARM).status_code in (200, 302))
staff.post("/shop/cart/add", data={"product_id": book["id"], "qty": 1}, base_url=FARM)
check("staff can test-buy while the shop is hidden", "The Preserver" in body(staff.get("/shop/cart", base_url=FARM)))
c.post("/shop/admin/visibility", data={"which": "shop", "hidden": "0"})
con = dbcompat.connect(os.environ["PLAYDATE_DB"]); con.execute("DELETE FROM shop_settings WHERE key='shop_hidden'"); con.commit(); con.close()
r = visitor.get("/", base_url=FARM)
check("a brand-new install treats the shop as hidden (front page stays on booking)", "/shop/" not in loc(r), loc(r))
c.post("/shop/admin/visibility", data={"which": "shop", "hidden": "0"})
h = body(staff.get("/shop/admin", base_url=FARM))
check("admin bar links stay on the farm address", 'href="{}/admin"'.format(FARM) in h and 'href="{}/shop/admin"'.format(FARM) in h
      and "booking.gooseberrybridge.com" not in h, h[:400])

# sale windows
later = (dt.datetime.now() + dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
c.post("/shop/admin/pages", data={"id": page["id"], "title": "Black Friday 2026", "slug": "black-friday-2026", "starts_at": later})
r = guest.get("/shop/s/black-friday-2026")
check("upcoming sale shows when it opens", "This sale opens" in body(r))
r = guest.post("/shop/cart/add", data={"product_id": bundle["id"], "owner": "me"}, follow_redirects=True)
check("can't buy before the sale opens", "available right now" in body(r))
earlier = (dt.datetime.now() - dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
c.post("/shop/admin/pages", data={"id": page["id"], "title": "Black Friday 2026", "slug": "black-friday-2026", "starts_at": "", "ends_at": earlier})
r = guest.get("/shop/p/{}".format(bundle["id"]))
check("ended sale can't be bought", "This sale has ended" in body(r) and "Add to cart" not in body(r))

# ---------------------------------------------------------------- admin pages and reports
for path in ["/shop/admin/products/new?kind=pass", "/shop/admin/products/new?kind=item", "/shop/admin/products/new",
             "/shop/admin/credits?edit=new", "/shop/admin/credits?edit={}".format(PLAY), "/shop/admin/pages?edit=new",
             "/shop/admin/pages?edit={}".format(page["id"]), "/shop/admin/passes/new", "/shop/admin/scan",
             "/shop/admin/products/{}".format(book["id"]), "/shop/", "/shop/cart", "/shop/s/black-friday-2026",
             "/shop/admin", "/shop/admin/products", "/shop/admin/credits", "/shop/admin/pages", "/shop/admin/orders",
             "/shop/admin/orders/" + ocode, "/shop/admin/passes", "/shop/admin/passes?q=Miller", "/shop/admin/settings",
             "/shop/admin/products/{}".format(bundle["id"])]:
    r = c.get(path)
    check("admin page loads: " + path, r.status_code == 200, r.status_code)
check("pass search finds the gift name", P in body(c.get("/shop/admin/passes?q=Miller")).replace("-", ""))
r = c.get("/shop/admin")
check("dashboard shows credits still owed", "Credits still owed" in body(r))
real_orders()
r = c.get("/shop/admin/orders.csv")
check("orders spreadsheet", r.status_code == 200 and "Spring Family Pass" in body(r))
c.post("/shop/admin/orders/{}/fulfilled".format(ocode), data={"tell": "1"})
check("mark shipped emails the customer", q("SELECT fulfilled_at FROM shop_orders WHERE code=?", ocode)[0]["fulfilled_at"] is not None
      and any("has shipped" in (x["subject"] or "") for x in q("SELECT subject FROM outbox WHERE recipient='ann@example.com'")))
r = c.get("/shop/admin/scan?code=" + P)
check("scan finds a pass", "/shop/pass/" + P in loc(r))
r = c.get("/shop/admin/scan?code=" + b2)
check("scan sends playdate tickets to check-in", "/admin/checkin/" + b2 in loc(r), loc(r))
c.post("/shop/admin/products/{}/copy".format(bundle["id"]))
check("copy a bundle", len(q("SELECT id FROM shop_products WHERE name='Copy of Spring Family Pass' AND hidden=1")) == 1)
r = c.post("/shop/admin/settings", data={"shop_name": "Farm Shop", "intro": "Hi", "terms": "Final sale.", "pickup_note": "Pick up at the barn.",
                                         "shop_hidden_message": "Closed", "shipping_flat": "5", "tax_rate": ""})
check("settings save", r.status_code == 302 and json.loads(q("SELECT value FROM shop_settings WHERE key='shipping_flat'")[0]["value"]) == 5)
check("playdate admin links to the shop", "/shop/admin" in body(c.get("/admin")))
check("bakery untouched", Client(wsgi.application).get("/bakery/").status_code == 200)

# ---------------------------------------------------------------- test orders: tagged, hidden, deletable
real_orders()
c.post("/shop/admin/visibility", data={"which": "shop", "hidden": "0"})
c.post("/shop/admin/products/new?kind=pass", data={"name": "Test-order pass", "price": "20", "cq_0": "1", "ct_0": str(PLAY)})
TP = q("SELECT id FROM shop_products WHERE name='Test-order pass'")[0]["id"]
g9 = Client(wsgi.application)
add_pass(g9, TP)
r = g9.post("/shop/checkout", data={"phone": "4175550100", "name": "Tess Test", "email": "tess@example.com", "agree": "on", **owners(g9),
                                    "ship_line1": "1 Main St", "ship_city": "Ozark", "ship_state": "MO", "ship_zip": "65721"})
tcode = loc(r).rstrip("/").split("/")[-1]
g9.post("/shop/pay/" + tcode, data={"card": "4242424242424242"})
T = q("SELECT * FROM shop_orders WHERE code=?", tcode)[0]
check("an order with no live Stripe key is tagged Test", T["test"] == 1 and T["status"] == "paid", T)
ol = body(c.get("/shop/admin/orders"))
check("test orders stay off the Orders list", "Tess Test" not in ol and "Test orders (1)" in ol)
check("...and out of the spreadsheet", "Tess Test" not in body(c.get("/shop/admin/orders.csv")))
check("...but show under Test orders", "Tess Test" in body(c.get("/shop/admin/orders?status=test")))
real = q("SELECT code FROM shop_orders WHERE test=0 AND status='paid' ORDER BY id LIMIT 1")[0]["code"]
r = c.post("/shop/admin/orders/{}/delete".format(real))
check("a real order can't be deleted", q("SELECT id FROM shop_orders WHERE code=?", real) and "Only test orders" in body(c.get(loc(r))))
tp = q("SELECT id FROM shop_passes WHERE order_id=?", T["id"])
check("(setup) the test order made a pass", len(tp) == 1)
r = guest.post("/shop/admin/orders/delete-tests")
check("customers can't delete anything", q("SELECT id FROM shop_orders WHERE code=?", tcode))
real_before = {"lines": q("SELECT COUNT(*) AS n FROM shop_order_lines WHERE order_id IN (SELECT id FROM shop_orders WHERE test=0)")[0]["n"],
               "passes": q("SELECT COUNT(*) AS n FROM shop_passes WHERE order_id IN (SELECT id FROM shop_orders WHERE test=0)")[0]["n"],
               "credits": q("SELECT COUNT(*) AS n FROM shop_pass_credits WHERE pass_id IN (SELECT p.id FROM shop_passes p JOIN shop_orders o ON o.id=p.order_id WHERE o.test=0)")[0]["n"]}
r = c.post("/shop/admin/orders/delete-tests")
real_after = {"lines": q("SELECT COUNT(*) AS n FROM shop_order_lines WHERE order_id IN (SELECT id FROM shop_orders WHERE test=0)")[0]["n"],
              "passes": q("SELECT COUNT(*) AS n FROM shop_passes WHERE order_id IN (SELECT id FROM shop_orders WHERE test=0)")[0]["n"],
              "credits": q("SELECT COUNT(*) AS n FROM shop_pass_credits WHERE pass_id IN (SELECT p.id FROM shop_passes p JOIN shop_orders o ON o.id=p.order_id WHERE o.test=0)")[0]["n"]}
check("...real orders keep every item, pass and credit", real_before == real_after and real_before["passes"] > 0, (real_before, real_after))
check("Delete all test orders removes them and their passes", not q("SELECT id FROM shop_orders WHERE code=?", tcode)
      and not q("SELECT id FROM shop_passes WHERE order_id=?", T["id"]) and not q("SELECT id FROM shop_pass_credits WHERE pass_id=?", tp[0]["id"])
      and not q("SELECT id FROM shop_order_lines WHERE order_id=?", T["id"]))
check("...and leaves real orders alone", q("SELECT id FROM shop_orders WHERE code=?", real) and q("SELECT COUNT(*) AS n FROM shop_orders WHERE test=0")[0]["n"] > 0)

# ---------------------------------------------------------------- staff adjust any credit on a pass
r = c.post("/shop/admin/passes/new", data={"title": "Adjust me", "cq_0": "1", "ct_0": str(PLAY), "cq_1": "5", "ct_1": str(EXTRA)})
A = q("SELECT code FROM shop_passes WHERE title='Adjust me'")[0]["code"]
page_ = body(c.get("/shop/pass/" + A))
check("staff see Adjust credits on a pass", "Adjust credits" in page_ and 'name="left_{}"'.format(PLAY) in page_ and 'name="add_type"' in page_)
check("customers don't", "Adjust credits" not in body(guest.get("/shop/pass/" + A)))
r = c.post("/shop/pass/{}/adjust".format(A), data={"left_{}".format(PLAY): "0", "left_{}".format(EXTRA): "5", "reason": ""})
check("a reason is required", left(A, PLAY) == 1)
c.post("/shop/pass/{}/adjust".format(A), data={"left_{}".format(PLAY): "0", "left_{}".format(EXTRA): "5", "reason": "Booked by phone for May 2"})
check("staff mark a booking-only playdate used", left(A, PLAY) == 0 and left(A, EXTRA) == 5, (left(A, PLAY), left(A, EXTRA)))
h = body(c.get("/shop/pass/" + A))
check("...and the history says so", "adjusted: Booked by phone for May 2" in h)
c.post("/shop/pass/{}/adjust".format(A), data={"left_{}".format(PLAY): "1", "left_{}".format(EXTRA): "7", "reason": "Goodwill"})
cr = {x["credit_type_id"]: x for x in q("SELECT credit_type_id, SUM(qty) AS qty FROM shop_pass_credits WHERE pass_id=(SELECT id FROM shop_passes WHERE code=?) GROUP BY credit_type_id", A)}
check("raising gives back used credits first, then adds more", left(A, PLAY) == 1 and left(A, EXTRA) == 7
      and int(cr[PLAY]["qty"]) == 1 and int(cr[EXTRA]["qty"]) == 7, (left(A, PLAY), left(A, EXTRA), cr))
c.post("/shop/pass/{}/adjust".format(A), data={"left_{}".format(PLAY): "1", "left_{}".format(EXTRA): "7", "add_type": str(FLOWER), "add_qty": "2",
                                               "reason": "Thank-you for helping at the event"})
check("staff add a credit the pass didn't have", left(A, FLOWER) == 2)
h = body(c.get("/shop/pass/" + A))
check("...shown in the history", "added 2: Thank-you for helping at the event" in h)
r = guest.post("/shop/pass/{}/adjust".format(A), data={"left_{}".format(PLAY): "9", "reason": "hack"})
check("customers can't adjust", left(A, PLAY) == 1 and r.status_code in (302, 303))
c.post("/shop/pass/{}/adjust".format(A), data={"left_{}".format(PLAY): "-4", "reason": "typo"})
check("a count can't go below zero", left(A, PLAY) == 0)
c.post("/shop/pass/{}/adjust".format(A), data={"left_{}".format(PLAY): "1", "reason": "undo typo"})
check("a playdate given back can be booked online again", left(A, PLAY) == 1)

# The "one save, once" script with its slow-save safety net (Nov 26, 2026): same file on the shop and playdate pages.
shop_js = open(os.path.join(ROOT, "shop", "static", "once.js")).read()
check("slow-save safety net is in the shop's script and the playdate pages' copy is the same",
      "taking longer than usual" in shop_js and shop_js == open(os.path.join(ROOT, "playdates", "static", "once.js")).read())
check("shop and playdate pages load it", "/shop/static/once.js" in body(guest.get("/shop/cart")) and "once.js" in body(guest.get("/book")))

check("links that stall get a note with a Try again button", "data-once-slow-link" in shop_js and "Try again" in shop_js and "window.stop()" in shop_js)

# The farm's icon (Nov 26, 2026): the leaf for browser tabs, the sprig for phone home screens; Mollie keeps her own.
icon_files = {name: open(os.path.join(ROOT, "icons", name), "rb").read() for name in ("favicon.ico", "icon.svg", "apple-touch-icon.png")}
for path, name, kind in (("/favicon.ico", "favicon.ico", "image/x-icon"), ("/icon.svg", "icon.svg", "image/svg+xml"),
                         ("/apple-touch-icon.png", "apple-touch-icon.png", "image/png"),
                         ("/apple-touch-icon-precomposed.png", "apple-touch-icon.png", "image/png")):
    r = visitor.get(path, base_url=FARM)
    check("farm address serves " + path, r.status_code == 200 and r.data == icon_files[name] and r.headers["Content-Type"] == kind,
          (r.status_code, r.headers.get("Content-Type")))
check("phone icon is a real 180px PNG", icon_files["apple-touch-icon.png"][:8] == b"\x89PNG\r\n\x1a\n"
      and int.from_bytes(icon_files["apple-touch-icon.png"][16:20], "big") == 180)
check("tab icon is a real .ico", icon_files["favicon.ico"][:4] == b"\x00\x00\x01\x00")
ICON_LINK = 'rel="icon" href="/favicon.ico?v=1"'
for label, url in (("shop page", "/shop/"), ("product page", "/shop/p/{}".format(signed["id"])), ("booking page", "/book"),
                   ("sign-in page", "/account/login"), ("shop admin sign-in", "/shop/admin/login"), ("playdate admin sign-in", "/admin/login")):
    h = body(visitor.get(url, base_url=FARM))
    check("the icon is on the " + label, ICON_LINK in h and 'rel="apple-touch-icon" href="/apple-touch-icon.png?v=1"' in h)
check("the icon is on the gift card", ICON_LINK in body(c.get("/shop/admin/gift-card-sample")))
bk = Client(wsgi.application)
r = bk.get("/favicon.ico", base_url="https://bakery.example.test")
check("Mollie's address doesn't get the farm icon", r.data != icon_files["favicon.ico"], r.status_code)
r = bk.get("/account/login", base_url="https://bakery.example.test")
check("Mollie's sign-in page doesn't link the farm icon", r.status_code == 200 and "Mollie" in body(r) and ICON_LINK not in body(r), r.status_code)

# ---------------------------------------------------------------- the farm hears about each new order (Nov 26, 2026)
def money_(x):
    x = float(x or 0)
    return "${:,.2f}".format(x) if round(x, 2) != int(round(x, 2)) else "${:,.0f}".format(x)


h = body(c.get("/shop/admin/settings"))
check("Settings offers new-order emails, on by default", 'name="order_alerts" value="1" checked' in h and 'name="order_alert_to"' in h)
r = c.post("/shop/admin/settings/email", data={"order_alerts": "1", "order_alert_to": "not an address", "email_daily_limit": "40"})
check("a mistyped address is refused", "look right" in body(c.get("/shop/admin/settings")))
c.post("/shop/admin/settings/email", data={"order_alerts": "1", "order_alert_to": "farm@example.com", "email_daily_limit": "40"})
nb = Client(wsgi.application)
nb.post("/shop/cart/add", data={"product_id": signed["id"], "qty": 1})
add_pass(nb, DUO)
add_pass(nb, DUO)
r = nb.post("/shop/checkout", data={"name": "Nell Notice", "email": "nell@example.com", "phone": "417-555-0101", "agree": "on", "how": "ship",
                                    **owners(nb, ["Grandma Jo"]),
                                    "ship_line1": "3 Oak Ln", "ship_city": "Ozark", "ship_state": "MO", "ship_zip": "65721"})
ncode = loc(r).rstrip("/").split("/")[-1]
check("no notice before the order is paid", not q("SELECT id FROM outbox WHERE recipient='farm@example.com'"))
nb.post("/shop/pay/" + ncode, data={"card": "4242 4242 4242 4242"})
nb.get("/shop/order/" + ncode)  # coming back to the order page doesn't send a second one
note_rows = q("SELECT * FROM outbox WHERE recipient='farm@example.com'")
check("one new-order email to the farm", len(note_rows) == 1, note_rows)
nm = note_rows[0] if note_rows else {"subject": "", "body": ""}
no = q("SELECT * FROM shop_orders WHERE code=?", ncode)[0]
check("its subject says how much, who and what", nm["subject"].startswith("New order " + money_(no["total"]) + " · Nell Notice · ")
      and "+ 2 more" in nm["subject"], nm["subject"])
for label, bit in (("customer's email", "nell@example.com"), ("phone", "417-555-0101"), ("the book, shipping", "× Signed copy"),
                   ("the passes", "× Duo pass"), ("who each pass is for", "A gift for Grandma Jo"), ("...and the buyer's own", "For the buyer"),
                   ("the total", "Total: " + money_(no["total"])), ("the address", "3 Oak Ln, Ozark MO 65721"),
                   ("that it's the test card", "TEST card"), ("a link to the order", "/shop/admin/orders/" + ncode)):
    check("the new-order email has " + label, bit in nm["body"], nm["body"])
check("...and how each line goes out", "(ships)" in nm["body"] and "(emailed pass)" in nm["body"])
check("it follows the shop's email switch", nm["email_status"] == "off")
c.post("/shop/admin/settings/email", data={"shop_emails": "1", "order_alerts": "1", "order_alert_to": "farm@example.com", "email_daily_limit": "8"})
nb4 = Client(wsgi.application)
add_pass(nb4, DUO)
r = nb4.post("/shop/checkout", data={"phone": "4175550100", "name": "Ora Busy", "email": "ora@example.com", "agree": "on", **owners(nb4)})
nb4.post("/shop/pay/" + loc(r).rstrip("/").split("/")[-1], data={"card": "4242 4242 4242 4242"})
farm_note = q("SELECT * FROM outbox WHERE recipient='farm@example.com' ORDER BY id DESC")[0]
receipt = q("SELECT * FROM outbox WHERE recipient='ora@example.com'")[0]
check("near the day's limit, the farm's notice steps aside for the customer's receipt",
      farm_note["email_status"] == "off" and "kept for customers" in farm_note["email_note"] and receipt["email_status"] not in ("off", "waiting"),
      (farm_note["email_status"], farm_note["email_note"], receipt["email_status"]))
c.post("/shop/admin/settings/email", data={"order_alert_to": "farm@example.com", "email_daily_limit": "40"})
nb2 = Client(wsgi.application)
add_pass(nb2, DUO)
r = nb2.post("/shop/checkout", data={"phone": "4175550100", "name": "Ned Quiet", "email": "ned@example.com", "agree": "on", **owners(nb2)})
nb2.post("/shop/pay/" + loc(r).rstrip("/").split("/")[-1], data={"card": "4242 4242 4242 4242"})
check("switched off, no new-order email", len(q("SELECT id FROM outbox WHERE recipient='farm@example.com'")) == 2
      and q("SELECT id FROM outbox WHERE recipient='ned@example.com'"))
c.post("/shop/admin/settings/email", data={"order_alerts": "1", "email_daily_limit": "40"})
before = len(q("SELECT id FROM outbox"))
nb3 = Client(wsgi.application)
add_pass(nb3, DUO)
r = nb3.post("/shop/checkout", data={"phone": "4175550100", "name": "Nan Blank", "email": "nan@example.com", "agree": "on", **owners(nb3)})
n3 = loc(r).rstrip("/").split("/")[-1]
nb3.post("/shop/pay/" + n3, data={"card": "4242 4242 4242 4242"})
check("with no farm address set up anywhere, the order still goes through (just the receipt)",
      q("SELECT status FROM shop_orders WHERE code=?", n3)[0]["status"] == "paid" and len(q("SELECT id FROM outbox")) == before + 1)

# ---------------------------------------------------------------- our own visitor counter (Nov 27, 2026)
def qw(sql, *args):
    con_ = dbcompat.connect(os.environ["PLAYDATE_DB"])
    con_.execute(sql, args)
    con_.commit()
    con_.close()


qw("DELETE FROM shop_visits")
SAFARI = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
def as_(ip, ua=SAFARI, **extra):
    return {"headers": dict({"User-Agent": ua, "X-Forwarded-For": ip}, **extra)}


va, vb = Client(wsgi.application), Client(wsgi.application)
va.get("/shop/", **as_("203.0.113.7"))
va.get("/shop/p/{}".format(signed["id"]), **as_("203.0.113.7"))
va.get("/shop/p/{}".format(signed["id"]), **as_("203.0.113.7"))
va.post("/shop/cart/add", data={"product_id": signed["id"], "qty": 1}, **as_("203.0.113.7"))
va.get("/shop/checkout", **as_("203.0.113.7"))
vb.get("/shop/", **as_("198.51.100.9"))
vb.get("/shop/p/{}".format(DUO), **as_("198.51.100.9"))
vb.get("/shop/p/999999", **as_("198.51.100.9"))                       # a missing page
vb.get("/shop/static/shop.css", **as_("198.51.100.9"))                # files aren't pages
vb.get("/shop/", **as_("198.51.100.9", **{"Sec-Purpose": "prefetch"}))  # Safari/Chrome guessing ahead
Client(wsgi.application).get("/shop/", **as_("66.249.66.1", "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"))
Client(wsgi.application).get("/shop/", **as_("31.13.1.1", "facebookexternalhit/1.1"))
c.get("/shop/", **as_("10.9.9.9"))                                       # the farm, logged in
vis = q("SELECT * FROM shop_visits")
check("visits recorded for two customers only", len({v["visitor"] for v in vis}) == 2, vis)
check("no IP address or browser name kept", not any("203.0.113" in json.dumps(v) or "198.51" in json.dumps(v) or "Safari" in json.dumps(v) for v in vis)
      and all(re.fullmatch(r"[0-9a-f]{16}", v["visitor"]) for v in vis))
check("page views: 4 + 2 (not the missing page, a file, a prefetch, robots or staff)", len([v for v in vis if v["kind"] == "view"]) == 6,
      [(v["kind"], v["product_id"]) for v in vis])
check("added to cart and started checkout recorded", [v["product_id"] for v in vis if v["kind"] == "cart"] == [signed["id"]]
      and len([v for v in vis if v["kind"] == "checkout"]) == 1)
today_s = dt.datetime.now(ZoneInfo("America/Chicago")).date().isoformat()
orders_before = len(q("SELECT id FROM shop_orders WHERE status='paid' AND test=0 AND SUBSTR(paid_at, 1, 10)=?", today_s))
paid_real = q("SELECT id FROM shop_orders WHERE status='paid' AND test=1 ORDER BY id DESC")[0]["id"]
qw("UPDATE shop_orders SET test=0, paid_at=? WHERE id=?", dt.datetime.now(ZoneInfo("America/Chicago")).replace(microsecond=0).isoformat(), paid_real)
h = body(c.get("/shop/admin"))
panel = h[h.find('id="visitors"'):h.find("Credits still owed")]
nums = lambda label: re.findall(r"<td class=\"num\">(?:<b>)?([\d,]+)", panel[panel.find(label):panel.find("</tr>", panel.find(label))])
check("home shows today's visitors", nums("<b>Visitors</b>")[:1] == ["2"], panel[:900])
check("...page views, carts, checkouts", nums("Page views")[:1] == ["6"] and nums("Added to cart")[:1] == ["1"] and nums("Started checkout")[:1] == ["1"])
check("...and today's real (not test) orders", nums("Ordered")[:1] == [str(orders_before + 1)], (orders_before, nums("Ordered")))
check("...who's on right now", "On the shop right now: 2" in panel)
check("...and the most viewed product", "Most viewed today:</b>" in panel and "Signed copy (2)" in panel, panel[-900:])
check("the farm's own visit to the admin isn't counted", len(q("SELECT * FROM shop_visits")) == len(vis))
yday = (dt.datetime.now(ZoneInfo("America/Chicago")).date() - dt.timedelta(days=1)).isoformat()
qw("UPDATE shop_visits SET day=?, at=?", yday, yday + "T12:00:00-06:00")
r = va.get("/shop/", **as_("203.0.113.7"))
vis2 = q("SELECT * FROM shop_visits WHERE day<>?", yday)
check("the same phone later the same day is the same visitor", len(vis2) == 1 and vis2[0]["visitor"] in {v["visitor"] for v in vis}, vis2)
with wsgi.shop.test_request_context("/", headers={"User-Agent": SAFARI}, environ_base={"REMOTE_ADDR": "203.0.113.7"}):
    vid = wsgi.shop.extensions["visitor_id"]
    check("...but the next day it's a new scramble (nobody can be followed day to day)", vid("2026-11-27") != vid("2026-11-28")
          and vid("2026-11-27") == vid("2026-11-27"))
h = body(c.get("/shop/admin"))
panel = h[h.find('id="visitors"'):h.find("Credits still owed")]
check("yesterday and the 7 days add up", nums("<b>Visitors</b>") == ["1", "2", "3"] and nums("Page views") == ["1", "6", "7"], (nums("<b>Visitors</b>"), nums("Page views")))
check("right now only counts the last 5 minutes", "On the shop right now: 1" in panel)
ten_ago = (dt.datetime.now(ZoneInfo("America/Chicago")) - dt.timedelta(minutes=10)).replace(microsecond=0)
qw("UPDATE shop_visits SET at=? WHERE day=?", ten_ago.isoformat(), ten_ago.date().isoformat())
check("...so someone gone 10 minutes isn't 'right now'", "On the shop right now: 0" in body(c.get("/shop/admin"))
      or ten_ago.date() != dt.datetime.now(ZoneInfo("America/Chicago")).date())  # (just after midnight there's nothing to test)

# ---------------------------------------------------------------- made to order + market pickup (Nov 29, 2026)
import base64
import io
pretty_code_ = lambda code: code[:4] + "-" + code[4:]
TZC = ZoneInfo("America/Chicago")
now_c = dt.datetime.now(TZC)
today_c = now_c.date()
wk = lambda d: d - dt.timedelta(days=d.weekday())  # the Monday of d's week
sats = [today_c + dt.timedelta(days=(5 - today_c.weekday()) % 7 + 7 * i) for i in range(8)]
extra = today_c + dt.timedelta(days=11)            # a one-off market day (a "Wednesday holiday market")
r = c.post("/shop/admin/settings/market", data={"market_name": "Farmers Market of the Ozarks", "market_where": "Booth 12",
                                                 "market_cutoff_days": "1", "market_cutoff_time": "08:00",
                                                 "new_start": "09:00", "new_end": "13:00", "new_date": extra.isoformat(),
                                                 "saturdays_until": sats[-1].isoformat()})
mset = json.loads(q("SELECT value FROM shop_settings WHERE key='market_dates'")[0]["value"])
check("market days added: every Saturday through a date, plus a one-off day", {x["date"] for x in mset} == {d.isoformat() for d in sats} | {extra.isoformat()}
      and all(x["start"] == "09:00" and x["end"] == "13:00" and not x["off"] for x in mset), mset)
hs = body(c.get("/shop/admin/settings"))
check("Settings lists the market days with when orders close", "Market pickup" in hs and "Orders close" in hs and "Booth 12" in hs)
closes = lambda d: dt.datetime(d.year, d.month, d.day, 8, 0, tzinfo=TZC) - dt.timedelta(days=1)
c.post("/shop/admin/products/new?kind=item", data={"name": "Custom Painted Ornament", "price": "45", "can_pickup": "1", "fmo": "1",
       "lead_days": "10", "week_cap": "2", "taxable": "on",
       "q_label_0": "A photo of your pet", "q_long_0": "photo", "q_req_0": "1",
       "q_label_1": "Your pet's name", "q_long_1": "0", "q_req_1": "1", "q_label_2": ""}, content_type="multipart/form-data")
orn = q("SELECT * FROM shop_products WHERE name='Custom Painted Ornament'")[0]
check("product keeps market pickup, days to make, most per week, and a photo question",
      orn["fmo"] == 1 and orn["lead_days"] == 10 and orn["week_cap"] == 2 and json.loads(orn["custom_fields"])[0]["photo"] is True, orn)
c.post("/shop/admin/products/{}/toggle".format(orn["id"]))  # show it
if q("SELECT hidden FROM shop_products WHERE id=?", orn["id"])[0]["hidden"]:
    c.post("/shop/admin/products/{}/toggle".format(orn["id"]))
h = body(Client(wsgi.application).get("/shop/p/{}".format(orn["id"])))
check("product page: made to order, how long, and a photo box", "Made to order." in h and "at least 10 days" in h and 'type="file" name="file_0"' in h
      and 'enctype="multipart/form-data"' in h and "Farmers Market of the Ozarks" in h, h[h.find("<h1"):h.find("<h1") + 2500])
cardh = card_of(body(Client(wsgi.application).get("/shop/")), orn["id"])
check("its card says Market pickup and Made to order", "Market pickup" in cardh and "Made to order" in cardh and "Farm pickup" in cardh)
JPG = b"\xff\xd8\xff\xe0" + b"\x00\x10JFIF" + bytes(range(256)) * 8
data_url = "data:image/jpeg;base64," + base64.b64encode(JPG).decode()
m1 = Client(wsgi.application)
r = m1.post("/shop/cart/add", data={"product_id": orn["id"], "qty": 1, "answer_1": "Biscuit"})
check("the photo is required when ticked", "Please answer: A photo of your pet" in body(m1.get(loc(r))))
r = m1.post("/shop/cart/add", data={"product_id": orn["id"], "qty": 1, "answer_1": "Biscuit", "photo_0": "data:image/jpeg;base64," + base64.b64encode(b"not a photo").decode()})
check("something that isn't a photo is refused", "didn&#39;t come through" in body(m1.get(loc(r))))
r = m1.post("/shop/cart/add", data={"product_id": orn["id"], "qty": 1, "answer_1": "Biscuit", "photo_0": data_url})
hc = body(m1.get("/shop/cart"))
pm = re.search(r"/shop/custom-photo/([0-9a-f]{32})\.jpg", hc)
check("the buyer sees their photo in the cart", bool(pm) and "Biscuit" in hc, hc[hc.find("Custom Painted"):hc.find("Custom Painted") + 600])
pr = Client(wsgi.application).get("/shop/custom-photo/{}.jpg".format(pm.group(1) if pm else "x"))
check("the photo is kept whole (sharp enough to paint from) and private", pr.status_code == 200 and pr.data == JPG
      and "private" in pr.headers.get("Cache-Control", "") and pr.headers.get("X-Robots-Tag") == "noindex", (pr.status_code, dict(pr.headers)))
check("a made-up photo address finds nothing", Client(wsgi.application).get("/shop/custom-photo/abc.jpg").status_code == 404
      and Client(wsgi.application).get("/shop/custom-photo/" + "0" * 32 + ".jpg").status_code == 404)
m2 = Client(wsgi.application)
r = m2.post("/shop/cart/add", data={"product_id": orn["id"], "qty": 1, "answer_1": "Rex", "file_0": (io.BytesIO(JPG), "rex.jpg")},
            content_type="multipart/form-data")
check("the photo file itself works too (no shrinking on the phone)", re.search(r"/shop/custom-photo/[0-9a-f]{32}\.jpg", body(m2.get("/shop/cart"))) is not None)
hk = body(m1.get("/shop/checkout"))
opts = re.findall(r'<option value="(\d{4}-\d\d-\d\d)"', hk)
expect = sorted({d.isoformat() for d in sats + [extra] if d >= today_c + dt.timedelta(days=10) and closes(d) > now_c})
check("checkout offers farm or market pickup", 'name="how" value="pickup"' in hk and 'name="how" value="fmo"' in hk and 'name="how" value="ship"' not in hk)
check("market days offered: only ones far enough out to make it, and still taking orders", opts == expect, (opts, expect))
check("...and says why", "Only days with time to make it are shown" in hk and "Booth 12" in hk)
r = m1.post("/shop/checkout", data={"name": "Mia Market", "email": "mia@example.com", "agree": "on", "how": "fmo", "phone": "4175550111"})
check("market pickup needs a day", "Please choose the market day" in body(r))
too_soon = sats[0].isoformat()
r = m1.post("/shop/checkout", data={"name": "Mia Market", "email": "mia@example.com", "agree": "on", "how": "fmo", "phone": "4175550111",
                                    "market_date": too_soon})
check("a day too soon to make it is refused", "/shop/pay/" not in loc(r) and "filled up or closed" in body(r))
r = m1.post("/shop/checkout", data={"name": "Mia Market", "email": "mia@example.com", "agree": "on", "how": "fmo", "market_date": expect[0]})
check("market pickup needs a mobile number", "text you when it" in body(r) and "/shop/pay/" not in loc(r))
d1 = dt.date.fromisoformat(expect[0])
m1.post("/shop/cart/update", data={k: "2" for k in re.findall(r'name="(qty_[^"]+)"', body(m1.get("/shop/cart")))})
r = m1.post("/shop/checkout", data={"name": "Mia Market", "email": "mia@example.com", "agree": "on", "how": "fmo", "phone": "4175550111",
                                    "market_date": expect[0]})
mcode = loc(r).rstrip("/").split("/")[-1]
mo = (q("SELECT * FROM shop_orders WHERE code=?", mcode) or [{}])[0]
check("market order keeps its day and the hours in words", mo.get("ready_on") == expect[0] and "9am–1pm at the Farmers Market of the Ozarks" in (mo.get("pickup_when") or ""), mo)
check("its lines say market pickup", [x["fulfillment"] for x in q("SELECT fulfillment FROM shop_order_lines WHERE order_id=?", mo.get("id", 0))] == ["fmo"])
same_week = [d for d in expect if wk(dt.date.fromisoformat(d)) == wk(d1)]
hk2 = body(m2.get("/shop/checkout"))
opts2 = re.findall(r'<option value="(\d{4}-\d\d-\d\d)"', hk2)
check("a full week's market days disappear for the next buyer (2 a week, 2 held)", not set(same_week) & set(opts2) and opts2 == [d for d in expect if d not in same_week],
      (same_week, opts2))
check("...but they can still order for a later week", len(opts2) > 0)
qw("UPDATE shop_orders SET hold_expires=? WHERE code=?", (now_c - dt.timedelta(minutes=1)).isoformat(), mcode)
check("a checkout that times out gives its spots back", expect[0] in re.findall(r'<option value="(\d{4}-\d\d-\d\d)"', body(m2.get("/shop/checkout"))))
r = m1.post("/shop/checkout", data={"name": "Mia Market", "email": "mia@example.com", "agree": "on", "how": "fmo", "phone": "4175550111",
                                    "market_date": expect[0]})
mcode = loc(r).rstrip("/").split("/")[-1]
m1.post("/shop/pay/" + mcode, data={"card": "4242 4242 4242 4242"})
check("...so the first buyer can check out again and pay", q("SELECT status FROM shop_orders WHERE code=?", mcode)[0]["status"] == "paid")
check("paid: the week stays full", expect[0] not in re.findall(r'<option value="(\d{4}-\d\d-\d\d)"', body(m2.get("/shop/checkout"))))
rec = q("SELECT body FROM outbox WHERE recipient='mia@example.com' ORDER BY id DESC")[0]["body"]
check("receipt email: the market day, hours and booth, and the photo link", "Pick up: " in rec and "9am–1pm at the Farmers Market of the Ozarks. Booth 12." in rec
      and re.search(r"/shop/custom-photo/[0-9a-f]{32}\.jpg", rec) is not None, rec)
oh = body(m1.get("/shop/order/" + mcode))
check("order page: the market day and the photo", "Pick up: " in oh and "custom-photo/" in oh)
ah = body(c.get("/shop/admin/orders/" + mcode))
check("farm's order page: market pickup, the day, the photo", "market pickup" in ah and "Pick up: " in ah and "custom-photo/" in ah)
# Farm pickup for something made to order: the first week with room past the making time, and "we'll text you".
r = m2.post("/shop/checkout", data={"name": "Fen Farm", "email": "fen@example.com", "agree": "on", "how": "pickup", "phone": "4175550112"})
fcode = loc(r).rstrip("/").split("/")[-1]
fo = (q("SELECT * FROM shop_orders WHERE code=?", fcode) or [{}])[0]
start = today_c + dt.timedelta(days=10)
check("farm pickup gets a due day: past the making time, in a week with room", fo.get("ready_on") ==
      (start if wk(start) != wk(d1) else wk(d1) + dt.timedelta(days=7)).isoformat(), (fo.get("ready_on"), start, d1))
m2.post("/shop/pay/" + fcode, data={"card": "4242 4242 4242 4242"})
check("...and the buyer's told about when, and that we'll text", "Ready around" in body(m2.get("/shop/order/" + fcode))
      and "We&#39;ll text you when it is." in body(m2.get("/shop/order/" + fcode)))
check("test-card orders stay out of the to-make list", pretty_code_(mcode) not in body(c.get("/shop/admin/orders?status=due")))
qw("UPDATE shop_orders SET test=0 WHERE code IN (?, ?)", mcode, fcode)  # as if they were real orders
due = body(c.get("/shop/admin/orders?status=due"))
pos = {x: due.find(pretty_code_(x)) for x in (mcode, fcode)}
by_day = sorted((mcode, fcode), key=lambda x: (q("SELECT ready_on FROM shop_orders WHERE code=?", x)[0]["ready_on"], x != mcode))
check("Orders > To make & hand over: grouped by day, soonest first", 0 < pos[by_day[0]] < pos[by_day[1]]
      and "Market pickup" in due and "To make &amp; hand over (2)" in due and "<b>{:%a}, {:%b} {}</b>".format(d1, d1, d1.day) in due,
      due[due.find("<table"):due.find("<table") + 1500])
alert = q("SELECT body FROM outbox WHERE recipient='farm@example.com' ORDER BY id DESC")
# A market-only item and a farm-only item can't share one pickup.
c.post("/shop/admin/products/new?kind=item", data={"name": "Market jam", "price": "8", "fmo": "1", "taxable": "on"}, content_type="multipart/form-data")
jam = q("SELECT * FROM shop_products WHERE name='Market jam'")[0]
if q("SELECT hidden FROM shop_products WHERE id=?", jam["id"])[0]["hidden"]:
    c.post("/shop/admin/products/{}/toggle".format(jam["id"]))
m3 = Client(wsgi.application)
m3.post("/shop/cart/add", data={"product_id": jam["id"], "qty": 1})
hj = body(m3.get("/shop/checkout"))
jopts = re.findall(r'<option value="(\d{4}-\d\d-\d\d)"', hj)
check("market-only item: always asks the day, any day still taking orders (nothing to make)", "Pickup day" in hj and 'name="how"' not in hj
      and jopts == sorted({d.isoformat() for d in sats + [extra] if closes(d) > now_c}), jopts)
m3.post("/shop/cart/add", data={"product_id": ib["id"], "qty": 1, "answer_0": "To Jo"})
r = m3.post("/shop/checkout", data={"name": "Jo Both", "email": "jo@example.com", "agree": "on", "phone": "4175550113", "market_date": jopts[0]})
check("a farm-only item and a market-only item can't share one pickup", "can only be picked up at the farm" in body(r) and "/shop/pay/" not in loc(r))
# Switching a day off, and a day with orders can't be removed.
sett = body(c.get("/shop/admin/settings"))
rows_ = re.findall(r'name="d_date_(\d+)" value="([\d-]+)"', sett)
form = {"market_name": "Farmers Market of the Ozarks", "market_where": "Booth 12", "market_cutoff_days": "1", "market_cutoff_time": "08:00"}
for i, d in rows_:
    form["d_date_" + i] = d
    form["d_start_" + i], form["d_end_" + i] = "09:00", "13:00"
    if d != jopts[0]:
        form["d_open_" + i] = "1"
c.post("/shop/admin/settings/market", data=form)
check("a day switched off isn't offered", jopts[0] not in re.findall(r'<option value="(\d{4}-\d\d-\d\d)"', body(m3.get("/shop/checkout"))))
check("a day with orders can't be removed (switch it off instead)", re.search(r'name="d_remove_\d+" value="1"\s+disabled', body(c.get("/shop/admin/settings"))) is not None)
form2 = dict(form, market_cutoff_days="2", market_cutoff_time="18:30")
c.post("/shop/admin/settings/market", data=form2)
st = {k: json.loads(q("SELECT value FROM shop_settings WHERE key=?", k)[0]["value"]) for k in ("market_cutoff_days", "market_cutoff_time")}
check("when orders close can be changed", st == {"market_cutoff_days": 2, "market_cutoff_time": "18:30"}, st)
closes2 = lambda d: dt.datetime(d.year, d.month, d.day, 18, 30, tzinfo=TZC) - dt.timedelta(days=2)
jopts2 = re.findall(r'<option value="(\d{4}-\d\d-\d\d)"', body(m3.get("/shop/checkout")))
check("...and the days offered follow it", jopts2 == sorted({d.isoformat() for d in sats + [extra] if closes2(d) > now_c and d.isoformat() != jopts[0]}), jopts2)
c.post("/shop/admin/settings/market", data=dict(form, market_cutoff_days="1", market_cutoff_time="08:00", new_date=today_c.isoformat()))
check("today's market isn't offered once orders closed (yesterday at 8am)",
      today_c.isoformat() not in re.findall(r'<option value="(\d{4}-\d\d-\d\d)"', body(m3.get("/shop/checkout"))))
def market_form(**extra):
    page = body(c.get("/shop/admin/settings"))
    out = {"market_name": "Farmers Market of the Ozarks", "market_where": "Booth 12"}
    for i, d in re.findall(r'name="d_date_(\d+)" value="([\d-]+)"', page):
        out["d_date_" + i], out["d_start_" + i], out["d_end_" + i] = d, "09:00", "13:00"
        if re.search(r'name="d_open_{}" value="1" checked'.format(i), page):
            out["d_open_" + i] = "1"
    out.update(extra)
    return out


if now_c.hour < 23:
    c.post("/shop/admin/settings/market", data=market_form(market_cutoff_days="0", market_cutoff_time="23:59"))
    check("...but with orders closing the same night, today is still offered",
          today_c.isoformat() in re.findall(r'<option value="(\d{4}-\d\d-\d\d)"', body(m3.get("/shop/checkout"))))
c.post("/shop/admin/settings/market", data=market_form(market_cutoff_days="1", market_cutoff_time="08:00"))

# ---------------------------------------------------------------- friendlier receipts (Nov 29, 2026)
c.post("/shop/admin/settings/email", data={"order_alerts": "1", "email_daily_limit": "40",
       "receipt_thanks": "Thank you for supporting our family's small farm!\n\nWe can't wait to see you.",
       "email_signoff": "With love,\nThe Hill family"})
hb = Client(wsgi.application)
add_pass(hb, DUO)
r = hb.post("/shop/checkout", data={"name": "Hana <b>Bold</b> Reed", "email": "hana@example.com", "agree": "on", "phone": "4175550120",
                                    **owners(hb, ["Grandpa <Joe>"])})
hcode = loc(r).rstrip("/").split("/")[-1]
hb.post("/shop/pay/" + hcode, data={"card": "4242 4242 4242 4242"})
em = q("SELECT * FROM outbox WHERE recipient='hana@example.com' ORDER BY id DESC")[0]
ho = q("SELECT * FROM shop_orders WHERE code=?", hcode)[0]
hp = q("SELECT code FROM shop_passes WHERE order_id=?", ho["id"])[0]["code"]
html_ = em.get("email_html") or ""
check("receipt subject thanks them", em["subject"].startswith("Thank you for your order from "), em["subject"])
check("receipt goes as plain text and a formatted version", html_.startswith("<!doctype html>") and "Hi Hana!" in em["body"])
check("formatted receipt: logo, thank-you by first name, the farm's own note, sign-off",
      "/shop/static/email-logo.png?v=1" in html_ and "Thank you, Hana" in html_ and "supporting our family&#39;s small farm!" in html_
      and "We can&#39;t wait to see you." in html_ and "With love,<br>The Hill family" in html_)
check("plain text: the same note and sign-off", "Thank you for supporting our family's small farm!" in em["body"] and "With love,\nThe Hill family" in em["body"])
check("formatted receipt: each pass with its QR picture, code, and buttons",
      "/shop/pass/{}/qr.png".format(hp) in html_ and pretty_code_(hp) in html_ and "See your pass" in html_
      and "Print a gift card" in html_ and "A gift for Grandpa &lt;Joe&gt;" in html_)
check("what buyers typed can't change the email's layout", "<b>Bold</b>" not in html_ and "Grandpa <Joe>" not in html_)
terms_saved = ho["agreed_terms"]
first_para = terms_saved.split("\n\n")[0]
check("terms they agreed to are in both versions, with when", "Terms you agreed to" in html_ and first_para.replace("'", "&#39;") in html_
      and "TERMS YOU AGREED TO (" in em["body"] and first_para in em["body"], em["body"][-600:])
pq = Client(wsgi.application).get("/shop/pass/{}/qr.png".format(hp))
import struct as _st, zlib as _zl
png = pq.data
w_, h_ = _st.unpack(">II", png[16:24]) if len(png) > 24 else (0, 0)
idat = png[png.find(b"IDAT") + 4:png.find(b"IEND") - 8] if b"IDAT" in png else b""
check("the QR picture is a real PNG", pq.status_code == 200 and pq.mimetype == "image/png" and png[:8] == b"\x89PNG\r\n\x1a\n" and w_ == h_ > 100
      and len(_zl.decompress(idat)) == h_ * (w_ + 1), (pq.status_code, w_, h_))
check("no QR picture for a made-up pass", Client(wsgi.application).get("/shop/pass/ZZZZZZZZ/qr.png").status_code == 404)
check("Settings: the thank-you note and sign-off can be edited", "name=\"receipt_thanks\"" in body(c.get("/shop/admin/settings")))
sample = body(c.get("/shop/admin/receipt-sample"))
check("a sample receipt shows the current wording", "Thank you, Sarah!" in sample and "The Hill family" in sample and "data:image/png;base64," in sample)
check("the sample is staff-only", "/admin/login" in (loc(Client(wsgi.application).get("/shop/admin/receipt-sample")) or ""))
c.post("/shop/admin/orders/{}/fulfilled".format(mcode), data={"tell": "1"})
ready = q("SELECT * FROM outbox WHERE recipient='mia@example.com' ORDER BY id DESC")[0]
check("'ready' email: friendly, formatted, with the market day", ready["subject"].endswith("is ready") and "Your order is ready!" in (ready.get("email_html") or "")
      and "ready to pick up at the market" in ready["body"] and "With love,\nThe Hill family" in ready["body"], ready["body"])

check("the one-at-a-time hint isn't about books", "Want each one different?" in body(Client(wsgi.application).get("/shop/p/{}".format(orn["id"])))
      and "books inscribed" not in body(Client(wsgi.application).get("/shop/p/{}".format(orn["id"]))))

# ---------------------------------------------------------------- hiding "Only N left" (Nov 29, 2026)
c.post("/shop/admin/products/new?kind=item", data={"name": "Stitched hat", "price": "30", "can_pickup": "1", "stock_limit": "4", "taxable": "on"},
       content_type="multipart/form-data")
hat_ = q("SELECT * FROM shop_products WHERE name='Stitched hat'")[0]
if hat_["hidden"]:
    c.post("/shop/admin/products/{}/toggle".format(hat_["id"]))
shows = lambda: ("Only 4 left" in card_of(body(Client(wsgi.application).get("/shop/")), hat_["id"]),
                 "Only 4 left." in body(Client(wsgi.application).get("/shop/p/{}".format(hat_["id"]))))
check("'Only 4 left' shows by default", shows() == (True, True), shows())
c.post("/shop/admin/products/{}".format(hat_["id"]), data={"name": "Stitched hat", "price": "30", "can_pickup": "1", "stock_limit": "4",
       "taxable": "on", "hide_left": "1"}, content_type="multipart/form-data")
check("...and can be hidden, on the card and the product page", q("SELECT hide_left FROM shop_products WHERE id=?", hat_["id"])[0]["hide_left"] == 1
      and shows() == (False, False), shows())
check("the limit itself still applies", q("SELECT stock_limit FROM shop_products WHERE id=?", hat_["id"])[0]["stock_limit"] == 4)

# ---------------------------------------------------------------- sales-tax report (Nov 29, 2026)
c.post("/shop/admin/products/new?kind=item", data={"name": "Untaxed sticker", "price": "4", "can_pickup": "1"}, content_type="multipart/form-data")
stk = q("SELECT * FROM shop_products WHERE name='Untaxed sticker'")[0]
if stk["hidden"]:
    c.post("/shop/admin/products/{}/toggle".format(stk["id"]))


def tax_order(items, how=None, state=None, day="2025-02-10"):
    g = Client(wsgi.application)
    for pid, n in items:
        if pid == DUO:
            add_pass(g, DUO)
        else:
            g.post("/shop/cart/add", data={"product_id": pid, "qty": n})
    data = {"name": "Tax Test", "email": "tax@example.com", "phone": "4175550199", "agree": "on", **owners(g)}
    if how:
        data["how"] = how
    if state:
        data.update(ship_line1="1 Main", ship_city="Town", ship_state=state, ship_zip="00001")
    r = g.post("/shop/checkout", data=data)
    code = loc(r).rstrip("/").split("/")[-1]
    g.post("/shop/pay/" + code, data={"card": "4242 4242 4242 4242"})
    qw("UPDATE shop_orders SET test=0, paid_at=? WHERE code=?", day + "T10:00:00-06:00", code)
    return q("SELECT * FROM shop_orders WHERE code=?", code)[0]


oA = tax_order([(signed["id"], 1)], how="pickup")                     # picked up: taxed
oB = tax_order([(signed["id"], 1)], how="ship", state="MO")           # shipped in Missouri: taxed, plus shipping
oC = tax_order([(signed["id"], 1)], how="ship", state="TX", day="2025-03-05")  # shipped out of state: not taxed
oD = tax_order([(stk["id"], 2)])                                      # not taxable
oE = tax_order([(DUO, 1)], day="2025-01-20")                          # a pass: taxed
oX = tax_order([(signed["id"], 1)], how="pickup", day="2025-04-01")   # next quarter: not in this one
pass_taxed = bool(q("SELECT taxable FROM shop_products WHERE id=?", DUO)[0]["taxable"])
check("tax orders are as expected", oA["tax"] > 0 and oB["shipping"] > 0 and oB["tax"] > 0 and oC["tax"] == 0 and oD["tax"] == 0 and (oE["tax"] > 0) == pass_taxed,
      [(o["subtotal"], o["shipping"], o["tax"]) for o in (oA, oB, oC, oD, oE)])
rep = body(c.get("/shop/admin/reports/sales-tax?period=2025-Q1"))
money2 = lambda x: ("${:,.2f}".format(x) if round(x, 2) != int(round(x, 2)) else "${:,.0f}".format(x))
taxable = 35 + 35 + (20 if pass_taxed else 0)
untaxed = 8 + (0 if pass_taxed else 20)
gross = 35 + 35 + oB["shipping"] + 35 + oC["shipping"] + 8 + 20
tax = oA["tax"] + oB["tax"] + oE["tax"]
check("report: gross sales (items + shipping, before tax)", "<b>{}</b>".format(money2(gross)) in rep, (money2(gross), rep[rep.find("Gross sales"):rep.find("Gross sales") + 300]))
check("report: shipping, out-of-state items and untaxed items come off", "− {}".format(money2(oB["shipping"] + oC["shipping"])) in rep
      and "− $35" in rep and "− {}".format(money2(untaxed)) in rep)
check("report: taxable sales and tax collected", "<b>{}</b>".format(money2(taxable)) in rep and "<b>{}</b>".format(money2(tax)) in rep, (taxable, tax))
check("report: next quarter's order isn't in this one", "5 orders." in rep, rep[rep.find("order"):rep.find("order") + 200])
check("report: month by month within the quarter", "January" in rep and "February" in rep and "March" in rep)
c.post("/shop/admin/orders/{}/refunded".format(oA["code"]), data={"amount": "{:.2f}".format(oA["total"])})
c.post("/shop/admin/orders/{}/refunded".format(oB["code"]), data={"amount": "{:.2f}".format(oB["total"] / 2)})
refB = q("SELECT refunded_amount FROM shop_orders WHERE id=?", oB["id"])[0]["refunded_amount"]
shareB = 1 - refB / oB["total"]
rep2 = body(c.get("/shop/admin/reports/sales-tax?period=2025-Q1"))
from decimal import ROUND_HALF_UP, Decimal
up = lambda x: float(Decimal(repr(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
taxable2 = up(35 * shareB) + (20 if pass_taxed else 0)
tax2 = up(oB["tax"] * shareB) + oE["tax"]
check("a full refund comes off entirely, a half refund takes off half of each part",
      "<b>{}</b>".format(money2(round(taxable2, 2))) in rep2 and "<b>{}</b>".format(money2(round(tax2, 2))) in rep2 and "already taken out" in rep2,
      (taxable2, tax2, rep2[rep2.find("Taxable sales in"):rep2.find("Taxable sales in") + 400]))
r = c.post("/shop/admin/orders/{}/refunded".format(oD["code"]), data={"amount": "999"})
check("a refund over the total is refused", q("SELECT refunded_amount FROM shop_orders WHERE id=?", oD["id"])[0]["refunded_amount"] is None)
c.post("/shop/admin/orders/{}/refunded".format(oA["code"]), data={"undo": "1"})
check("the refund mark can be removed", q("SELECT refunded_amount FROM shop_orders WHERE id=?", oA["id"])[0]["refunded_amount"] is None)
csvr = c.get("/shop/admin/reports/sales-tax.csv?period=2025-Q1")
lines_ = csvr.data.decode().strip().splitlines()
check("spreadsheet: one row per order plus a total", csvr.status_code == 200 and len(lines_) == 1 + 5 + 1 and lines_[-1].startswith("Total"), lines_[-1:])
check("the report is staff-only", "/admin/login" in (loc(Client(wsgi.application).get("/shop/admin/reports/sales-tax")) or ""))
check("test orders stay out", "tax@example.com" not in json.dumps(q("SELECT email FROM shop_orders WHERE test=1 AND email='tax@example.com'")))
check("the period list offers quarters and months with sales", "2025-Q1" in rep and 'value="2025-02"' in rep)

# ---------------------------------------------------------------- one product in several colors (Dec 8, 2026)
def color_form(**kw):
    d = {"name": "Color beanie", "price": "25", "can_pickup": "1", "taxable": "1", "ch_label": "Color", "ch_id": ["", "", "", ""],
         "ch_name": ["Green", "Blue", "", "Oatmeal"], "ch_qty": ["2", "1", "9", ""]}
    d.update(kw)
    return d


def color_product():
    return q("SELECT * FROM shop_products WHERE name LIKE 'Color beanie%' AND archived=0")[0]


def color_buy(color=None, qty=1, client=None, pay=True, **extra):
    g = client or Client(wsgi.application)
    ids = {x["name"]: x["id"] for x in json.loads(color_product()["choices"] or '{"items": []}')["items"]}
    g.post("/shop/cart/add", data=dict({"product_id": CB, "qty": qty}, **({"choice": ids.get(color, color)} if color else {}), **extra))
    if not pay:
        return g, None
    r = g.post("/shop/checkout", data={"name": "Hue Buyer", "email": "hue@example.com", "phone": "4175550133", "agree": "on"})
    if r.status_code != 302:
        return g, body(r)
    code = loc(r).rstrip("/").split("/")[-1]
    g.post("/shop/pay/" + code, data={"card": "4242 4242 4242 4242"})
    return g, code


c.post("/shop/admin/products/new?kind=item", data=color_form(), content_type="multipart/form-data")
cb = color_product()
CB = cb["id"]
ch = json.loads(cb["choices"])
check("colors: saved with their counts, blank rows skipped", [(x["name"], x["qty"]) for x in ch["items"]] == [("Green", 2), ("Blue", 1), ("Oatmeal", None)]
      and len({x["id"] for x in ch["items"]}) == 3 and cb["stock_limit"] is None, ch)
CID = {x["name"]: x["id"] for x in ch["items"]}
pg_ = body(Client(wsgi.application).get("/shop/p/{}".format(CB)))
check("colors: a drop-down the buyer must use", '<select name="choice"' in pg_ and "Oatmeal</option>" in pg_ and "Green (only 2 left)" in pg_ and "required" in pg_)
check("colors: the shop card says so", "Choose your color" in body(Client(wsgi.application).get("/shop/")))
g, _ = color_buy(pay=False)
check("colors: none chosen, nothing added", "Color beanie" not in body(g.get("/shop/cart")) or "Your cart is empty" in body(g.get("/shop/cart")))
g, _ = color_buy("zzzzzz", pay=False)
check("colors: a made-up color is refused", "Your cart is empty" in body(g.get("/shop/cart")))
g, code = color_buy("Blue")
line = q("SELECT l.* FROM shop_order_lines l JOIN shop_orders o ON o.id=l.order_id WHERE o.code=?", code)[0]
check("colors: the order says which", line["choice"] == CID["Blue"] and json.loads(line["answers"])[0] == {"q": "Color", "a": "Blue", "choice": CID["Blue"]}, line)
qw("UPDATE shop_orders SET test=0 WHERE code=?", code)  # (test orders are left out of the spreadsheet)
check("colors: on the buyer's page, the admin order and the spreadsheet", "Blue" in body(g.get("/shop/order/" + code)) and "Blue" in body(c.get("/shop/admin/orders/" + code))
      and "Color: Blue" in body(c.get("/shop/admin/orders.csv")))
mail_ = q("SELECT body FROM outbox WHERE recipient='hue@example.com' ORDER BY id DESC LIMIT 1")
check("colors: in the receipt", mail_ and "Color: Blue" in mail_[0]["body"], mail_)
pg_ = body(Client(wsgi.application).get("/shop/p/{}".format(CB)))
check("colors: a sold-out color can't be picked", "Blue (sold out)" in pg_ and re.search(r'value="%s"[^>]*disabled' % CID["Blue"], pg_))
g, _ = color_buy("Blue", pay=False)
check("colors: ...even by going around the menu", "Your cart is empty" in body(g.get("/shop/cart")))
g, _ = color_buy("Green", qty=5, pay=False)
with_green = body(g.get("/shop/cart"))
check("colors: no more than there are", re.search(r'<option value="2" selected>', with_green), with_green[with_green.find("<select"):][:400])
g, _ = color_buy("Green", client=g, pay=False)
check("colors: ...adding again doesn't get around it", "as many Color beanie (Green)" in body(g.get("/shop/cart")) or re.search(r'<option value="2" selected>', body(g.get("/shop/cart"))))
g, _ = color_buy("Oatmeal", client=g, pay=False)
both = body(g.get("/shop/cart"))
check("colors: two colors are two lines in the cart", both.count("<b>Color beanie</b>") == 2 and "Oatmeal" in both and "Green" in both)
other, code2 = color_buy("Green")
r = g.post("/shop/checkout", data={"name": "Slow", "email": "slow@example.com", "phone": "4175550133", "agree": "on"})
check("colors: someone else got one first", r.status_code == 200 and "Only 1 Color beanie left in Green" in body(r), body(r)[:200])
key = [k for k in re.findall(r'name="qty_([^"]+)"', body(g.get("/shop/cart")))]
g.post("/shop/cart/update", data={"qty_" + k: "1" for k in key})
r = g.post("/shop/checkout", data={"name": "Slow", "email": "slow@example.com", "phone": "4175550133", "agree": "on"})
check("colors: fewer is fine", r.status_code == 302, body(r)[:300])
late, page_ = color_buy("Green")
check("colors: one in someone's checkout is held", page_ is None or "sold out" in str(page_) or "empty" in body(late.get("/shop/cart")), page_)
check("colors: one without a limit keeps selling", color_buy("Oatmeal", qty=3)[1] and color_product()["choices"])
lst = body(c.get("/shop/admin/products"))
check("colors: the product list shows what's left of each", "Blue: 0 left" in lst and "Oatmeal: no limit" in lst, lst[lst.find("Color beanie"):][:700])
ed = body(c.get("/shop/admin/products/{}".format(CB)))
check("colors: the form shows how many sold", "1 sold" in ed and 'value="Green"' in ed and "checked" in ed[ed.find("has_choices"):][:60])
# rename one, restock one, drop one
c.post("/shop/admin/products/{}".format(CB), data=color_form(ch_id=[CID["Green"], CID["Blue"]], ch_name=["Forest green", "Blue"], ch_qty=["2", "3"]), content_type="multipart/form-data")
pg_ = body(Client(wsgi.application).get("/shop/p/{}".format(CB)))
check("colors: renamed, it still counts what's sold; restocked, it's back", "Forest green (sold out)" in pg_ and "Blue (only 2 left)" in pg_ and "Oatmeal" not in pg_, re.findall(r"<option value=.*?</option>", pg_))
g, _ = color_buy("Blue", pay=False)
c.post("/shop/admin/products/{}".format(CB), data=color_form(ch_id=[CID["Green"]], ch_name=["Forest green"], ch_qty=["9"]), content_type="multipart/form-data")
r = g.post("/shop/checkout", data={"name": "Gone", "email": "gone@example.com", "phone": "4175550133", "agree": "on"})
check("colors: one that's dropped while it's in a cart is caught", r.status_code == 200 and "Please choose a color" in body(r))
check("colors: past orders keep theirs", "Blue" in body(c.get("/shop/admin/orders/" + code)))
r = c.post("/shop/admin/products/{}".format(CB), data=color_form(ch_name=["Red", "red", "", ""], ch_qty=["1", "x", "", ""]), content_type="multipart/form-data")
check("colors: doubles and nonsense counts are refused", "listed twice" in body(r) and "should be a number" in body(r) and "Forest green" in color_product()["choices"])
check("colors: ...and what was typed is still there", 'value="Red"' in body(r))
before_ = color_product()
c.post("/shop/admin/products/{}/copy".format(CB))
cp = q("SELECT * FROM shop_products WHERE name='Copy of Color beanie'")[0]
check("colors: a copy keeps the colors, with nothing sold", cp["choices"] == before_["choices"] and "9 left" in body(c.get("/shop/admin/products")))
c.post("/shop/admin/products/{}".format(CB), data={"name": "Color beanie", "price": "25", "can_pickup": "1", "stock_limit": "50"}, content_type="multipart/form-data")
check("colors: turned off, it's an ordinary product again", color_product()["choices"] == "" and color_product()["stock_limit"] == 50
      and 'name="choice"' not in body(Client(wsgi.application).get("/shop/p/{}".format(CB))))
g, _ = color_buy(pay=False)
c.post("/shop/admin/products/{}".format(CB), data=color_form(), content_type="multipart/form-data")
r = g.post("/shop/checkout", data={"name": "Early", "email": "early@example.com", "phone": "4175550133", "agree": "on"})
check("colors: added while it's in a cart, the buyer is asked to choose", r.status_code == 200 and "Please choose a color" in body(r))
c.post("/shop/admin/products/{}".format(CB), data=color_form(one_of_a_kind="1"), content_type="multipart/form-data")
check("colors: a one-of-a-kind piece has none", color_product()["choices"] == "" and color_product()["stock_limit"] == 1)
c.post("/shop/admin/products/{}/remove".format(CB))

# ---------------------------------------------------------------- more photos on a product (Dec 8, 2026)
def up(color=(200, 30, 60)):
    import io
    b = io.BytesIO()
    try:
        from PIL import Image
        Image.new("RGB", (20, 20), color).save(b, "JPEG")
        data = b.getvalue()
    except ImportError:  # no picture library on the Mac: any JPEG-looking bytes do for a check
        data = b"\xff\xd8\xff\xe0" + bytes(color) * 50
    r = c.post("/shop/admin/products/photo", data={"photo_data": "data:image/jpeg;base64," + base64.b64encode(data).decode()})
    return r.status_code, (r.get_json() or {}).get("name")


st_, n1 = up()
st2_, n2 = up((20, 120, 40))
check("more photos: each uploads on its own", st_ == 200 and re.fullmatch(r"[a-f0-9]+\.jpg", n1 or "") and n2 != n1, (st_, n1))
check("more photos: not a photo is refused", c.post("/shop/admin/products/photo", data={"photo_data": "hello"}).status_code == 400)
check("more photos: staff only", Client(wsgi.application).post("/shop/admin/products/photo", data={"photo_data": "x"}).status_code in (302, 303))
form_ = color_form(name="Photo beanie", mp_name=[n1, n2, "../../etc/passwd"], mp_color=["Blue", "Green", ""], mp_main="Oatmeal")
c.post("/shop/admin/products/new?kind=item", data=form_, content_type="multipart/form-data")
pb = q("SELECT * FROM shop_products WHERE name='Photo beanie'")[0]
ph_ = json.loads(pb["photos"])
ids_ = {x["name"]: x["id"] for x in json.loads(pb["choices"])["items"]}
check("more photos: with no main photo, the first becomes it", pb["photo"] == n1 and ph_["main"] == ids_["Blue"], (pb["photo"], ph_))
check("more photos: the rest are kept with their colors, junk names dropped", ph_["more"] == [{"f": n2, "c": ids_["Green"]}], ph_)
c.post("/shop/admin/products/{}".format(pb["id"]), data=dict(form_, name="Photo beanie", mp_name=[n2, n1], mp_color=["Green", ""], mp_main="Blue",
       ch_id=[ids_["Green"], ids_["Blue"], "", ids_["Oatmeal"]]), content_type="multipart/form-data")
pb = q("SELECT * FROM shop_products WHERE name='Photo beanie'")[0]
ph_ = json.loads(pb["photos"])
check("more photos: reordered, and a color typed by name finds its id", pb["photo"] == n1 and ph_["more"] == [{"f": n2, "c": ids_["Green"]}, {"f": n1, "c": ""}] and ph_["main"] == ids_["Blue"], ph_)
if pb["hidden"]:
    c.post("/shop/admin/products/{}/toggle".format(pb["id"]))
pp = body(Client(wsgi.application).get("/shop/p/{}".format(pb["id"])))
check("more photos: small photos under the big one, named by color", pp.count('data-full=') == 3 and 'data-color="{}"'.format(ids_["Green"]) in pp and "<span>Green</span>" in pp and "<span>Blue</span>" in pp)
check("more photos: the photos load", Client(wsgi.application).get("/shop/photos/" + n2).status_code == 200)
ed = body(c.get("/shop/admin/products/{}".format(pb["id"])))
check("more photos: the form shows them with their colors", ed.count('name="mp_name" value="') == 2 + 1 and 'data-name="Green"' in ed and "gallery.js" in ed, ed.count('name="mp_name"'))
c.post("/shop/admin/products/{}".format(pb["id"]), data={"name": "Photo beanie", "price": "25", "can_pickup": "1"}, content_type="multipart/form-data")
pb = q("SELECT * FROM shop_products WHERE name='Photo beanie'")[0]
check("more photos: all removed, the main one stays", pb["photos"] == "" and pb["photo"] == n1 and "data-full=" not in body(Client(wsgi.application).get("/shop/p/{}".format(pb["id"]))))
c.post("/shop/admin/products/{}/remove".format(pb["id"]))

summary = {"database": "postgres" if os.environ.get("DATABASE_URL") else "sqlite", "passed": len(results) - len(failures),
           "total": len(results), "failures": failures}
print(json.dumps(summary, indent=1))
sys.exit(1 if failures else 0)
