"""Stand-in for Claude, so the LLM code path can be tested without an API key."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent import llm, settings  # noqa: E402

PROMPTS = []


def fake_json_call(model, system, prompt, schema, max_tokens=4000, effort="medium"):
    PROMPTS.append(prompt)
    if "propose" in system.lower() or "on-call" in system:
        if 'strptime(day_str, "%d-%m-%Y")' in prompt:
            return {"root_cause": "booking.parse_day parses dates as %d-%m-%Y but the form, the API and app.py all send ISO "
                                  "dates (yyyy-mm-dd), so every slot lookup raises ValueError.",
                    "confidence": 0.93,
                    "edits": [{"file": "booking.py", "old": 'strptime(day_str, "%d-%m-%Y")', "new": 'strptime(day_str, "%Y-%m-%d")'}],
                    "commands": [], "restart": True}, {"model": model, "input_tokens": len(prompt) // 4, "output_tokens": 120}
        return {"root_cause": "unknown", "confidence": 0.1, "edits": [], "commands": [], "restart": False}, {"model": model}
    if "alt" in system.lower():
        return {"alt": "Portrait of the dentist smiling in the clinic"}, {"model": model}
    return None, {"model": model, "error": "not scripted"}


if __name__ == "__main__":
    settings.USE_LLM = True
    llm._json_call = fake_json_call
    subprocess.run([sys.executable, str(ROOT / "break_site.py"), "booking_code"], check=True)
    from agent.loop import run_cycle
    summary = run_cycle()
    print(f"\nprompt sent to the fake model: {len(PROMPTS[0]) if PROMPTS else 0} characters")
    sys.exit(0 if summary["final"] == "healthy" else 1)
