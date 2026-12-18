"""Paths and tunables for the agent. Override with environment variables."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
STATE = ROOT / "agent_state"           # memory, baseline, backups, cursor
LOGS = ROOT / "logs"                   # heal_log.jsonl and HEAL_LOG.md

MODEL_REASONING = os.getenv("WEBHEAL_MODEL_REASONING", "claude-sonnet-5-5")
MODEL_FAST = os.getenv("WEBHEAL_MODEL_FAST", "claude-haiku-5-5")
USE_LLM = bool(os.getenv("ANTHROPIC_API_KEY")) and os.getenv("WEBHEAL_NO_LLM") != "1"

CHECK_EVERY_SECONDS = int(os.getenv("WEBHEAL_INTERVAL", "300"))
MAX_ATTEMPTS = 3
MAX_PAGES = 80
CHROME_PATH = os.getenv("WEBHEAL_CHROME")  # optional: use an installed Chrome instead of Playwright's

# Files the agent is allowed to change (relative to site/).
EDITABLE = ("data/", "templates/", "static/", "config.yaml", "app.py", "booking.py")

for d in (STATE, LOGS, STATE / "backups"):
    d.mkdir(parents=True, exist_ok=True)
