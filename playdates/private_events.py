"""Private events and set-aside times, added Dec 30, 2026.

A private event is a time sold to one group: a birthday party, or a private visit before opening. Staff make
it in Admin > Private events and send the customer its private link. On that page the customer enters their
details and pays, either in full or as a deposit with the balance due later. The payment goes through the farm
shop's card checkout as a shop order, so Stripe, the receipt email, the hello@ alert, the Orders page and the
sales-tax report all work just as they do for the shop. The day doesn't have to be released: the link works
on its own, and while the event stands, playdate guests can't book arrivals that would overlap it.

A set-aside time stops playdate arrivals between two times on one day (a break, chores, a field trip).
"Farm to ourselves" also keeps out earlier groups who would still be here when it starts. "Just no new
arrivals" stops only arrivals in that time.

Both reach the booking rules in one place: sfor() in app.py gives each day's settings its blocks, and
logic.windows_for() marks the arrival windows they cover. Everything else (the guest's list of times,
fits(), the day sheet, moving a booking) follows from that.

Money: a price is "a minimum, or so much a person, whichever is higher". Staff choose how the customer pays when
they book: in full, a deposit (a set amount or a percent of the minimum), or nothing now (book only, for non-profits
and field trips). Staff also choose whether the customer is asked how many are coming: a rough guess, a must-answer,
or not at all, since people rarely know for sure; until someone enters a count, the price is the minimum and the rest
is settled up at the event. The balance is due a set number of days before the event (0 = the day of). Booking with
nothing to pay still makes a $0 shop order, so the customer gets the same receipt (terms, QR ticket) and the farm
the same hello@ alert. Prep time before and clean-up time after are only for staff; customers see start to end. Amounts
here are prices before tax (the playdate tax setting adds tax on top, or counts it as included); an online
payment's tax is on its shop order. Card payments count once their shop order is paid. Cash, Square and
check payments are recorded here only (they're in Square or the cash box already, not in the shop's
sales-tax report).
"""
import datetime as dt
import json
import os
import secrets
import struct
import zlib

import logic

SCHEMA = """
CREATE TABLE IF NOT EXISTS private_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  token TEXT NOT NULL,                 -- the private link: /event/<token>
  date TEXT NOT NULL,
  start_time TEXT NOT NULL,            -- HH:MM
  end_time TEXT NOT NULL,
  after_minutes INTEGER DEFAULT 0,     -- clean-up time after it, kept free of playdate arrivals too
  before_minutes INTEGER DEFAULT 0,    -- prep time before it (the customer never sees prep or clean-up)
  title TEXT DEFAULT 'Private event',  -- what the customer sees: "Birthday party"
  name TEXT DEFAULT '', email TEXT DEFAULT '', phone TEXT DEFAULT '',
  people INTEGER,                      -- the group size they booked for
  final_people INTEGER,                -- the headcount on the day, when staff enter it
  notes TEXT DEFAULT '',               -- the customer's own note
  staff_note TEXT DEFAULT '',          -- only staff see this
  price_min REAL DEFAULT 0,            -- "$200 minimum"
  price_per REAL DEFAULT 0,            -- "$10 a person" (the higher of the two is the price)
  pay_mode TEXT DEFAULT 'full',        -- 'full' when they book | 'deposit' now and the balance later | 'none' book only
  ask_people TEXT DEFAULT 'optional',  -- ask the customer how many: 'optional' (a guess) | 'required' | 'no' 
  deposit_pct REAL,                    -- deposit as a percent of the minimum
  deposit_flat REAL,                   -- or a set amount
  balance_days INTEGER DEFAULT 0,      -- balance due this many days before (0 = the day of the event)
  terms TEXT DEFAULT '',
  status TEXT DEFAULT 'open',          -- 'open' (link out) | 'booked' (staff marked it booked) | 'cancelled'
  agreed_at TEXT,
  created_at TEXT,
  cancelled_at TEXT
);
CREATE TABLE IF NOT EXISTS private_event_payments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_id INTEGER NOT NULL,
  what TEXT DEFAULT '',                -- 'deposit' | 'full' | 'balance' | 'payment'
  amount REAL NOT NULL DEFAULT 0,      -- toward the price (before tax when tax is added on top)
  method TEXT DEFAULT 'online',        -- 'online' (a shop order) | 'cash' | 'square' | 'check' | 'other'
  order_id INTEGER,                    -- online: the shop order that takes the card payment
  note TEXT DEFAULT '',
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS day_blocks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  date TEXT NOT NULL,
  start_time TEXT NOT NULL,
  end_time TEXT NOT NULL,
  mode TEXT DEFAULT 'clear',           -- 'clear' farm to ourselves | 'arrivals' just no new arrivals
  label TEXT DEFAULT '',
  series TEXT DEFAULT '',              -- the same code on every day of one repeating set-aside time ('' = a single day)
  created_at TEXT
);
"""

DEPOSIT_TERMS = (
    "Your deposit is a booking fee. It reserves this date and time just for your group, so it isn't refundable.\n\n"
    "The rest of the price depends on how many people come. We'll settle up with you in person at your event, "
    "or you can pay it on your event page.\n\n"
    "If the weather means we can't hold your event, we'll choose a new date together. We can't give a refund "
    "because of weather.")
NONE_TERMS = (
    "There's nothing to pay now. Your booking reserves this date and time just for your group.\n\n"
    "The price depends on how many people come, and we'll settle up with you in person at your event.\n\n"
    "If the weather means we can't hold your event, we'll choose a new date together. If your plans change, "
    "please let us know as soon as you can.")
FULL_TERMS = (
    "Your payment reserves this date and time just for your group, so it isn't refundable.\n\n"
    "If the weather means we can't hold your event, we'll choose a new date together. We can't give a refund "
    "because of weather.\n\n"
    "The price is based on how many people come. If more people come than you paid for, we'll settle the "
    "difference in person at your event.")
TERMS = {"full": FULL_TERMS, "deposit": DEPOSIT_TERMS, "none": NONE_TERMS}

METHODS = {"online": "Card (online)", "cash": "Cash", "square": "Square", "check": "Check", "other": "Other"}
HOLD_MINUTES = 30  # an unfinished card payment is dropped after this (as the shop's checkout does)


def ensure_schema(con):
    con.executescript(SCHEMA)
    from farm_passes import add_column
    # Dec 30, 2026 (after Jeremy tried it): prep time, and asking for the group size is up to staff.
    add_column(con, "private_events", "before_minutes", "INTEGER DEFAULT 0")
    add_column(con, "private_events", "ask_people", "TEXT DEFAULT 'optional'")
    # Repeating set-aside times on chosen days of the week, removable as one set (Dec 30, 2026).
    add_column(con, "day_blocks", "series", "TEXT DEFAULT ''")


# ---------------------------------------------------------------- money

def r2(x):
    return round(float(x or 0) + 1e-9, 2)


def price_for(e, people):
    """The price for a group: the minimum, or so much a person, whichever is higher."""
    return r2(max(float(e["price_min"] or 0), float(e["price_per"] or 0) * int(people or 0)))


def needs_count(e):
    """True when the price due now can't be worked out without the group size."""
    if e.get("ask_people") == "required":
        return True
    if e["pay_mode"] == "full":
        return not float(e["price_min"] or 0)
    if e["pay_mode"] == "deposit":
        return e.get("deposit_flat") in (None, "") and not float(e["price_min"] or 0)
    return False


def deposit_for(e, people):
    """What they pay when they book. Without a group size, the price is the minimum."""
    if e["pay_mode"] == "none":
        return 0.0
    price = price_for(e, people) if people else r2(e["price_min"])
    if e["pay_mode"] != "deposit":
        return price
    if e.get("deposit_flat") not in (None, ""):
        amount = float(e["deposit_flat"])
    else:
        base = float(e["price_min"] or 0) or price  # no minimum: a percent of their price
        amount = base * float(e.get("deposit_pct") or 0) / 100.0
    return r2(min(amount, price)) if price else r2(amount)


def due_date(e):
    return (dt.date.fromisoformat(e["date"]) - dt.timedelta(days=int(e.get("balance_days") or 0))).isoformat()


def price_rule(e, money):
    """'$10 a person, $200 minimum' in words."""
    mn, pp = float(e["price_min"] or 0), float(e["price_per"] or 0)
    if mn and pp:
        return "{} a person, with a {} minimum".format(money(pp), money(mn))
    if pp:
        return "{} a person".format(money(pp))
    return "{} for your group".format(money(mn))


def deposit_rule(e, money):
    if e["pay_mode"] == "none":
        return "nothing"
    if e["pay_mode"] != "deposit":
        return ""
    if e.get("deposit_flat") not in (None, ""):
        return "{} deposit".format(money(float(e["deposit_flat"])))
    pct = float(e.get("deposit_pct") or 0)
    pct_s = ("%g" % pct)
    return "{}% deposit{}".format(pct_s, " ({} of the {} minimum)".format(money(float(e["price_min"]) * pct / 100.0), money(float(e["price_min"])))
                                     if float(e["price_min"] or 0) else "")


# ---------------------------------------------------------------- reading

def event_by_id(con, eid):
    r = con.execute("SELECT * FROM private_events WHERE id=?", (eid,)).fetchone()
    return dict(r) if r else None


def event_by_token(con, token):
    if not token or len(token) < 16:
        return None
    r = con.execute("SELECT * FROM private_events WHERE token=?", (token,)).fetchone()
    return dict(r) if r else None


def payments(con, e, now_iso):
    """Every payment on the event. A card payment counts once its shop order is paid (less any refund
    marked on the order); one still on its payment page is 'pending'; one that was abandoned is 'dropped'."""
    out = []
    for r in con.execute("""SELECT p.*, o.code AS order_code, o.status AS order_status, o.total AS order_total,
                                   o.tax AS order_tax, o.refunded_amount AS refunded, o.hold_expires AS hold_expires,
                                   o.paid_at AS paid_at, o.test AS order_test
                            FROM private_event_payments p LEFT JOIN shop_orders o ON o.id = p.order_id
                            WHERE p.event_id=? ORDER BY p.id""", (e["id"],)):
        p = dict(r)
        if p["method"] != "online":
            p["state"], p["counted"] = "paid", r2(p["amount"])
        elif p["order_status"] == "paid":
            total = float(p["order_total"] or 0)
            share = 1.0 - min(1.0, float(p["refunded"] or 0) / total) if total else 1.0
            p["state"], p["counted"] = "paid", r2(float(p["amount"]) * share)
        elif p["order_status"] == "pending" and (p["hold_expires"] or "") > now_iso:
            p["state"], p["counted"] = "pending", 0.0
        else:
            p["state"], p["counted"] = "dropped", 0.0
        out.append(p)
    return out


def summary(con, e, s, now_iso, money):
    """Everything a page needs to say where an event stands."""
    pays = payments(con, e, now_iso)
    paid = r2(sum(p["counted"] for p in pays))
    people = e["final_people"] or e["people"] or 0
    known = bool(people)  # until someone enters a count, the price is the minimum and the rest is settled at the event
    price = price_for(e, people) if people else r2(e["price_min"])
    balance = r2(max(0.0, price - paid))
    booked = e["status"] == "booked" or any(p["state"] == "paid" for p in pays)
    pending = next((p for p in reversed(pays) if p["state"] == "pending"), None)
    when_due = "at the event" if not int(e.get("balance_days") or 0) else "by " + short_date(due_date(e))
    if e["status"] == "cancelled":
        state, label = "cancelled", "Cancelled"
    elif not booked:
        state, label = "open", "Link sent, not booked yet"
    elif not known:
        state = "balance"
        label = "Booked · {} paid · settle up {}".format(money(paid), when_due) if paid else "Booked · settle up {}".format(when_due)
    elif balance > 0:
        state, label = "balance", "Booked · {} still due {}".format(money(balance), when_due)
    else:
        state, label = "paid", "Paid in full"
    rate = float(s.get("tax_rate") or 0)
    return {"payments": pays, "paid": paid, "people": people, "price": price, "balance": balance, "booked": booked,
            "pending": pending, "state": state, "label": label, "overpaid": r2(max(0.0, paid - price)) if booked else 0.0,
            "due": due_date(e), "late": state == "balance" and known and due_date(e) < now_iso[:10], "known": known,
            "when_due": when_due,
            "plus_tax": rate > 0 and s.get("tax_mode") != "included"}


def short_date(iso):
    d = dt.date.fromisoformat(iso[:10])
    return d.strftime("%a, %b ") + str(d.day)


def long_date(iso):
    d = dt.date.fromisoformat(iso[:10])
    return d.strftime("%A, %B ") + str(d.day)


def blocks_on(con, d):
    """The times on day d that playdate arrivals must avoid: set-aside times, and every private event that stands
    (from its start to its end plus clean-up time). Each is {start, end, mode, label}."""
    out = []
    for r in con.execute("SELECT * FROM day_blocks WHERE date=? ORDER BY start_time", (d,)):
        out.append({"start": r["start_time"], "end": r["end_time"], "mode": r["mode"] or "clear",
                    "label": (r["label"] or "").strip() or "Set aside"})
    for r in con.execute("SELECT * FROM private_events WHERE date=? AND status <> 'cancelled' ORDER BY start_time", (d,)):
        end = min(24 * 60 - 1, to_min(r["end_time"]) + int(r["after_minutes"] or 0))
        start = max(0, to_min(r["start_time"]) - int(r["before_minutes"] or 0))
        out.append({"start": "{:02d}:{:02d}".format(start // 60, start % 60), "end": "{:02d}:{:02d}".format(end // 60, end % 60), "mode": "clear",
                    "label": "Private event"})
    return out


def to_min(hhmm):
    h, m = str(hhmm).split(":")[:2]
    return int(h) * 60 + int(m)


def overlaps(con, d, start, end, stay, skip_event=None):
    """What's already on day d that a new private event or set-aside time from start to end would run into:
    paid playdate groups who'd still be here, and other private events."""
    a, b = to_min(start), to_min(end)
    groups = [dict(r) for r in con.execute("SELECT * FROM bookings WHERE date=? AND status='paid' ORDER BY window_start", (d,))
              if to_min(r["window_start"]) < b and to_min(r["window_start"]) + stay > a]
    events = [dict(r) for r in con.execute("SELECT * FROM private_events WHERE date=? AND status <> 'cancelled'", (d,))
              if r["id"] != skip_event and to_min(r["start_time"]) < b and to_min(r["end_time"]) > a]
    return groups, events


# ---------------------------------------------------------------- the web pages

def register(pd):
    """Adds private events and set-aside times to the playdate app (module `pd`)."""
    from flask import Response, abort, flash, redirect, render_template, request, url_for

    import farm_passes as fp
    logic = pd.logic
    money = logic.money
    app = pd.app
    with app.app_context():
        con = pd.dbcompat.connect(pd.DB_PATH)
        ensure_schema(con)
        con.close()

    def now_iso():
        return pd.now().isoformat()

    def nice_range(e):
        return logic.short_range(e["start_time"], e["end_time"])

    def summ(e):
        return summary(pd.db(), e, pd.get_settings(), now_iso(), money)

    def event_url(e):
        return url_for("private_event", token=e["token"], _external=True)

    def staff_url(e):
        """What the event's QR code opens: its staff page (balance, "Paid at the farm"). Like a playdate ticket's QR,
        it only works for someone signed in to the admin."""
        return url_for("admin_event", eid=e["id"], _external=True)

    def private_on(day):
        """A day's private events, for the Today page, the day sheet and the calendar."""
        out = []
        for r in pd.db().execute("SELECT * FROM private_events WHERE date=? AND status <> 'cancelled' ORDER BY start_time", (day,)):
            e = dict(r)
            prep = int(e.get("before_minutes") or 0)
            clean = int(e.get("after_minutes") or 0)
            out.append(dict(e, when=nice_range(e), sum=summ(e),
                            prep_from=logic.nice_time(logic.from_min(max(0, to_min(e["start_time"]) - prep))) if prep else "",
                            clean_until=logic.nice_time(logic.from_min(min(1439, to_min(e["end_time"]) + clean))) if clean else ""))
        return out

    def set_aside_on(day):
        return [dict(r) for r in pd.db().execute("SELECT * FROM day_blocks WHERE date=? ORDER BY start_time", (day,))]

    app.jinja_env.globals.update(private_on=private_on, set_aside_on=set_aside_on, METHODS=METHODS,
                                 short_range=logic.short_range)
    # Jinja's capitalize lowercases the rest ("Mon, wed, fri"); this only raises the first letter.
    app.jinja_env.filters["first_up"] = lambda s: (str(s)[:1].upper() + str(s)[1:]) if s else ""

    # ------------------------------------------------------------ the customer's page

    def tax_note(s):
        if float(s.get("tax_rate") or 0) <= 0:
            return ""
        return "plus tax" if s.get("tax_mode") != "included" else "tax included"

    def start_payment(e, what, amount, ip):
        """Opens a card payment for `amount` (toward the price) as a shop order, and returns its code.
        An unfinished one for the same thing and amount is reused; any other unfinished one is dropped first,
        so a customer who goes back and changes their group size doesn't end up with two."""
        s = pd.get_settings()
        con = pd.db()
        tax, total = logic.tax_for(amount, s)
        pre = r2(total - tax)
        when = now_iso()
        con.execute("BEGIN IMMEDIATE")
        try:
            for p in payments(con, e, when):
                if p["state"] != "pending":
                    continue
                if p["what"] == what and r2(p["amount"]) == r2(amount):
                    con.execute("COMMIT")
                    return p["order_code"]
                con.execute("UPDATE shop_orders SET status='expired', hold_expires=NULL WHERE id=? AND status='pending'", (p["order_id"],))
            label = {"deposit": "Private event deposit", "balance": "Private event balance",
                     "booking": "Private event booking"}.get(what, "Private event")
            if e["title"] and e["title"].strip().lower() != "private event":
                label += ": " + e["title"].strip()
            people = e["final_people"] or e["people"] or 0
            answers = [{"q": "Date", "a": long_date(e["date"])}, {"q": "Time", "a": nice_range(e)}]
            if people:
                answers.append({"q": "Group", "a": "About {} {}".format(people, "person" if people == 1 else "people")
                                if not e["final_people"] and e.get("ask_people") != "required" else
                                "{} {}".format(people, "person" if people == 1 else "people")})
            when_due = ("in person at your event" if not int(e.get("balance_days") or 0)
                        else "by " + long_date(due_date(e)))
            if what == "booking":
                answers.append({"q": "To pay", "a": "Nothing now. The price ({}) is settled up {}.".format(price_rule(e, money), when_due)})
            elif what in ("deposit", "full"):
                if people:
                    rest = r2(max(0.0, price_for(e, people) - amount))
                    if rest > 0:
                        answers.append({"q": "Balance", "a": "{}{} due {}".format(
                            money(rest), " " + tax_note(s) if tax_note(s) == "plus tax" else "", when_due)})
                elif e["price_per"]:
                    answers.append({"q": "The rest", "a": "Depends on how many people come ({}); settled up {}".format(
                        price_rule(e, money), when_due)})
            answers.append({"q": "Your event page", "a": event_url(e), "link": True, "label": "See your event",
                            "img": url_for("private_event_qr", token=e["token"], _external=True)})
            key = os.environ.get("FARM_STRIPE_SECRET_KEY", "").strip()
            code = fp.new_code(con, "shop_orders")
            cur = con.execute("""INSERT INTO shop_orders(code, status, name, email, phone, ship_name, subtotal, shipping, tax, total,
                                     agreed_terms, agreed_at, created_at, hold_expires, hold_ip, test)
                                 VALUES (?, 'pending', ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)""",
                              (code, e["name"], e["email"], e["phone"], e["name"], pre, tax, total, e["terms"] or "",
                               e["agreed_at"] or when, when,
                               (pd.now() + dt.timedelta(minutes=HOLD_MINUTES)).isoformat(), ip,
                               0 if "_live_" in key else 1))  # no real money until the farm's live key is set
            oid = cur.lastrowid
            con.execute("""INSERT INTO shop_order_lines(order_id, product_id, kind, name, unit_price, qty, fulfillment, taxable,
                               gift_for, answers) VALUES (?, NULL, 'event', ?, ?, 1, 'event', 1, '[]', ?)""",
                        (oid, label, pre, json.dumps(answers)))
            con.execute("""INSERT INTO private_event_payments(event_id, what, amount, method, order_id, created_at)
                           VALUES (?, ?, ?, 'online', ?, ?)""", (e["id"], what, r2(amount), oid, when))
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        return code

    def to_payment(code):
        return redirect(request.script_root + "/shop/pay/" + code)

    def people_from(form, errors):
        try:
            n = int((form.get("people") or "").strip())
        except ValueError:
            n = 0
        if not 1 <= n <= 500:
            errors.append("Please enter how many people are coming.")
        return n

    @app.route("/event/<token>", methods=["GET", "POST"], endpoint="private_event")
    def private_event(token):
        con = pd.db()
        e = event_by_token(con, token)
        if not e:
            abort(404)
        s = pd.get_settings()
        if e["status"] == "cancelled":
            return render_template("message.html", title="This link isn't active",
                                   body="This private event link isn't active anymore. Please contact us if you have questions.")
        sm = summ(e)
        errors, f = [], request.form
        if request.method == "POST" and not sm["booked"]:
            name, email, phone = f.get("name", "").strip(), f.get("email", "").strip(), f.get("phone", "").strip()
            if needs_count(e) or (f.get("people") or "").strip():
                people = people_from(f, errors)
            else:
                people = e["people"]  # a guess is optional (or not asked): keep whatever staff entered
            if not name:
                errors.append("Please enter your name.")
            if "@" not in email or "." not in email.split("@")[-1]:
                errors.append("Please enter an email address so we can send your receipt.")
            if not f.get("agree"):
                errors.append("Please read and agree to the terms.")
            if not errors:
                con.execute("""UPDATE private_events SET name=?, email=?, phone=?, people=?, notes=?, agreed_at=? WHERE id=?""",
                            (name[:120], email[:200], phone[:40], people, f.get("notes", "").strip()[:1000], now_iso(), e["id"]))
                e = event_by_id(con, e["id"])
                amount = deposit_for(e, people)
                what = "booking" if amount <= 0 else ("deposit" if e["pay_mode"] == "deposit" else "full")
                # Nothing to pay still goes through a $0 shop order: the same receipt (terms, QR ticket) and hello@ alert.
                return to_payment(start_payment(e, what, max(0.0, amount), request.remote_addr or ""))
        return render_template("private_event.html", e=e, sm=sm, errors=errors, f=f, tax_note=tax_note(s),
                               qr=pd.qr_svg(staff_url(e)) if sm["booked"] else None, needs_count=needs_count(e),
                               rule=price_rule(e, money), dep_rule=deposit_rule(e, money),
                               terms=[t for t in (e["terms"] or "").split("\n\n") if t.strip()],
                               when=nice_range(e), long_date=long_date, short_date=short_date, due=due_date(e))

    @app.get("/event/<token>/qr.png", endpoint="private_event_qr")
    def private_event_qr(token):
        """The event's QR code as a picture, for the receipt email."""
        e = event_by_token(pd.db(), token)
        if not e or e["status"] == "cancelled" or not pd.qrcode:
            abort(404)
        return Response(qr_png(staff_url(e)), mimetype="image/png", headers={"Cache-Control": "public, max-age=86400"})

    @app.post("/event/<token>/balance", endpoint="private_event_balance")
    def private_event_balance(token):
        con = pd.db()
        e = event_by_token(con, token)
        if not e or e["status"] == "cancelled":
            abort(404)
        if not summ(e)["booked"]:
            return redirect(url_for("private_event", token=token))
        if (request.form.get("people") or "").strip() and e.get("ask_people") != "no" and not e["final_people"]:
            errors = []
            people = people_from(request.form, errors)
            if errors:
                return redirect(url_for("private_event", token=token))
            con.execute("UPDATE private_events SET people=? WHERE id=?", (people, e["id"]))
        e = event_by_id(con, e["id"])
        sm = summ(e)
        if request.form.get("pay") and sm["balance"] > 0:
            return to_payment(start_payment(e, "balance", sm["balance"], request.remote_addr or ""))
        return redirect(url_for("private_event", token=token))

    # ------------------------------------------------------------ staff pages

    def form_event(f, old=None):
        """The event form's values, checked. Returns (values, errors)."""
        errors = []
        v = {}
        try:
            v["date"] = dt.date.fromisoformat(f.get("date", "")).isoformat()
        except ValueError:
            errors.append("Pick the date.")
        v["start_time"], v["end_time"] = f.get("start_time", "")[:5], f.get("end_time", "")[:5]
        try:
            if to_min(v["end_time"]) <= to_min(v["start_time"]):
                errors.append("The end time has to be after the start time.")
        except (ValueError, IndexError):
            errors.append("Enter a start and end time.")

        def num(key, whole=False, blank=None):
            x = (f.get(key) or "").strip().replace("$", "").replace(",", "").replace("%", "")
            if x == "":
                return blank
            try:
                n = int(x) if whole else float(x)
            except ValueError:
                errors.append("That doesn't look like a number: {}".format(x))
                return blank
            return max(0, n)

        v["after_minutes"] = num("after_minutes", True, 0)
        v["before_minutes"] = num("before_minutes", True, 0)
        v["title"] = (f.get("title") or "").strip()[:80] or "Private event"
        v["name"], v["email"], v["phone"] = (f.get("name") or "").strip()[:120], (f.get("email") or "").strip()[:200], (f.get("phone") or "").strip()[:40]
        v["people"] = num("people", True)
        v["final_people"] = num("final_people", True)
        v["price_min"], v["price_per"] = num("price_min", blank=0), num("price_per", blank=0)
        if not v["price_min"] and not v["price_per"]:
            errors.append("Enter a minimum charge, a price per person, or both.")
        v["pay_mode"] = f.get("pay_mode") if f.get("pay_mode") in ("deposit", "none") else "full"
        v["ask_people"] = f.get("ask_people") if f.get("ask_people") in ("required", "no") else "optional"
        v["deposit_flat"] = num("deposit_flat") if f.get("deposit_how") == "flat" else None
        v["deposit_pct"] = num("deposit_pct") if f.get("deposit_how") != "flat" else None
        if v["pay_mode"] == "deposit":
            if f.get("deposit_how") == "flat" and not v["deposit_flat"]:
                errors.append("Enter the deposit amount.")
            if f.get("deposit_how") != "flat" and not v["deposit_pct"]:
                errors.append("Enter the deposit percent.")
            if f.get("deposit_how") != "flat" and v["deposit_pct"] and v["deposit_pct"] > 100:
                errors.append("The deposit can't be more than 100%.")
        v["balance_days"] = min(365, num("balance_days", True, 0))
        terms = (f.get("terms") or "").replace("\r", "").strip()
        v["terms"] = terms or TERMS[v["pay_mode"]]
        v["staff_note"] = (f.get("staff_note") or "").strip()[:1000]
        return v, errors

    def warn_overlaps(e, skip=None):
        """Flash what an event's time (with prep and clean-up) runs into on its day. Nobody is moved."""
        s = pd.get_settings()
        d = e["date"]
        start_m = max(0, to_min(e["start_time"]) - int(e.get("before_minutes") or 0))
        end_m = min(1439, to_min(e["end_time"]) + int(e.get("after_minutes") or 0))
        groups, events = overlaps(pd.db(), d, logic.from_min(start_m), logic.from_min(end_m), int(s["stay_minutes"]), skip)
        if groups:
            flash("Heads up: {} playdate group{} ({} people) already booked on {} would still be on the farm then: {}. "
                  "Nobody was moved; contact them if they need to change.".format(
                      len(groups), "" if len(groups) == 1 else "s", sum(g["tickets"] for g in groups), logic.nice_date(d),
                      ", ".join("{} at {}".format(g["name"] or "a guest", logic.nice_time(g["window_start"])) for g in groups)))
        if events:
            flash("Heads up: this overlaps another private event that day ({}).".format(
                ", ".join("{} {}".format(x["title"], logic.short_range(x["start_time"], x["end_time"])) for x in events)))

    @app.route("/admin/events", endpoint="admin_events")
    @pd.admin_required
    def admin_events():
        con = pd.db()
        today = pd.today().isoformat()
        show_past = request.args.get("past") == "1"
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM private_events WHERE " + ("date < ?" if show_past else "date >= ?") + " ORDER BY date "
            + ("DESC" if show_past else "") + ", start_time", (today,))]
        for e in rows:
            e["when"], e["sum"] = nice_range(e), summ(e)
        blocks = group_blocks([dict(r) for r in con.execute("SELECT * FROM day_blocks WHERE date >= ? ORDER BY date, start_time", (today,))])
        return render_template("admin_events.html", events=rows, blocks=blocks, show_past=show_past, today=today,
                               new_date=request.args.get("date") or "")

    @app.route("/admin/events/new", methods=["GET", "POST"], endpoint="admin_event_new")
    @pd.admin_required
    def admin_event_new():
        f = request.form
        if request.method == "POST":
            v, errors = form_event(f)
            if not errors:
                con = pd.db()
                token = secrets.token_urlsafe(18)
                cols = ["token", "created_at", "status"] + list(v)
                cur = con.execute("INSERT INTO private_events({}) VALUES ({})".format(", ".join(cols), ", ".join("?" * len(cols))),
                                  [token, now_iso(), "open"] + list(v.values()))
                flash("Saved. Send the customer the link below.")
                warn_overlaps(v, cur.lastrowid)
                return redirect(url_for("admin_event", eid=cur.lastrowid))
            for x in errors:
                flash(x)
        d = request.args.get("date", "")
        blank = {"date": d, "start_time": "", "end_time": "", "after_minutes": 0, "before_minutes": 0, "title": "Private event",
                 "price_min": "", "price_per": "", "pay_mode": "full", "ask_people": "optional", "deposit_pct": 50, "deposit_flat": None, "balance_days": 0,
                 "terms": "", "name": "", "email": "", "phone": "", "people": None, "final_people": None, "staff_note": ""}
        if request.method == "POST":
            blank.update({k: f.get(k) for k in blank if k in f})
        return render_template("admin_event.html", e=blank, new=True, sm=None, TERMS=TERMS)

    @app.route("/admin/events/<int:eid>", methods=["GET", "POST"], endpoint="admin_event")
    @pd.admin_required
    def admin_event(eid):
        con = pd.db()
        e = event_by_id(con, eid)
        if not e:
            abort(404)
        if request.method == "POST":
            v, errors = form_event(request.form, e)
            if errors:
                for x in errors:
                    flash(x)
            else:
                con.execute("UPDATE private_events SET {} WHERE id=?".format(", ".join(k + "=?" for k in v)), list(v.values()) + [eid])
                flash("Saved.")
                keys = ("date", "start_time", "end_time", "after_minutes", "before_minutes")
                if [v[k] or 0 for k in keys] != [e.get(k) or 0 for k in keys]:
                    warn_overlaps(v, eid)
                return redirect(url_for("admin_event", eid=eid))
        sm = summ(e)
        s = pd.get_settings()
        return render_template("admin_event.html", e=e, new=False, sm=sm, url=event_url(e), when=nice_range(e),
                               long_date=long_date, short_date=short_date, rule=price_rule(e, money),
                               dep_rule=deposit_rule(e, money), first_due=deposit_for(e, e["people"] or 0),
                               tax_note=tax_note(s), TERMS=TERMS,
                               shop_order_url=lambda code: request.script_root + "/shop/admin/orders/" + code)

    @app.post("/admin/events/<int:eid>/payment", endpoint="admin_event_payment")
    @pd.admin_required
    def admin_event_payment(eid):
        con = pd.db()
        e = event_by_id(con, eid)
        if not e:
            abort(404)
        f = request.form
        try:
            amount = r2(float((f.get("amount") or "").replace("$", "").replace(",", "")))
        except ValueError:
            amount = 0
        method = f.get("method") if f.get("method") in ("cash", "square", "check", "other") else "other"
        if amount <= 0:
            flash("Enter the amount they paid.")
        else:
            con.execute("""INSERT INTO private_event_payments(event_id, what, amount, method, note, created_at)
                           VALUES (?, 'payment', ?, ?, ?, ?)""", (eid, amount, method, (f.get("note") or "").strip()[:300], now_iso()))
            flash("Recorded {} paid by {}.".format(money(amount), METHODS[method].lower()))
        return redirect(url_for("admin_event", eid=eid) + "#payments")

    @app.post("/admin/events/<int:eid>/payment/<int:pid>/remove", endpoint="admin_event_payment_remove")
    @pd.admin_required
    def admin_event_payment_remove(eid, pid):
        """Takes back a cash/Square/check payment recorded by mistake (card payments are changed in the shop's Orders)."""
        n = pd.db().execute("DELETE FROM private_event_payments WHERE id=? AND event_id=? AND method <> 'online'", (pid, eid)).rowcount
        flash("Removed that payment." if n else "Card payments can't be removed here. Mark a refund on the order in the shop's Orders.")
        return redirect(url_for("admin_event", eid=eid) + "#payments")

    @app.post("/admin/events/<int:eid>/status", endpoint="admin_event_status")
    @pd.admin_required
    def admin_event_status(eid):
        con = pd.db()
        e = event_by_id(con, eid)
        if not e:
            abort(404)
        to = request.form.get("to")
        if to == "cancelled":
            con.execute("UPDATE private_events SET status='cancelled', cancelled_at=? WHERE id=?", (now_iso(), eid))
            flash("Cancelled. Its link no longer works and its time is open for playdates again. No money was refunded: "
                  "if you're giving any back, refund it in Stripe and mark the refund on the order in the shop's Orders.")
        elif to == "open":
            con.execute("UPDATE private_events SET status='open', cancelled_at=NULL WHERE id=?", (eid,))
            flash("Back on. Its link works again and its time is held.")
            warn_overlaps(e, eid)
        elif to == "booked":
            con.execute("UPDATE private_events SET status='booked' WHERE id=?", (eid,))
            flash("Marked booked.")
        return redirect(url_for("admin_event", eid=eid))

    @app.post("/admin/blocks", endpoint="admin_block_add")
    @pd.admin_required
    def admin_block_add():
        f = request.form
        back = f.get("back") or url_for("admin_events") + "#blocks"
        if not back.startswith("/") or back.startswith("//"):
            back = url_for("admin_events")
        try:
            day = dt.date.fromisoformat(f.get("date", ""))
            start, end = f.get("start_time", "")[:5], f.get("end_time", "")[:5]
            if to_min(end) <= to_min(start):
                raise ValueError
        except (ValueError, IndexError):
            flash("Pick a day, and an end time after the start time.")
            return redirect(back)
        until = None
        if f.get("until"):
            try:
                until = dt.date.fromisoformat(f["until"])
            except ValueError:
                until = None
        mode = "arrivals" if f.get("mode") == "arrivals" else "clear"
        label = (f.get("label") or "").strip()[:60]
        con = pd.db()
        # Repeat through a date on the ticked days of the week (Mon=0 ... Sun=6); none ticked = the first day's weekday.
        weekdays = {int(x) for x in f.getlist("days") if x in ("0", "1", "2", "3", "4", "5", "6")} or {day.weekday()}
        days, d = [], day
        while d <= (until or day) and len(days) < 400:
            if d == day and not until or d.weekday() in weekdays:
                days.append(d)
            d += dt.timedelta(days=1)
        if not days:
            flash("None of the days you ticked fall between {} and {}.".format(logic.nice_date(day.isoformat()), logic.nice_date(until.isoformat())))
            return redirect(back)
        series = secrets.token_hex(6) if len(days) > 1 else ""
        for d in days:
            con.execute("INSERT INTO day_blocks(date, start_time, end_time, mode, label, series, created_at) VALUES (?,?,?,?,?,?,?)",
                        (d.isoformat(), start, end, mode, label, series, now_iso()))
        stay = int(pd.get_settings()["stay_minutes"])
        hit = []
        for d in days:
            groups, _ = overlaps(con, d.isoformat(), start, end, stay if mode == "clear" else 0)
            if mode == "arrivals":
                groups = [g for g in groups if to_min(start) <= to_min(g["window_start"]) < to_min(end)]
            hit += groups
        flash("Set aside {} on {}.".format(logic.short_range(start, end),
                                         logic.nice_date(day.isoformat()) if len(days) == 1 else
                                         "{} days ({}), {} through {}".format(len(days), which_days({x.weekday() for x in days}),
                                                                          logic.nice_date(days[0].isoformat()), logic.nice_date(days[-1].isoformat()))))
        if hit:
            flash("Heads up: {} playdate group{} already booked in that time. Nobody was moved; contact them if they need to change.".format(
                len(hit), "" if len(hit) == 1 else "s"))
        return redirect(back)

    @app.post("/admin/blocks/series/<series>/delete", endpoint="admin_block_series_delete")
    @pd.admin_required
    def admin_block_series_delete(series):
        """Removes every upcoming day of a repeating set-aside time at once."""
        n = pd.db().execute("DELETE FROM day_blocks WHERE series=? AND series <> '' AND date >= ?", (series, pd.today().isoformat())).rowcount
        flash("Removed {} day{}. Those times are open for playdates again.".format(n, "" if n == 1 else "s"))
        return redirect(url_for("admin_events") + "#blocks")

    @app.post("/admin/blocks/<int:bid>/delete", endpoint="admin_block_delete")
    @pd.admin_required
    def admin_block_delete(bid):
        pd.db().execute("DELETE FROM day_blocks WHERE id=?", (bid,))
        flash("Removed. That time is open for playdates again.")
        back = request.form.get("back") or ""
        return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("admin_events") + "#blocks")


def event_days(con):
    """{date: ["10–12 PM", ...]} for every private event that stands, for the release calendar."""
    out = {}
    for r in con.execute("SELECT date, start_time, end_time FROM private_events WHERE status <> 'cancelled' ORDER BY date, start_time"):
        a, b = r["start_time"], r["end_time"]
        out.setdefault(r["date"], []).append((a, b))
    return {d: [short(a, b) for a, b in v] for d, v in out.items()}


def qr_png(data, scale=8):
    """A QR code as a PNG picture for emails (same hand-written PNG as the shop's pass QR; needs only qrcode)."""
    import qrcode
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


DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def which_days(weekdays):
    """{0, 2, 4} -> 'Mon, Wed, Fri'; all seven -> 'every day'."""
    if len(weekdays) == 7:
        return "every day"
    return ", ".join(DAY_NAMES[i] for i in sorted(weekdays, key=lambda i: (i + 1) % 7))  # Sunday first, like the calendar


def group_blocks(rows):
    """Upcoming set-aside times for the list: a repeating set is one line (its days, first and last date, how many)."""
    out, sets = [], {}
    for b in rows:
        if not b.get("series"):
            out.append(dict(b, count=1))
            continue
        g = sets.get(b["series"])
        if g is None:
            g = sets[b["series"]] = dict(b, count=0, last=b["date"], weekdays=set())
            out.append(g)
        g["count"] += 1
        g["last"] = b["date"]
        g["weekdays"].add(dt.date.fromisoformat(b["date"]).weekday())
    for g in out:
        if g["count"] > 1:
            g["days_text"] = which_days(g["weekdays"])
    return out


def short(a, b):
    return logic.short_range(a, b)
