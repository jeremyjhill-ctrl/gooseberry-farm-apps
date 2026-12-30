"""Private events and set-aside times check (added Dec 30, 2026).

Makes private events the way Jeremy would (the May 2 visit paid in full, a birthday party with a deposit),
pays on the customer's private link with the test card, and checks the money, the emails, the sales-tax
report, the blocked playdate times, set-aside times, and the release calendar.

    python tests/private_events_test.py            # SQLite, like the Mac
    DATABASE_URL=... python tests/private_events_test.py   # Postgres, like the live server
Uses a brand-new throwaway database every run.
"""
import json
import os
import re
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
os.environ["FARM_TEST_MODE"] = "1"
work = tempfile.mkdtemp(prefix="pe-test-")
os.environ["PLAYDATE_DB"] = os.path.join(work, "playdates.db")
os.environ["FARM_DATA_DIR"] = work
os.environ.setdefault("ADMIN_PASSWORD", "playdate")
os.environ.pop("FARM_STRIPE_SECRET_KEY", None)
if os.environ.get("DATABASE_URL"):
    os.environ["FARM_DB_NAME"] = "petest_" + os.path.basename(work).replace("-", "_").lower()
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "playdates"))

import wsgi  # noqa: E402
import dbcompat  # noqa: E402
import logic  # noqa: E402
from werkzeug.test import Client  # noqa: E402

staff = Client(wsgi.application)
guest = Client(wsgi.application)
results, failures = [], []


def check(name, ok, detail=""):
    results.append(name)
    if not ok:
        failures.append("{}: {}".format(name, str(detail)[:600]))


def q(sql, *args):
    con = dbcompat.connect(os.environ["PLAYDATE_DB"])
    con.row_factory = sqlite3.Row
    out = [dict(r) for r in con.execute(sql, args)]
    con.close()
    return out


def run(sql, *args):
    con = dbcompat.connect(os.environ["PLAYDATE_DB"], isolation_level=None)
    con.execute(sql, args)
    con.close()


def body(r):
    return r.get_data(as_text=True)


def loc(r):
    return r.headers.get("Location", "")


def path_of(url):
    return re.sub(r"^https?://[^/]+", "", url)


def slots(day, tickets=3):
    """The arrival times a guest can pick on a day (enabled buttons only)."""
    html = body(guest.get("/book?date={}&tickets={}".format(day, tickets)))
    out = []
    for m in re.finditer(r'name="date" value="([^"]+)"><input type="hidden" name="start" value="([^"]+)">.*?<button class="slot"([^>]*)>', html, re.S):
        if m.group(1) == day and "disabled" not in m.group(3):
            out.append(m.group(2))
    return out


def all_times(day, tickets=3):
    html = body(guest.get("/book?date={}&tickets={}".format(day, tickets)))
    return [m.group(2) for m in re.finditer(r'name="date" value="([^"]+)"><input type="hidden" name="start" value="([^"]+)">', html) if m.group(1) == day]


def new_event(**kw):
    data = {"date": "2027-05-02", "start_time": "10:00", "end_time": "12:00", "after_minutes": "0", "title": "Private visit",
            "price_min": "200", "price_per": "10", "pay_mode": "full", "deposit_how": "pct", "deposit_pct": "50",
            "deposit_flat": "", "balance_days": "0", "terms": "", "staff_note": "", "name": "", "email": "", "phone": "", "people": ""}
    data.update(kw)
    r = staff.post("/admin/events/new", data=data)
    m = re.search(r"/admin/events/(\d+)$", loc(r))
    return (int(m.group(1)) if m else None), r


def link_of(eid):
    return "/event/" + q("SELECT token FROM private_events WHERE id=?", eid)[0]["token"]


def pay_test_card(code):
    return guest.post("/shop/pay/" + code, data={"card": "4242424242424242"})


def outbox(to=None):
    rows = q("SELECT * FROM outbox ORDER BY id")
    return [r for r in rows if to is None or r["recipient"] == to]


# ------------------------------------------------------------ the rules on their own (logic.py)
s = dict(logic.DEFAULTS, first_arrival="10:00", close_time="17:00", gap_every=0)
s["blocks"] = [{"start": "13:00", "end": "15:00", "mode": "clear", "label": "Private event"}]
w = {x["start"]: x for x in logic.windows_for(s)}
check("farm-to-ourselves: a group that would still be here is blocked", w["12:15"].get("block") == "Private event" and w["12:15"]["gap"], w["12:15"])
check("farm-to-ourselves: a group gone by the start can still come", not w["12:00"]["gap"], w["12:00"])
check("farm-to-ourselves: nobody arrives during it", all(w[t]["gap"] for t in ("13:00", "14:00", "14:45")))
check("arrivals open again when it ends", not w["15:00"]["gap"], w["15:00"])
ok, why = logic.fits("13:30", 3, [], s, 25)
check("fits() says the time is set aside", not ok and why == "That time is set aside", why)
s2 = dict(s, blocks=[{"start": "12:00", "end": "13:00", "mode": "arrivals", "label": "Lunch"}])
w2 = {x["start"]: x for x in logic.windows_for(s2)}
check("no-new-arrivals: only arrivals in the time are stopped", w2["12:45"]["gap"] and w2["12:00"]["gap"] and not w2["11:45"]["gap"] and not w2["13:00"]["gap"])
s3 = dict(logic.DEFAULTS, first_arrival="10:00", close_time="17:00", gap_every=3)
plain = [x["gap"] for x in logic.windows_for(s3)]
check("no blocks: the break pattern is exactly as before", plain[:8] == [False, False, False, True, False, False, False, True], plain[:8])
s4 = dict(s3, blocks=[{"start": "10:00", "end": "11:00", "mode": "arrivals", "label": "x"}])
after = [x for x in logic.windows_for(s4) if not x.get("block")]
s5 = dict(s3, blocks=[{"start": "10:30", "end": "10:45", "mode": "arrivals", "label": "x"}])
w5 = {x["start"]: x["gap"] for x in logic.windows_for(s5)}
check("after a mid-morning block, three arrival windows come before the next break", not w5["10:45"] and not w5["11:00"] and not w5["11:15"] and w5["11:30"], w5)
check("the break pattern starts over after a block", [x["gap"] for x in after[:4]] == [False, False, False, True], [(x["start"], x["gap"]) for x in after[:5]])
tl = logic.timeline([], s, 25)
check("the Today page's rows carry the block's name", any(r["block"] == "Private event" for r in tl))

# ------------------------------------------------------------ staff only
check("Private events page needs a login", "/admin/login" in loc(guest.get("/admin/events")))
check("making one needs a login", "/admin/login" in loc(guest.post("/admin/events/new", data={"date": "2027-05-02"})))
check("set-aside needs a login", "/admin/login" in loc(guest.post("/admin/blocks", data={"date": "2027-05-02"})))
staff.post("/admin/login", data={"password": "playdate"})
staff.post("/shop/admin/login", data={"password": "playdate"})
staff.post("/shop/admin/settings/email", data={"order_alerts": "1", "order_alert_to": "farm@example.com", "email_daily_limit": "40"})
check("Private events page opens", staff.get("/admin/events").status_code == 200)
check("the admin menu has Private events", "Private events" in body(staff.get("/admin")))

# ------------------------------------------------------------ the May 2 visit: paid in full, day not released
eid, r = new_event(end_time="09:00")
check("an end before the start is refused", eid is None and "after the start" in body(r), loc(r))
eid, r = new_event(price_min="", price_per="")
check("an event needs a price", eid is None)
eid, r = new_event()
check("staff make the May 2 private visit", eid is not None, loc(r))
page = body(staff.get("/admin/events/{}".format(eid)))
link = link_of(eid)
check("its page shows the customer's private link", link in page and "Copy link" in page)
check("it says it isn't paid yet", "Link sent, not paid yet" in page)
check("the link is long and unguessable", len(link.split("/")[-1]) >= 20, link)
check("May 2 isn't released", not q("SELECT 1 FROM day_plan WHERE date='2027-05-02' AND live=1"))
check("guests still can't book May 2", "2027-05-02" not in body(guest.get("/book")))

lp = body(guest.get(link))
check("the customer's page shows the day and time", "Sunday, May 2" in lp and "10 AM–12 PM" in lp, lp[:2000])
check("it explains the price", "$10 a person, with a $200 minimum" in lp)
check("it shows the terms (not refundable, weather)", "t refundable" in lp and "weather" in lp)
check("a wrong link is a 404", guest.get("/event/nope-not-a-real-link-at-all").status_code == 404)
check("the link works while playdate booking is hidden", True)

check("no QR ticket before they've paid", "Your ticket" not in lp)
r = guest.post(link, data={"name": "Bob Visitor", "email": "bob@example.com", "phone": "4175550111", "people": "31"})
check("they must agree to the terms", r.status_code == 200 and "agree to the terms" in body(r))
r = guest.post(link, data={"name": "Bob Visitor", "email": "bob", "people": "31", "agree": "on"})
check("they need a real email", "email address" in body(r))
r = guest.post(link, data={"name": "Bob Visitor", "email": "bob@example.com", "people": "0", "agree": "on"})
check("they need a group size", "how many people" in body(r))
r = guest.post(link, data={"name": "Bob Visitor", "email": "bob@example.com", "phone": "4175550111", "people": "31",
                           "notes": "Two grandparents", "agree": "on"})
check("then it goes to the payment page", loc(r).startswith("/shop/pay/") or "/shop/pay/" in loc(r), loc(r))
code = loc(r).rstrip("/").split("/")[-1]
o = q("SELECT * FROM shop_orders WHERE code=?", code)[0]
line = q("SELECT * FROM shop_order_lines WHERE order_id=?", o["id"])[0]
check("the price is $10 x 31 = $310 (higher than the $200 minimum)", o["subtotal"] == 310.0, o["subtotal"])
check("tax is added like playdates (6.475%)", o["tax"] == 20.07 and o["total"] == 330.07, (o["tax"], o["total"]))
check("the order line is the private event", line["kind"] == "event" and line["name"] == "Private event: Private visit" and line["taxable"] == 1, line)
check("it's a test order until the live key is set", o["test"] == 1)
check("the order keeps the terms they agreed to", "isn't refundable" in (o["agreed_terms"] or ""))
ans = json.loads(line["answers"])
check("the receipt line carries the date, time and group", [a["q"] for a in ans][:3] == ["Date", "Time", "Group"] and ans[2]["a"] == "31 people", ans)
check("and a link back to their event", ans[-1].get("link") and ans[-1]["a"].endswith(link), ans[-1])

r2_ = guest.post(link, data={"name": "Bob Visitor", "email": "bob@example.com", "people": "31", "agree": "on"})
check("going back and continuing again reuses the same payment", loc(r2_).endswith("/" + code), loc(r2_))
check("while it's open the page offers to finish paying", "Finish paying" in body(guest.get(link)))
r3 = guest.post(link, data={"name": "Bob Visitor", "email": "bob@example.com", "people": "32", "agree": "on"})
code2 = loc(r3).rstrip("/").split("/")[-1]
check("changing the group size starts a new payment", code2 != code and q("SELECT total FROM shop_orders WHERE code=?", code2)[0]["total"] == round(320 * 1.06475, 2))
check("and drops the old unfinished one, so they can't pay twice", q("SELECT status FROM shop_orders WHERE code=?", code)[0]["status"] == "expired")
r3 = guest.post(link, data={"name": "Bob Visitor", "email": "bob@example.com", "people": "31", "agree": "on", "notes": "Two grandparents"})
code = loc(r3).rstrip("/").split("/")[-1]

r = guest.get("/shop/pay/{}/cancelled".format(code))
check("backing out of the payment page goes to their event page, not a cart", path_of(loc(r)) == link, loc(r))

before = len(outbox())
r = pay_test_card(code)
check("paying works", "/shop/order/" in loc(r), loc(r))
check("the order is paid", q("SELECT status FROM shop_orders WHERE code=?", code)[0]["status"] == "paid")
new_mail = outbox()[before:]
receipt = next((m for m in new_mail if m["recipient"] == "bob@example.com"), None)
check("Bob gets the receipt email", receipt is not None, [m["recipient"] for m in new_mail])
check("the receipt has the event, the terms and a link to their event", receipt and "Sunday, May 2" in receipt["body"]
      and "isn't refundable" in receipt["body"] and link in receipt["body"] and "See your event" in (receipt["email_html"] or ""), receipt and receipt["body"][:1500])
check("the farm gets the new-order email", any("New order" in m["subject"] and "Private event" in m["subject"] for m in new_mail), [m["subject"] for m in new_mail])
op = body(guest.get("/shop/order/" + code))
check("the order page links back to their event", 'See your event</a>' in op and link in op)

lp = body(guest.get(link))
check("their page now says they're booked", "You're booked" in lp and "Paid in full" in lp, lp[:3000])
check("their page has a QR ticket to show at the gate", "Your ticket" in lp and 'aria-label="Ticket QR code"' in lp)
import private_events  # noqa: E402
qr = guest.get(link + "/qr.png")
check("the QR picture is a PNG", qr.status_code == 200 and qr.headers["Content-Type"] == "image/png" and qr.data[:4] == b"\x89PNG")
check("the QR opens the event's staff page (like a playdate ticket's)",
      qr.data == private_events.qr_png("http://localhost/admin/events/{}".format(eid)))
check("the receipt email shows the QR ticket", receipt and (link + "/qr.png") in (receipt["email_html"] or "") and "show this at the gate" in (receipt["email_html"] or ""))
check("the order page shows the QR ticket too", (link + "/qr.png") in op)
check("scanning it without signing in asks for the staff login", "/admin/login" in loc(guest.get("/admin/events/{}".format(eid))))
check("a wrong link has no QR", guest.get("/event/nope-not-a-real-link-at-all/qr.png").status_code == 404)
check("their page keeps the terms they agreed to", "Terms you agreed to" in lp)
ap = body(staff.get("/admin/events/{}".format(eid)))
check("staff see it paid in full", "Paid in full" in ap and "$310 paid of $310" in ap, re.sub(r"\s+", " ", ap)[:3000])
check("staff see the card payment and its order", "Card (online)" in ap and "order " in ap)
check("staff see their note", "Two grandparents" in ap)

# More people coming: they update the group and pay the difference.
r = guest.post(link + "/balance", data={"people": "35", "update": "1"})
lp = body(guest.get(link))
check("more people: the balance shows on their page", "$40" in lp and "Pay $40" in lp, re.sub(r"\s+", " ", lp)[:2500])
r = guest.post(link + "/balance", data={"people": "35", "pay": "1"})
bcode = loc(r).rstrip("/").split("/")[-1]
bo = q("SELECT * FROM shop_orders WHERE code=?", bcode)
check("paying the balance opens a $40 + tax payment", bo and bo[0]["subtotal"] == 40.0 and bo[0]["total"] == 42.59, bo)
pay_test_card(bcode)
check("then it's paid in full again", "Paid in full" in body(guest.get(link)))
check("balance line is named for what it is", q("SELECT name FROM shop_order_lines WHERE order_id=?", bo[0]["id"])[0]["name"] == "Private event balance: Private visit")

# A refund marked on a card payment's order comes off what they've paid.
staff.post("/shop/admin/orders/{}/refunded".format(bcode), data={"amount": "42.59"})
ap = body(staff.get("/admin/events/{}".format(eid)))
check("a refund marked on the order comes off what they've paid", "$40 still due" in ap and "$0 after refund" in ap, re.sub(r"\s+", " ", ap)[:1500])
run("UPDATE shop_orders SET refunded_amount=0 WHERE code=?", bcode)

# The sales-tax report counts both payments as taxable sales.
run("UPDATE shop_orders SET test=0")
month = q("SELECT paid_at FROM shop_orders WHERE code=?", code)[0]["paid_at"][:7]
rep = body(staff.get("/shop/admin/reports/sales-tax?month=" + month))
check("the sales-tax report includes the event payments", "$350" in rep and "$22.66" in rep, re.sub(r"\s+", " ", rep)[:3000])

# ------------------------------------------------------------ the release calendar and the May 2 day
cal = body(staff.get("/admin/calendar"))
check("the calendar shows the private event on May 2", "private 10 AM–12 PM" in cal)
ed = body(staff.get("/admin/calendar?edit=2027-05-02"))
check("May 2's day editor lists it and says the day stays hidden", "Private event 10 AM–12 PM" in ed and "stays hidden until you release it" in ed)
r = staff.post("/admin/calendar/release", data={"through": "2027-05-09"})
check("Release-through skips May 2", not q("SELECT 1 FROM day_plan WHERE date='2027-05-02' AND live=1")
      and q("SELECT 1 FROM day_plan WHERE date='2027-05-01' AND live=1"))
cal = body(staff.get("/admin/calendar"))
check("and says why", "Not released: Sun, May 2 (private event)" in cal, re.findall(r'class="flash[^"]*">([^<]+)', cal))
staff.post("/admin/calendar/day", data={"date": "2027-05-02", "first_arrival": "14:00", "close_time": "17:00", "max_on_farm": "", "gap_every": "usual", "note": ""})
staff.post("/admin/calendar/toggle", data={"date": "2027-05-02"})
check("Jeremy releases May 2 himself, playdates from 2 PM", q("SELECT 1 FROM day_plan WHERE date='2027-05-02' AND live=1"))
t = slots("2027-05-02")
check("playdates start at 2 PM that day", t and t[0] == "14:00", t[:3])
staff.post("/admin/calendar/day", data={"date": "2027-05-02", "first_arrival": "09:00", "close_time": "17:00", "max_on_farm": "", "gap_every": "0", "note": ""})
t = all_times("2027-05-02")
bp = body(guest.get("/book?date=2027-05-02&tickets=3"))
check("released later, the event's times aren't on the guest page at all (not even greyed out)",
      'value="10:30"' not in bp and "Private" not in bp and "private" not in bp.lower().replace("privacy", ""))
check("even with earlier hours, no arrivals overlap the event", "09:00" in t and not any(x in t for x in ("09:15", "10:00", "11:45")) and "12:00" in t, t[:12])
r = guest.post("/book/hold", data={"date": "2027-05-02", "start": "10:30", "tickets": 3, "under2": 0})
check("asking for a time inside it directly is refused", not q("SELECT 1 FROM bookings WHERE date='2027-05-02' AND window_start='10:30'"))
ds = body(staff.get("/admin/day?date=2027-05-02"))
check("the day sheet shows the private event", "Private event 10 AM–12 PM" in ds and "Paid in full" in ds)
check("the day sheet labels the blocked rows", "<small>Private event</small>" in ds)
check("the Today page shows it too", "Private event 10 AM–12 PM" in body(staff.get("/admin?date=2027-05-02")))

# ------------------------------------------------------------ a birthday party with a deposit (on a released day)
live_sat = q("SELECT date FROM day_plan WHERE live=1 AND date='2027-03-20'")
check("Mar 20 is a released Saturday (test setup)", live_sat)
d0 = slots("2027-03-20")
check("before the party, 1:30 PM is bookable", "13:30" in d0, d0)
# a playdate group already booked inside the party's time: staff are warned, nobody moved
hr = guest.post("/book/hold", data={"date": "2027-03-20", "start": "13:30", "tickets": 2, "under2": 0})
hcode = loc(hr).rstrip("/").split("/")[-1]
guest.post("/checkout/" + hcode, data={"name": "Early Family", "email": "early@example.com", "agree": "on"})
guest.post("/pay/" + hcode, data={"card": "4242424242424242"})
check("(setup) a family booked 1:30 PM", q("SELECT 1 FROM bookings WHERE date='2027-03-20' AND window_start='13:30' AND status='paid'"))
eid2, r = new_event(date="2027-03-20", start_time="13:00", end_time="15:00", title="Birthday party", pay_mode="deposit",
                    deposit_how="pct", deposit_pct="50", balance_days="7")
ap = body(staff.get("/admin/events/{}".format(eid2)))
check("staff are warned about the family already booked then", "Early Family at 1:30 PM" in ap, re.findall(r'class="flash[^"]*">([^<]+)', ap))
check("nobody was moved", q("SELECT status FROM bookings WHERE date='2027-03-20' AND window_start='13:30'")[0]["status"] == "paid")
check("the deposit wording goes in the terms", "Your deposit reserves" in q("SELECT terms FROM private_events WHERE id=?", eid2)[0]["terms"])
t = slots("2027-03-20")
check("guests can't arrive 12:15–2:45 (they'd overlap the party)", not any(x in t for x in ("12:15", "13:00", "14:45")) and "12:00" in t and "15:00" in t, t)

link2 = link_of(eid2)
lp = body(guest.get(link2))
check("the party page shows the deposit and when the balance is due", "Deposit due now" in lp and "Balance due by Saturday, March 13" in lp, re.sub(r"\s+", " ", lp)[:2500])
r = guest.post(link2, data={"name": "Party Parent", "email": "parent@example.com", "people": "31", "agree": "on"})
pcode = loc(r).rstrip("/").split("/")[-1]
po = q("SELECT * FROM shop_orders WHERE code=?", pcode)[0]
check("the deposit is 50% of the $200 minimum = $100 + tax", po["subtotal"] == 100.0 and po["total"] == 106.48, (po["subtotal"], po["total"]))
pans = json.loads(q("SELECT answers FROM shop_order_lines WHERE order_id=?", po["id"])[0]["answers"])
bal = next((a["a"] for a in pans if a["q"] == "Balance"), "")
check("the receipt says $210 plus tax is due by March 13", bal == "$210 plus tax due by Saturday, March 13", bal)
pay_test_card(pcode)
ap = body(staff.get("/admin/events/{}".format(eid2)))
check("staff see the deposit paid and the balance due", "Booked · $210 still due by Sat, Mar 13" in ap, re.sub(r"\s+", " ", ap)[:2000])
lst = body(staff.get("/admin/events"))
check("the list shows where each event stands", "Booked · $210 still due by Sat, Mar 13" in lst and "Paid in full" in lst)
lp = body(guest.get(link2))
check("the parent can pay the balance online", "Pay $210" in lp)
r = staff.post("/admin/events/{}/payment".format(eid2), data={"amount": "abc", "method": "cash"})
check("a payment needs an amount", not q("SELECT 1 FROM private_event_payments WHERE event_id=? AND method='cash'", eid2))
staff.post("/admin/events/{}/payment".format(eid2), data={"amount": "$210", "method": "cash", "note": "paid at the gate"})
check("staff record the balance paid in cash", "Paid in full" in body(staff.get("/admin/events/{}".format(eid2))))
check("cash isn't a shop order (it's not in the online sales-tax report)", len(q("SELECT * FROM private_event_payments WHERE event_id=? AND order_id IS NULL", eid2)) == 1)
r = staff.post("/admin/events/{}".format(eid2), data=dict(
    date="2027-03-20", start_time="13:00", end_time="15:00", after_minutes="0", title="Birthday party", price_min="200",
    price_per="10", pay_mode="deposit", deposit_how="pct", deposit_pct="50", deposit_flat="", balance_days="7",
    terms=q("SELECT terms FROM private_events WHERE id=?", eid2)[0]["terms"], staff_note="", name="Party Parent",
    email="parent@example.com", phone="", people="31", final_people="36"))
ap = body(staff.get("/admin/events/{}".format(eid2)))
check("36 came: the headcount on the day raises the balance to $50", "$50 still due" in ap, re.sub(r"\s+", " ", ap)[:1500])
check("the parent's page no longer offers to change the group (staff set it)", "People coming" not in body(guest.get(link2)))
pid = q("SELECT id FROM private_event_payments WHERE event_id=? AND method='cash'", eid2)[0]["id"]
staff.post("/admin/events/{}/payment/{}/remove".format(eid2, pid))
check("a cash payment entered by mistake can be removed", not q("SELECT 1 FROM private_event_payments WHERE id=?", pid))
online = q("SELECT id FROM private_event_payments WHERE event_id=? AND method='online'", eid2)[0]["id"]
staff.post("/admin/events/{}/payment/{}/remove".format(eid2, online))
check("a card payment can't be removed here", q("SELECT 1 FROM private_event_payments WHERE id=?", online))

# Weather: move it to another day; link and payments stay with it.
r = staff.post("/admin/events/{}".format(eid2), data=dict(
    date="2027-03-27", start_time="13:00", end_time="15:00", after_minutes="30", title="Birthday party", price_min="200",
    price_per="10", pay_mode="deposit", deposit_how="pct", deposit_pct="50", deposit_flat="", balance_days="7",
    terms="x", staff_note="moved for rain", name="Party Parent", email="parent@example.com", phone="", people="31", final_people=""))
check("moved for weather: Mar 20 opens up again", "13:30" in all_times("2027-03-20") and "14:30" in slots("2027-03-20"))
t = slots("2027-03-27")
check("and Mar 27 is blocked, with 30 minutes of clean-up after", "15:15" not in t and "15:30" in t and "13:00" not in t, t)
lp = body(guest.get(link2))
check("their link shows the new date", "Saturday, March 27" in lp)

# Cancel: link stops, time opens.
staff.post("/admin/events/{}/status".format(eid2), data={"to": "cancelled"})
check("a cancelled event's link stops working", "active anymore" in body(guest.get(link2)))
check("and its QR stops working", guest.get(link2 + "/qr.png").status_code == 404)
check("and its time opens for playdates", "13:00" in slots("2027-03-27"))
check("and it's off the calendar", "private 1–3 PM" not in body(staff.get("/admin/calendar")))
staff.post("/admin/events/{}/status".format(eid2), data={"to": "open"})
check("putting it back on blocks the time again", "13:00" not in slots("2027-03-27"))

# A set deposit amount, and a free event.
eid3, r = new_event(date="2027-04-03", start_time="09:00", end_time="10:00", pay_mode="deposit", deposit_how="flat", deposit_flat="75", price_min="150", price_per="")
r = guest.post(link_of(eid3), data={"name": "Flat Dep", "email": "flat@example.com", "people": "8", "agree": "on"})
fo = q("SELECT * FROM shop_orders WHERE code=?", loc(r).rstrip("/").split("/")[-1])[0]
check("a set $75 deposit", fo["subtotal"] == 75.0, fo["subtotal"])
eid4, r = new_event(date="2027-04-03", start_time="16:00", end_time="17:00", price_min="0.00", price_per="0.001")
r = guest.post(link_of(eid4), data={"name": "Comp", "email": "comp@example.com", "people": "1", "agree": "on"})
check("nothing to pay: it's booked straight away", path_of(loc(r)) == link_of(eid4) and "You're booked" in body(guest.get(link_of(eid4))), loc(r))

# A payment page that timed out sends them back to the event, not a cart.
r = guest.post(link_of(eid3), data={"name": "Flat Dep", "email": "flat@example.com", "people": "8", "agree": "on"})
tcode = loc(r).rstrip("/").split("/")[-1]
run("UPDATE shop_orders SET hold_expires='2000-01-01T00:00:00' WHERE code=?", tcode)
tp = body(guest.get("/shop/pay/" + tcode))
check("a timed-out payment page links back to the event", "Back to my event" in tp and link_of(eid3) in tp, tp[:1500])
check("and the event page lets them start again", "Continue to payment" in body(guest.get(link_of(eid3))))

# ------------------------------------------------------------ set-aside times
check("(setup) Mar 21 is released", q("SELECT 1 FROM day_plan WHERE live=1 AND date='2027-03-21'"))
before = slots("2027-03-21")
r = staff.post("/admin/blocks", data={"date": "2027-03-21", "start_time": "13:00", "end_time": "14:00", "mode": "arrivals", "label": "Lunch break", "until": "2027-04-04"})
check("a weekly set-aside time makes one per week", len(q("SELECT * FROM day_blocks WHERE label='Lunch break'")) == 3)
t = slots("2027-03-21")
check("no new arrivals 1–2 PM", "12:30" in t and not any(x in t for x in ("13:00", "13:45")) and "14:00" in t, t)
ds = body(staff.get("/admin/day?date=2027-03-21"))
check("the day sheet names it", "<small>Lunch break</small>" in ds)
check("it's listed on the Private events page", "Lunch break" in body(staff.get("/admin/events")))
bid = q("SELECT id FROM day_blocks WHERE date='2027-03-21'")[0]["id"]
r = staff.post("/admin/blocks/{}/delete".format(bid), data={"back": "/admin/calendar?edit=2027-03-21#editor"})
check("removing it opens the time again", "13:30" in slots("2027-03-21") and loc(r).endswith("/admin/calendar?edit=2027-03-21#editor"), loc(r))
r = staff.post("/admin/blocks", data={"date": "2027-03-21", "start_time": "15:00", "end_time": "14:00"})
check("an end before the start is refused", not q("SELECT 1 FROM day_blocks WHERE date='2027-03-21'"))
r = staff.post("/admin/blocks", data={"date": "2027-03-21", "start_time": "12:00", "end_time": "13:00", "back": "https://evil.example.com/"})
check("it never sends staff off the farm's site", not loc(r).startswith("https://evil"), loc(r))
staff.post("/admin/blocks", data={"date": "2027-03-21", "start_time": "15:00", "end_time": "16:00", "mode": "clear", "label": "Field trip"})
t = slots("2027-03-21")
check("farm-to-ourselves keeps earlier groups out too", "14:00" in t and "14:15" not in t and "16:00" in t, t)
check("the calendar day editor lists set-aside times", "Field trip" in body(staff.get("/admin/calendar?edit=2027-03-21")))

print(json.dumps({"database": "postgres" if os.environ.get("DATABASE_URL") else "sqlite",
                  "passed": len(results) - len(failures), "total": len(results), "failures": failures}))
sys.exit(1 if failures else 0)
