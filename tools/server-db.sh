# Shared by the Backup and Copy Settings files: finds the live database address and the add-ons they need.
[ -x .venv/bin/python ] || { echo "Run Start Farm Apps once first."; return 1; }
./.venv/bin/pip install -q "psycopg[binary]" >/dev/null 2>&1 || { echo "Couldn't install the database add-on (offline?)."; return 1; }
if [ ! -s .server-db-url ]; then
  echo "Paste the External Database URL from Render (Pasture Keeper's database > Connect > External)."
  echo "It's saved only on this Mac, in a hidden file in this folder."
  echo "(It won't show as you paste it, because it has the password in it. Press Command-V, then Return.)"
  read -r -s -p "> " url; echo
  url="$(printf '%s' "$url" | tr -d '[:space:]')"
  case "$url" in
    postgres://*|postgresql://*) ;;
    "") echo "No address was pasted."; return 1 ;;
    *) echo "That isn't a database address: it should start with postgresql://"; return 1 ;;
  esac
  printf '%s\n' "$url" > .server-db-url && chmod 600 .server-db-url
fi
export DATABASE_URL="$(cat .server-db-url)"
