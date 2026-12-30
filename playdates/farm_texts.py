"""Texts through Quo (the farm's business phone, formerly OpenPhone), added Dec 30, 2026.

The playdate app has always written its texts into Admin > Messages (the `outbox` table): the booking confirmation
with the ticket link, the moved-booking note, the weather closure, the day-before reminder. This sends them for
real from the farm's Quo number and records what happened on each one, like farm_mail does for email:

  sent     Quo took it (it shows in the Quo app's conversation with that customer)
  waiting  Quo was busy or down, or out of prepaid credits, or the farm's daily limit was reached: tries again
  failed   something trying again won't fix (not a textable number, they replied STOP, a bad key): Send again
  off      texting is switched off (test mode), or Quo isn't set up yet: it only shows in Messages

Setup (Render > Environment, never in chat or code):
  QUO_API_KEY      from Quo: Workspace Settings > API > Generate API key (owners and admins can)
  PLAYDATE_TEXTS   on   (off until playdates go live; the "Send a test text" button works either way)
The number to send from is picked on Admin > Messages > Texting (it's not a secret, so it's a setting).

Only texts about a booking, never ads. Checkout asks for a mobile number and says right beside it that the ticket,
the day-before reminder and weather changes are texted there (that disclosure, at the moment they give the number for
the booking, is their consent for these informational texts); "Don't text me (email only)" opts out, with a warning.
Replies land in the Quo app like any text. A STOP reply is handled by Quo itself: it won't send them anything more, and the
message here says so.

Quo's API (version 2026-03-30): POST /messages {content, from: "PN...", to: ["+1..."]}, GET /phone-numbers.
$0.01 per segment from prepaid credits (Quo > Plans & Billing; turn on auto-recharge). 10 requests a second.
Tests replace call() with a stand-in, so they never reach Quo.

Day-before reminders go out by themselves at the time set on the Texting page, once per booking, from a timer
that runs in each server process. Every send is claimed in the database first, so two processes (Render runs
two, and briefly four during a publish) never send the same text or reminder twice.
"""
import datetime as dt
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

BASE = "https://api.quo.com"
VERSION = "2026-03-30"
TIMEOUT = 15
RETRY_MINUTES = 15
MAX_TRIES = 8
DEFAULT_DAILY_LIMIT = 300
DEFAULT_REMINDER_TIME = "16:00"
MAX_TICKET_TEXTS = 3  # "Text me my ticket" on the ticket page, per booking (stops anyone using a ticket link to pester a number)
CENTRAL = ZoneInfo("America/Chicago")

OUTBOX_COLUMNS = (("text_status", "TEXT DEFAULT ''"), ("text_note", "TEXT DEFAULT ''"), ("text_id", "TEXT DEFAULT ''"),
                  ("text_sent_at", "TEXT DEFAULT ''"), ("text_tries", "INTEGER DEFAULT 0"), ("text_next_try", "TEXT DEFAULT ''"))
BOOKING_COLUMNS = (("reminder_sent_at", "TEXT"), ("ticket_texts", "INTEGER DEFAULT 0"))


class QuoError(Exception):
    pass


def api_key():
    return os.environ.get("QUO_API_KEY", "").strip()


def switched_on():
    return os.environ.get("PLAYDATE_TEXTS", "off").strip().lower() in ("on", "yes", "true", "1")


def call(method, path, body=None):
    """One request to Quo. Returns (HTTP status, parsed JSON or {}). Status 0 = couldn't reach Quo."""
    if os.environ.get("FARM_TEST_MODE"):
        return 0, {"message": "test mode: Quo is never called"}  # the tests put a stand-in here
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={
        "Authorization": api_key(), "Quo-Api-Version": VERSION, "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
    except (urllib.error.URLError, OSError, ValueError) as e:
        return 0, {"message": str(e)}


def quo_message(data):
    """Quo's own words about an error, as best we can find them."""
    if not isinstance(data, dict):
        return ""
    msg = data.get("message") or data.get("title") or ""
    for err in data.get("errors") or []:
        if isinstance(err, dict) and err.get("message"):
            msg = (msg + " " + err["message"]).strip()
    return str(msg)[:300]


def e164(phone):
    """A US/Canada number as +1XXXXXXXXXX, or '' if it can't be one."""
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10 or digits[0] in "01" or digits[3] in "01":
        return ""
    return "+1" + digits


def nice_phone(phone):
    n = e164(phone)
    return "({}) {}-{}".format(n[2:5], n[5:8], n[8:]) if n else (phone or "")


def ensure_schema(con, add_column):
    for name, decl in OUTBOX_COLUMNS:
        add_column(con, "outbox", name, decl)
    for name, decl in BOOKING_COLUMNS:
        add_column(con, "bookings", name, decl)


def setting(con, key, default):
    r = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if not r:
        return default
    try:
        return json.loads(r[0])
    except ValueError:
        return default


def now():
    return dt.datetime.now(CENTRAL).replace(microsecond=0)


def _set(con, oid, **cols):
    keys = list(cols)
    con.execute("UPDATE outbox SET {} WHERE id=?".format(", ".join("{}=?".format(k) for k in keys)), tuple(cols[k] for k in keys) + (oid,))


def sent_today(con, at):
    start = at.replace(hour=0, minute=0, second=0).isoformat()
    return con.execute("SELECT COUNT(*) FROM outbox WHERE channel='text' AND text_status='sent' AND text_sent_at >= ?", (start,)).fetchone()[0]


def deliver(con, oid, by_hand=False, test=False):
    """Sends one Messages row by text. Never raises; returns the new status. Claims the row first, so two server
    processes can't both send it. test: the Texting page's test text (goes out even while texting is switched off)."""
    at = now()
    allowed = ("queued", "waiting", "failed", "off") if by_hand else ("queued", "waiting")
    claimed = con.execute("UPDATE outbox SET text_status='sending', text_next_try=? WHERE id=? AND channel='text' AND text_status IN ({})"
                          .format(", ".join("?" * len(allowed))), ((at + dt.timedelta(minutes=10)).isoformat(), oid) + allowed).rowcount
    if claimed != 1:
        r = con.execute("SELECT text_status FROM outbox WHERE id=?", (oid,)).fetchone()
        return r[0] if r else ""
    row = dict(con.execute("SELECT * FROM outbox WHERE id=?", (oid,)).fetchone())
    to = e164(row.get("recipient"))
    tries = int(row.get("text_tries") or 0)
    if not to:
        _set(con, oid, text_status="failed", text_note="That isn't a US or Canadian phone number we can text.")
        return "failed"
    if not switched_on() and not test:
        _set(con, oid, text_status="off", text_note="Texting is off (test mode). Turn it on with PLAYDATE_TEXTS=on in Render.")
        return "off"
    if not api_key():
        _set(con, oid, text_status="off", text_note="Quo isn't connected yet: add QUO_API_KEY in Render.")
        return "off"
    sender = setting(con, "quo_from_id", "")
    if not sender:
        _set(con, oid, text_status="off", text_note="Pick the number to send from on Messages > Texting.")
        return "off"
    limit = int(setting(con, "texts_daily_limit", DEFAULT_DAILY_LIMIT) or 0)
    if not by_hand and not test and sent_today(con, at) >= limit:
        tomorrow = (at + dt.timedelta(days=1)).replace(hour=7, minute=0, second=0)
        _set(con, oid, text_status="waiting", text_next_try=tomorrow.isoformat(),
             text_note="Held: the farm's daily text limit ({}) was reached. It goes out tomorrow morning.".format(limit))
        return "waiting"
    status, data = call("POST", "/messages", {"content": row["body"], "from": sender, "to": [to], "inboxStatus": "done"})
    said = quo_message(data)
    if status in (200, 201, 202):
        msg = (data or {}).get("data") or {}
        _set(con, oid, text_status="sent", text_id=str(msg.get("id") or ""), text_sent_at=at.isoformat(), text_note="",
             text_tries=tries + 1)
        return "sent"
    later = None
    if status == 400 and "opt" in said.lower():
        note = "They replied STOP, so Quo won't text them. If they want texts again, they can reply START."
    elif status == 400:
        note = "Quo couldn't send it: {}".format(said or "it said the message or number isn't valid.")
    elif status == 401:
        note = "Quo didn't accept the API key. Check QUO_API_KEY in Render."
    elif status == 402:
        note, later = "Quo is out of prepaid credits. Add some in Quo (Plans & Billing) and turn on auto-recharge.", 60
    elif status == 403 and ("cap" in said.lower() or "daily" in said.lower()):
        note, later = "Quo's daily texting limit for your number was reached. It tries again in the morning.", 12 * 60
    elif status == 403:
        note = "Quo says this number can't send that: {}".format(said or "the API key's user may not be on the sending number.")
    elif status == 422:
        note = "Quo couldn't deliver it, and it can't be retried: {}".format(said)
    else:  # 429, 5xx, or Quo unreachable: try again shortly
        note, later = "Quo was busy or couldn't be reached{}. Trying again shortly.".format(" ({})".format(said) if said else ""), RETRY_MINUTES
    if later and tries + 1 < MAX_TRIES:
        _set(con, oid, text_status="waiting", text_note=note, text_tries=tries + 1,
             text_next_try=(at + dt.timedelta(minutes=later)).isoformat())
        return "waiting"
    _set(con, oid, text_status="failed", text_note=note, text_tries=tries + 1)
    return "failed"


def describe(row):
    """A short label and colour for a Messages row's text status (like farm_mail.describe for email)."""
    if row.get("channel") != "text":
        return None
    s = row.get("text_status") or ""
    note = row.get("text_note") or ""
    if s == "sent":
        return {"label": "Texted", "cls": "", "note": note}
    if s in ("queued", "sending"):
        return {"label": "Sending", "cls": "amber", "note": note}
    if s == "waiting":
        try:
            when = dt.datetime.fromisoformat(row.get("text_next_try") or "").astimezone(CENTRAL).strftime("%a %b %-d, %-I:%M %p")
        except ValueError:
            when = ""
        return {"label": "Waiting to text", "cls": "amber", "note": note, "when": when}
    if s == "failed":
        return {"label": "Not texted", "cls": "red", "note": note}
    if s == "off":
        return {"label": "Texting off (test mode)", "cls": "grey", "note": note}
    return {"label": "", "cls": "grey", "note": note}


# ---------------------------------------------------------------- the timer

_wake = threading.Event()
_started = {"pid": None}
_start_lock = threading.Lock()


def wake():
    _wake.set()


def register(pd):
    """Adds Quo texting, automatic reminders and the group-message page to the playdate app (module `pd`)."""
    from flask import abort, flash, redirect, render_template, request, url_for

    import farm_passes as fp
    import farm_stores
    app = pd.app
    logic = pd.logic
    with app.app_context():
        con = pd.dbcompat.connect(pd.DB_PATH)
        ensure_schema(con, fp.add_column)
        con.close()

    def queue(con, oid):
        """Called by the app's send() for every text it writes: mark it to go out, and nudge the timer."""
        _set(con, oid, text_status="queued", text_note="", text_next_try=now().isoformat())
        if os.environ.get("FARM_TEST_MODE"):
            deliver(con, oid)  # test runs have no timer: send it now (they never reach Quo: see call())
            return
        ensure_running()
        wake()

    pd.queue_text = queue

    # ---------------------------------------------------------- what the timer does

    def reminder_body(b, s):
        return "Gooseberry Bridge Farm: See you {}! Your ticket & arrival details: {}".format(pd.text_window(b, s), pd.ticket_link(b["code"]))

    def remind(b, s):
        """Sends one booking's day-before reminder (text if they opted in, and the email), if it hasn't had one. Returns True if sent."""
        if pd.db().execute("UPDATE bookings SET reminder_sent_at=? WHERE id=? AND reminder_sent_at IS NULL",
                           (now().isoformat(), b["id"])).rowcount != 1:
            return False  # someone (the other server process, or the button) already did
        pd.send(b, "text", None, reminder_body(b, s))
        pd.send(b, "email", "See you soon at Gooseberry Bridge Farm",
                "See you {}, arrival window {}. {}\nYour tickets: {}".format(logic.nice_date(b["date"], long=True),
                                                                           logic.window_label(b["window_start"], s),
                                                                           pd.describe(b, s), pd.ticket_link(b["code"])))
        return True

    pd.remind_booking = remind

    def reminders_due(at=None):
        """The automatic day-before reminders whose time has come: for the day `reminder_days` ahead, from the reminder
        time on. Someone who booked after that time today just got their confirmation, so they don't get one too."""
        at = at or now()
        s = pd.get_settings()
        days = int(s.get("reminder_days") or 0)
        if days <= 0:
            return 0
        hh, mm = (str(s.get("reminder_time") or DEFAULT_REMINDER_TIME) + ":00").split(":")[:2]
        send_at = at.replace(hour=int(hh), minute=int(mm), second=0)
        if at < send_at:
            return 0
        target = (at.date() + dt.timedelta(days=days)).isoformat()
        n = 0
        for r in pd.db().execute("SELECT * FROM bookings WHERE date=? AND status='paid' AND reminder_sent_at IS NULL", (target,)).fetchall():
            b = dict(r)
            if (b.get("paid_at") or "") >= send_at.isoformat():
                continue
            n += remind(b, s)
        return n

    def send_waiting(at=None, limit=50):
        at = at or now()
        rows = pd.db().execute("""SELECT id FROM outbox WHERE channel='text' AND (text_status='queued'
                                  OR (text_status IN ('waiting', 'sending') AND text_next_try <= ?)) ORDER BY id LIMIT ?""",
                               (at.isoformat(), limit)).fetchall()
        if rows:
            pd.db().execute("UPDATE outbox SET text_status='waiting' WHERE channel='text' AND text_status='sending' AND text_next_try <= ?",
                            (at.isoformat(),))  # a send that died part way (a restart): try it again
        done = 0
        for r in rows:
            deliver(pd.db(), r[0])
            done += 1
            if done < len(rows):
                time.sleep(0.12)  # Quo allows 10 requests a second
        return done

    def tick(at=None):
        """One round of the timer: reminders whose time has come, then any texts waiting to go out."""
        base = (os.environ.get("FARM_URL") or farm_stores.FARM_URL).rstrip("/") + "/"
        with app.test_request_context("/", base_url=base):
            reminders_due(at)
            send_waiting(at)

    pd.texts_tick = tick

    def loop():
        while True:
            _wake.wait(60)
            _wake.clear()
            try:
                tick()
            except Exception:  # noqa: BLE001  never let the timer die; the next round tries again
                app.logger.exception("Texts timer")

    def ensure_running():
        """Starts the timer in this server process, once. Not in the test runs (they call tick() themselves)."""
        if os.environ.get("FARM_TEST_MODE") or os.environ.get("TEXTS_TIMER", "on").lower() == "off":
            return
        with _start_lock:
            if _started["pid"] == os.getpid():
                return
            _started["pid"] = os.getpid()
        threading.Thread(target=loop, name="farm-texts", daemon=True).start()

    # gunicorn loads the app once and then splits into worker processes; a timer only survives in the process that
    # started it, so each worker starts its own right after the split (and on its first page, as a backstop).
    if hasattr(os, "register_at_fork"):
        os.register_at_fork(after_in_child=ensure_running)

    @app.before_request
    def start_texts_timer():
        ensure_running()

    # ---------------------------------------------------------- staff: the Texting page

    def texting_state():
        s = pd.get_settings()
        return {"on": switched_on(), "key": bool(api_key()), "from_id": s.get("quo_from_id") or "",
                "from_number": s.get("quo_from_number") or "", "reminder_time": s.get("reminder_time") or DEFAULT_REMINDER_TIME,
                "reminder_days": int(s.get("reminder_days") or 0), "limit": int(s.get("texts_daily_limit") or DEFAULT_DAILY_LIMIT)}

    app.jinja_env.globals.update(text_state=describe, texting_state=texting_state, nice_phone=nice_phone)

    @app.route("/admin/texts", methods=["GET", "POST"], endpoint="admin_texts")
    @pd.admin_required
    def admin_texts():
        numbers, f = None, request.form
        if request.method == "POST":
            action = f.get("action")
            if action == "numbers":
                if not api_key():
                    flash("Add QUO_API_KEY in Render first (Quo: Workspace Settings > API > Generate API key).")
                else:
                    status, data = call("GET", "/phone-numbers?limit=50")
                    if status == 200:
                        numbers = [{"id": n.get("id"), "number": n.get("phoneNumber"), "name": n.get("name") or "",
                                    "pretty": n.get("formattedNumber") or n.get("phoneNumber")} for n in (data.get("data") or [])]
                        if not numbers:
                            flash("Quo didn't list any numbers for this API key.")
                    elif status == 401:
                        flash("Quo didn't accept the API key. Check QUO_API_KEY in Render.")
                    else:
                        flash("Couldn't reach Quo just now ({}). Try again in a minute.".format(quo_message(data) or status))
            elif action == "use" and str(f.get("id", "")).startswith("PN"):
                pd.save_setting("quo_from_id", f["id"][:40])
                pd.save_setting("quo_from_number", (f.get("number") or "")[:20])
                flash("Texts will come from {}.".format(nice_phone(f.get("number"))))
                return redirect(url_for("admin_texts"))
            elif action == "settings":
                t = (f.get("reminder_time") or DEFAULT_REMINDER_TIME)[:5]
                if re.fullmatch(r"\d\d:\d\d", t):
                    pd.save_setting("reminder_time", t)
                try:
                    pd.save_setting("reminder_days", max(0, min(7, int(f.get("reminder_days", 1)))))
                    pd.save_setting("texts_daily_limit", max(0, min(5000, int(f.get("limit", DEFAULT_DAILY_LIMIT)))))
                except ValueError:
                    pass
                flash("Saved.")
                return redirect(url_for("admin_texts"))
            elif action == "test":
                to = f.get("phone", "")
                if not e164(to):
                    flash("Enter a US mobile number for the test text.")
                else:
                    cur = pd.db().execute("INSERT INTO outbox(booking_id, channel, recipient, subject, body, created_at, text_status) "
                                          "VALUES (NULL, 'text', ?, NULL, ?, ?, 'queued')",
                                          (to, "Gooseberry Bridge Farm: a test text from the farm apps. It works!", now().isoformat()))
                    result = deliver(pd.db(), cur.lastrowid, test=True)
                    row = pd.db().execute("SELECT text_note FROM outbox WHERE id=?", (cur.lastrowid,)).fetchone()
                    flash("Test text sent to {}. Check your phone.".format(nice_phone(to)) if result == "sent"
                          else "The test text didn't go: {}".format(row[0] if row else result))
                return redirect(url_for("admin_texts"))
        st = texting_state()
        return render_template("admin_texts.html", st=st, numbers=numbers,
                               counts={r[0]: r[1] for r in pd.db().execute(
                                   "SELECT text_status, COUNT(*) FROM outbox WHERE channel='text' GROUP BY text_status")})

    @app.post("/admin/messages/<int:oid>/text-again", endpoint="admin_text_again")
    @pd.admin_required
    def admin_text_again(oid):
        result = deliver(pd.db(), oid, by_hand=True)
        flash({"sent": "Texted.", "off": "Not sent: texting is off or Quo isn't set up (see the note on it).",
               "waiting": "Not sent yet: it's waiting and will go out by itself."}.get(result, "It still couldn't be texted. See the note on it."))
        return redirect(url_for("admin_messages"))

    # ---------------------------------------------------------- staff: message a day's guests

    # Fits one text segment (160) with a ticket link on the farm's address: each extra segment is another cent per guest.
    DEFAULT_GROUP = "Gooseberry Bridge Farm: Sorry, weather closes us {date}. Your ticket is still good. Pick a new day: {link}"
    DEFAULT_SUBJECT = "About your playdate on {date}"

    def fill(text, b, s, link):
        out = text
        for k, v in (("{name}", (b.get("name") or "there").split(" ")[0]), ("{date}", logic.nice_date(b["date"])),
                     ("{time}", logic.window_label(b["window_start"], s)), ("{link}", link)):
            out = out.replace(k, v)
        return out

    @app.route("/admin/message-guests", methods=["GET", "POST"], endpoint="admin_message_guests")
    @pd.admin_required
    def admin_message_guests():
        s = pd.get_settings()
        f = request.form if request.method == "POST" else request.args
        day = f.get("date") or pd.today().isoformat()
        try:
            dt.date.fromisoformat(day)
        except ValueError:
            day = pd.today().isoformat()
        start, end = (f.get("from") or "")[:5], (f.get("to") or "")[:5]
        groups = [dict(r) for r in pd.db().execute("SELECT * FROM bookings WHERE date=? AND status='paid' ORDER BY window_start, id", (day,))]
        if re.fullmatch(r"\d\d:\d\d", start):
            groups = [b for b in groups if b["window_start"] >= start]
        if re.fullmatch(r"\d\d:\d\d", end):
            groups = [b for b in groups if b["window_start"] < end]
        texting = [b for b in groups if b.get("sms_ok") and e164(b.get("phone"))]
        emailing = [b for b in groups if b.get("email")]
        body = (f.get("body") if "body" in f else DEFAULT_GROUP).replace("\r", "")
        subject = f.get("subject") if "subject" in f else DEFAULT_SUBJECT
        let_move = (f.get("let_move") == "1") if request.method == "POST" else True
        close_day = request.method == "POST" and f.get("close_day") == "1"
        do_text = (f.get("do_text") == "1") if request.method == "POST" else True
        do_email = (f.get("do_email") == "1") if request.method == "POST" else True

        def link_for(b):
            return url_for("manage", code=b["code"], _external=True) if let_move else pd.ticket_link(b["code"])

        sample = groups[0] if groups else {"name": "Jane Smith", "date": day, "window_start": "10:00", "code": "SAMPLE00"}
        sample_text = fill(body, sample, s, link_for(sample) if groups else "https://shop.gooseberrybridge.com/m/SAMPLE00")
        seg = pd.text_segments(sample_text)
        cost = round(seg["segments"] * len(texting) * 0.01, 2) if do_text else 0
        if request.method == "POST" and f.get("action") == "send":
            if not body.strip():
                flash("Write the message first.")
            elif not groups:
                flash("Nobody is booked then.")
            elif not (do_text or do_email):
                flash("Tick texts, emails, or both.")
            else:
                if close_day:
                    pd.db().execute("INSERT OR IGNORE INTO stopped_days(date, stopped_at) VALUES (?,?)", (day, now().isoformat()))
                    pd.db().execute("UPDATE stopped_days SET closed=1 WHERE date=?", (day,))
                    pd.db().execute("UPDATE bookings SET status='released' WHERE date=? AND status='held'", (day,))
                for b in groups:
                    if let_move:
                        pd.db().execute("UPDATE bookings SET weather_moved=1 WHERE id=?", (b["id"],))
                    if do_text:
                        pd.send(b, "text", None, fill(body, b, s, link_for(b)))
                    if do_email:
                        pd.send(b, "email", fill(subject, b, s, link_for(b)), fill(body, b, s, link_for(b)))
                flash("Sent to {} group{}: {} by text, {} by email.{}{}".format(
                    len(groups), "" if len(groups) == 1 else "s", len(texting) if do_text else 0, len(emailing) if do_email else 0,
                    " They can each pick a new day from their link." if let_move else "",
                    " {} is closed to new bookings.".format(logic.nice_date(day)) if close_day else ""))
                return redirect(url_for("admin_messages"))
        return render_template("admin_message_guests.html", day=day, start=start, end=end, groups=groups, texting=texting,
                               emailing=emailing, body=body, subject=subject, let_move=let_move, close_day=close_day,
                               do_text=do_text, do_email=do_email, sample_text=sample_text, seg=seg, cost=cost,
                               st=texting_state(), preview=request.method == "POST")

    # ---------------------------------------------------------- guests: "Text me my ticket"

    @app.post("/t/<code>/text", endpoint="ticket_text")
    def ticket_text(code):
        b = pd.booking_by_code(code)
        if b["status"] != "paid":
            abort(404)
        phone = request.form.get("phone", "")
        if not request.form.get("sms_ok"):
            flash("Tick the box to say it's OK to text you.")
        elif not e164(phone):
            flash("Please enter a US mobile number.")
        elif int(b.get("ticket_texts") or 0) >= MAX_TICKET_TEXTS:
            flash("We've already texted this ticket a few times. Please contact us if it isn't arriving.")
        else:
            pd.db().execute("UPDATE bookings SET phone=?, sms_ok=1, ticket_texts=COALESCE(ticket_texts, 0) + 1 WHERE id=?",
                            (phone.strip()[:40], b["id"]))
            b = pd.booking_by_code(code)
            pd.send(b, "text", None, "Gooseberry Bridge Farm: Your playdate ticket for {}: {} Reply STOP to opt out".format(
                pd.text_window(b, pd.get_settings()), pd.ticket_link(code)))
            flash("We'll text your ticket to {}. We'll also text you a reminder the day before.".format(nice_phone(phone)))
        return redirect(url_for("ticket", code=code))
