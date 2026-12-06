"""Simulated enterprise systems that Amber works against.

This is the *outside world*: a submittal log, a schedule, a vendor directory and a
mailbox, stored in ``world.db``. It is deliberately separate from the agent's own
memory (``ledger.db``) so that killing and restarting the agent never touches it.

All data is synthetic. See ``amber/sim_data.py`` for how it is generated.
"""
from __future__ import annotations

import random
import re
from datetime import date, timedelta
from pathlib import Path

from .config import START_DATE
from .db import connect, transaction
from .errors import TransientToolError

ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
AMBER_ADDRESS = "amber@project-alpha.example.test"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS vendors(
  id TEXT PRIMARY KEY, name TEXT, email TEXT, reply_profile TEXT, reply_delay_days INTEGER);
CREATE TABLE IF NOT EXISTS schedule(
  id TEXT PRIMARY KEY, name TEXT, need_day INTEGER, lead_time_days INTEGER, review_days INTEGER);
CREATE TABLE IF NOT EXISTS submittals(
  id TEXT PRIMARY KEY, package TEXT, title TEXT, vendor_id TEXT, due_day INTEGER, status TEXT,
  promised_day INTEGER, note TEXT, last_chased_day INTEGER, activity_id TEXT);
CREATE TABLE IF NOT EXISTS lead_times(
  id TEXT PRIMARY KEY, package TEXT, p50_days INTEGER, p80_days INTEGER, drivers TEXT);
CREATE TABLE IF NOT EXISTS mail(
  n INTEGER PRIMARY KEY AUTOINCREMENT, day INTEGER, direction TEXT, sender TEXT, recipient TEXT,
  subject TEXT, body TEXT, related_submittal TEXT, idem_key TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS scheduled_mail(
  n INTEGER PRIMARY KEY AUTOINCREMENT, deliver_day INTEGER, sender TEXT, recipient TEXT,
  subject TEXT, body TEXT, related_submittal TEXT, delivered INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS faults(tool TEXT PRIMARY KEY, remaining INTEGER);
"""

_TABLE_KEYS = {"submittals", "schedule", "vendors", "lead_times"}


def mail_id(n: int) -> str:
    return f"M-{n:04d}"


class World:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        if not self.path.exists():
            raise FileNotFoundError(
                f"{self.path} not found. Run `amber init` first to generate the synthetic project."
            )
        self.conn = connect(self.path)

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------ clock
    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )

    def sim_day(self) -> int:
        return int(self.get_meta("sim_day", "0"))

    @staticmethod
    def date_of(day: int | None) -> str | None:
        return None if day is None else (START_DATE + timedelta(days=day)).isoformat()

    @staticmethod
    def day_of(iso: str) -> int:
        return (date.fromisoformat(iso) - START_DATE).days

    def today(self) -> str:
        return self.date_of(self.sim_day())  # type: ignore[return-value]

    # ------------------------------------------------------------------ reads
    def _submittal(self, r) -> dict:
        today = self.sim_day()
        overdue = r["status"] == "not_received" and r["due_day"] < today
        return {
            "id": r["id"],
            "package": r["package"],
            "title": r["title"],
            "vendor": r["vendor_name"],
            "due_date": self.date_of(r["due_day"]),
            "status": r["status"],
            "promised_date": self.date_of(r["promised_day"]),
            "last_chased_day": r["last_chased_day"],
            "activity_id": r["activity_id"],
            "overdue": overdue,
            "days_overdue": today - r["due_day"] if overdue else 0,
            "note": r["note"],
        }

    _SUB_SQL = (
        "SELECT s.*, v.name AS vendor_name FROM submittals s JOIN vendors v ON v.id = s.vendor_id "
    )

    def list_submittals(self, overdue_only=False, status=None, vendor=None, package=None) -> list[dict]:
        rows = self.conn.execute(self._SUB_SQL + "ORDER BY s.id").fetchall()
        out = [self._submittal(r) for r in rows]
        if overdue_only:
            out = [s for s in out if s["overdue"]]
        if status:
            out = [s for s in out if s["status"] == status]
        if vendor:
            out = [s for s in out if vendor.lower() in s["vendor"].lower()]
        if package:
            out = [s for s in out if package.lower() in s["package"].lower()]
        return out

    def get_submittal(self, sid: str) -> dict | None:
        r = self.conn.execute(self._SUB_SQL + "WHERE s.id=?", (sid,)).fetchone()
        return self._submittal(r) if r else None

    def get_vendor(self, name: str) -> dict | None:
        rows = self.conn.execute("SELECT * FROM vendors").fetchall()
        exact = [r for r in rows if r["name"].lower() == name.lower()]
        part = [r for r in rows if name.lower() in r["name"].lower()]
        match = exact or (part if len(part) == 1 else [])
        if not match:
            return None
        r = match[0]
        return {"id": r["id"], "name": r["name"], "email": r["email"]}

    def list_schedule(self, activity_id: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM schedule", ()
        if activity_id:
            sql, args = sql + " WHERE id=?", (activity_id,)
        out = []
        for r in self.conn.execute(sql + " ORDER BY id", args).fetchall():
            out.append(
                {
                    "id": r["id"],
                    "name": r["name"],
                    "need_date": self.date_of(r["need_day"]),
                    "lead_time_days": r["lead_time_days"],
                    "review_days": r["review_days"],
                    "latest_submittal_date": self.date_of(
                        r["need_day"] - r["lead_time_days"] - r["review_days"]
                    ),
                }
            )
        return out

    def get_lead_time(self, package: str) -> dict | None:
        rows = self.conn.execute("SELECT * FROM lead_times").fetchall()
        match = [r for r in rows if package.lower() in r["package"].lower() or r["package"].lower() in package.lower()]
        if not match:
            return None
        r = match[0]
        return {"id": r["id"], "package": r["package"], "p50_days": r["p50_days"],
                "p80_days": r["p80_days"], "drivers": r["drivers"].split("|")}

    def read_inbox(self, since_day: int = 0) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM mail WHERE direction='inbound' AND day>=? ORDER BY n", (since_day,)
        ).fetchall()
        return [self._mail(r) for r in rows]

    def inbound_after(self, cursor: int) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM mail WHERE direction='inbound' AND n>? ORDER BY n", (cursor,)
        ).fetchall()
        return [dict(self._mail(r), n=r["n"]) for r in rows]

    def outbound_mail(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM mail WHERE direction='outbound' ORDER BY n").fetchall()
        return [dict(self._mail(r), idem_key=r["idem_key"]) for r in rows]

    @staticmethod
    def _mail(r) -> dict:
        return {
            "id": mail_id(r["n"]),
            "day": r["day"],
            "from": r["sender"],
            "to": r["recipient"],
            "subject": r["subject"],
            "body": r["body"],
            "related_submittal": r["related_submittal"],
        }

    # ----------------------------------------------------------------- writes
    def update_submittal(self, sid: str, promised_date=None, status=None, note=None) -> dict:
        before = self.get_submittal(sid)
        if before is None:
            raise KeyError(f"unknown submittal {sid}")
        sets, vals = [], []
        if promised_date is not None:
            if not ISO_DATE.match(promised_date):
                raise ValueError("promised_date must be YYYY-MM-DD")
            sets.append("promised_day=?")
            vals.append(self.day_of(promised_date))
        if status is not None:
            sets.append("status=?")
            vals.append(status)
        if note is not None:
            sets.append("note=?")
            vals.append(note)
        if not sets:
            raise ValueError("nothing to update: give promised_date, status or note")
        self.conn.execute(f"UPDATE submittals SET {', '.join(sets)} WHERE id=?", (*vals, sid))
        return {"before": before, "after": self.get_submittal(sid)}

    def send_mail(self, idem_key: str, to: str, subject: str, body: str, related: str | None) -> dict:
        """Deliver an email. Idempotent on ``idem_key`` (the sink dedupes, so replays are safe)."""
        with transaction(self.conn):
            day = self.sim_day()
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO mail(day,direction,sender,recipient,subject,body,related_submittal,idem_key)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (day, "outbound", AMBER_ADDRESS, to, subject, body, related, idem_key),
            )
            if cur.rowcount == 0:
                row = self.conn.execute("SELECT n FROM mail WHERE idem_key=?", (idem_key,)).fetchone()
                return {"message_id": mail_id(row["n"]), "duplicate": True}
            if related:
                self.conn.execute("UPDATE submittals SET last_chased_day=? WHERE id=?", (day, related))
            self._schedule_reply(to, related, day)
            return {"message_id": mail_id(cur.lastrowid), "duplicate": False}

    def _schedule_reply(self, to: str, related: str | None, day: int) -> None:
        vendor = self.conn.execute("SELECT * FROM vendors WHERE email=?", (to,)).fetchone()
        if vendor is None or related is None or vendor["reply_profile"] == "silent":
            return
        if vendor["reply_profile"] == "vague":
            body = ("Thanks for the reminder. We are working on it and will send it over "
                    "as soon as we can.")
        else:
            rng = random.Random(f"{self.get_meta('seed')}:{vendor['id']}:{related}")
            promised = self.date_of(rng.randint(9, 20))
            body = f"Thanks for chasing. We expect to submit {related} by {promised}. Regards, {vendor['name']}"
        self.conn.execute(
            "INSERT INTO scheduled_mail(deliver_day,sender,recipient,subject,body,related_submittal)"
            " VALUES(?,?,?,?,?,?)",
            (day + vendor["reply_delay_days"], vendor["email"], AMBER_ADDRESS,
             f"Re: submittal {related}", body, related),
        )

    def tick(self) -> list[dict]:
        """Advance the simulated clock by one day and deliver due vendor replies. Atomic."""
        with transaction(self.conn):
            day = self.sim_day() + 1
            self.set_meta("sim_day", str(day))
            due = self.conn.execute(
                "SELECT * FROM scheduled_mail WHERE delivered=0 AND deliver_day<=? ORDER BY n", (day,)
            ).fetchall()
            events = []
            for r in due:
                cur = self.conn.execute(
                    "INSERT INTO mail(day,direction,sender,recipient,subject,body,related_submittal)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (day, "inbound", r["sender"], r["recipient"], r["subject"], r["body"], r["related_submittal"]),
                )
                self.conn.execute("UPDATE scheduled_mail SET delivered=1 WHERE n=?", (r["n"],))
                events.append({"kind": "new_mail", "id": mail_id(cur.lastrowid)})
            return events

    # ------------------------------------------------------- fault injection
    def set_fault(self, tool: str, times: int) -> None:
        self.conn.execute(
            "INSERT INTO faults(tool,remaining) VALUES(?,?) ON CONFLICT(tool) DO UPDATE SET remaining=excluded.remaining",
            (tool, times),
        )

    def maybe_fail(self, tool: str) -> None:
        """Consume one injected failure for ``tool`` if any remain. The counter is committed
        BEFORE raising, otherwise the rollback would undo the decrement."""
        fail_now = False
        with transaction(self.conn):
            row = self.conn.execute("SELECT remaining FROM faults WHERE tool=?", (tool,)).fetchone()
            if row and row["remaining"] > 0:
                self.conn.execute("UPDATE faults SET remaining=remaining-1 WHERE tool=?", (tool,))
                fail_now = True
        if fail_now:
            raise TransientToolError(f"simulated outage in {tool}")

    # ------------------------------------------------------------ provenance
    def source_exists(self, ref: str) -> bool:
        """True if a ``world:<table>/<id>`` reference points at a real record."""
        m = re.fullmatch(r"world:([a-z_]+)/(.+)", ref or "")
        if not m:
            return False
        table, key = m.groups()
        if table == "mail":
            mm = re.fullmatch(r"M-(\d+)", key)
            if not mm:
                return False
            return self.conn.execute("SELECT 1 FROM mail WHERE n=?", (int(mm.group(1)),)).fetchone() is not None
        if table in _TABLE_KEYS:
            return self.conn.execute(f"SELECT 1 FROM {table} WHERE id=?", (key,)).fetchone() is not None
        return False

    def snapshot(self) -> dict:
        """Compact view of the world's mutable state, used by the evaluation harness."""
        return {
            "outbound": [(m["to"], m["subject"], m["related_submittal"]) for m in self.outbound_mail()],
            "submittals": [(s["id"], s["status"], s["promised_date"]) for s in self.list_submittals()],
        }
