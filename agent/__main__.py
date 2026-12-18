"""WebHeal command line.

    python -m agent check              run one check-and-heal cycle now
    python -m agent watch [--every N]  check every N seconds (default 300) until stopped
    python -m agent memory             show what the agent has learned
    python -m agent reset-memory       forget everything learned (keeps the logs)
    python -m agent dashboard [--every N]  dashboard on http://127.0.0.1:5056, checks every N s (default 30)
"""
import argparse
import json
import shutil
import sys

from . import settings


def main():
    ap = argparse.ArgumentParser(prog="python -m agent", description="Self-healing agent for the BrightSmile site")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    w = sub.add_parser("watch")
    w.add_argument("--every", type=int, default=settings.CHECK_EVERY_SECONDS, help="seconds between checks")
    sub.add_parser("memory")
    sub.add_parser("reset-memory")
    d = sub.add_parser("dashboard")
    d.add_argument("--port", type=int, default=5056)
    d.add_argument("--every", type=int, default=30, help="seconds between scheduled checks (0 = off)")
    args = ap.parse_args()

    if args.cmd == "check":
        from .loop import run_cycle
        summary = run_cycle()
        sys.exit(0 if summary["final"] == "healthy" else 1)

    if args.cmd == "watch":
        from apscheduler.schedulers.blocking import BlockingScheduler
        from .loop import run_cycle
        sched = BlockingScheduler()
        sched.add_job(run_cycle, "interval", kwargs={"trigger": "scheduled"}, seconds=args.every, max_instances=1, coalesce=True,
                      next_run_time=__import__("datetime").datetime.now())
        print(f"WebHeal watching the site every {args.every} s. Ctrl+C to stop.")
        try:
            sched.start()
        except (KeyboardInterrupt, SystemExit):
            print("stopped")

    if args.cmd == "memory":
        from .memory import Memory
        data = Memory().summary()
        print(f"Learned fixes ({len(data['fixes'])}):")
        for sig, f in data["fixes"].items():
            print(f"  {sig}\n     learned via {f['learned_from']} · used {f['successes']}x · failed {f['failures']}x\n     {f['root_cause'][:140]}")
        print("\nStrategy track record:")
        for kind, strategies in data["strategies"].items():
            print(f"  {kind}: " + ", ".join(f"{n} {s['ok']}/{s['ok'] + s['fail']}" for n, s in strategies.items()))
        print(f"\nLessons kept for Claude: {len(data['lessons'])}")

    if args.cmd == "dashboard":
        from .dashboard import serve
        serve(args.port, args.every)

    if args.cmd == "reset-memory":
        for name in ("memory.json", "baseline.json"):
            (settings.STATE / name).unlink(missing_ok=True)
        shutil.rmtree(settings.STATE / "backups", ignore_errors=True)
        print("memory cleared")


if __name__ == "__main__":
    main()
