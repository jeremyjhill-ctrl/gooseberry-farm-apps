"""Shops the farm hosts for friends (Dec 8, 2026). The first is Charlotte's Threads.

Each one is the farm shop's own code (shop/__init__.py) started a second time with its OWN database, photos folder,
look, emails and login checkbox, so a friend never sees the farm's orders or customers, and the farm's shop never
shows theirs. Passes, playdates, the market, Shippo labels and Stripe's dashboard are all left out of it.

Who does what:
- The farm is the seller. Cards go through the farm's Stripe account, the farm's sales-tax rate is added (Missouri
  only), and these sales are part of the farm's Sales tax report.
- The friend manages products, shipping prices and orders, and ships from home.
- The Money page keeps a running total of what the farm owes the friend: items + shipping, minus Stripe's fee.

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
]


def by_key(key):
    return next((s for s in STORES if s["key"] == key), None)


def by_host(host):
    return next((s for s in STORES if host in s["hosts"]), None)
