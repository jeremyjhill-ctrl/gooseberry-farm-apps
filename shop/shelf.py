"""The Shelf (Dec 24, 2026): what a maker has on hand, what it cost, and what each kit costs to make.

A section of the shop that's switched on per shop ("shelf": True in playdates/farm_stores.py). Only Threaded Pastures
(Kelly's quilt shop) has it. The farm shop and Charlotte's Threads never load this file's pages.

How it keeps count:
- Whole numbers only, never floats. Money is cents. Fabric is ten-thousandths of a yard (UNIT), so eighths, fat quarters
  (1/4 yd) and fat eighths (1/8 yd) are exact. Strips (count x width / 36) aren't a clean decimal, so they round UP.
- Every change to the shelf is a line in shelf_moves (opened, bought, cut, cost set, taken back). shelf_stock is the
  running total of those lines, kept beside them so lists stay quick with 1,000 fabrics.
- A fabric's yardage and its precut fat quarters are separate counts ("forms": yd, fq). Other things are pieces (pc),
  or yards too when they come off a roll (batting, lace): how a thing is measured is its own choice, not its type.
  Each form carries its own cost, because precuts cost more per yard than bolts. "Cut fat quarters" moves yards, and
  what they cost, into the fat-quarter count.
- Yardage is kept as pieces (shelf_pieces), so the longest single piece is always known. A cut comes off the shortest
  piece that's long enough, which keeps the long pieces long.
- Cost is Known, Estimated or Unknown. Unknown is never treated as $0: a kit with an Unknown material shows no margin.

The pages use the Threaded Pastures look and its plain words ("Costs you", "You keep", "Fabric shelf").

A fabric (or panel, pattern...) can carry a shop price for each way it sells: a yard, a fat quarter, or each. Until a
shopper can buy a cut (stage 3: holding yards at checkout, shipping), listed fabric shows in the shop to her and her helpers only.

Still to come (see claude/threaded-pastures.md in the project): Make kits with undo, Sold one on Etsy, count corrections,
spreadsheet downloads, and a shopper buying fabric by the yard from this same count.
"""
import csv
import datetime as dt
import io
import re
import secrets
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from flask import Response, abort, flash, jsonify, redirect, render_template, request, session, url_for

UNIT = 10000                 # one yard
FQ, F8 = UNIT // 4, UNIT // 8  # a fat quarter and a fat eighth, as yardage
KINDS = [("fabric", "Fabric"), ("panel", "Panel"), ("batting", "Batting"), ("pattern", "Pattern"), ("notion", "Notion"), ("packaging", "Packaging")]
KIND_NAMES = dict(KINDS)
# How each kind can be measured, the usual way first. Fabric is always yards. Panels, patterns and packaging are always
# counted. Batting comes off a roll by the yard (or packaged, counted). Notions are counted (or by the yard: lace, binding).
MEASURES = {"fabric": ("yd",), "panel": ("pc",), "batting": ("yd", "pc"), "pattern": ("pc",), "notion": ("pc", "yd"), "packaging": ("pc",)}
# "What are you adding?": the button for each kind, and the heading on its screen.
ADDING = [("fabric", "Fabric", "By the yard, off a bolt", "Add fabric"),
          ("panel", "A panel", "A printed piece, counted one by one", "Add a panel"),
          ("batting", "Batting", "Off a roll, or packaged", "Add batting"),
          ("pattern", "A pattern", "Printed patterns you tuck into kits or sell", "Add a pattern"),
          ("notion", "A notion", "Thread, buttons, zippers, lace", "Add a notion"),
          ("packaging", "Packaging", "Bags, labels, boxes", "Add packaging")]
SELL_WAYS = {"yd": "a yard", "fq": "a fat quarter", "pc": "each"}
COSTS = [("known", "Known"), ("estimated", "Estimated"), ("unknown", "Unknown")]
# What a product is, so the shop can sort it under Quilt kits, Finished quilts or Crochet.
PRODUCT_KINDS = [("kit", "A quilt kit"), ("bundle", "A fabric bundle"), ("quilt", "A finished quilt"), ("crochet", "Crochet"), ("", "Something else")]
# "Add something to sell": the button for each, a line under it, and whether it's made from the shelf (has a recipe).
SELLING = [("kit", "A quilt kit", "Fabric cut and counted for one quilt", True),
           ("bundle", "A fabric bundle", "Fat quarters or cuts that go together", True),
           ("quilt", "A finished quilt", "One of a kind, ready to wrap", False),
           ("crochet", "Crochet", "Dishcloths, hats, blankets", False),
           ("other", "Something else", "Stickers, patterns, anything", False)]
RANK = {"known": 0, "estimated": 1, "unknown": 2}
PER_PAGE = 50
WORDS = ("color", "designer", "collection", "vendor", "spot")  # the words kept with a fabric, all searchable
SORTS = [("name", "Name"), ("designer", "Designer"), ("collection", "Collection"), ("most", "Most on the shelf"), ("least", "Least on the shelf"), ("newest", "Newest first")]
SORT_SQL = {"name": "LOWER(m.name), m.id",
            "designer": "CASE WHEN m.designer = '' THEN 1 ELSE 0 END, LOWER(m.designer), LOWER(m.collection), LOWER(m.name), m.id",
            "collection": "CASE WHEN m.collection = '' THEN 1 ELSE 0 END, LOWER(m.collection), LOWER(m.name), m.id",
            "most": "COALESCE(s.qty, 0) DESC, LOWER(m.name), m.id", "least": "COALESCE(s.qty, 0), LOWER(m.name), m.id", "newest": "m.id DESC"}
MAX_IMPORT_ROWS = 3000
DEFAULTS = {
    # Fees are settings (Settings on the Kits & pricing page). Etsy in the US, checked Dec 24, 2026: 6.5% transaction +
    # 3% payment processing, and 25 cents processing + 20 cents listing on each sale. Her own site: Stripe's 2.9% + 30 cents.
    "shelf_etsy_pct": "9.5", "shelf_etsy_fixed": 45,
    "shelf_site_pct": "2.9", "shelf_site_fixed": 30,
    "shelf_target": "50",          # the margin she's aiming for, percent of the price
    "shelf_labor_on": False,       # labor is left out of costs until this is turned on
    "shelf_labor_rate": 1500,      # cents an hour
    # Shipping fabric by the yard, in steps she sets on the Shipping page: [up to this many yards (ten-thousandths), cents].
    # The starting steps follow what fits in a mailer, a padded flat rate envelope, and the medium and large flat rate boxes.
    "ship_fabric_steps": [[2 * 10000, 700], [6 * 10000, 1300], [20 * 10000, 2100], [30 * 10000, 2900]],
    "ship_panel_yards": 10000,     # what one panel counts as, toward those steps
}
MAX_STEPS = 12
GLYPHS = {1250: "⅛", 2500: "¼", 3750: "⅜", 5000: "½", 6250: "⅝", 7500: "¾", 8750: "⅞"}
TYPED = {"⅛": "1/8", "¼": "1/4", "⅜": "3/8", "½": "1/2", "⅝": "5/8", "¾": "3/4", "⅞": "7/8", "⅓": "1/3", "⅔": "2/3"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS shelf_materials (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'fabric',   -- fabric | panel | batting | pattern | notion | packaging
  unit TEXT NOT NULL DEFAULT 'yd',       -- how it's measured. yd: ten-thousandths of a yard. pc: counted (see MEASURES)
  color TEXT DEFAULT '', designer TEXT DEFAULT '', collection TEXT DEFAULT '', vendor TEXT DEFAULT '', spot TEXT DEFAULT '',
  photo TEXT DEFAULT '', thumb TEXT DEFAULT '',
  low_at INTEGER,                        -- low-stock mark in the base unit (blank = none)
  reserve INTEGER DEFAULT 0,             -- yards kept back for kits when fabric sells by the yard (stage 3)
  search TEXT DEFAULT '',                -- name, color, designer, collection, vendor and shelf spot in small letters
  archived INTEGER DEFAULT 0,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS shelf_stock (
  material_id INTEGER NOT NULL,
  form TEXT NOT NULL,                    -- yd (yardage) | fq (precut fat quarters) | pc (pieces)
  qty INTEGER NOT NULL DEFAULT 0,
  value INTEGER NOT NULL DEFAULT 0,      -- cents paid for what's on the shelf in this form
  cost TEXT NOT NULL DEFAULT 'unknown',  -- known | estimated | unknown
  ref_qty INTEGER DEFAULT 0, ref_value INTEGER DEFAULT 0,  -- the last cost per unit, for pricing a kit while the shelf is empty
  PRIMARY KEY (material_id, form)
);
CREATE TABLE IF NOT EXISTS shelf_pieces (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  material_id INTEGER NOT NULL,
  len INTEGER NOT NULL                   -- one continuous piece of yardage
);
CREATE TABLE IF NOT EXISTS shelf_moves (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL, by_whom TEXT DEFAULT '',
  kind TEXT NOT NULL,                    -- open | buy | cut | cost | undo (later: make, sold, etsy, fix)
  material_id INTEGER, product_id INTEGER,
  form TEXT DEFAULT '', qty INTEGER NOT NULL DEFAULT 0, value INTEGER NOT NULL DEFAULT 0,
  note TEXT DEFAULT '', batch TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS shelf_purchases (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  bought_on TEXT NOT NULL, vendor TEXT DEFAULT '',
  material_id INTEGER NOT NULL,
  how TEXT NOT NULL,                     -- yards | bolt | fq | bundle | pieces
  detail TEXT DEFAULT '',                -- in words: "1 bolt of 15 yd"
  form TEXT NOT NULL, qty INTEGER NOT NULL,
  total INTEGER NOT NULL,                -- cents paid, shipping included
  receipt TEXT DEFAULT '',
  batch TEXT DEFAULT '', undone_at TEXT DEFAULT '',
  created_at TEXT, created_by TEXT
);
CREATE TABLE IF NOT EXISTS shelf_recipes (
  product_id INTEGER PRIMARY KEY,
  waste_bp INTEGER DEFAULT 0,            -- waste, in hundredths of a percent (500 = 5%)
  labor_minutes INTEGER DEFAULT 0,
  flat_cost INTEGER,                     -- cents, for a product with no recipe (crochet goods)
  etsy_price INTEGER,                    -- cents, when the Etsy price differs from the shop price
  notes TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS shelf_recipe_lines (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  product_id INTEGER NOT NULL,
  material_id INTEGER NOT NULL,
  cut TEXT NOT NULL,                     -- yd | fq | f8 | strip | pc
  qty INTEGER NOT NULL,                  -- yd: ten-thousandths of a yard. Otherwise how many
  width INTEGER DEFAULT 0,               -- strips: how wide, in hundredths of an inch
  source TEXT DEFAULT 'yd',              -- fat quarters: yd = cut from yardage, fq = from the precut count
  sort INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_shelf_materials_name ON shelf_materials(archived, name);
CREATE INDEX IF NOT EXISTS ix_shelf_materials_designer ON shelf_materials(archived, designer);
CREATE INDEX IF NOT EXISTS ix_shelf_materials_collection ON shelf_materials(archived, collection);
CREATE INDEX IF NOT EXISTS ix_shelf_moves_material ON shelf_moves(material_id);
CREATE INDEX IF NOT EXISTS ix_shelf_pieces_material ON shelf_pieces(material_id);
CREATE INDEX IF NOT EXISTS ix_shelf_lines_product ON shelf_recipe_lines(product_id);
CREATE INDEX IF NOT EXISTS ix_shelf_purchases_material ON shelf_purchases(material_id)
"""


class Short(Exception):
    """There isn't enough on the shelf (or no single piece is long enough)."""

    def __init__(self, have, longest=None):
        Exception.__init__(self, "not enough on the shelf")
        self.have, self.longest = have, longest


# ---------------------------------------------------------------- exact numbers
def half_up(x):
    """A fraction to the nearest whole number, halves up (47.6875 cents -> 48 is wrong: this works in the units given)."""
    x = Fraction(x)
    return int((x.numerator * 2 + x.denominator) // (x.denominator * 2))


def ceil(x):
    x = Fraction(x)
    return int(-((-x.numerator) // x.denominator))


def parse_yards(text):
    """'3.25', '3 1/4', '3-1/4', '3¼', '1/2 yd' -> ten-thousandths of a yard (None if it isn't a length)."""
    t = (text or "").strip().lower()
    if t.startswith("-"):
        return None
    for glyph, typed in TYPED.items():
        t = t.replace(glyph, " " + typed)
    t = re.sub(r"\s*(yards?|yds?\.?)$", "", t).replace("-", " ").strip()
    m = re.fullmatch(r"(?:(\d+(?:\.\d+)?|\.\d+))?\s*(?:(\d+)\s*/\s*(\d+))?", t)
    if not m or (m.group(1) is None and m.group(2) is None) or (m.group(3) is not None and int(m.group(3)) == 0):
        return None
    total = Fraction(Decimal(m.group(1))) if m.group(1) else Fraction(0)
    if m.group(2):
        total += Fraction(int(m.group(2)), int(m.group(3)))
    units = half_up(total * UNIT)
    return units if units < 10 ** 9 else None


def yards(units):
    """32500 -> '3¼'. Eighths show as quilters write them; anything else as a short decimal."""
    units = int(units or 0)
    sign, units = ("−" if units < 0 else ""), abs(units)
    whole, rest = divmod(units, UNIT)
    if rest == 0:
        return sign + str(whole)
    if rest in GLYPHS:
        return sign + (str(whole) if whole else "") + GLYPHS[rest]
    return sign + ("{:.4f}".format(units / float(UNIT)).rstrip("0").rstrip("."))


def parse_money(text):
    """'$6.50', '6.5', '1,200' -> cents (None if it isn't an amount)."""
    t = (text or "").strip().replace("$", "").replace(",", "")
    if not t:
        return None
    try:
        d = Decimal(t)
    except InvalidOperation:
        return None
    if not d.is_finite() or d < 0 or d >= 10 ** 7:
        return None
    return half_up(Fraction(d) * 100)


def usd(cents):
    if cents is None:
        return ""
    cents = int(cents)
    return "{}${:,}.{:02d}".format("−" if cents < 0 else "", abs(cents) // 100, abs(cents) % 100)


def parse_count(text, most=100000):
    t = (text or "").strip().replace(",", "")
    return int(t) if re.fullmatch(r"\d{1,6}", t) and int(t) <= most else None


def parse_pct(text):
    """'9.5', '9.5%' -> the same as a tidy string ('9.5'); None if it isn't a percent from 0 to under 100."""
    t = (text or "").strip().replace("%", "")
    try:
        d = Decimal(t)
    except InvalidOperation:
        return None
    if not d.is_finite() or d < 0 or d >= 100:
        return None
    return str(d.normalize()) if d != d.to_integral_value() else str(int(d))


def pct(text):
    return Fraction(Decimal(str(text or "0")))


def yds_words(units):
    """'3¼ yards', '⅝ yard', '1 yard'."""
    return yards(units) + (" yard" if 0 < int(units or 0) <= UNIT else " yards")


def line_sub(l, each):
    """The small line under a recipe row: what's cut, and what a yard (or each one) costs. each: cents per base unit, or None."""
    cut, n = l["cut"], int(l["qty"])
    if l["form"] == "yd":
        at = " at {}".format(usd(half_up(each * UNIT))) if each is not None else ""
        if cut == "yd":
            return yds_words(l["need"]) + at
        if cut == "fq":
            return "{} fat quarter{}, {}{}".format(n, "" if n == 1 else "s", yds_words(l["need"]), at)
        if cut == "f8":
            return "{} fat eighth{}, {}{}".format(n, "" if n == 1 else "s", yds_words(l["need"]), at)
        return "{} strip{} {}″ wide, {}{}".format(n, "" if n == 1 else "s", yards(half_up(Fraction(int(l["width"]), 100) * UNIT)), yds_words(l["need"]), at)
    at = " at {} each".format(usd(half_up(each))) if each is not None else ""
    if l["form"] == "fq":
        return "{} precut fat quarter{}{}".format(n, "" if n == 1 else "s", at)
    return "{}{}".format(n, at) if n != 1 else (at.strip() or "1")


def waste_text(bp):
    """750 -> '7.5' (percent)."""
    d = Decimal(int(bp or 0)) / 100
    return str(int(d)) if d == d.to_integral_value() else str(d.normalize())


def qty_text(form, qty):
    qty = int(qty or 0)
    if form == "yd":
        return yards(qty) + " yd"
    if form == "fq":
        return "{} fat quarter{}".format(qty, "" if qty == 1 else "s")
    return "{} piece{}".format(qty, "" if qty == 1 else "s")


def per_unit(form):
    return {"yd": "a yard", "fq": "a fat quarter", "pc": "each"}[form]


def worst(a, b):
    return a if RANK[a] >= RANK[b] else b


def forms_of(m):
    """The counts a material keeps: yardage (and precut fat quarters, for fabric), or pieces."""
    if m["unit"] != "yd":
        return ["pc"]
    return ["yd", "fq"] if m["kind"] == "fabric" else ["yd"]


def unit_for(kind, asked="", current=""):
    """How a thing of this kind is measured: what was asked for if the kind allows it, else as it is now, else the usual."""
    ways = MEASURES.get(kind, ("pc",))
    return asked if asked in ways else (current if current in ways else ways[0])


def clean_steps(raw):
    """The fabric shipping steps as [(up to this many yards, cents)], shortest first. Anything malformed is dropped."""
    out = {}
    for step in raw if isinstance(raw, list) else []:
        try:
            upto, cents = int(step[0]), int(step[1])
        except (TypeError, ValueError, IndexError):
            continue
        if upto > 0 and cents >= 0:
            out[upto] = cents
    return sorted(out.items())[:MAX_STEPS]


def fabric_ship(units, steps):
    """Cents to ship this much fabric (ten-thousandths of a yard): the first step it fits in. More than the last step goes
    in another parcel, and the steps start again. None when there are no steps (the shop's standard charge applies)."""
    units = int(units or 0)
    if units <= 0:
        return 0
    if not steps:
        return None
    top, top_cents = steps[-1]
    parcels, rest = divmod(units, top)
    if rest == 0:
        parcels, rest = parcels - 1, top
    return parcels * top_cents + next(cents for upto, cents in steps if rest <= upto)


def ship_units(m, form, qty, panel_units):
    """What a cut counts as toward the fabric steps: yards as they are, a fat quarter as a quarter yard, a panel as the
    Shipping page says. A fabric ticked "counts double" (wide backing, flannel) counts twice."""
    qty = int(qty or 0)
    units = qty if form == "yd" else (qty * FQ if form == "fq" else qty * int(panel_units))
    return units * (2 if m.get("ship_double") else 1)


def order_ship(charges, extra):
    """Her shop's rule for one order: the highest charge in full, plus the add-on for every other item. All the fabric
    in an order is one of those charges (its step). Cents."""
    charges = [int(c) for c in charges]
    return max(charges) + int(extra) * (len(charges) - 1) if charges else 0


def step_words(steps):
    """[(words for the range, cents)]: 'Up to 2 yards', 'Over 2, up to 6 yards'."""
    out, last = [], None
    for upto, cents in steps:
        out.append(("Up to {}".format(yds_words(upto)) if last is None else "Over {}, up to {}".format(yards(last), yds_words(upto)), cents))
        last = upto
    return out


def sale(price, each, pct_text):
    """Selling one yard (or fat quarter, or piece) on her own site: the card's percent comes off, then what it cost her.
    The card's fixed charge is per order, not per yard, so it's left out here. each: exact cents, or None (unknown)."""
    if not price:
        return {"price": price, "fees": None, "keeps": None, "margin": None}
    fees = half_up(price * pct(pct_text) / 100)
    keeps = None if each is None else price - fees - half_up(each)
    return {"price": price, "fees": fees, "keeps": keeps, "margin": None if keeps is None else "{:.0f}".format(float(Fraction(keeps * 100, price)))}


# ---------------------------------------------------------------- the shelf itself (works on any connection)
def stock_of(con, mid, form):
    r = con.execute("SELECT * FROM shelf_stock WHERE material_id=? AND form=?", (mid, form)).fetchone()
    return dict(r) if r else {"material_id": mid, "form": form, "qty": 0, "value": 0, "cost": "unknown", "ref_qty": 0, "ref_value": 0, "new": True}


def _save_stock(con, s):
    if s["cost"] != "unknown" and s["qty"] > 0:
        s["ref_qty"], s["ref_value"] = s["qty"], s["value"]
    if s.pop("new", False):
        con.execute("INSERT INTO shelf_stock(material_id, form, qty, value, cost, ref_qty, ref_value) VALUES (?,?,?,?,?,?,?)",
                    (s["material_id"], s["form"], s["qty"], s["value"], s["cost"], s["ref_qty"], s["ref_value"]))
    else:
        con.execute("UPDATE shelf_stock SET qty=?, value=?, cost=?, ref_qty=?, ref_value=? WHERE material_id=? AND form=?",
                    (s["qty"], s["value"], s["cost"], s["ref_qty"], s["ref_value"], s["material_id"], s["form"]))


def _note(con, when, who, kind, mid, form, qty, value, note, batch):
    con.execute("INSERT INTO shelf_moves(at, by_whom, kind, material_id, form, qty, value, note, batch) VALUES (?,?,?,?,?,?,?,?,?)",
                (when, who, kind, mid, form, qty, value, note[:300], batch))


def pieces_of(con, mid):
    return [dict(r) for r in con.execute("SELECT id, len FROM shelf_pieces WHERE material_id=? ORDER BY len, id", (mid,))]


def put(con, when, who, kind, mid, form, qty, value, cost, note="", batch="", pieces=None):
    """Onto the shelf. value: cents paid for it (ignored when the cost is unknown). pieces: yardage that arrived as
    more than one piece (their lengths); otherwise it's one piece."""
    s = stock_of(con, mid, form)
    value = 0 if cost == "unknown" else int(value)
    s["cost"] = worst(s["cost"], cost) if s["qty"] > 0 else cost
    s["qty"] += qty
    s["value"] += value
    _save_stock(con, s)
    if form == "yd":
        for length in (pieces or [qty]):
            if length > 0:
                con.execute("INSERT INTO shelf_pieces(material_id, len) VALUES (?, ?)", (mid, length))
    _note(con, when, who, kind, mid, form, qty, value, note, batch)


def cut_pieces(con, mid, need, whole):
    """Takes `need` off the yardage pieces. whole: it has to come off one piece (the shortest that's long enough).
    Otherwise the shortest piece that fits, or failing that the short pieces first."""
    ps = pieces_of(con, mid)
    fit = next((p for p in ps if p["len"] >= need), None)
    if whole and not fit:
        raise Short(sum(p["len"] for p in ps), max([p["len"] for p in ps] or [0]))
    for p in ([fit] if fit else ps):
        used = min(p["len"], need)
        if used == p["len"]:
            con.execute("DELETE FROM shelf_pieces WHERE id=?", (p["id"],))
        else:
            con.execute("UPDATE shelf_pieces SET len=? WHERE id=?", (p["len"] - used, p["id"]))
        need -= used
        if need <= 0:
            break


def take(con, when, who, kind, mid, form, qty, note="", batch="", whole=False, value=None):
    """Off the shelf. Returns the cents that went with it: its share of what the shelf cost, so the yards left behind
    keep the same cost per yard (or exactly `value`, when taking a purchase back)."""
    s = stock_of(con, mid, form)
    if qty > s["qty"]:
        raise Short(s["qty"])
    if form == "yd":
        cut_pieces(con, mid, qty, whole)
    out = s["value"] if qty == s["qty"] else half_up(Fraction(s["value"] * qty, s["qty"]))
    if value is not None:
        out = min(int(value), s["value"])
    s["qty"] -= qty
    s["value"] -= out
    _save_stock(con, s)
    _note(con, when, who, kind, mid, form, -qty, -out, note, batch)
    return out


def set_cost(con, when, who, mid, form, cents_each, cost, note=""):
    """Says what this form of a material costs per yard (or per fat quarter, or each), for all that's on the shelf."""
    s = stock_of(con, mid, form)
    one = UNIT if form == "yd" else 1
    before = s["value"]
    if cost == "unknown":
        s["value"], s["cost"], s["ref_qty"], s["ref_value"] = 0, "unknown", 0, 0
    else:
        s["value"], s["cost"] = half_up(Fraction(s["qty"] * cents_each, one)), cost
        s["ref_qty"], s["ref_value"] = one, cents_each
    _save_stock(con, s)
    _note(con, when, who, "cost", mid, form, 0, s["value"] - before, note or "Cost set: {}".format(cost), "")


def unit_cost(s):
    """(cents per base unit as an exact fraction, known|estimated) or (None, 'unknown')."""
    if not s or s.get("cost", "unknown") == "unknown":
        return None, "unknown"
    if s["qty"] > 0:
        return Fraction(s["value"], s["qty"]), s["cost"]
    if s.get("ref_qty"):
        return Fraction(s["ref_value"], s["ref_qty"]), s["cost"]
    return None, "unknown"


# ---------------------------------------------------------------- recipes and what they cost
def line_need(l, waste_bp):
    """(form it comes from, how much one kit needs, whether it must be one continuous piece)."""
    cut, n = l["cut"], int(l["qty"])
    if cut == "pc":
        return "pc", n, False
    if cut == "fq" and l["source"] == "fq":
        return "fq", n, False
    if cut == "yd":
        base, whole = Fraction(n), True
    elif cut == "fq":
        base, whole = Fraction(n * FQ), False
    elif cut == "f8":
        base, whole = Fraction(n * F8), False
    else:  # strips: count x width in inches / 36
        base, whole = Fraction(n * int(l["width"]) * UNIT, 3600), False
    return "yd", ceil(base * (10000 + int(waste_bp or 0)) / 10000), whole


def line_words(l):
    cut, n = l["cut"], int(l["qty"])
    if cut == "yd":
        return yards(n) + " yd"
    if cut == "fq":
        return "{} fat quarter{}{}".format(n, "" if n == 1 else "s", " (precut)" if l["source"] == "fq" else " (cut from yardage)")
    if cut == "f8":
        return "{} fat eighth{}".format(n, "" if n == 1 else "s")
    if cut == "strip":
        w = Fraction(int(l["width"]), 100)
        return "{} strip{} × {}″".format(n, "" if n == 1 else "s", yards(half_up(w * UNIT)))
    return "{} piece{}".format(n, "" if n == 1 else "s")


def recipe(con, pid):
    r = con.execute("SELECT * FROM shelf_recipes WHERE product_id=?", (pid,)).fetchone()
    rec = dict(r) if r else {"product_id": pid, "waste_bp": 0, "labor_minutes": 0, "flat_cost": None, "etsy_price": None, "notes": "", "new": True}
    rec["lines"] = [dict(x) for x in con.execute(
        """SELECT l.*, m.name, m.kind, m.unit, m.thumb, m.archived AS gone FROM shelf_recipe_lines l JOIN shelf_materials m ON m.id = l.material_id
           WHERE l.product_id=? ORDER BY l.sort, l.id""", (pid,))]
    return rec


def needs(con, pid, n=1):
    """{(material id, form): how much making n takes}."""
    rec, out = recipe(con, pid), {}
    for l in rec["lines"]:
        form, need, _ = line_need(l, rec["waste_bp"])
        out[(l["material_id"], form)] = out.get((l["material_id"], form), 0) + need * n
    return out


def yards_for(con, pid, n=1):
    """Yards of fabric that making n takes off the yardage."""
    return sum(q for (_, form), q in needs(con, pid, n).items() if form == "yd")


def kit_cost(con, pid, conf):
    """What one costs to make. total is None when any part is Unknown (never $0)."""
    rec = recipe(con, pid)
    out = {"recipe": rec, "lines": [], "yards": 0, "state": "known", "estimated": [], "unknown": [], "known_part": Fraction(0)}
    for l in rec["lines"]:
        form, need, whole = line_need(l, rec["waste_bp"])
        s = stock_of(con, l["material_id"], form)
        each, state = unit_cost(s)
        cost = None if each is None else each * need
        if form == "yd":
            out["yards"] += need
        if state == "unknown":
            if l["name"] not in out["unknown"]:
                out["unknown"].append(l["name"])
        else:
            out["known_part"] += cost
            if state == "estimated" and l["name"] not in out["estimated"]:
                out["estimated"].append(l["name"])
        line = dict(l, form=form, need=need, whole=whole, words=line_words(l), have=s["qty"], state=state,
                    cost=cost, cents=None if cost is None else half_up(cost))
        line["sub"] = line_sub(line, each)
        out["lines"].append(line)
    minutes = int(rec["labor_minutes"] or 0)
    out["labor"] = Fraction(minutes * int(conf["shelf_labor_rate"]), 60) if conf["shelf_labor_on"] and minutes else Fraction(0)
    if not rec["lines"]:
        if rec["flat_cost"] is None:
            out.update(state="none", total=None, cents=None)   # no recipe and no cost typed in: nothing to subtract
            return out
        out["known_part"] = Fraction(int(rec["flat_cost"]))
    out["state"] = "unknown" if out["unknown"] else ("estimated" if out["estimated"] else "known")
    out["total"] = None if out["unknown"] else out["known_part"] + out["labor"]
    out["cents"] = None if out["total"] is None else half_up(out["total"])
    return out


def channel(price, cost, pct_text, fixed, target_text):
    """One place to sell (Etsy, or her own site): the fees, what she keeps, and the price for her target margin.
    price and fixed are cents, cost is an exact fraction of cents or None (unknown)."""
    rate = pct(pct_text) / 100
    out = {"price": price, "fees": None, "keeps": None, "margin": None, "target_price": None}
    if price:
        out["fees"] = half_up(price * rate) + int(fixed)
        if cost is not None:
            out["keeps"] = price - out["fees"] - half_up(cost)
            out["margin"] = "{:.1f}".format(float(Fraction(out["keeps"] * 100, price)))
    room = 1 - rate - pct(target_text) / 100
    if cost is not None and room > 0:
        out["target_price"] = ceil((cost + int(fixed)) / room)
    return out


def can_make(con, pid, most=200):
    """(how many more can be made from the shelf as it stands, what's short for making one, what runs out first)."""
    rec = recipe(con, pid)
    if not rec["lines"]:
        return None, [], ""
    have, pieces = {}, {}
    for l in rec["lines"]:
        form, _, _ = line_need(l, rec["waste_bp"])
        key = (l["material_id"], form)
        if key not in have:
            have[key] = stock_of(con, l["material_id"], form)["qty"]
            if form == "yd":
                pieces[l["material_id"]] = [p["len"] for p in pieces_of(con, l["material_id"])]
    made, short, first = 0, [], ""
    while made < most:
        problems = []
        for l in rec["lines"]:
            form, need, whole = line_need(l, rec["waste_bp"])
            key = (l["material_id"], form)
            if have[key] < need:
                problems.append({"name": l["name"], "words": "needs {}, have {}".format(qty_text(form, need), qty_text(form, have[key]))})
                continue
            if form == "yd":
                ps = sorted(pieces[l["material_id"]])
                fit = next((i for i, p in enumerate(ps) if p >= need), None)
                if fit is None and whole:
                    problems.append({"name": l["name"], "words": "needs {} in one piece, and the longest piece is {}".format(
                        qty_text("yd", need), qty_text("yd", max(ps or [0])))})
                    continue
                left = need
                for i in ([fit] if fit is not None else range(len(ps))):
                    used = min(ps[i], left)
                    ps[i] -= used
                    left -= used
                    if left <= 0:
                        break
                pieces[l["material_id"]] = [p for p in ps if p > 0]
            have[key] -= need
        if problems:
            first = problems[0]["name"]
            if made == 0:
                short = problems
            break
        made += 1
    return made, short, first


# ---------------------------------------------------------------- the pages
def register(app, ctx):
    """Adds the Shelf pages to one shop. ctx: the shop's own helpers (see the call in shop/__init__.py)."""
    db, rows, row, now = ctx["db"], ctx["rows"], ctx["row"], ctx["now"]
    settings, save_setting, admin_required = ctx["settings"], ctx["save_setting"], ctx["admin_required"]
    save_photo, staff_name, connect = ctx["save_photo"], ctx["staff_name"], ctx["connect"]
    is_admin, ship_profiles = ctx["is_admin"], ctx["ship_profiles"]

    con = connect()
    con.executescript(SCHEMA)
    ctx["add_column"](con, "shop_products", "shelf_kind", "TEXT DEFAULT ''")  # kit | bundle | quilt | crochet | '' (only in a shop with a Shelf)
    for way in ("yd", "fq", "pc"):  # her price in the shop for a yard, a fat quarter, or each (cents), and whether it's listed that way
        ctx["add_column"](con, "shelf_materials", "price_" + way, "INTEGER")
        ctx["add_column"](con, "shelf_materials", "sell_" + way, "INTEGER DEFAULT 0")
    ctx["add_column"](con, "shelf_materials", "ship_double", "INTEGER DEFAULT 0")  # heavy or wide: counts double toward the fabric shipping steps
    con.close()

    def conf():
        s = settings()
        return {k: s.get(k, v) for k, v in DEFAULTS.items()}

    def stamp():
        return now().isoformat()

    def changing(work):
        """Runs `work(con)` as one change to the shelf: all of it is saved, or none of it."""
        con = db()
        con.execute("BEGIN IMMEDIATE")
        try:
            out = work(con)
        except Exception:
            con.execute("ROLLBACK")
            raise
        con.execute("COMMIT")
        return out

    def material_or_404(mid):
        m = row("SELECT * FROM shelf_materials WHERE id=?", mid)
        if not m:
            abort(404)
        return m

    def decorate(ms):
        """Adds what's on hand to a list of materials, in two queries however long the list is."""
        if not ms:
            return ms
        ids = [m["id"] for m in ms]
        marks = ",".join("?" * len(ids))
        stock, c = {}, conf()
        for s in rows("SELECT * FROM shelf_stock WHERE material_id IN ({})".format(marks), *ids):
            stock.setdefault(s["material_id"], {})[s["form"]] = s
        longest, count = {}, {}
        for r in rows("SELECT material_id, MAX(len) AS n, COUNT(*) AS c FROM shelf_pieces WHERE material_id IN ({}) GROUP BY material_id".format(marks), *ids):
            longest[r["material_id"]], count[r["material_id"]] = r["n"], r["c"]
        for m in ms:
            mine = stock.get(m["id"], {})
            m["on_hand"] = [dict(s, words=qty_text(f, s["qty"]), each=unit_cost(s)[0]) for f, s in
                            ((f, mine.get(f)) for f in forms_of(m)) if s and (s["qty"] or f == m["unit"])]
            base = mine.get(m["unit"]) or {"qty": 0}
            m["base_qty"] = base["qty"]
            m["longest"], m["pieces"] = longest.get(m["id"], 0), count.get(m["id"], 0)
            m["low"] = m["low_at"] is not None and base["qty"] <= m["low_at"]
            states = [s["cost"] for s in mine.values() if s["qty"]]
            m["cost_state"] = max(states, key=lambda c: RANK[c]) if states else ""
            m["value"] = sum(s["value"] for s in mine.values() if s["cost"] != "unknown")
            each, state = unit_cost(mine.get(m["unit"]))
            m["cost_words"] = ("Cost you {} {}{}".format(usd(half_up(each * (UNIT if m["unit"] == "yd" else 1))), "a yard" if m["unit"] == "yd" else "each",
                                                         " (a guess)" if state == "estimated" else "") if each is not None
                               else ("Cost not known yet" if base["qty"] else ""))
            m["fq"] = (mine.get("fq") or {"qty": 0})["qty"]
            m["ways"] = ways_of(m, mine, c)
        return ms

    def ways_of(m, stock, c=None):
        """Each way this can sell (a yard, a fat quarter, each): what it costs her, her price, and what she'd keep."""
        c = c or conf()
        out = []
        for form in forms_of(m):
            each, state = unit_cost(stock.get(form))
            if form == "fq" and not (stock.get(form) or {"qty": 0})["qty"] and each is None:  # no precuts here: one cut from the bolt costs a quarter of a yard
                per_yard, state = unit_cost(stock.get("yd"))
                each = None if per_yard is None else per_yard * FQ
            elif form == "yd" and each is not None:
                each = each * UNIT
            price = m.get("price_" + form)
            out.append(dict(sale(price, each, c["shelf_site_pct"]), form=form, per=SELL_WAYS[form], on=bool(m.get("sell_" + form)) and bool(price),
                            cost=None if each is None else half_up(each), state=state, have=(stock.get(form) or {"qty": 0})["qty"]))
        return out

    def search_text(f):
        return " ".join((f.get(k) or "").strip().lower() for k in ("name",) + WORDS)

    def known(column):
        """The designers (or collections) already on the shelf, for picking from a list and for suggestions as she types."""
        return [r["v"] for r in rows("SELECT DISTINCT {0} AS v FROM shelf_materials WHERE archived=0 AND {0} <> '' ORDER BY {0} LIMIT 500".format(column))]

    def photo_from_form():
        """The fabric photo and its little list picture, both shrunk on her phone before they're sent."""
        return save_photo(request.form.get("photo_data", "")) or "", save_photo(request.form.get("thumb_data", "")) or ""

    def kind_from_form(f, current=""):
        kind = f.get("kind") if f.get("kind") in KIND_NAMES else "fabric"
        return kind, unit_for(kind, f.get("unit", ""), current)

    def prices_from_form(f, m, errors):
        """Her shop price for each way this sells, and the on/off switch beside it. A switch needs a price."""
        out = {}
        for form in ("yd", "fq", "pc"):
            price, on = None, False
            if form in forms_of(m):
                t = f.get("price_" + form, "").strip()
                price = parse_money(t) if t else None
                if t and not price:
                    errors.append("The price {} should be an amount like 12.50.".format(SELL_WAYS[form]))
                on = f.get("sell_" + form) == "1"
                if on and not price and not (t and not price):
                    errors.append("Type a price {} before switching it on in the shop.".format(SELL_WAYS[form]))
            out["price_" + form], out["sell_" + form] = price, 1 if on and price else 0
        return out

    def low_from_form(f, unit):
        t = f.get("low_at", "").strip()
        if not t:
            return None, None
        v = parse_yards(t) if unit == "yd" else parse_count(t)
        return v, (None if v is not None else "The low-stock mark should be a number.")

    def cost_from_form(f, unit, errors):
        """(known|estimated|unknown, cents per yard or each)."""
        state = f.get("cost") if f.get("cost") in RANK else "unknown"
        if state == "unknown":
            return state, 0
        cents = parse_money(f.get("cost_each", ""))
        if cents is None:
            errors.append("Type what it cost {}, or choose Don't know.".format("a yard" if unit == "yd" else "each"))
        return state, cents or 0

    app.jinja_env.globals.update(yards=yards, usd=usd, qty_text=qty_text, per_unit=per_unit, KIND_NAMES=KIND_NAMES, SHELF_KINDS=KINDS,
                                 SHELF_COSTS=COSTS, SHELF_UNIT=UNIT, half_up=half_up, waste_text=waste_text, yds_words=yds_words, PRODUCT_KINDS=PRODUCT_KINDS,
                                 SHELF_MEASURES=MEASURES, plain_money=lambda cents: "" if cents is None else "{}.{:02d}".format(cents // 100, cents % 100))

    # ---- the shelf list
    @app.get("/admin/shelf")
    @admin_required
    def shelf_home():
        q, kind, only = request.args.get("q", "").strip()[:80], request.args.get("kind", ""), request.args.get("only", "")
        page = max(1, request.args.get("page", 1, type=int) or 1)
        where, args = ["m.archived=0"], []
        for word in q.lower().split()[:6]:
            where.append("m.search LIKE ?")
            args.append("%" + word.replace("%", "").replace("_", " ") + "%")
        if kind in KIND_NAMES:
            where.append("m.kind=?")
            args.append(kind)
        designer, collection = request.args.get("designer", "").strip()[:80], request.args.get("collection", "").strip()[:80]
        sort = request.args.get("sort") if request.args.get("sort") in SORT_SQL else "name"
        for column, value in (("designer", designer), ("collection", collection)):
            if value:
                where.append("m.{}=?".format(column))
                args.append(value)
        join = "LEFT JOIN shelf_stock s ON s.material_id = m.id AND s.form = m.unit"
        if only == "low":
            where.append("m.low_at IS NOT NULL AND COALESCE(s.qty, 0) <= m.low_at")
        elif only == "unknown":
            where.append("EXISTS (SELECT 1 FROM shelf_stock u WHERE u.material_id = m.id AND u.qty > 0 AND u.cost = 'unknown')")
        sql = " FROM shelf_materials m {} WHERE {}".format(join, " AND ".join(where))
        found = row("SELECT COUNT(*) AS n" + sql, *args)["n"]
        pages = max(1, -(-found // PER_PAGE))
        page = min(page, pages)
        ms = decorate(rows("SELECT m.*" + sql + " ORDER BY " + SORT_SQL[sort] + " LIMIT ? OFFSET ?", *(args + [PER_PAGE, (page - 1) * PER_PAGE])))
        t = row("""SELECT COALESCE(SUM(CASE WHEN s.cost <> 'unknown' THEN s.value ELSE 0 END), 0) AS value,
                          COALESCE(SUM(CASE WHEN s.cost = 'estimated' AND s.qty > 0 THEN 1 ELSE 0 END), 0) AS estimated,
                          COALESCE(SUM(CASE WHEN s.form = 'yd' AND m.kind = 'fabric' THEN s.qty ELSE 0 END), 0) AS yd,
                          COALESCE(SUM(CASE WHEN s.form = 'fq' THEN s.qty ELSE 0 END), 0) AS fq
                   FROM shelf_stock s JOIN shelf_materials m ON m.id = s.material_id WHERE m.archived=0""")
        totals = dict(t, materials=row("SELECT COUNT(*) AS n FROM shelf_materials WHERE archived=0")["n"],
                      unknown=row("""SELECT COUNT(DISTINCT s.material_id) AS n FROM shelf_stock s JOIN shelf_materials m ON m.id = s.material_id
                                     WHERE m.archived=0 AND s.qty > 0 AND s.cost = 'unknown'""")["n"],
                      low=row("""SELECT COUNT(*) AS n FROM shelf_materials m {} WHERE m.archived=0 AND m.low_at IS NOT NULL
                                 AND COALESCE(s.qty, 0) <= m.low_at""".format(join))["n"],
                      fabrics=row("SELECT COUNT(*) AS n FROM shelf_materials WHERE archived=0 AND kind='fabric'")["n"])
        look = {k: v for k, v in (("q", q), ("kind", kind), ("designer", designer), ("collection", collection), ("sort", sort if sort != "name" else "")) if v}
        return render_template("shelf/list.html", items=ms, q=q, kind=kind, only=only, page=page, pages=pages, found=found, t=totals, sort=sort,
                               designer=designer, collection=collection, designers=known("designer"), collections=known("collection"), sorts=SORTS, look=look)

    @app.get("/admin/shelf/find")
    @admin_required
    def shelf_find():
        """The fabric picker on a recipe: the first few matches as she types."""
        where, args = ["archived=0"], []
        for word in request.args.get("q", "").lower().split()[:6]:
            where.append("search LIKE ?")
            args.append("%" + word.replace("%", "").replace("_", " ") + "%")
        ms = rows("SELECT id, name, kind, unit, color, designer, collection, thumb FROM shelf_materials WHERE {} ORDER BY name LIMIT 12".format(" AND ".join(where)), *args)
        return jsonify([{"id": m["id"], "name": m["name"], "unit": m["unit"] if m["unit"] == "pc" or m["kind"] == "fabric" else "len", "kind": KIND_NAMES[m["kind"]],
                         "more": " · ".join(x for x in (m["color"], m["designer"], m["collection"]) if x),
                         "thumb": url_for("photo", name=m["thumb"]) if m["thumb"] else ""} for m in ms])

    # ---- adding to the shelf: first "What are you adding?", then a quick phone screen that fits the answer
    def cost_paid(f, unit, qty, errors):
        """What she paid, typed either as the total for all of it or as the cost a yard (or each).
        -> (known|estimated|unknown, cents for all of it, exact cents per base unit)."""
        state = f.get("cost") if f.get("cost") in RANK else "unknown"
        if state == "unknown":
            return state, 0, Fraction(0)
        one, per = (UNIT if unit == "yd" else 1), ("a yard" if unit == "yd" else "each")
        total_text, each_text = f.get("cost_total", "").strip(), f.get("cost_each", "").strip()
        if f.get("cost_by") == "each" and each_text:
            total_text = ""  # she typed the cost a yard, and the total box was worked out for her
        elif f.get("cost_by") == "total" and total_text:
            each_text = ""
        if total_text:
            total = parse_money(total_text)
            if total is None:
                errors.append("What you paid should be an amount like 97.50.")
            elif not qty:
                errors.append("To use the total you paid, type how {} there {} too.".format("many yards" if unit == "yd" else "many", "are"))
            else:
                return state, total, Fraction(total, qty)
            return state, 0, Fraction(0)
        cents = parse_money(each_text)
        if cents is None:
            errors.append("Type what you paid for it, or what it cost {}. If you don't know, choose Don't know.".format(per))
            return state, 0, Fraction(0)
        return state, half_up(Fraction((qty or 0) * cents, one)), Fraction(cents, one)

    @app.route("/admin/shelf/add", methods=["GET", "POST"])
    @admin_required
    def shelf_add():
        sticky = session.get("shelf_sticky") or {}
        errors, f = [], request.form
        asked = request.args.get("kind", "")
        added = session.get("shelf_added") or ["", 0]
        added = added[1] if added[0] == now().date().isoformat() else 0
        if request.method == "GET" and asked not in KIND_NAMES:
            return render_template("shelf/adding.html", adding=ADDING, added=added)
        if request.method == "POST":
            name = f.get("name", "").strip()[:120]
            kind, unit = kind_from_form(f)
            m = {"kind": kind, "unit": unit}
            if not name:
                errors.append("Give it a name, even a short one like “blue floral”.")
            qty = (parse_yards(f.get("qty", "")) if unit == "yd" else parse_count(f.get("qty", ""))) if f.get("qty", "").strip() else 0
            if qty is None:
                errors.append("Yards can be typed like 3.5 or 3 1/2." if unit == "yd" else "How many should be a whole number.")
            fqs = parse_count(f.get("fq", "")) if "fq" in forms_of(m) and f.get("fq", "").strip() else 0
            if fqs is None:
                errors.append("Fat quarters should be a whole number.")
            state, value, each = cost_paid(f, unit, qty or 0, errors)
            low, problem = low_from_form(f, unit)
            if problem:
                errors.append(problem)
            prices = prices_from_form(f, m, errors)
            if not errors:
                photo, thumb = photo_from_form()
                keep = {k: f.get(k, "").strip()[:80] for k in WORDS}

                def work(con):
                    cur = con.execute("""INSERT INTO shelf_materials(name, kind, unit, color, designer, collection, vendor, spot, photo, thumb, low_at, search, created_at,
                                                                     price_yd, sell_yd, price_fq, sell_fq, price_pc, sell_pc)
                                         VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                                      (name, kind, unit, keep["color"], keep["designer"], keep["collection"], keep["vendor"], keep["spot"], photo, thumb, low,
                                       search_text(dict(keep, name=name)), stamp(), prices["price_yd"], prices["sell_yd"], prices["price_fq"], prices["sell_fq"],
                                       prices["price_pc"], prices["sell_pc"]))
                    mid = cur.lastrowid
                    if qty:
                        put(con, stamp(), staff_name(), "open", mid, unit, qty, value, state, "Already on the shelf")
                    if fqs:  # precut fat quarters beside the yardage: a quarter of what a yard cost
                        put(con, stamp(), staff_name(), "open", mid, "fq", fqs, half_up(fqs * each * FQ), state, "Already on the shelf")
                    return mid
                changing(work)
                # Designer, collection, vendor and shelf spot stay for the next one. So does how this kind is measured.
                session["shelf_sticky"] = dict({k: v for k, v in keep.items() if k != "color"}, cost=state,
                                               units=dict(sticky.get("units") or {}, **{kind: unit}))
                today, before = now().date().isoformat(), session.get("shelf_added") or ["", 0]
                session["shelf_added"] = [today, (before[1] if before[0] == today else 0) + 1]
                on = " · ".join(x for x in ((qty_text(unit, qty) if qty else ""), (qty_text("fq", fqs) if fqs else "")) if x)
                flash("Saved: {}{}".format(name, " · " + on if on else ""))
                return redirect(url_for("shelf_add", kind=kind))
        else:
            kind = asked
            unit = unit_for(kind, request.args.get("unit", ""), (sticky.get("units") or {}).get(kind, ""))
        return render_template("shelf/add.html", errors=errors, f=f if errors else {}, sticky=sticky, designers=known("designer"), collections=known("collection"),
                               added=added, kind=kind, unit=unit, heading=next(a[3] for a in ADDING if a[0] == kind), c=conf(),
                               can_fq=kind == "fabric", choose_unit=len(MEASURES[kind]) > 1)

    # ---- one material
    @app.route("/admin/shelf/<int:mid>", methods=["GET", "POST"])
    @admin_required
    def shelf_material(mid):
        m = material_or_404(mid)
        errors = []
        if request.method == "POST":
            f = request.form
            name = f.get("name", "").strip()[:120]
            kind, unit = kind_from_form(f, current=m["unit"])
            if not name:
                errors.append("It needs a name.")
            counted = row("SELECT 1 AS x FROM shelf_moves WHERE material_id=? LIMIT 1", mid)
            if unit != m["unit"] and counted:
                errors.append("This one already has a count on the shelf, so it can't switch between yards and pieces. "
                              "Add it again as a new one instead.")
            elif kind != "fabric" and stock_of(db(), mid, "fq")["qty"]:
                errors.append("This one has precut fat quarters, so it stays a fabric.")
            low, problem = low_from_form(f, unit)
            if problem:
                errors.append(problem)
            if not errors:
                keep = {k: f.get(k, "").strip()[:80] for k in WORDS}
                photo, thumb = photo_from_form()
                db().execute("""UPDATE shelf_materials SET name=?, kind=?, unit=?, color=?, designer=?, collection=?, vendor=?, spot=?, low_at=?, search=?,
                                photo=?, thumb=? WHERE id=?""",
                             (name, kind, unit, keep["color"], keep["designer"], keep["collection"], keep["vendor"], keep["spot"], low, search_text(dict(keep, name=name)),
                              photo or m["photo"], thumb or (m["thumb"] if not photo else ""), mid))
                flash("Saved.")
                return redirect(url_for("shelf_material", mid=mid))
        m = decorate([m])[0]
        return render_template("shelf/material.html", m=m, errors=errors, pieces=pieces_of(db(), mid)[::-1], designers=known("designer"), collections=known("collection"),
                               stock={f: stock_of(db(), mid, f) for f in forms_of(m)}, unit_cost=unit_cost, c=conf(), is_fabric=m["kind"] == "fabric",
                               moves=rows("SELECT * FROM shelf_moves WHERE material_id=? ORDER BY id DESC LIMIT 40", mid),
                               purchases=rows("SELECT * FROM shelf_purchases WHERE material_id=? ORDER BY bought_on DESC, id DESC LIMIT 20", mid),
                               used_in=rows("""SELECT DISTINCT p.id, p.name FROM shelf_recipe_lines l JOIN shop_products p ON p.id = l.product_id
                                               WHERE l.material_id=? AND p.archived=0 ORDER BY p.name""", mid),
                               today=now().date().isoformat())

    @app.post("/admin/shelf/<int:mid>/shop")
    @admin_required
    def shelf_material_shop(mid):
        """Her price in the shop for a yard, a fat quarter, or each, and the switch for listing it that way."""
        m = material_or_404(mid)
        errors = []
        prices = prices_from_form(request.form, m, errors)
        if errors:
            for e in errors:
                flash(e)
        else:
            db().execute("UPDATE shelf_materials SET price_yd=?, sell_yd=?, price_fq=?, sell_fq=?, price_pc=?, sell_pc=?, ship_double=? WHERE id=?",
                         (prices["price_yd"], prices["sell_yd"], prices["price_fq"], prices["sell_fq"], prices["price_pc"], prices["sell_pc"],
                          1 if m["unit"] == "yd" and request.form.get("ship_double") == "1" else 0, mid))
            flash("Saved your shop prices.")
        return redirect(url_for("shelf_material", mid=mid) + "#shop")

    @app.post("/admin/shelf/<int:mid>/remove")
    @admin_required
    def shelf_material_remove(mid):
        m = material_or_404(mid)
        if row("SELECT 1 AS x FROM shelf_recipe_lines l JOIN shop_products p ON p.id = l.product_id WHERE l.material_id=? AND p.archived=0 LIMIT 1", mid):
            flash("{} is in a recipe, so it stays. Take it out of the recipe first.".format(m["name"]))
            return redirect(url_for("shelf_material", mid=mid))
        db().execute("UPDATE shelf_materials SET archived=1 WHERE id=?", (mid,))
        flash("Took {} off the shelf list. Its history is kept.".format(m["name"]))
        return redirect(url_for("shelf_home"))

    @app.post("/admin/shelf/<int:mid>/buy")
    @admin_required
    def shelf_buy(mid):
        """A purchase: it adds to the count and to what the shelf cost, so the average cost follows by itself."""
        m = material_or_404(mid)
        f, errors = request.form, []
        how = f.get("how", "")
        allowed = (("yards", "bolt", "fq", "bundle") if m["kind"] == "fabric" else ("yards", "bolt")) if m["unit"] == "yd" else ("pieces", "bundle")
        if how not in allowed:
            errors.append("Choose how it came.")
        count = parse_count(f.get("count", "") or "1")
        pieces, form, qty, detail = None, m["unit"], 0, ""
        if how == "yards":
            qty = parse_yards(f.get("amount", ""))
            detail = "{} yd".format(yards(qty or 0))
        elif how == "bolt":
            size = parse_yards(f.get("amount", ""))
            if size and count:
                qty, pieces = size * count, [size] * count
                roll = "bolt" if m["kind"] == "fabric" else "roll"
                detail = "{} {}{} of {} yd".format(count, roll, "" if count == 1 else "s", yards(size))
        elif how in ("fq", "pieces"):
            form, qty = ("fq" if how == "fq" else "pc"), parse_count(f.get("amount", ""))
            detail = qty_text(form, qty or 0)
        elif how == "bundle":
            size = parse_count(f.get("amount", ""))
            form = "fq" if m["unit"] == "yd" else "pc"
            if size and count:
                qty = size * count
                detail = "{} bundle{} of {}".format(count, "" if count == 1 else "s", size)
        if not errors and not qty:
            errors.append("How much came? Yards can be typed like 3.5 or 3 1/2.")
        total = parse_money(f.get("total", ""))
        if total is None:
            errors.append("Type the total paid, shipping included.")
        try:
            day = dt.date.fromisoformat(f.get("bought_on", "")).isoformat()
        except ValueError:
            day = ""
            errors.append("Choose the day it was bought.")
        if errors:
            for e in errors:
                flash(e)
            return redirect(url_for("shelf_material", mid=mid) + "#buy")
        receipt = save_photo(f.get("receipt_data", "")) or ""
        batch = secrets.token_hex(6)

        def work(con):
            put(con, stamp(), staff_name(), "buy", mid, form, qty, total, "known", "Bought: {} for {}".format(detail, usd(total)), batch, pieces=pieces)
            con.execute("""INSERT INTO shelf_purchases(bought_on, vendor, material_id, how, detail, form, qty, total, receipt, batch, created_at, created_by)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (day, f.get("vendor", "").strip()[:80], mid, how, detail, form, qty, total, receipt, batch, stamp(), staff_name()))
        changing(work)
        flash("Added {} of {} for {}.".format(detail, m["name"], usd(total)))
        return redirect(url_for("shelf_material", mid=mid))

    @app.post("/admin/shelf/purchases/<int:pid>/undo")
    @admin_required
    def shelf_buy_undo(pid):
        p = row("SELECT * FROM shelf_purchases WHERE id=?", pid)
        if not p:
            abort(404)
        if p["undone_at"]:
            return redirect(url_for("shelf_material", mid=p["material_id"]))

        def work(con):
            take(con, stamp(), staff_name(), "undo", p["material_id"], p["form"], p["qty"], "Took back: " + p["detail"], p["batch"], value=p["total"])
            con.execute("UPDATE shelf_purchases SET undone_at=? WHERE id=?", (stamp(), pid))
        try:
            changing(work)
            flash("Took that purchase back off the shelf.")
        except Short:
            flash("Some of that purchase has been used already, so it can't be taken back whole.")
        return redirect(url_for("shelf_material", mid=p["material_id"]))

    @app.post("/admin/shelf/<int:mid>/cut-fq")
    @admin_required
    def shelf_cut_fq(mid):
        """Cut fat quarters: yards move into the fat-quarter count, and what they cost goes with them."""
        m = material_or_404(mid)
        n = parse_count(request.form.get("count", ""))
        if "fq" not in forms_of(m):
            abort(404)
        if not n:
            flash("How many fat quarters are you cutting?")
            return redirect(url_for("shelf_material", mid=mid) + "#cut")
        batch = secrets.token_hex(6)

        def work(con):
            state = stock_of(con, mid, "yd")["cost"]
            cents = take(con, stamp(), staff_name(), "cut", mid, "yd", n * FQ, "Cut into {}".format(qty_text("fq", n)), batch)
            put(con, stamp(), staff_name(), "cut", mid, "fq", n, cents, state, "Cut from {} yd".format(yards(n * FQ)), batch)
        try:
            changing(work)
            flash("Cut {} from {} yd of {}.".format(qty_text("fq", n), yards(n * FQ), m["name"]))
        except Short as e:
            flash("That needs {} yd, and there's {} yd of yardage.".format(yards(n * FQ), yards(e.have)))
        return redirect(url_for("shelf_material", mid=mid))

    @app.post("/admin/shelf/<int:mid>/cost")
    @admin_required
    def shelf_set_cost(mid):
        m = material_or_404(mid)
        form = request.form.get("form", "")
        if form not in forms_of(m):
            abort(404)
        errors = []
        state, each = cost_from_form(request.form, "yd" if form == "yd" else "pc", errors)
        if errors:
            flash("Type what it cost {}, or choose Unknown.".format(per_unit(form)))
        else:
            changing(lambda con: set_cost(con, stamp(), staff_name(), mid, form, each, state,
                                          "Cost set: {}".format("unknown" if state == "unknown" else "{} {} ({})".format(usd(each), per_unit(form), state))))
            flash("Cost saved.")
        return redirect(url_for("shelf_material", mid=mid))

    @app.post("/admin/shelf/estimate-unknown")
    @admin_required
    def shelf_estimate_unknown():
        """Old fabric with no receipts: give every Unknown yardage one estimated cost a yard, in one go."""
        each = parse_money(request.form.get("cost_each", ""))
        if not each:
            flash("Type an estimated cost a yard, like 6.50.")
            return redirect(url_for("shelf_home", only="unknown"))
        todo = rows("""SELECT s.material_id, s.form FROM shelf_stock s JOIN shelf_materials m ON m.id = s.material_id
                       WHERE m.archived=0 AND m.kind='fabric' AND s.qty > 0 AND s.cost='unknown'""")

        def work(con):
            for s in todo:
                cents = each if s["form"] == "yd" else half_up(Fraction(each, 4))
                set_cost(con, stamp(), staff_name(), s["material_id"], s["form"], cents, "estimated", "Estimated at {} a yard (all unknown fabric)".format(usd(each)))
        changing(work)
        flash("Marked {} fabric count{} as Estimated at {} a yard.".format(len(todo), "" if len(todo) == 1 else "s", usd(each)))
        return redirect(url_for("shelf_home"))

    @app.get("/admin/shelf/purchases")
    @admin_required
    def shelf_purchases():
        ps = rows("""SELECT p.*, m.name FROM shelf_purchases p JOIN shelf_materials m ON m.id = p.material_id
                     ORDER BY p.bought_on DESC, p.id DESC LIMIT 200""")
        return render_template("shelf/purchases.html", purchases=ps)

    # ---- opening stock from a spreadsheet
    COLUMNS = ["Name", "Type", "Color", "Designer", "Collection", "Vendor", "Shelf spot", "Yards", "Fat quarters", "Pieces",
               "Cost per yard or piece", "Cost is", "Low stock at"]
    EXAMPLES = [["(example) Blue floral", "Fabric", "Blue", "A designer", "Meadow Lane", "Fabric shop", "Shelf B2", "3 1/2", "4", "", "6.50", "Known", "1"],
                ["(example) Old red print", "Fabric", "Red", "", "", "", "Bin 4", "2.25", "", "", "", "Unknown", ""],
                ["(example) Quilt pattern", "Pattern", "", "", "", "", "", "", "", "10", "2.00", "Estimated", "3"],
                ["(example) Barn panel", "Panel", "", "A designer", "", "Fabric shop", "", "", "", "6", "7.00", "Known", ""],
                ["(example) Cotton batting, roll", "Batting", "", "", "", "", "Closet", "30", "", "", "4.50", "Known", "5"]]

    @app.get("/admin/shelf/template.csv")
    @admin_required
    def shelf_template():
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(COLUMNS)
        w.writerows(EXAMPLES)
        return Response("\ufeff" + out.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=shelf-opening-stock-template.csv"})

    def read_sheet(data):
        """[(row number, cleaned row)], [problems]. Nothing is saved unless there are no problems."""
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("latin-1")
        table = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
        if not table:
            return [], ["That file is empty."]
        head = [re.sub(r"[^a-z]", "", c.lower()) for c in table[0]]
        want = {re.sub(r"[^a-z]", "", c.lower()): c for c in COLUMNS}
        if "name" not in head:
            return [], ["The first row should be the column names from the template (Name, Type, Yards...)."]
        if len(table) - 1 > MAX_IMPORT_ROWS:
            return [], ["That's more than {:,} rows. Split it into smaller files.".format(MAX_IMPORT_ROWS)]
        good, problems = [], []
        kinds = {v.lower(): k for k, v in KINDS}
        for n, raw in enumerate(table[1:], start=2):
            r = {want[h]: (raw[i].strip() if i < len(raw) else "") for i, h in enumerate(head) if h in want}
            name = r.get("Name", "")[:120]
            if not name or name.lower().startswith("(example"):
                continue
            kind = kinds.get((r.get("Type") or "fabric").lower().rstrip("s"), None) or kinds.get((r.get("Type") or "fabric").lower())
            if not kind:
                problems.append("Row {}: Type “{}” should be one of {}.".format(n, r.get("Type"), ", ".join(v for _, v in KINDS)))
                continue
            unit = unit_for(kind, "yd" if r.get("Yards") and not r.get("Pieces") else ("pc" if r.get("Pieces") else ""))  # batting, lace: Yards or Pieces says which
            yd = parse_yards(r["Yards"]) if r.get("Yards") else 0
            fq = parse_count(r["Fat quarters"]) if r.get("Fat quarters") else 0
            pc = parse_count(r["Pieces"]) if r.get("Pieces") else 0
            each = parse_money(r["Cost per yard or piece"]) if r.get("Cost per yard or piece") else None
            state = (r.get("Cost is") or ("known" if each is not None else "unknown")).lower()
            low = (parse_yards(r["Low stock at"]) if unit == "yd" else parse_count(r["Low stock at"])) if r.get("Low stock at") else None
            bad = [label for label, v in (("Yards", yd), ("Fat quarters", fq), ("Pieces", pc)) if v is None]
            if r.get("Cost per yard or piece") and each is None:
                bad.append("Cost per yard or piece")
            if r.get("Low stock at") and low is None:
                bad.append("Low stock at")
            if state not in RANK:
                bad.append("Cost is (Known, Estimated or Unknown)")
            if state in ("known", "estimated") and each is None and "Cost per yard or piece" not in bad:
                bad.append("Cost per yard or piece (or make Cost is Unknown)")
            if unit == "yd" and pc:
                bad.append("Pieces (this one is in Yards)")
            if unit == "pc" and (yd or fq):
                bad.append("Yards / Fat quarters ({})".format("a {} is counted: use Pieces".format(KIND_NAMES[kind].lower()) if len(MEASURES[kind]) == 1
                                                             else "give Yards or Pieces, not both"))
            if fq and kind != "fabric" and unit == "yd":
                bad.append("Fat quarters (only fabric has those)")
            if bad:
                problems.append("Row {} ({}): check {}.".format(n, name, "; ".join(bad)))
                continue
            good.append((n, {"name": name, "kind": kind, "unit": unit, "color": r.get("Color", "")[:80], "designer": r.get("Designer", "")[:80],
                             "collection": r.get("Collection", "")[:80],
                             "vendor": r.get("Vendor", "")[:80], "spot": r.get("Shelf spot", "")[:80], "yd": yd, "fq": fq, "pc": pc,
                             "each": each or 0, "state": state, "low": low}))
        return good, problems

    @app.route("/admin/shelf/import", methods=["GET", "POST"])
    @admin_required
    def shelf_import():
        problems, done = [], None
        if request.method == "POST":
            up = request.files.get("sheet")
            data = up.read() if up else b""
            if not data:
                problems = ["Choose the spreadsheet file first (saved as CSV)."]
            elif data[:2] == b"PK":
                problems = ["That's an Excel or Numbers file. Save it as CSV first (File > Save As, or Export To > CSV), then choose the CSV."]
            else:
                good, problems = read_sheet(data)
            if not problems:
                have = {r["name"].lower() for r in rows("SELECT name FROM shelf_materials WHERE archived=0")}
                fresh, skipped = [], []
                for n, r in good:
                    if r["name"].lower() in have:
                        skipped.append(r["name"])
                    else:
                        have.add(r["name"].lower())
                        fresh.append(r)

                def work(con):
                    for r in fresh:
                        cur = con.execute("""INSERT INTO shelf_materials(name, kind, unit, color, designer, collection, vendor, spot, low_at, search, created_at)
                                             VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                                          (r["name"], r["kind"], r["unit"], r["color"], r["designer"], r["collection"], r["vendor"], r["spot"], r["low"],
                                           search_text(r), stamp()))
                        mid = cur.lastrowid
                        for form, qty, per in (("yd", r["yd"], UNIT), ("fq", r["fq"], 4), ("pc", r["pc"], 1)):
                            if qty:
                                put(con, stamp(), staff_name(), "open", mid, form, qty, half_up(Fraction(qty * r["each"], per)), r["state"],
                                    "Already on the shelf (spreadsheet)")
                changing(work)
                done = {"added": len(fresh), "skipped": skipped}
        return render_template("shelf/import.html", problems=problems, done=done, columns=COLUMNS)

    # ---- kits: recipes, what they cost, and pricing
    def priced(p, c=None):
        """A product with its cost and both places to sell, side by side."""
        c = c or conf()
        k = kit_cost(db(), p["id"], c)
        price = half_up(Fraction(Decimal(str(p["price"] or 0))) * 100)
        etsy_price = k["recipe"]["etsy_price"] if k["recipe"]["etsy_price"] is not None else price
        return dict(p, cost=k, price_cents=price, etsy_price=etsy_price,
                    etsy=channel(etsy_price, k["total"], c["shelf_etsy_pct"], c["shelf_etsy_fixed"], c["shelf_target"]),
                    site=channel(price, k["total"], c["shelf_site_pct"], c["shelf_site_fixed"], c["shelf_target"]))

    @app.get("/admin/kits")
    @admin_required
    def shelf_kits():
        c = conf()
        items = [priced(p, c) for p in rows("SELECT * FROM shop_products WHERE archived=0 AND kind='item' ORDER BY sort, name, id")]
        for p in items:
            p["can_make"] = can_make(db(), p["id"], most=50)[0] if p["cost"]["recipe"]["lines"] else None
            # Made from the shelf: anything called a kit or a bundle (even before its recipe is in), or anything with a recipe.
            p["made"] = "bundle" if p["shelf_kind"] == "bundle" else ("kit" if p["shelf_kind"] == "kit" or p["cost"]["recipe"]["lines"] else "")
        return render_template("shelf/kits.html", kits=[p for p in items if p["made"] == "kit"], bundles=[p for p in items if p["made"] == "bundle"],
                               others=[p for p in items if not p["made"]], c=c)

    def profile_from_form(f):
        """The shipping profile picked for a thing she sells (Back room > More > Shipping prices). None: her standard charge."""
        pid = f.get("ship_profile_id", type=int)
        return pid if pid and any(pr["id"] == pid for pr in ship_profiles()) else None

    # ---- something new to sell: a kit, a bundle, a finished quilt, crochet, or anything else (stickers)
    @app.route("/admin/sell/new", methods=["GET", "POST"])
    @admin_required
    def shelf_sell_new():
        what = request.values.get("what", "")
        chosen = next((x for x in SELLING if x[0] == what), None)
        if not chosen:
            if request.method == "POST":
                abort(400)
            return render_template("shelf/sell_new.html", selling=SELLING, chosen=None, errors=[], f={}, profiles=[])
        errors, f = [], request.form
        if request.method == "POST":
            name = f.get("name", "").strip()[:120]
            if not name:
                errors.append("Give it a name: it's what shoppers will see.")
            price = parse_money(f.get("price", ""))
            if not price:
                errors.append("Type the price you'd sell it for, like 24.00. It can be changed any time.")
            ready = None
            if what != "quilt" and f.get("ready", "").strip():
                ready = parse_count(f.get("ready", ""))
                if ready is None:
                    errors.append("How many you have should be a whole number, or leave it blank.")
            flat = None
            if not chosen[3] and f.get("flat_cost", "").strip():
                flat = parse_money(f.get("flat_cost", ""))
                if flat is None:
                    errors.append("What one costs you should be an amount like 3.50, or leave it blank.")
            if not errors:
                photo = save_photo(f.get("photo_data", "")) or ""
                one, ships = (1 if what == "quilt" else 0), profile_from_form(f)

                def work(con):
                    last = con.execute("SELECT COALESCE(MAX(sort), 0) FROM shop_products").fetchone()[0]
                    cur = con.execute("""INSERT INTO shop_products(kind, name, description, photo, price, hidden, fulfillment, taxable, sort, archived, created_at,
                                                                   shelf_kind, one_of_a_kind, stock_limit, per_order_limit, ship_profile_id)
                                         VALUES ('item', ?, ?, ?, ?, ?, 'both', 1, ?, 0, ?, ?, ?, ?, ?, ?)""",
                                      (name, f.get("description", "").strip()[:2000], photo, price / 100.0, 1 if f.get("hidden") == "1" else 0, int(last or 0) + 1,
                                       stamp(), "" if what == "other" else what, one, 1 if one else ready, 1 if one else None, ships))
                    pid = cur.lastrowid
                    save_recipe(con, pid, flat_cost=flat)
                    return pid
                pid = changing(work)
                if chosen[3]:
                    flash("Saved {}. Now list what goes in one, and the cost works itself out.".format(name))
                    return redirect(url_for("shelf_kit", pid=pid) + "#add")
                flash("Saved {}.{}".format(name, " It's hidden from shoppers for now." if f.get("hidden") == "1" else ""))
                return redirect(url_for("shelf_kits"))
        return render_template("shelf/sell_new.html", selling=SELLING, chosen=chosen, errors=errors, f=f if errors else {}, profiles=ship_profiles())

    # ---- the shop's side: fabric (and panels, patterns...) with a price and its switch on
    def listed():
        """What's switched on to sell from the shelf, with the price for each way it sells."""
        ms = rows("""SELECT * FROM shelf_materials WHERE archived=0 AND ((sell_yd=1 AND price_yd > 0) OR (sell_fq=1 AND price_fq > 0) OR (sell_pc=1 AND price_pc > 0))
                     ORDER BY LOWER(name), id LIMIT 600""")
        for m in decorate(ms):
            m["ways"] = [w for w in m["ways"] if w["on"]]
            m["prices"] = " · ".join("{} {}".format(usd(w["price"]), w["per"]) for w in m["ways"])
        return ms

    @app.get("/fabric/<int:mid>")
    def shelf_fabric(mid):
        """One listed fabric as a shopper will see it. Until buying a cut is built, only her and her helpers can open it."""
        if not is_admin():
            abort(404)
        m = next((x for x in listed() if x["id"] == mid), None)
        if not m:
            abort(404)
        return render_template("shelf/fabric.html", m=m, steps=step_words(clean_steps(conf()["ship_fabric_steps"])))

    # ---- shipping: everything a shopper pays to have things sent, on one page
    def cents_of(dollars):
        return 0 if dollars in (None, "") else half_up(Fraction(Decimal(str(dollars))) * 100)

    @app.get("/admin/shipping")
    @admin_required
    def shelf_shipping():
        c, s = conf(), settings()
        steps = clean_steps(c["ship_fabric_steps"])
        standard, extra = cents_of(s.get("shipping_flat")), cents_of(s.get("ship_extra_item"))
        used = {r["ship_profile_id"]: r["n"] for r in rows("""SELECT ship_profile_id, COUNT(*) AS n FROM shop_products
                                                              WHERE archived=0 AND ship_profile_id IS NOT NULL GROUP BY ship_profile_id""")}
        tried, tried_cents = parse_yards(request.args.get("try", "")), None
        if tried:
            tried_cents = fabric_ship(tried, steps)
            tried_cents = standard if tried_cents is None else tried_cents
        # A worked example in her own numbers: a kit at the standard charge with a few yards of fabric.
        sample = 3 * UNIT
        sample_cents = fabric_ship(sample, steps)
        sample_cents = standard if sample_cents is None else sample_cents
        top = steps[-1] if steps else None
        return render_template("shelf/shipping.html", c=c, steps=steps, words=step_words(steps), profiles=ctx["ship_profiles"](), used=used,
                               standard=standard, extra=extra, tried=tried, tried_cents=tried_cents, max_steps=MAX_STEPS,
                               sample=sample, sample_cents=sample_cents, both=order_ship([standard, sample_cents], extra),
                               over=(top[0] + 5 * UNIT, fabric_ship(top[0] + 5 * UNIT, steps)) if top else None)

    @app.post("/admin/shipping/fabric")
    @admin_required
    def shelf_shipping_fabric():
        """The steps for fabric by the yard: how many yards each one goes up to, and what the shopper pays."""
        f, steps, errors = request.form, [], []
        for i in range(min(f.get("rows", 0, type=int) or 0, 40)):
            yd_text, price_text = f.get("upto_{}".format(i), "").strip(), f.get("price_{}".format(i), "").strip()
            if f.get("remove_{}".format(i)) or (not yd_text and not price_text):
                continue
            upto, cents = parse_yards(yd_text), parse_money(price_text)
            if not upto:
                errors.append("“{}” should be a number of yards, like 2 or 6.".format(yd_text or "A blank"))
            elif cents is None:
                errors.append("The price for up to {} should be an amount like 7.00.".format(yds_words(upto)))
            else:
                steps.append([upto, cents])
        if len({u for u, _ in steps}) != len(steps):
            errors.append("Two steps end at the same number of yards. Each step needs its own.")
        if len(steps) > MAX_STEPS:
            errors.append("That's more than {} steps. A few is plenty.".format(MAX_STEPS))
        panel = parse_yards(f.get("panel_yards", "") or "1")
        if not panel:
            errors.append("What a panel counts as should be a number of yards, like 1 or 2/3.")
        if errors:
            for e in errors:
                flash(e)
            flash("Nothing was changed.")
        else:
            steps.sort()
            save_setting("ship_fabric_steps", steps)
            save_setting("ship_panel_yards", panel)
            dearer = next((yds_words(a[0]) for a, b in zip(steps, steps[1:]) if b[1] < a[1]), "")
            flash("Fabric shipping saved." + (" One thing to check: a bigger step costs less than up to {}.".format(dearer) if dearer else "")
                  + (" With no steps, fabric ships at your standard charge." if not steps else ""))
        return redirect(url_for("shelf_shipping") + "#fabric")

    @app.post("/admin/kits/time")
    @admin_required
    def shelf_time():
        """The "Count your own time too" switch."""
        save_setting("shelf_labor_on", request.form.get("on") == "1")
        back = request.form.get("back", "")
        return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("shelf_kits"))

    @app.post("/admin/kits/<int:pid>/price")
    @admin_required
    def shelf_price(pid):
        p = product_or_404(pid)
        f = request.form
        cents = parse_money(f.get("price", ""))
        if cents is None:
            cents = half_up(Fraction(Decimal(str(p["price"] or 0))) * 100)
        cents += {"up": 100, "down": -100}.get(f.get("step", ""), 0)
        if not 0 < cents < 10 ** 7:
            flash("The price should be an amount like 89.00.")
        else:
            db().execute("UPDATE shop_products SET price=? WHERE id=?", (cents / 100.0, pid))  # the shop keeps prices as dollars
        return redirect(url_for("shelf_kit", pid=pid) + "#price")

    def product_or_404(pid):
        p = row("SELECT * FROM shop_products WHERE id=? AND archived=0 AND kind='item'", pid)
        if not p:
            abort(404)
        return p

    def save_recipe(con, pid, **fields):
        rec = recipe(con, pid)
        if rec.get("new"):
            con.execute("INSERT INTO shelf_recipes(product_id) VALUES (?)", (pid,))
        for k, v in fields.items():
            con.execute("UPDATE shelf_recipes SET {}=? WHERE product_id=?".format(k), (v, pid))

    @app.route("/admin/kits/<int:pid>", methods=["GET", "POST"])
    @admin_required
    def shelf_kit(pid):
        p = product_or_404(pid)
        c = conf()
        if request.method == "POST":
            f, errors = request.form, []
            waste = parse_pct(f.get("waste", "") or "0")
            if waste is None or pct(waste) > 50:
                errors.append("Waste should be a percent from 0 to 50.")
            minutes = parse_count(f.get("labor_minutes", "") or "0", most=100000)
            if minutes is None:
                errors.append("Labor should be whole minutes.")
            etsy = parse_money(f.get("etsy_price", "")) if f.get("etsy_price", "").strip() else None
            if f.get("etsy_price", "").strip() and etsy is None:
                errors.append("The Etsy price should be an amount like 89.00.")
            flat = parse_money(f.get("flat_cost", "")) if f.get("flat_cost", "").strip() else None
            if f.get("flat_cost", "").strip() and flat is None:
                errors.append("The cost should be an amount like 12.50.")
            if errors:
                for e in errors:
                    flash(e)
            else:
                changing(lambda con: save_recipe(con, pid, waste_bp=half_up(pct(waste) * 100), labor_minutes=minutes, etsy_price=etsy, flat_cost=flat))
                if f.get("shelf_kind") in dict(PRODUCT_KINDS):
                    db().execute("UPDATE shop_products SET shelf_kind=? WHERE id=?", (f["shelf_kind"], pid))
                if "ship_profile_id" in f:  # the Shipping drop-down
                    db().execute("UPDATE shop_products SET ship_profile_id=? WHERE id=?", (profile_from_form(f), pid))
                flash("Saved.")
            return redirect(url_for("shelf_kit", pid=pid))
        made, short, first = can_make(db(), pid)
        return render_template("shelf/kit.html", p=priced(p, c), c=c, can_make=made, short=short, runs_out=first, profiles=ship_profiles())

    @app.post("/admin/kits/<int:pid>/lines")
    @admin_required
    def shelf_kit_line(pid):
        product_or_404(pid)
        f = request.form
        m = row("SELECT * FROM shelf_materials WHERE id=? AND archived=0", f.get("material_id", type=int) or 0)
        cut, width, source, qty, problem = f.get("cut", ""), 0, "yd", None, ""
        if not m:
            problem = "Choose what goes in: start typing its name and pick it from the list."
        elif m["unit"] == "pc":
            cut, qty = "pc", parse_count(f.get("count", ""))
            problem = "" if qty else "How many go in each one?"
        elif cut == "yd" or m["kind"] != "fabric":  # batting or lace by the yard: only ever yards
            cut = "yd"
            qty = parse_yards(f.get("yards", ""))
            if not qty:
                problem = "How many yards? Eighths are fine: 3 1/4, 0.625, 5/8."
            elif qty % F8:
                problem = "Cuts are in eighths of a yard: 3 1/4, 0.625, 5/8."
        elif cut in ("fq", "f8"):
            qty = parse_count(f.get("count", ""))
            source = "fq" if cut == "fq" and f.get("source") == "fq" else "yd"
            problem = "" if qty else "How many?"
        elif cut == "strip":
            qty, inches = parse_count(f.get("count", "")), parse_yards(f.get("width", ""))  # the same reader: 2.5, 2 1/2
            width = (inches or 0) // 100
            problem = "" if qty and 0 < width <= 4400 and (inches or 0) % 100 == 0 else "Strips need how many, and how wide in inches (like 2.5)."
        else:
            problem = "Choose how it's cut."
        if problem:
            flash(problem)
            return redirect(url_for("shelf_kit", pid=pid) + "#add")

        def work(con):
            save_recipe(con, pid)
            last = con.execute("SELECT COALESCE(MAX(sort), 0) FROM shelf_recipe_lines WHERE product_id=?", (pid,)).fetchone()[0]
            con.execute("INSERT INTO shelf_recipe_lines(product_id, material_id, cut, qty, width, source, sort) VALUES (?,?,?,?,?,?,?)",
                        (pid, m["id"], cut, qty, width, source, int(last or 0) + 1))
        changing(work)
        return redirect(url_for("shelf_kit", pid=pid))

    @app.post("/admin/kits/<int:pid>/lines/<int:lid>/remove")
    @admin_required
    def shelf_kit_line_remove(pid, lid):
        product_or_404(pid)
        db().execute("DELETE FROM shelf_recipe_lines WHERE id=? AND product_id=?", (lid, pid))
        return redirect(url_for("shelf_kit", pid=pid))

    @app.route("/admin/kits/settings", methods=["GET", "POST"])
    @admin_required
    def shelf_settings():
        if request.method == "POST":
            f, errors, new = request.form, [], {}
            for key, label in (("shelf_etsy_pct", "Etsy's percent"), ("shelf_site_pct", "Your site's percent"), ("shelf_target", "The margin you're aiming for")):
                v = parse_pct(f.get(key, ""))
                if v is None:
                    errors.append("{} should be a percent, like 9.5.".format(label))
                new[key] = v
            for key, label in (("shelf_etsy_fixed", "Etsy's amount per sale"), ("shelf_site_fixed", "Your site's amount per sale"),
                               ("shelf_labor_rate", "The hourly rate")):
                v = parse_money(f.get(key, ""))
                if v is None:
                    errors.append("{} should be an amount, like 0.45.".format(label))
                new[key] = v
            new["shelf_labor_on"] = f.get("shelf_labor_on") == "1"
            if errors:
                for e in errors:
                    flash(e)
            else:
                for k, v in new.items():
                    save_setting(k, v)
                flash("Saved.")
            return redirect(url_for("shelf_settings"))
        return render_template("shelf/settings.html", c=conf())

    # For the checkout, once a shopper can buy a cut (stage 3): the steps, what a cut counts as, and the order rule.
    app.extensions["shelf"] = {"conf": conf, "priced": priced, "listed": listed,
                               "fabric_steps": lambda: clean_steps(conf()["ship_fabric_steps"])}
