"""Texting check (added Dec 30, 2026): texts through Quo, automatic day-before reminders, messaging a day's guests,
and opting in to texts. A stand-in replaces Quo, so nothing is ever really sent.

    python tests/texts_test.py            # SQLite, like the Mac
    DATABASE_URL=... python tests/texts_test.py   # Postgres, like the live server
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
work = tempfile.mkdtemp(prefix="texts-test-")
os.environ["PLAYDATE_DB"] = os.path.join(work, "playdates.db")
os.environ["FARM_DATA_DIR"] = work
os.environ.setdefault("ADMIN_PASSWORD", "playdate")
os.environ.update(PLAYDATE_TEXTS="on", QUO_API_KEY="test-key-not-real")
if os.environ.get("DATABASE_URL"):
    os.environ["FARM_DB_NAME"] = "textstest_" + os.path.basename(work).replace("-", "_").lower()
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "playdates"))

import wsgi  # noqa: E402
import dbcompat  # noqa: E402
import farm_texts  # noqa: E402
from werkzeug.test import Client  # noqa: E402

CENTRAL = ZoneInfo("America/Chicago")
results, failures = [], []


def check(name, ok, detail=""):
    results.append(name)
    if not ok:
        failures.append("{}: {}".format(name, str(detail)[:600]))


real_call = farm_texts.call
check("in test runs the real Quo call refuses to go out", real_call("POST", "/messages", {})[0] == 0)

# The stand-in for Quo: records every request and answers with whatever is queued up next (default: accepted).
calls, answers = [], []


def fake_call(method, path, body=None):
    calls.append({"method": method, "path": path, "body": body})
    if answers:
        return answers.pop(0)
    if path.startswith("/phone-numbers"):
        return 200, {"data": [{"id": "PNfarm123", "phoneNumber": "+14175550100", "formattedNumber": "(417) 555-0100", "name": "Farm line"},
                              {"id": "PNother9", "phoneNumber": "+14175550199", "formattedNumber": "(417) 555-0199", "name": "Jeremy"}]}
    return 202, {"data": {"id": "AC{}".format(len(calls)), "status": "queued"}}


farm_texts.call = fake_call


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


def sends():
    return [c for c in calls if c["path"] == "/messages"]


def open_slot(client, tickets, day=None):
    html = body(client.get("/book?tickets={}{}".format(tickets, "&date=" + day if day else "")))
    for m in re.finditer(r'name="date" value="([^"]+)"><input type="hidden" name="start" value="([^"]+)">.*?<button class="slot"([^>]*)>', html, re.S):
        if "disabled" not in m.group(3) and (day is None or m.group(1) == day):
            return m.group(1), m.group(2)
    return None, None


def book(name, phone="", sms=False, tickets=2, day=None):
    g = Client(wsgi.application)
    d = start = None
    for dd in ([day] if day else [r["date"] for r in q("SELECT date FROM day_plan WHERE live=1 ORDER BY date")]):
        d, start = open_slot(g, tickets, dd)
        if d:
            break
    code = loc(g.post("/book/hold", data={"date": d, "start": start, "tickets": tickets, "under2": 0})).rstrip("/").split("/")[-1]
    data = {"name": name, "email": name.split(" ")[0].lower() + "@example.com", "phone": phone or "(417) 555-0999", "agree": "on"}
    if not sms:
        data["no_texts"] = "on"
    r = g.post("/checkout/" + code, data=data)
    if "/pay/" not in loc(r):
        return code, r
    g.post("/pay/" + code, data={"card": "4242424242424242"})
    return code, r


def texts_for(code):
    bid = q("SELECT id FROM bookings WHERE code=?", code)[0]["id"]
    return q("SELECT * FROM outbox WHERE booking_id=? AND channel='text' ORDER BY id", bid)


# ------------------------------------------------------------ phone numbers
check("(417) 555-0123 becomes +14175550123", farm_texts.e164("(417) 555-0123") == "+14175550123")
check("1-417-555-0123 too", farm_texts.e164("1-417-555-0123") == "+14175550123")
check("too short, or an impossible area code, isn't textable", farm_texts.e164("555-0123") == "" and farm_texts.e164("(017) 555-0123") == ""
      and farm_texts.e164("") == "" and farm_texts.e164("+44 20 7946 0958") == "")

# ------------------------------------------------------------ the Texting page
staff = Client(wsgi.application)
check("the Texting page is staff-only", "/admin/login" in loc(Client(wsgi.application).get("/admin/texts")))
check("so is messaging guests", "/admin/login" in loc(Client(wsgi.application).get("/admin/message-guests")))
staff.post("/admin/login", data={"password": "playdate"})
tp = body(staff.get("/admin/texts"))
check("it says Quo is connected and texting is on, but no number is picked", "QUO_API_KEY is set" in tp and "Not picked yet" in tp and "texts go out for real" in tp)

# Before a number is picked, texts wait on the Messages page and say why.
c1, _ = book("Early Bird", "417-555-0111", sms=True)
t1 = texts_for(c1)
check("no sending number yet: the text is held, and says what to do", t1 and t1[0]["text_status"] == "off" and "Pick the number" in t1[0]["text_note"] and not sends(), t1)

r = staff.post("/admin/texts", data={"action": "numbers"})
check("Find my Quo numbers lists them", "(417) 555-0100" in body(r) and "Farm line" in body(r) and calls[-1]["path"].startswith("/phone-numbers"))
staff.post("/admin/texts", data={"action": "use", "id": "PNfarm123", "number": "+14175550100"})
check("picking one saves it", "(417) 555-0100" in body(staff.get("/admin/texts")))
staff.post("/admin/texts", data={"action": "use", "id": "nope", "number": "+1"})
check("only a real Quo number ID is accepted", q("SELECT value FROM settings WHERE key='quo_from_id'")[0]["value"] == '"PNfarm123"')

staff.post("/admin/messages/{}/text-again".format(t1[0]["id"]))
check("Send again then texts it", texts_for(c1)[0]["text_status"] == "sent" and len(sends()) == 1)

# ------------------------------------------------------------ booking texts
calls.clear()
g = Client(wsgi.application)
d, start = open_slot(g, 2)
hcode = loc(g.post("/book/hold", data={"date": d, "start": start, "tickets": 2, "under2": 0})).rstrip("/").split("/")[-1]
co = body(g.get("/checkout/" + hcode))
box = re.search(r'<input type="checkbox" name="no_texts"[^>]*>', co).group(0)
check("booking texts are the default: the Don't-text-me box starts unticked", "checked" not in box, box)
check("the mobile number is required (for texts)", re.search(r'<input type="tel" name="phone"[^>]*required', co) is not None)
check("beside it: what we text, booking texts only, never ads, and how to stop",
      "text your ticket to this number, plus a reminder the day before and any weather changes" in co and "never ads" in co and "Reply STOP" in co)
check("opting out shows a warning about weather", "you'll only hear by email" in co)
r = g.post("/checkout/" + hcode, data={"name": "Bad Phone", "email": "bad@example.com", "phone": "555", "agree": "on"})
check("no real mobile number: refused", r.status_code == 200 and "mobile number" in body(r))
r = g.post("/checkout/" + hcode, data={"name": "Bad Phone", "email": "", "phone": "", "no_texts": "on", "agree": "on"})
check("email only: no phone needed (the farm only texts or emails, never calls)", r.status_code == 200 and "mobile number" not in body(r) and "valid email" in body(r))
check("their no-texts choice stays ticked, and the phone box isn't required then", "checked" in re.search(r'<input type="checkbox" name="no_texts"[^>]*>', body(r)).group(0)
      and not re.search(r'<input type="tel" name="phone"[^>]*required', body(r)))
r = g.post("/checkout/" + hcode, data={"name": "Email Only", "email": "emailonly@example.com", "phone": "", "no_texts": "on", "agree": "on"})
check("so an email-only guest can book with no phone", "/pay/" in loc(r) and q("SELECT sms_ok, phone FROM bookings WHERE code=?", hcode)[0]["sms_ok"] == 0, loc(r))

c2, _ = book("Text Yes", "(417) 555-0123", sms=True)
s = sends()
check("a booking texts the ticket through Quo", len(s) == 1 and s[0]["body"]["to"] == ["+14175550123"]
      and s[0]["body"]["from"] == "PNfarm123" and "/t/" + c2 in s[0]["body"]["content"], s)
check("it doesn't clutter the Quo inbox (marked done until they reply)", s and s[0]["body"].get("inboxStatus") == "done")
t2 = texts_for(c2)
check("the Messages row says Texted, with Quo's message ID", t2[0]["text_status"] == "sent" and t2[0]["text_id"] == "AC1", t2)
calls.clear()
c3, _ = book("Text No", "(417) 555-0124", sms=False)
check("Don't text me: no text at all", not sends() and not texts_for(c3) and q("SELECT sms_ok FROM bookings WHERE code=?", c3)[0]["sms_ok"] == 0)
check("the done page doesn't claim we texted them", "texted you" not in body(Client(wsgi.application).get("/done/" + c3)))

msgs = body(staff.get("/admin/messages"))
check("Messages shows Texted on a sent text", ">Texted<" in msgs.replace("Texted</span>", "Texted<"))

# ------------------------------------------------------------ what Quo says back
def try_answer(status, data, name, phone="(417) 555-0130"):
    answers.append((status, data))
    code, _ = book(name, phone, sms=True)
    return texts_for(code)[0], code


row, _ = try_answer(400, {"message": "User Opted Out"}, "Stop Person")
check("they replied STOP: not texted, and says so", row["text_status"] == "failed" and "replied STOP" in row["text_note"], row)
row, _ = try_answer(402, {"message": "Insufficient credits"}, "No Credit")
check("out of Quo credits: waits and says to add credits", row["text_status"] == "waiting" and "prepaid credits" in row["text_note"], row)
row, _ = try_answer(401, {"message": "Unauthorized"}, "Bad Key")
check("a bad key: not texted, says to check the key", row["text_status"] == "failed" and "QUO_API_KEY" in row["text_note"], row)
row, busy_code = try_answer(503, {}, "Busy Quo")
check("Quo busy: waits and tries again", row["text_status"] == "waiting" and row["text_tries"] == 1, row)
row, _ = try_answer(0, {"message": "timed out"}, "No Network")
check("Quo unreachable: waits too", row["text_status"] == "waiting", row)
row, _ = try_answer(403, {"message": "A2P 10DLC daily cap reached"}, "Capped")
check("Quo's daily cap: waits until morning", row["text_status"] == "waiting" and "daily texting limit" in row["text_note"], row)

later = dt.datetime.now(CENTRAL) + dt.timedelta(hours=13)
before = len(sends())
wsgi.playdates.texts_tick(later)
row = texts_for(busy_code)[0]
check("when the time comes, waiting texts go out by themselves", row["text_status"] == "sent" and len(sends()) > before, row)
check("ones that can't be fixed by waiting aren't retried",
      all(r["text_status"] == "failed" for r in q("SELECT * FROM outbox WHERE channel='text' AND text_note LIKE '%replied STOP%'")))

# A text can't be sent twice, even if two server processes reach for it together.
oid = texts_for(c2)[0]["id"]
run("UPDATE outbox SET text_status='queued' WHERE id=?", oid)
n0 = len(sends())
con = dbcompat.connect(os.environ["PLAYDATE_DB"], isolation_level=None)
con.row_factory = sqlite3.Row
farm_texts.deliver(con, oid)
farm_texts.deliver(con, oid)
con.close()
check("a claimed text is only sent once", len(sends()) == n0 + 1)

# A send that died part way (a restart) is picked up again.
run("UPDATE outbox SET text_status='sending', text_next_try='2000-01-01T00:00:00' WHERE id=?", oid)
wsgi.playdates.texts_tick()
check("a half-finished send is retried after a restart", q("SELECT text_status FROM outbox WHERE id=?", oid)[0]["text_status"] == "sent")

# The farm's own daily limit.
staff.post("/admin/texts", data={"action": "settings", "reminder_days": "1", "reminder_time": "16:00", "limit": "1"})
row, _ = try_answer(202, {"data": {"id": "ACx"}}, "Over Limit")
check("past the farm's daily limit, texts wait for tomorrow", row["text_status"] == "waiting" and "daily text limit" in row["text_note"], row)
staff.post("/admin/texts", data={"action": "settings", "reminder_days": "1", "reminder_time": "16:00", "limit": "300"})
answers.clear()

# Texting switched off: rows only show on Messages.
os.environ["PLAYDATE_TEXTS"] = "off"
cx, _ = book("Switched Off", "(417) 555-0140", sms=True)
row = texts_for(cx)[0]
check("switched off: not sent, labelled test mode", row["text_status"] == "off" and "test mode" in row["text_note"].lower(), row)
r = staff.post("/admin/texts", data={"action": "test", "phone": "(417) 555-0199"})
check("the test text still goes out while switched off", sends()[-1]["body"]["to"] == ["+14175550199"] and "test text" in sends()[-1]["body"]["content"])
check("and says so", "Test text sent" in body(staff.get("/admin/texts")))
os.environ["PLAYDATE_TEXTS"] = "on"

# ------------------------------------------------------------ "Text me my ticket" on the ticket page
tk = body(Client(wsgi.application).get("/t/" + c3))
check("a guest who didn't opt in sees Get your ticket by text", "Get your ticket by text" in tk)
check("one who did doesn't", "Get your ticket by text" not in body(Client(wsgi.application).get("/t/" + c2)))
gg = Client(wsgi.application)
gg.post("/t/{}/text".format(c3), data={"phone": "(417) 555-0124"})
check("they have to tick the box", not texts_for(c3) and q("SELECT sms_ok FROM bookings WHERE code=?", c3)[0]["sms_ok"] == 0)
r = gg.post("/t/{}/text".format(c3), data={"phone": "(417) 555-0124", "sms_ok": "on"})
t3 = texts_for(c3)
check("then the ticket is texted and they're opted in", t3 and t3[0]["text_status"] == "sent" and "/t/" + c3 in t3[0]["body"]
      and q("SELECT sms_ok FROM bookings WHERE code=?", c3)[0]["sms_ok"] == 1, t3)
for _ in range(4):
    gg.post("/t/{}/text".format(c3), data={"phone": "(417) 555-0124", "sms_ok": "on"})
check("a ticket link can't be used to pester a number (3 at most)", len(texts_for(c3)) == 3, len(texts_for(c3)))

# ------------------------------------------------------------ automatic day-before reminders
day = q("SELECT date FROM bookings WHERE code=?", c2)[0]["date"]
target = dt.date.fromisoformat(day)
eve = dt.datetime.combine(target - dt.timedelta(days=1), dt.time(15, 59), CENTRAL)
on_day = [b for b in q("SELECT * FROM bookings WHERE date=? AND status='paid'", day)]
opted = [b for b in on_day if b["sms_ok"] and farm_texts.e164(b["phone"])]
n0 = len(sends())
wsgi.playdates.texts_tick(eve)
check("before the reminder time: nothing", not [c for c in sends()[n0:] if "See you" in c["body"]["content"]]
      and not q("SELECT 1 FROM bookings WHERE reminder_sent_at IS NOT NULL"))
wsgi.playdates.texts_tick(eve + dt.timedelta(minutes=2))
rem = [c for c in sends()[n0:] if "See you" in c["body"]["content"]]
check("at 4 PM the day before, every opted-in group gets a reminder text", len(rem) == len(opted) and len(opted) >= 2, (len(rem), len(opted)))
check("with their window and ticket link on the farm's address", rem and "shop.gooseberrybridge.com/t/" in rem[0]["body"]["content"], rem[:1])
emails = q("SELECT * FROM outbox WHERE channel='email' AND subject='See you soon at Gooseberry Bridge Farm'")
check("and everyone booked gets the reminder email", len(emails) == len(on_day), (len(emails), len(on_day)))
check("each booking is marked reminded", all(b["reminder_sent_at"] for b in q("SELECT * FROM bookings WHERE date=? AND status='paid'", day)))
n1 = len(sends())
wsgi.playdates.texts_tick(eve + dt.timedelta(hours=2))
r = staff.post("/admin/remind", data={"date": day})
check("nobody gets a second reminder (timer again, or the Today button)", len(sends()) == n1, len(sends()) - n1)
check("the button says they already had theirs", "already had theirs" in body(staff.get("/admin?date=" + day)))
# Someone who books after the reminder time doesn't get one.
late, _ = book("Late Booker", "(417) 555-0150", sms=True, tickets=1)
run("UPDATE bookings SET date=?, paid_at=?, reminder_sent_at=NULL WHERE code=?", day, (eve + dt.timedelta(hours=1)).isoformat(), late)
wsgi.playdates.texts_tick(eve + dt.timedelta(hours=3))
check("someone who booked after 4 PM the day before isn't reminded (they just got their ticket)",
      q("SELECT reminder_sent_at FROM bookings WHERE code=?", late)[0]["reminder_sent_at"] is None)
staff.post("/admin/texts", data={"action": "settings", "reminder_days": "0", "reminder_time": "16:00", "limit": "300"})
run("UPDATE bookings SET reminder_sent_at=NULL WHERE date=?", day)
n2 = len(sends())
wsgi.playdates.texts_tick(eve + dt.timedelta(hours=1))
check("0 days before switches reminders off", len(sends()) == n2)
staff.post("/admin/texts", data={"action": "settings", "reminder_days": "1", "reminder_time": "16:00", "limit": "300"})

# ------------------------------------------------------------ messaging a day's guests
quiet, _ = book("Phone No Texts", "(417) 555-0190", sms=False, tickets=1)
run("UPDATE bookings SET date=? WHERE code=?", day, quiet)
mg = body(staff.get("/admin/message-guests?date=" + day))
groups_on_day = q("SELECT * FROM bookings WHERE date=? AND status='paid'", day)
check("the page counts who'd get it", "{} groups booked".format(len(groups_on_day)) in mg, re.sub(r"\s+", " ", mg)[:1500])
check("and shows who's email only", "email only (said no to texts)" in mg and "(417) 555-0190" not in mg)
check("the default message is the weather one, with their own link", "weather closes us" in mg and "{link}" in mg)
check("nothing is sent until you preview", "Send to" not in mg)
check("the default fits one text segment, even with the farm's full link", len("Gooseberry Bridge Farm: Sorry, weather closes us Wed, Mar 31. Your ticket is still good. Pick a new day: https://shop.gooseberrybridge.com/booking/ABCD2345") <= 160
      and "Gooseberry Bridge Farm: Sorry, weather closes us {date}. Your ticket is still good. Pick a new day: {link}" in mg)
pv = staff.post("/admin/message-guests", data={"date": day, "body": "Hi {name}! Rain on {date}. New day: {link}", "subject": "Rain on {date}",
                                               "let_move": "1", "do_text": "1", "do_email": "1", "action": "preview"})
pb = body(pv)
first = groups_on_day and sorted(groups_on_day, key=lambda b: (b["window_start"], b["id"]))[0]
check("the preview fills in the first guest's name and link", first and "Hi {}!".format(first["name"].split(" ")[0]) in pb and "/booking/" + first["code"] in pb,
      re.sub(r"\s+", " ", pb)[:2000])
check("it shows the segments and about what the texts cost", "segment" in pb and "$0.0" in pb)
check("and offers to send", "Send to {} group".format(len(groups_on_day)) in pb)
n3 = len(sends())
e0 = len(q("SELECT * FROM outbox WHERE channel='email'"))
r = staff.post("/admin/message-guests", data={"date": day, "body": "Hi {name}! Rain on {date}. New day: {link}", "subject": "Rain on {date}",
                                              "let_move": "1", "close_day": "1", "do_text": "1", "do_email": "1", "action": "send"})
new_texts = sends()[n3:]
opted_now = [b for b in groups_on_day if b["sms_ok"] and farm_texts.e164(b["phone"])]
check("texts go only to guests who opted in", len(new_texts) == len(opted_now) and not any("+14175550190" in c["body"]["to"] for c in new_texts),
      (len(new_texts), len(opted_now)))
check("(the day has a guest with a phone who didn't opt in)", any(b["code"] == quiet for b in groups_on_day))
check("each with their own name and their own link", all("/booking/" in t["body"]["content"] for t in new_texts)
      and len({t["body"]["content"] for t in new_texts}) == len(new_texts))
check("everyone gets the email", len(q("SELECT * FROM outbox WHERE channel='email'")) - e0 == len(groups_on_day))
check("they can each move themselves (even inside the cutoff)", all(b["weather_moved"] for b in q("SELECT * FROM bookings WHERE date=? AND status='paid'", day)))
check("and the day is closed to new bookings", q("SELECT closed FROM stopped_days WHERE date=?", day)[0]["closed"] == 1)
check("it reports what went out", "by text" in body(staff.get("/admin/messages")))
# A time range narrows it.
other_day = q("SELECT date FROM bookings WHERE status='paid' AND date <> ? ORDER BY date", day)
c5, _ = book("Morning One", "(417) 555-0161", sms=True, day=None)
d5 = q("SELECT date, window_start FROM bookings WHERE code=?", c5)[0]
mg = body(staff.post("/admin/message-guests", data={"date": d5["date"], "from": "23:00", "body": "x", "subject": "x", "action": "preview"}))
check("a time range leaves out groups arriving outside it", "0 groups booked" in mg)
mg = body(staff.get("/admin/message-guests?date=2099-01-01"))
check("a day with nobody booked can't be sent", "0 groups booked" in mg and "Send to" not in mg)

# ------------------------------------------------------------ weather closing from the Today page uses Quo too
c6, _ = book("Close Me", "(417) 555-0170", sms=True)
d6 = q("SELECT date FROM bookings WHERE code=?", c6)[0]["date"]
staff.post("/admin/stop", data={"date": d6})
n4 = len(sends())
staff.post("/admin/close", data={"date": d6})
check("Close day & message guests texts through Quo", any("/booking/" + c6 in c["body"]["content"] for c in sends()[n4:]))

# ------------------------------------------------------------ the Messages page
answers.append((503, {}))
cw, _ = book("Still Waiting", "(417) 555-0180", sms=True)
staff.post("/admin/messages/clear")
check("Clear keeps texts that are still waiting to go out", any(r["text_status"] == "waiting" for r in q("SELECT * FROM outbox WHERE channel='text'")))
answers.clear()

print("FAILS", failures) if failures else None
print(json.dumps({"database": "postgres" if os.environ.get("DATABASE_URL") else "sqlite",
                  "passed": len(results) - len(failures), "total": len(results), "failures": failures}))
sys.exit(1 if failures else 0)
