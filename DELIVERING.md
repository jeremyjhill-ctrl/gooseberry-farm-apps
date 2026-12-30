# Delivering an update (notes for Claude)

The code is owned by the chat Jeremy started on Dec 7, 2026 (it took over from "Booking App - Original Chat 1"; see claude/handoff.md in the project). The farm apps live in `Claude Projects/Farm Apps` on Jeremy's Mac and in the private GitHub repo
`gooseberry-farm-apps`, which Render deploys from. Jeremy publishes; Claude never pushes.

1. Start from the current code: the Mac folder's `.publish-work/` is a git repo with the published history
   (stage `.publish-work/.git` or rebuild from `_published/*.bundle`), so updates fast-forward cleanly.
2. Make the change. Keep `playdates/app.py` and `playdates/logic.py` changes minimal; the booking app is the part to protect.
   Pass codes hook into the booking app through `playdates/farm_passes.py` (registered at the end of app.py) plus a few
   lines in checkout(), pay() and admin_cancel(). The farm shop lives in `shop/`.
3. Run the checks: `python tests/playdate_safety_test.py original|combined` (also with DATABASE_URL on a Postgres),
   `python tests/bakery_test.py` (also `--r2`), `python tests/playdate_email_test.py` and `python tests/shop_test.py`
   (also on Postgres). Results must match the original booking app.
   Watch for: no semicolons inside SQL comments (the Postgres setup splits on them), and booleans in SQL written as
   `x = 1` rather than bare `?` (Postgres is stricter than SQLite).
4. Commit, then `git bundle create farm-apps.bundle main` and put it at `Farm Apps/_pending/farm-apps.bundle`.
5. Tell Jeremy to double-click **Publish Farm Apps** (it re-runs the checks on the delivery, shows the changes,
   pushes to GitHub on [l]ive, and updates the folder's code).

Never: put secrets in the repo, touch Desktop/Booking App (the untouched original), or touch Pasture Keeper.

## Test like the Mac before delivering
Publish Farm Apps runs every check on Jeremy's Mac, which uses Apple's built-in **Python 3.9 without hashlib.scrypt**
and only the packages in its .venv (flask 3.1.3, werkzeug 3.1.9, jinja2 3.1.6, qrcode 8.2, ...; no psycopg or gunicorn).
Run the checks under a Python 3.9 with those packages and `del hashlib.scrypt` first; code must not need newer Python
syntax or scrypt (passwords use pbkdf2:sha256).

## Build numbers
Every page shows "Build 1a2b3c4" at the bottom (farm pages, the shop, and Mollie's admin only; her customer
page stays plain). On Render it's the deployed commit (RENDER_GIT_COMMIT); on the Mac, Publish Farm Apps writes the
published commit to a BUILD file. When delivering, tell Jeremy "build <short commit> is in _pending".

## Before delivering, also
- `python tests/layout_check.py` (Chrome + playwright): no stretched round buttons/checkboxes or spilling labels on
  any admin page at 1300 / 820 / 390 px wide.
- `gunicorn.conf.py` sets keepalive = 130 (longer than Render's ~120 s connection reuse). Without it, form saves
  were sometimes lost before reaching the app (Safari showed "server unexpectedly dropped the connection").

## Copying files to the Mac
Deliver only `_pending/farm-apps.bundle`. Never replace a `.command` file on the Mac directly: the copy tool writes
plain files without the "can be run" permission, so Jeremy would have to `chmod +x` it again (happened twice, Nov 21).
Publish Farm Apps updates the folder's code from git after publishing, which keeps the permission, so a changed
`.command` (e.g. a new check added to Publish) reaches the Mac by itself at the next publish.

## Payments and labels (Nov 21, 2026)
- Stripe Checkout: `tests/stripe_test.py` (stand-in Stripe; `STRIPE_REAL=1` uses the real library for signatures).
  Stripe's library v17 objects don't support `.get()`: convert with `.to_dict()` before reading.
- Shipping labels: `playdates/farm_shippo.py` (stdlib only, no new packages), `tests/label_test.py` (stand-in Shippo,
  plus a local pretend-Shippo web server for the real connection code). Stripe and Shippo aren't reachable from
  Claude's workspace, so all checks use stand-ins; the live proof is Jeremy's test purchase / practice label.


## Friends' shops (Dec 8, 2026)
- `shop/create_app(store, farm)` runs the farm shop's code for a friend (`playdates/farm_stores.py`). In templates, `STORE` is
  None for the farm. A change to the farm shop changes friends' shops too: new farm-only pages go in `STORE_OFF`
  (shop/__init__.py), and new admin menu items need an `{% if not STORE %}`.
- Friends never get the farm's Stripe dashboard, Shippo, refunds, tax rate or other people's orders.
- `tests/store_test.py` (also on Postgres). Publish runs it.

## Bakery new-order emails (Dec 10, 2026)
- Mollie gets "New order #… · $… · name · item" (bakery/emails.py `compose_alert`): app orders when reserved, card orders
  when paid; none when she marks an app order paid herself. Settings: `orderAlerts`, `orderAlertTo` (default
  mollie@gooseberrybridge.com). Reply-to is the customer. Sent once per order (`"alert"` in the order's `mailed` list).
- The heading and note above the preorder cards are settings too (`chooseHeading`, `chooseNote`).
- Built in the Nov 14 "Mollie's bakery / farm apps" chat on top of published build 19766d7, with nothing pending.


## Threaded Pastures and the Shelf (Dec 24, 2026)
- Built in a separate chat (not the code-owning one) on top of published build 0d2f3eb, with nothing pending. Plan and status:
  claude/threaded-pastures.md in the project.
- Kelly's shop is an entry in `playdates/farm_stores.py` with three switches. `"seller": "own"`: she is the seller (her own Stripe keys
  `THREADEDPASTURES_STRIPE_SECRET_KEY` / `_WEBHOOK_SECRET`, her own Sales tax page, no Money page, not on the farm's Sales tax tab).
  In shop/__init__.py that's `own` / `hosted`; in templates `OWN` / `HOSTED`. Use `HOSTED`, not `STORE`, for anything that's true only
  because the farm takes the cards. `"shelf": True` and `"soon_page": True` are explained in the entry.
- The Shelf is `shop/shelf.py` (its own templates in `shop/templates/shelf/`, `shop/static/shelf.css` and `shelf.js`). It's registered at
  the end of `create_app` only where the switch is on; the farm shop and Charlotte's Threads don't get its tables or pages.
  Whole numbers only: cents, and ten-thousandths of a yard. Every change to the shelf goes through `put` / `take` / `set_cost`, which write
  a line in `shelf_moves`; the check proves counts and costs equal the sum of their history.
- `tests/shelf_test.py` (also on Postgres). Publish runs it. New auto-numbered tables must be added to `ID_TABLES` in dbcompat.py.
- Her shop has its own look (`"theme": "pastures"`), matched to the demo Jeremy gave Kelly for Christmas 2026: `shop/static/stores/threadedpastures.css`
  (everything under `body.tp`), the fonts in `shop/static/fonts/`, `templates/store/_top_pastures.html` (header and the phone's bottom menu),
  `_tabs_pastures.html` (the Back room's Fabric shelf / Kits / Sales / More) and `home_pastures.html`. base.html only branches on `THEME`.
  "Back room" is drawn only when `is_admin()`; shoppers never get the link. The hills and star pictures were drawn once from the demo's art.
  The farm shop's and Charlotte's Threads' pages were compared before and after (30 pages, identical).
- Her words, not ours: "Costs you", "You keep", "Fabric shelf", "Make kits", "Sold one on Etsy", "a guess" (Estimated), "no cost yet" (Unknown).
- **Practice time** (`"practice": True`, `shop/practice.py`, pictures and list in `shop/static/practice/`): sample things and "Start over" in her
  shop until someone from the farm ends it for good (`practice_over` in her shop_settings). While it's on the shop can't be opened to customers.
  Nothing is cleared while a real paid order exists. A new table that holds things people enter must be added to `CLEARED` in practice.py.

- **Adding, measures and shop prices (Dec 24 evening, after Amanda tried it):** adding to the shelf starts with "What are you adding?"
  (`shelf/adding.html`); the type is never a box halfway down a form. How a thing is measured (`unit`: yd or pc) is its own choice within
  what its kind allows (`MEASURES` in shelf.py): fabric always yards, panels counted, batting off a roll by the yard. Only kind `fabric`
  has fat quarters (`forms_of`). The add screen takes the total paid or the cost a yard; the total is kept to the cent (`cost_paid`).
  Each way a thing sells (a yard, a fat quarter, each) has her price and an on/off switch on the material (`price_yd`, `sell_yd`...).
  **Listed fabric shows in the shop to her and her helpers only** (`listed()`, `/fabric/<id>`, `is_admin()` in `home()`), until a shopper
  can buy a cut: that is stage 3 and needs holding yards at checkout and a shipping plan Jeremy has agreed to. Don't remove that gate without it.
- "Add something to sell" (`/admin/sell/new`, `shelf/sell_new.html`) is the short way to add a kit, a bundle, a finished quilt, crochet or
  anything else; the farm shop's full product form is still behind "name and photo". Bundles (`shelf_kind` 'bundle') are costed like kits.
- A login with a good password but without her shop's box gets a plain page saying so (`store/no_box.html`, from `admin_login`), not the
  empty log-in form again. Only in her shop (a shop with a `theme`): the farm's admins and Charlotte's Threads still bounce to the form.
  Publish now prints the date of the newest backup before it asks to go live.
- **Shipping has its own page in her shop** (`/admin/shipping`, `shelf/shipping.html`, More > Shipping): the standard charge and shipping profiles
  (saved by the shop's own `admin_settings_shipping`, which now lands back on `shipping_page()`), and **fabric by the yard in steps she sets**
  (`ship_fabric_steps` in her shop_settings: up to N yards, price). `fabric_ship`, `ship_units` and `order_ship` in shelf.py are the sums: all
  the fabric in an order is one charge (its step), then her usual rule runs (highest charge in full, plus the add-on for each other item).
  They are not wired into checkout yet, because shoppers can't buy a cut yet. The farm shop and Charlotte's Threads keep shipping in Settings.
- **The gift link** (`shop/practice.py`, `/hello/<token>`): a QR code that signs one person in. Only someone from the farm can make one, only for a
  login whose one box is that shop, only during practice time, for 1, 3 or 7 days. Only its SHA-256 fingerprint is saved. Never widen it to
  a login with other boxes, and never put a password in a link.

## Private events and set-aside times (Dec 30, 2026)
- `playdates/private_events.py` (registered at the end of app.py, after farm_passes). Tables: `private_events`, `private_event_payments`,
  `day_blocks` (all in ID_TABLES). The farm side only; friends' shops never see them, so nothing goes in practice.py's CLEARED.
- The booking rules see them in one place: `sfor()` puts the day's blocks in `s["blocks"]`, and `logic.windows_for()` marks covered windows
  as gaps with a `block` label (the break pattern starts over after a block). With no blocks, every window is exactly as before.
  "Farm to ourselves" (private events always) blocks arrivals whose stay would overlap; "just no new arrivals" blocks only arrivals inside it.
- A card payment is a shop order with one line, `kind='event'`, `fulfillment='event'`, `product_id` NULL, taxable, its answers carrying the
  date, time, group, balance and a `link` answer back to the event page (the shop uses that link for "See your event", and to send a buyer
  who backs out or times out back to the event instead of a cart). So Stripe, receipts, hello@ alerts, Orders, refunds and the sales-tax
  report need nothing new. An event payment counts when its order is paid, less any refund marked on the order. Cash/Square/check payments
  are rows in private_event_payments only (not in the shop's sales-tax report: Square and the cash records have them).
- "Release your usual days through" skips a day with a private event until Jeremy releases it himself.
- QR ticket: the event page (once booked), the receipt and the order page show a QR that opens the event's staff page (`/event/<token>/qr.png` for emails), like a playdate ticket's.
- After Jeremy tried it (Dec 30): pay_mode is 'full' | 'deposit' | 'none' (book only: a $0 shop order, which the shop's /pay finishes by
  itself, so the receipt, QR and hello@ alert still go out). ask_people is 'optional' (default) | 'required' | 'no'; with no count the price
  is the minimum and the rest is settled at the event (`needs_count` forces a count only when the amount due now can't be known without one).
  before_minutes is prep time; prep and clean-up widen the block but customers only ever see start to end. staff_note shows on Today and the
  day sheet as "Setup & notes". New columns come in through add_column (tested by upgrading a database made with 863a1c1 on Postgres).
- Set-aside times repeat through a date on ticked days of the week (`days`, Python weekday numbers; none ticked = the first day's
  weekday). Every day of one repeat shares a `series` code, so the Private events list shows it as one line with "Remove all"
  (upcoming days only); single days are removed from the calendar's day editor. Use the `first_up` filter, not Jinja's `capitalize`
  (which lowercases the rest: "Mon, wed, fri").
- `tests/private_events_test.py` (also on Postgres). Publish doesn't run it yet; Claude runs it before delivering.

## Texts through Quo (Dec 30, 2026)
- `playdates/farm_texts.py` (registered at the end of app.py, after private_events). Quo API version 2026-03-30 at https://api.quo.com:
  `POST /messages {content, from: "PN...", to: ["+1..."], inboxStatus: "done"}`, `GET /phone-numbers`. Header `Authorization: <key>`
  (no "Bearer") plus `Quo-Api-Version: 2026-03-30`. Stdlib only. Tests replace `farm_texts.call`; in FARM_TEST_MODE the real call refuses.
- Render: `QUO_API_KEY` (secret) and `PLAYDATE_TEXTS=on` (off until playdates go live). The sending number (a PN id) is a setting picked on
  Admin > Messages > Texting. The test-text button sends even while switched off.
- Every text app.send() writes gets `text_status` (queued, sending, sent, waiting, failed, off) on its outbox row. A timer thread in each
  gunicorn worker (started at fork, and on a worker's first page as a backstop) sends queued texts and the day-before reminders. Both are
  claimed in the database first (outbox status, `bookings.reminder_sent_at`), so two workers or an overlapping publish never double-send.
- Booking texts are the default: checkout requires a mobile number and discloses beside it what is texted (booking texts only, never ads);
  "Don't text me (email only)" sets sms_ok=0, with a weather warning, and then no phone is needed (the farm texts or emails, never calls). Texts go only to bookings with sms_ok. "Text me my ticket"
  on the ticket page opts in later (3 per booking at most). Message a day's guests: texts to opted-in, email to all, each with their own link.
- `tests/texts_test.py` (also on Postgres). Publish doesn't run it yet; Claude runs it before delivering.
