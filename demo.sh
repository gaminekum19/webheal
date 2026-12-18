#!/bin/bash
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  echo "First run: setting up (takes a minute)"
  python3 -m venv .venv
  source .venv/bin/activate
  pip install -q -r requirements.txt
  python -m playwright install chromium
  python site/manage.py init-db
else
  source .venv/bin/activate
  pip install -q -r requirements.txt
fi
if [ -d .pristine ]; then
  python break_site.py restore
else
  python sitectl.py restart
  python break_site.py snapshot
fi
python -m agent reset-memory
echo ""
echo "Site:     http://127.0.0.1:5055"
echo "WebHeal:  http://127.0.0.1:5056  (the agent checks and fixes the site every 30 s)"
python -m agent dashboard "$@"
