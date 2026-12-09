#!/bin/bash
# Copies everything on the live farm apps server (bookings, orders, settings) into backups/ on this Mac,
# as ordinary database files the apps can run on. Photos stay in the R2 bucket, which keeps its own copies.
cd "$(dirname "$0")" || exit 1
[ -f tools/server-db.sh ] || cd "$HOME/Desktop/Claude Projects/Farm Apps" 2>/dev/null  # run from a copy on the Desktop
[ -f tools/server-db.sh ] || { echo "NO BACKUP WAS MADE."; echo "Couldn't find the Farm Apps folder. Run this from Desktop > Claude Projects > Farm Apps."; read -r -p "Press Return to close."; exit 1; }
source "./tools/server-db.sh" || { echo "NO BACKUP WAS MADE."; read -r -p "Press Return to close."; exit 1; }
OUT=$(./.venv/bin/python tools/farm_data.py backup | tee /dev/tty | tail -1)
if [ -d "$OUT" ]; then
  echo
  echo "A backup nobody has opened is a guess. Open this one in the apps now to look it over?"
  read -r -p "Type y to open it (at http://127.0.0.1:5051/admin and /bakery/), or press Return to skip: " look
  if [ "$look" = "y" ] || [ "$look" = "Y" ]; then
    (sleep 2; open "http://127.0.0.1:5051/admin"; open "http://127.0.0.1:5051/bakery/#admin") &
    echo "Close this window (or press Control-C) when you're done looking. Nothing on the live site changes."
    env -u DATABASE_URL -u PLAYDATE_DB FARM_DATA_DIR="$OUT" PORT=5051 ./.venv/bin/python wsgi.py
  fi
else
  echo
  echo "NO BACKUP WAS MADE. The reason is above."
  read -r -p "To paste the database address again next time, type r. Otherwise just press Return: " again
  [ "$again" = "r" ] || [ "$again" = "R" ] && rm -f .server-db-url && echo "OK. Run this again and it will ask for the address."
fi
read -r -p "Press Return to close."
