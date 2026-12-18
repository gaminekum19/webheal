"""Appointment slots and bookings, stored in SQLite."""
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent


def _db(cfg):
    path = BASE / cfg["booking"]["db_file"]
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            branch TEXT NOT NULL, service TEXT NOT NULL,
            day TEXT NOT NULL, slot TEXT NOT NULL,
            name TEXT NOT NULL, phone TEXT NOT NULL, email TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(branch, day, slot))"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT, email TEXT, phone TEXT, topic TEXT, body TEXT, created_at TEXT)"""
    )
    return conn


def parse_day(day_str):
    return datetime.strptime(day_str, "%Y-%m-%d").date()


def _hm(value):
    h, m = value.split(":")
    return int(h) * 60 + int(m)


def available_slots(cfg, branch, day_str, now=None):
    """Return a list of 'HH:MM' strings that are free for this branch and day."""
    now = now or datetime.now()
    day = parse_day(day_str)
    step = int(cfg["booking"]["slot_minutes"])
    lead = timedelta(hours=cfg["booking"]["lead_time_hours"])
    lunch_start, lunch_end = (_hm(t) for t in cfg["booking"]["lunch_break"])
    if day < now.date() or day > now.date() + timedelta(days=cfg["booking"]["max_days_ahead"]):
        return []
    if day.weekday() == 6:  # Sunday: emergencies only, by phone
        return []
    start, end = _hm(branch["open"]), _hm(branch["close"])
    with _db(cfg) as conn:
        taken = {r["slot"] for r in conn.execute(
            "SELECT slot FROM bookings WHERE branch=? AND day=?", (branch["slug"], day_str))}
    slots = []
    for minute in range(start, end - step + 1, step):
        if lunch_start <= minute < lunch_end:
            continue
        label = f"{minute // 60:02d}:{minute % 60:02d}"
        when = datetime.combine(day, datetime.min.time()) + timedelta(minutes=minute)
        if when < now + lead or label in taken:
            continue
        slots.append(label)
    return slots


def create_booking(cfg, branch, service, day_str, slot, name, phone, email):
    if slot not in available_slots(cfg, branch, day_str):
        raise ValueError("That slot was just taken. Please pick another time.")
    with _db(cfg) as conn:
        cur = conn.execute(
            "INSERT INTO bookings (branch, service, day, slot, name, phone, email, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (branch["slug"], service, day_str, slot, name, phone, email, datetime.now().isoformat(timespec="seconds")),
        )
        return cur.lastrowid


def save_message(cfg, name, email, phone, topic, body):
    with _db(cfg) as conn:
        conn.execute(
            "INSERT INTO messages (name, email, phone, topic, body, created_at) VALUES (?,?,?,?,?,?)",
            (name, email, phone, topic, body, datetime.now().isoformat(timespec="seconds")),
        )
