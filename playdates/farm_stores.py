"""Shops the farm hosts for friends (Dec 8, 2026). The first is Charlotte's Threads.

Each one is the farm shop's own code (shop/__init__.py) started a second time with its OWN database, photos folder,
look, emails and login checkbox, so a friend never sees the farm's orders or customers, and the farm's shop never
shows theirs. Passes, playdates, the market, Shippo labels and Stripe's dashboard are all left out of it.

Who does what:
- The farm is the seller. Cards go through the farm's Stripe account, the farm's sales-tax rate is added (Missouri
  only), and these sales are part of the farm's Sales tax report.
- The friend manages products, shipping prices and orders, and ships from home.
- The Money page keeps a running total of what the farm owes the friend: items + shipping, minus Stripe's fee.

A shop can instead sell for itself ("seller": "own"; Threaded Pastures): see its entry below.

To add another friend: add an entry to STORES, plus its web address (a CNAME at the DNS host and a Custom Domain in
Render). The key is used in the database name and the login checkbox: small letters only, and never change it.
"""
import os

# The farm's own address, for links back to the farm's admins from a friend's address.
FARM_URL = os.environ.get("FARM_URL") or "https://shop.gooseberrybridge.com/"

STORES = [
    {
        "key": "charlottesthreads",
        "name": "Charlotte's Threads",
        "owner": "Emily",
        "hosts": ["charlottesthreads.gooseberrybridge.com"],
        # Main color (buttons, header), its darker shade, and a pale tint for boxes.
        "colors": {"main": "#732247", "dark": "#561733", "tint": "#F6E8EE", "ground": "#FBF8F5"},
        "intro": "Creating handmade pieces of love & comfort.",  # from her Instagram
        "logo": "stores/charlottesthreads-logo.png", "email_logo": "stores/charlottesthreads-email.png",
        "instagram": "https://www.instagram.com/charlottesthreads90/",  # what customers see for questions and custom orders
        "email": "emilyguske@gmail.com",  # new orders and customers' replies (she can change it in Settings)
    },
    {
        # Kelly's quilt shop (Dec 24, 2026). A separate site to shoppers, on the same code. Unlike Charlotte's Threads:
        # - "seller": "own": Kelly is the seller. Cards go to HER Stripe account (THREADEDPASTURES_STRIPE_SECRET_KEY and
        #   THREADEDPASTURES_STRIPE_WEBHOOK_SECRET in Render), she has her own Sales tax page, and none of her sales show
        #   on the farm's Sales tax tab or a Money page. Until her keys are set, the shop can't be opened to customers.
        # - "shelf": True: the Shelf (materials, recipes, costing and pricing; shop/shelf.py).
        # - "soon_page": True: while hidden, visitors see her name and "opening soon" with a sign-in link.
        # - "practice": True: practice time (shop/practice.py). Sample things and "Start over" for trying the shop out, until someone
        #   from the farm ends it for good. The shop can't open to customers while it's on.
        # - "theme": "pastures": her shop's own look (shop/static/stores/threadedpastures.css, templates/store/*_pastures.html):
        #   pine, barn red and gold, Young Serif and Nunito Sans, stitched buttons, the patchwork hills, and on a phone a bottom
        #   menu with a "Back room" that only Kelly and Amanda see. No other shop uses it.
        "key": "threadedpastures",
        "name": "Threaded Pastures",
        "owner": "Kelly",
        "hosts": ["threadedpastures.com", "www.threadedpastures.com", "demo.threadedpastures.com"],
        "seller": "own", "shelf": True, "soon_page": True, "theme": "pastures", "practice": True,
        "emails_per_day": 15,  # her own share of Resend's free 100 a day (the farm has 40, Charlotte's Threads 20)
        "colors": {"main": "#1F3B34", "dark": "#16302A", "tint": "#E3EBE5", "ground": "#F6F8F5",
                   "ink": "#22302C", "muted": "#55645F", "pale": "#DCE8E2", "note": "#22302C"},
        "intro": "Quilts, kits and fabric by the yard",
        "logo": "", "email_logo": "stores/threadedpastures-email.png",
        "instagram": "",  # none yet: the "message me on Instagram" line is left off
        "place": "Rogersville, Missouri",
        "email": "",  # Kelly's address goes in her Settings (new orders and customers' replies)
    },
]


def by_key(key):
    return next((s for s in STORES if s["key"] == key), None)


def by_host(host):
    return next((s for s in STORES if host in s["hosts"]), None)
