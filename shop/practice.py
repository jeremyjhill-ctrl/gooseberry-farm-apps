"""Practice time (Dec 24, 2026): a shop that's still being tried out can be filled with sample things and wiped clean.

Switched on per shop ("practice": True in playdates/farm_stores.py). Only Threaded Pastures has it. While it's on:
- anyone signed in to that shop can fill it with made-up fabrics and kits, and can start over (clear every fabric, kit,
  product and practice order; logins, fees and shipping prices stay),
- the shop can't be opened to customers.
Someone from the farm ends practice time, once, for good. After that these pages are gone and nothing here can clear
the shop again. Nothing is ever cleared while the shop holds a real paid order.

The gift link (Dec 24, 2026: Kelly gets her shop on Christmas morning, and typing a password "takes the fun away"):
someone from the farm can make a link, to print as a QR code, that signs one person in when it's opened. It's a long
random code, like a password-reset link, never a password in the address. Anyone holding the code can use it, so:
it works only during practice time, only for a login whose one and only box is this shop, only until it runs out
(1, 3 or 7 days), and it can be switched off. Only its fingerprint is kept, so it's shown once, when it's made.
"""
import base64
import datetime as dt
import hashlib
import json
import os
import secrets

from flask import abort, flash, redirect, render_template, request, session, url_for

from . import shelf

HERE = os.path.dirname(os.path.abspath(__file__))
# Everything someone adds while trying the shop out. Settings, shipping prices and logins are not in this list.
GIFT_DAYS = (1, 3, 7)  # how long a gift link can last
CLEARED = ["shelf_recipe_lines", "shelf_recipes", "shelf_purchases", "shelf_moves", "shelf_pieces", "shelf_stock", "shelf_materials",
           "shop_order_lines", "shop_orders", "shop_labels", "shop_pass_uses", "shop_pass_credits", "shop_pass_holds", "shop_passes",
           "shop_product_credits", "shop_products", "shop_pages", "shop_visits", "outbox"]


def register(app, ctx):
    db, rows, row, now = ctx["db"], ctx["rows"], ctx["row"], ctx["now"]
    settings, save_setting, admin_required = ctx["settings"], ctx["save_setting"], ctx["admin_required"]
    save_photo, farm_staff, has_shelf = ctx["save_photo"], ctx["farm_staff"], ctx["has_shelf"]
    fa, qr_svg, key = ctx["fa"], ctx["qr_svg"], ctx["key"]

    def practicing():
        return not settings().get("practice_over")

    app.jinja_env.globals["PRACTICE"] = practicing
    app.jinja_env.filters["as_time"] = lambda text: dt.datetime.fromisoformat(text)
    app.extensions["practicing"] = practicing

    @app.before_request
    def practice_is_over():
        if (request.endpoint or "").startswith("practice_") and not practicing():
            abort(404)

    def real_orders():
        return row("SELECT COUNT(*) AS n FROM shop_orders WHERE status='paid' AND test=0")["n"]

    def clear(con):
        for table in CLEARED:
            if table.startswith("shelf_") and not has_shelf:
                continue
            con.execute("DELETE FROM {}".format(table))
        con.execute("DELETE FROM shop_settings WHERE key='practice_samples'")

    def changing(work):
        con = db()
        con.execute("BEGIN IMMEDIATE")
        try:
            out = work(con)
        except Exception:
            con.execute("ROLLBACK")
            raise
        con.execute("COMMIT")
        return out

    def counts():
        return {"fabrics": row("SELECT COUNT(*) AS n FROM shelf_materials WHERE archived=0")["n"] if has_shelf else 0,
                "products": row("SELECT COUNT(*) AS n FROM shop_products WHERE archived=0")["n"],
                "orders": row("SELECT COUNT(*) AS n FROM shop_orders WHERE status='paid'")["n"]}

    # ---- the gift link: a QR code that signs one person in, for a few days, during practice time
    def fingerprint(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def only_this_shop(u):
        """A login whose one and only box is this shop (Kelly, Amanda). Never someone from the farm, or with any other box."""
        return bool(u and u["active"] and fa.can(u, key) and not any(fa.can(u, k) for k, _ in fa.APPS if k != key))

    def gift():
        """The gift link as saved: who it's for, when it runs out, how often it's been used. None if there isn't one."""
        g = settings().get("gift_link")
        if not isinstance(g, dict) or not g.get("hash"):
            return None
        g = dict(g, until=dt.datetime.fromisoformat(g["expires"]))
        g["on"] = now() < g["until"]
        return g

    def when(d):
        return "{} {}, {}".format(d.strftime("%A %B"), d.day, d.strftime("%I:%M %p").lstrip("0").lower())

    @app.get("/admin/practice")
    @admin_required
    def practice_home():
        people = [u for u in fa.users() if only_this_shop(u)] if farm_staff() else []
        return render_template("store/practice.html", n=counts(), samples_in=bool(settings().get("practice_samples")), real=real_orders(),
                               gift=gift() if farm_staff() else None, people=people, gift_days=GIFT_DAYS, when=when)

    @app.post("/admin/practice/gift")
    @admin_required
    def practice_gift():
        if not farm_staff():
            abort(403)
        f = request.form
        u = fa.user_by_id(f.get("user_id", type=int) or 0)
        days = f.get("days", type=int)
        if not only_this_shop(u):
            flash("A gift link can only be for a login that opens this shop and nothing else. Check that person's boxes on Logins.")
            return redirect(url_for("practice_home") + "#gift")
        if days not in GIFT_DAYS:
            flash("Choose how long the link should work.")
            return redirect(url_for("practice_home") + "#gift")
        token = secrets.token_urlsafe(24)
        save_setting("gift_link", {"hash": fingerprint(token), "user_id": u["id"], "name": u["name"], "days": days,
                                   "expires": (now() + dt.timedelta(days=days)).isoformat(), "land": "back" if f.get("land") == "back" else "front",
                                   "made_at": now().isoformat(), "uses": 0, "last": ""})
        session["gift_once"] = token  # to show it once on the next page, and never again
        return redirect(url_for("practice_gift_show"))

    @app.get("/admin/practice/gift")
    @admin_required
    def practice_gift_show():
        """The new link and its QR code, to print. Shown once: only the link's fingerprint is kept."""
        token, g = session.pop("gift_once", None), gift()
        if not farm_staff() or not token or not g or g["hash"] != fingerprint(token):
            return redirect(url_for("practice_home") + "#gift")
        link = url_for("practice_hello", token=token, _external=True)
        svg = qr_svg(link)
        svg = svg.replace("Pass QR code", "Gift link QR code") if svg else ""
        resp = app.make_response(render_template("store/gift_link.html", link=link, g=g, when=when, qr=svg,
                                                 qr_file="data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode() if svg else ""))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.post("/admin/practice/gift/off")
    @admin_required
    def practice_gift_off():
        if not farm_staff():
            abort(403)
        db().execute("DELETE FROM shop_settings WHERE key='gift_link'")
        flash("The gift link is switched off. Anyone already signed in with it stays signed in until they log out.")
        return redirect(url_for("practice_home") + "#gift")

    @app.get("/hello/<token>")
    def practice_hello(token):
        """Opening the gift link. A good one signs its person in and goes to the shop. Anything else (wrong, run out,
        switched off, or the login isn't only this shop's any more) just goes to the shop's front door, signed out as before."""
        g = gift()
        u = fa.user_by_id(g["user_id"]) if g and g["on"] and secrets.compare_digest(g["hash"], fingerprint(token)) else None
        if not only_this_shop(u):
            resp = redirect(url_for("home"))
        else:
            save_setting("gift_link", {k: v for k, v in dict(g, uses=int(g.get("uses") or 0) + 1, last=now().isoformat()).items() if k not in ("until", "on")})
            resp = fa.set_cookie(redirect(url_for("admin_home") if g.get("land") == "back" else url_for("home")), request, fa.start_login(u))
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    @app.post("/admin/practice/start-over")
    @admin_required
    def practice_start_over():
        if request.form.get("sure") != "1":
            flash("Tick the box first, so nothing is cleared by accident.")
        elif real_orders():
            flash("There's a real paid order here, so nothing was cleared.")
        else:
            changing(clear)
            flash("All cleared. The shop is empty and ready to start again.")
        return redirect(url_for("practice_home"))

    @app.post("/admin/practice/end")
    @admin_required
    def practice_end():
        """Only someone from the farm: practice time ends for good, with or without one last clearing."""
        if not farm_staff():
            abort(403)
        f = request.form
        if f.get("sure") != "1":
            flash("Tick the box first: ending practice time can't be undone from here.")
            return redirect(url_for("practice_home"))
        if f.get("keep") != "1":
            if real_orders():
                flash("There's a real paid order here, so nothing was cleared and practice time is still on.")
                return redirect(url_for("practice_home"))
            changing(clear)
        save_setting("practice_over", True)
        flash("Practice time is over. {} From here on, nothing can clear the shop.".format(
            "Everything that was here was kept." if f.get("keep") == "1" else "The practice things were cleared."))
        return redirect(url_for("admin_home"))

    def data_url(name):
        with open(os.path.join(HERE, "static", "practice", name), "rb") as fh:
            return "data:image/jpeg;base64," + base64.b64encode(fh.read()).decode()

    @app.post("/admin/practice/samples")
    @admin_required
    def practice_samples():
        """A handful of made-up fabrics, kits and finished things, with drawn pictures, to have something to press."""
        if settings().get("practice_samples") or not has_shelf:
            return redirect(url_for("practice_home"))
        with open(os.path.join(HERE, "static", "practice", "samples.json")) as fh:
            data = json.load(fh)
        photos = {m["photo"]: (save_photo(data_url(m["photo"])), save_photo(data_url("t-" + m["photo"]))) for m in data["materials"] if m.get("photo")}
        pics = {p["photo"]: save_photo(data_url(p["photo"])) for p in data["products"] if p.get("photo")}
        stamp, today = now().isoformat(), now().date()

        def work(con):
            ids = {}
            for m in data["materials"]:
                unit, shop = shelf.unit_for(m["kind"], m.get("unit", "")), m.get("shop", {})
                photo, thumb = photos.get(m.get("photo"), ("", ""))
                words = " ".join((m.get(k) or "").lower() for k in ("name",) + shelf.WORDS)
                cur = con.execute("""INSERT INTO shelf_materials(name, kind, unit, color, designer, collection, vendor, spot, photo, thumb, low_at, search, created_at,
                                                                 price_yd, sell_yd, price_fq, sell_fq, price_pc, sell_pc)
                                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                                  (m["name"], m["kind"], unit, m.get("color", ""), m.get("designer", ""), m.get("collection", ""), m.get("vendor", ""),
                                   m.get("spot", ""), photo or "", thumb or "", m.get("low"), words, stamp, shop.get("price_yd"), shop.get("sell_yd", 0),
                                   shop.get("price_fq"), shop.get("sell_fq", 0), shop.get("price_pc"), shop.get("sell_pc", 0)))
                mid = ids[m["name"]] = cur.lastrowid
                for b in m.get("bought", []):
                    batch = secrets.token_hex(6)
                    shelf.put(con, stamp, "Sample", "buy", mid, b["form"], b["qty"], b["total"], "known", "Bought: {} for {}".format(b["detail"], shelf.usd(b["total"])), batch)
                    con.execute("""INSERT INTO shelf_purchases(bought_on, vendor, material_id, how, detail, form, qty, total, batch, created_at, created_by)
                                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                                ((today - dt.timedelta(days=b.get("days_ago", 30))).isoformat(), m.get("vendor", ""), mid, b["how"], b["detail"], b["form"], b["qty"],
                                 b["total"], batch, stamp, "Sample"))
                for o in m.get("open", []):
                    shelf.put(con, stamp, "Sample", "open", mid, o["form"], o["qty"], o.get("value", 0), o["cost"], "Already on the shelf")
            for i, p in enumerate(data["products"]):
                cur = con.execute("""INSERT INTO shop_products(kind, name, description, photo, price, hidden, fulfillment, taxable, sort, archived, created_at, shelf_kind)
                                     VALUES ('item', ?, ?, ?, ?, 0, 'both', 1, ?, 0, ?, ?)""",
                                  (p["name"], p["description"], pics.get(p.get("photo")) or "", p["price"], i, stamp, p["kind"]))
                pid = cur.lastrowid
                con.execute("INSERT INTO shelf_recipes(product_id, waste_bp, labor_minutes, flat_cost) VALUES (?, 0, ?, ?)", (pid, p.get("minutes", 0), p.get("flat_cost")))
                for j, l in enumerate(p.get("lines", [])):
                    con.execute("INSERT INTO shelf_recipe_lines(product_id, material_id, cut, qty, width, source, sort) VALUES (?,?,?,?,?,?,?)",
                                (pid, ids[l["material"]], l["cut"], l["qty"], l.get("width", 0), l.get("source", "yd"), j + 1))
        changing(work)
        save_setting("practice_samples", True)
        flash("Sample fabrics, kits and finished things are in. Press anything: “Start over” clears it all away.")
        return redirect(url_for("shelf_home"))
