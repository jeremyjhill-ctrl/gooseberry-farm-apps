#!/bin/bash
# Publish Farm Apps.command: double-click to publish an update to the farm apps (playdates, farm shop + Mollie's bakery).
#
# Claude puts a new delivery (farm-apps.bundle) into _pending/. This script:
#   1. checks the delivery isn't damaged,
#   2. runs the playdate safety test and the bakery check ON THE DELIVERED CODE (stops if anything fails),
#   3. shows what changed, and warns if GitHub has changes the delivery doesn't include,
#   4. on [l]ive: pushes to GitHub with YOUR Mac's GitHub login; Render updates the site in a few minutes,
#   5. updates the code in this folder to match, so Start Farm Apps runs the same version.
# Your test data (data/) and backups are never touched. Nothing here touches Pasture Keeper.

set -euo pipefail
cd "$(dirname "$0")"
HERE="$(pwd)"
BUNDLE="$HERE/_pending/farm-apps.bundle"
CONFIG="$HERE/.publish-config"
WORK="$HERE/.publish-work"

pause() { echo; read -r -p "Press Return to close this window." _; }
trap 'echo; echo "Something went wrong (see above). Nothing was published."; pause' ERR

echo "== Farm apps: publish =="
echo

if [ ! -f "$BUNDLE" ]; then
  echo "No delivery waiting in _pending/. Nothing to publish."
  pause; exit 0
fi

if [ ! -f "$CONFIG" ]; then
  echo "First run: paste the GitHub address of the gooseberry-farm-apps repository"
  echo "(looks like https://github.com/YOURNAME/gooseberry-farm-apps.git) and press Return:"
  read -r REPO_URL
  case "$REPO_URL" in
    https://github.com/*/gooseberry-farm-apps.git) ;;
    *) echo "That doesn't look like the gooseberry-farm-apps repository address. Stopping so nothing goes to the wrong place."; pause; exit 1 ;;
  esac
  echo "REPO_URL=\"$REPO_URL\"" > "$CONFIG"
fi
# shellcheck disable=SC1090
source "$CONFIG"

if [ ! -d "$WORK/.git" ]; then
  git init -q "$WORK"
  git -C "$WORK" remote add gh "$REPO_URL"
fi
git -C "$WORK" remote set-url gh "$REPO_URL"

git -C "$WORK" bundle verify "$BUNDLE" >/dev/null 2>&1 || { echo "The delivery file is damaged or incomplete. Ask Claude to deliver it again."; pause; exit 1; }
git -C "$WORK" fetch -q "$BUNDLE" "main:refs/remotes/delivery/main" --force
NEW="$(git -C "$WORK" rev-parse --short refs/remotes/delivery/main)"

# Safety checks on exactly the code that would go live.
if [ ! -x "$HERE/.venv/bin/python" ]; then
  echo "Setting up Python for the checks (first time only, about a minute)..."
  python3 -m venv "$HERE/.venv" && "$HERE/.venv/bin/pip" install -q --upgrade pip && "$HERE/.venv/bin/pip" install -q -r "$HERE/requirements-mac.txt"
fi
git -C "$WORK" checkout -q -f --detach refs/remotes/delivery/main
rm -f /tmp/farm-shop.json
echo "Running the playdate safety test, the bakery check and the shop check on this delivery..."
if ! (cd "$WORK" && env -u DATABASE_URL "$HERE/.venv/bin/python" tests/playdate_safety_test.py combined > /tmp/farm-safety.json 2>/tmp/farm-safety.log); then
  echo "STOPPED: the playdate safety test failed on this delivery, so nothing was published."
  grep -A20 '"failures"' /tmp/farm-safety.json || tail -20 /tmp/farm-safety.log
  pause; exit 1
fi
if ! (cd "$WORK" && env -u DATABASE_URL "$HERE/.venv/bin/python" tests/bakery_test.py > /tmp/farm-bakery.json 2>/tmp/farm-bakery.log); then
  echo "STOPPED: the bakery check failed on this delivery, so nothing was published."
  cat /tmp/farm-bakery.json; tail -20 /tmp/farm-bakery.log
  pause; exit 1
fi
if [ -f "$WORK/tests/playdate_email_test.py" ] && ! (cd "$WORK" && env -u DATABASE_URL "$HERE/.venv/bin/python" tests/playdate_email_test.py > /tmp/farm-email.json 2>/tmp/farm-email.log); then
  echo "STOPPED: the playdate email check failed on this delivery, so nothing was published."
  cat /tmp/farm-email.json; tail -20 /tmp/farm-email.log
  pause; exit 1
fi
if [ -f "$WORK/tests/shop_test.py" ] && ! (cd "$WORK" && env -u DATABASE_URL "$HERE/.venv/bin/python" tests/shop_test.py > /tmp/farm-shop.json 2>/tmp/farm-shop.log); then
  echo "STOPPED: the farm shop check failed on this delivery, so nothing was published."
  cat /tmp/farm-shop.json; tail -20 /tmp/farm-shop.log
  pause; exit 1
fi
rm -f /tmp/farm-logins.json
if [ -f "$WORK/tests/login_test.py" ] && ! (cd "$WORK" && env -u DATABASE_URL "$HERE/.venv/bin/python" tests/login_test.py > /tmp/farm-logins.json 2>/tmp/farm-logins.log); then
  echo "STOPPED: the personal logins check failed on this delivery, so nothing was published."
  cat /tmp/farm-logins.json; tail -20 /tmp/farm-logins.log
  pause; exit 1
fi
rm -f /tmp/farm-emailstatus.json
if [ -f "$WORK/tests/email_status_test.py" ] && ! (cd "$WORK" && env -u DATABASE_URL "$HERE/.venv/bin/python" tests/email_status_test.py > /tmp/farm-emailstatus.json 2>/tmp/farm-emailstatus.log); then
  echo "STOPPED: the email status check failed on this delivery, so nothing was published."
  cat /tmp/farm-emailstatus.json; tail -20 /tmp/farm-emailstatus.log
  pause; exit 1
fi
rm -f /tmp/farm-stripe.json
if [ -f "$WORK/tests/stripe_test.py" ] && ! (cd "$WORK" && env -u DATABASE_URL "$HERE/.venv/bin/python" tests/stripe_test.py > /tmp/farm-stripe.json 2>/tmp/farm-stripe.log); then
  echo "STOPPED: the Stripe payments check failed on this delivery, so nothing was published."
  cat /tmp/farm-stripe.json; tail -20 /tmp/farm-stripe.log
  pause; exit 1
fi
rm -f /tmp/farm-labels.json
if [ -f "$WORK/tests/label_test.py" ] && ! (cd "$WORK" && env -u DATABASE_URL "$HERE/.venv/bin/python" tests/label_test.py > /tmp/farm-labels.json 2>/tmp/farm-labels.log); then
  echo "STOPPED: the shipping labels check failed on this delivery, so nothing was published."
  cat /tmp/farm-labels.json; tail -20 /tmp/farm-labels.log
  pause; exit 1
fi
rm -f /tmp/farm-stores.json
if [ -f "$WORK/tests/store_test.py" ] && ! (cd "$WORK" && env -u DATABASE_URL "$HERE/.venv/bin/python" tests/store_test.py > /tmp/farm-stores.json 2>/tmp/farm-stores.log); then
  echo "STOPPED: the friends' shops check failed on this delivery, so nothing was published."
  cat /tmp/farm-stores.json; tail -20 /tmp/farm-stores.log
  pause; exit 1
fi
rm -f /tmp/farm-shelf.json
if [ -f "$WORK/tests/shelf_test.py" ] && ! (cd "$WORK" && env -u DATABASE_URL "$HERE/.venv/bin/python" tests/shelf_test.py > /tmp/farm-shelf.json 2>/tmp/farm-shelf.log); then
  echo "STOPPED: the Threaded Pastures (Shelf) check failed on this delivery, so nothing was published."
  cat /tmp/farm-shelf.json; tail -20 /tmp/farm-shelf.log
  pause; exit 1
fi
echo "All checks passed: $(python3 -c 'import json;d=json.load(open("/tmp/farm-safety.json"));print(d["passed"],"of",d["total"])') playdate, $(python3 -c 'import json;d=json.load(open("/tmp/farm-bakery.json"));print(d["passed"],"of",d["total"])') bakery$([ -f /tmp/farm-shop.json ] && python3 -c 'import json;d=json.load(open("/tmp/farm-shop.json"));print(",",d["passed"],"of",d["total"],"shop")' | tr -d '\n')$([ -f /tmp/farm-logins.json ] && python3 -c 'import json;d=json.load(open("/tmp/farm-logins.json"));print(",",d["passed"],"of",d["total"],"logins")' | tr -d '\n')$([ -f /tmp/farm-emailstatus.json ] && python3 -c 'import json;d=json.load(open("/tmp/farm-emailstatus.json"));print(",",d["passed"],"of",d["total"],"email status")' | tr -d '\n')$([ -f /tmp/farm-stripe.json ] && python3 -c 'import json;d=json.load(open("/tmp/farm-stripe.json"));print(",",d["passed"],"of",d["total"],"Stripe")' | tr -d '\n')$([ -f /tmp/farm-labels.json ] && python3 -c 'import json;d=json.load(open("/tmp/farm-labels.json"));print(",",d["passed"],"of",d["total"],"labels")' | tr -d '\n')$([ -f /tmp/farm-stores.json ] && python3 -c 'import json;d=json.load(open("/tmp/farm-stores.json"));print(",",d["passed"],"of",d["total"],"friends shops")' | tr -d '\n')$([ -f /tmp/farm-shelf.json ] && python3 -c 'import json;d=json.load(open("/tmp/farm-shelf.json"));print(",",d["passed"],"of",d["total"],"Threaded Pastures")' | tr -d '\n')."

echo
echo "Checking what's on GitHub now..."
if git -C "$WORK" fetch -q gh main 2>/dev/null; then
  LIVE="$(git -C "$WORK" rev-parse --short FETCH_HEAD)"
  git -C "$WORK" update-ref refs/remotes/gh/main FETCH_HEAD
  echo
  if [ "$LIVE" = "$NEW" ]; then
    echo "The live site already has this version ($NEW)."
  else
    echo "Changes in this delivery (newest first):"
    git -C "$WORK" log --format='  - %s' refs/remotes/gh/main..refs/remotes/delivery/main || true
    if ! git -C "$WORK" merge-base --is-ancestor refs/remotes/gh/main refs/remotes/delivery/main; then
      echo
      echo "WARNING: GitHub has changes that this delivery doesn't include."
      echo "Ask Claude before publishing, or those changes would be replaced."
    fi
  fi
else
  echo "GitHub has nothing yet: this will be the first version."
fi

echo
echo "Delivery version: $NEW"
# The newest backup on this Mac, so a missed "back up first" shows before going live. (Dec 24, 2026: an old copy of Backup Farm
# Apps on the Desktop had failed quietly, and an update that changed the database was published without a backup.)
LAST_BACKUP="$(ls -1 "$HERE/backups" 2>/dev/null | grep '^farm-apps-20' | sort | tail -1 || true)"
if [ -z "$LAST_BACKUP" ]; then
  echo "Newest backup: none on this Mac yet. If this update says \"back up first\", cancel, run Backup Farm Apps, then publish."
elif [ "${LAST_BACKUP:10:10}" = "$(date +%Y-%m-%d)" ]; then
  echo "Newest backup: today (${LAST_BACKUP:10})."
else
  echo "Newest backup: ${LAST_BACKUP:10:10}. That is NOT today. If this update says \"back up first\", cancel, run Backup Farm Apps, then publish."
fi
echo "Publishing restarts nothing you'll notice: the server swaps to the new version once it's ready."
read -r -p "Publish [l]ive, or [c]ancel? " CHOICE
case "$CHOICE" in
  l|L)
    git -C "$WORK" push gh "refs/remotes/delivery/main:refs/heads/main"
    # Bring this folder's code up to date (data/, backups/ and .venv/ are left alone).
    git -C "$WORK" archive refs/remotes/delivery/main | tar -x -C "$HERE"
    echo "$NEW" > "$HERE/BUILD"   # the build number shown at the bottom of each page when run on this Mac
    mkdir -p "$HERE/_published"
    mv "$BUNDLE" "$HERE/_published/farm-apps-$NEW-$(date +%Y%m%d-%H%M).bundle"
    echo
    echo "Published ($NEW). Render is building it now; the live site updates in a few minutes."
    echo "This folder now has the same version, so Start Farm Apps runs it too."
    ;;
  *)
    echo "Cancelled. Nothing was published."
    ;;
esac
pause
