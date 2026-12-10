"""The two emails a bakery customer gets.

  reserved: a Venmo / Cash App / PayPal order is held; here's exactly how to pay.
  paid:     the order is paid (card, or Mollie tapped Mark paid); here's what and where to pick up.

Plain text, short, and written to be replied to: replies go to Mollie's inbox.
"""
import datetime as dt

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

from . import store


def _when(iso_text, tz_name):
    ms = store.parse_ms(iso_text)
    if ms is None:
        return ""
    d = dt.datetime.fromtimestamp(ms / 1000, tz=dt.timezone.utc)
    try:
        d = d.astimezone(ZoneInfo(tz_name or "America/Chicago"))
    except Exception:  # no time zone data: show Central time by fixed offset rather than fail
        d = d.astimezone(dt.timezone(dt.timedelta(hours=-6)))
    return d.strftime("%a, %b %d at %I:%M %p").replace(" 0", " ").replace("at 0", "at ")


def _lines(o):
    out = ["  {} x {}   {}".format(l["qty"], l["name"], store.money(l["qty"] * l["price"])) for l in o["lines"]]
    if o.get("discount"):
        out.append("  App payment discount   -{}".format(store.money(o["discount"])))
    out.append("  Total   {}".format(store.money(o["total"])))
    return "\n".join(out)


def _pickup(o):
    if o.get("pickupWhen"):
        text = "Pickup: {}\n  {}".format(o["pickupWhen"], o["pickupLabel"])
    else:
        text = "Pickup: {}".format(o["pickupLabel"])
    if o.get("pickupDetails"):
        text += "\n  {}".format(o["pickupDetails"])
    if o.get("pickupTime"):
        text += "\n  You said you'd come: {}".format(o["pickupTime"])
    return text


def compose(kind, o, s, order_url):
    shop = s.get("shopName") or "Mollie's Farmhouse Bakery"
    name = o["customer"]["name"].split(" ")[0] or o["customer"]["name"]
    if kind == "reserved":
        pay_by = _when(store.iso(store.hold_until(o, s)), s.get("timezone"))
        how = []
        for a in store.app_links(s, o):
            if a.get("copy"):
                how.append("  {}: send to {}".format(a["app"], a["handle"]))
            else:
                how.append("  {} ({}): {}".format(a["app"], a["handle"], a["url"]))
        subject = "Order #{} is reserved: please send {}".format(o["number"], store.money(o["total"]))
        body = "\n\n".join([
            "Hi {},".format(name),
            "Thanks for your order! It's reserved for you until {}. To finish it, send {} with any of these:".format(pay_by, store.money(o["total"])),
            "\n".join(how),
            'Please put "Order #{}" in the payment note so Mollie can match it up.'.format(o["number"]),
            "Your order:\n" + _lines(o),
            _pickup(o),
            "If it isn't paid by {}, the items go back on sale.".format(pay_by),
            "Your order page: {}".format(order_url),
            "Questions? Just reply to this email.\n{}".format(shop),
        ])
    else:
        subject = "Order #{} is confirmed - {}".format(o["number"], shop)
        body = "\n\n".join([
            "Hi {},".format(name),
            "Your order is paid and confirmed. Thank you!",
            "Your order:\n" + _lines(o),
            _pickup(o),
        ] + ([s["thankYouNote"]] if s.get("thankYouNote") else []) + [
            "Your order page: {}".format(order_url),
            "Questions? Just reply to this email.\n{}".format(shop),
        ])
    return subject, body


def compose_alert(o, s, admin_url, demo=False):
    """Mollie's own heads-up about a new order (Dec 10, 2026). Replying reaches the customer."""
    c = o["customer"]
    first = o["lines"][0]["name"] if o["lines"] else "an order"
    more = len(o["lines"]) - 1
    subject = "New order #{} \u00b7 {} \u00b7 {} \u00b7 {}{}".format(
        o["number"], store.money(o["total"]), c["name"], first, " + {} more".format(more) if more > 0 else "")
    if o.get("payMethod") == "app":
        pay_by = _when(store.iso(store.hold_until(o, s)), s.get("timezone"))
        status = "Reserved: waiting for {} by Venmo, Cash App or PayPal (by {}). Tap Mark paid when it arrives.".format(
            store.money(o["total"]), pay_by)
    elif demo:
        status = "Demo mode: marked paid without a real payment."
    else:
        status = "Paid {} by card through Stripe.".format(store.money(o.get("amountPaid") or o["total"]))
    parts = [status]
    if o.get("bakeName"):
        parts.append("Preorder: {}".format(o["bakeName"]))
    who = ["Customer: {}".format(c["name"]), "Email: {}".format(c["email"])]
    if c.get("phone"):
        who.append("Phone: {}".format(c["phone"]))
    parts += ["\n".join(who), "What they ordered:\n" + _lines(o), _pickup(o).replace("You said you'd come", "They said they'd come")]
    if o.get("allergyNote"):
        parts.append("Allergy note: {}".format(o["allergyNote"]))
    parts.append("Your orders: {}".format(admin_url))
    parts.append("Reply to this email to reach {}.".format(c["name"].split(" ")[0] or c["name"]))
    return subject, "\n\n".join(parts)
