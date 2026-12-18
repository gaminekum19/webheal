"""Start, stop and inspect the BrightSmile site process.

    python sitectl.py start | stop | restart | status
"""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parent
SITE = ROOT / "site"


def _cfg():
    return yaml.safe_load((SITE / "config.yaml").read_text())


def _ops():
    return yaml.safe_load((SITE / "ops.yaml").read_text())


def base_url():
    try:
        return _cfg()["site"]["base_url"].rstrip("/")
    except Exception:  # config itself may be broken; fall back to the default
        return "http://127.0.0.1:5055"


def pid_file():
    return SITE / _ops()["service"]["pid_file"]


def log_file():
    return SITE / _ops()["service"]["log"]


def read_pid():
    try:
        return int(pid_file().read_text().strip())
    except (FileNotFoundError, ValueError):
        return None


def pid_alive(pid):
    if not pid:
        return False
    # reap it if it's our own dead child (zombie)
    try:
        done, _ = os.waitpid(pid, os.WNOHANG)
        if done == pid:
            return False
    except ChildProcessError:
        pass  # not our child
    except OSError:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    # zombies still answer kill(0)
    stat = Path(f"/proc/{pid}/stat")
    if stat.exists():
        return stat.read_text().split()[2] != "Z"
    try:
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=3).stdout.strip()
        return bool(state) and not state.startswith("Z")
    except Exception:
        return True


def healthy(timeout=2.0):
    try:
        r = requests.get(base_url() + _ops()["service"]["health"], timeout=timeout)
        return r.status_code == 200
    except requests.RequestException:
        return False


def start(wait=15.0):
    if healthy():
        return True
    log_file().parent.mkdir(parents=True, exist_ok=True)
    pid_file().parent.mkdir(parents=True, exist_ok=True)
    cmd = _ops()["service"]["start"].split()
    if cmd[0] == "python":
        cmd[0] = sys.executable
    with open(log_file(), "a") as log:
        proc = subprocess.Popen(cmd, cwd=SITE, stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)
    pid_file().write_text(str(proc.pid))
    deadline = time.time() + wait
    while time.time() < deadline:
        if proc.poll() is not None:
            return False  # crashed during startup; the traceback is in the log
        if healthy(1.0):
            return True
        time.sleep(0.3)
    return False


def stop():
    pid = read_pid()
    if pid_alive(pid):
        try:
            os.killpg(pid, signal.SIGTERM)
        except OSError:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        for _ in range(30):
            if not pid_alive(pid):
                break
            time.sleep(0.1)
        if pid_alive(pid):
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass
    try:
        pid_file().unlink()
    except FileNotFoundError:
        pass


def restart():
    stop()
    time.sleep(0.3)
    return start()


def status():
    pid = read_pid()
    return {"pid": pid, "process_alive": pid_alive(pid), "healthy": healthy(), "url": base_url()}


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    if action == "start":
        print("started" if start() else "FAILED to start (see site/logs/server.log)")
    elif action == "stop":
        stop()
        print("stopped")
    elif action == "restart":
        print("restarted" if restart() else "FAILED to start (see site/logs/server.log)")
    else:
        print(status())
