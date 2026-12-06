"""The agent's durable memory (``ledger.db``).

Everything the agent needs to resume after a crash lives here:
  * jobs           - goal, status, the full message history (the checkpoint)
  * events         - append-only audit log of every step, tool call and decision
  * actions        - every side-effecting call, with an idempotency record
  * notifications  - things that happened while the agent was away (approvals, mail)
  * llm_calls      - tokens and latency per model call (for the cost report)
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .db import connect, transaction

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
  job_id TEXT PRIMARY KEY, goal TEXT, status TEXT, created_day INTEGER, planner TEXT,
  messages TEXT, seen_sources TEXT, steps INTEGER DEFAULT 0, wake_day INTEGER,
  report TEXT, error TEXT, report_attempts INTEGER DEFAULT 0, nudges INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS events(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, sim_day INTEGER, kind TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS actions(
  action_id TEXT PRIMARY KEY, job_id TEXT, call_id TEXT, tool TEXT, args TEXT, semantic_key TEXT,
  kind TEXT, status TEXT, result TEXT, undo TEXT, note TEXT, created_day INTEGER,
  UNIQUE(job_id, call_id));
CREATE TABLE IF NOT EXISTS notifications(
  nid INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, sim_day INTEGER, kind TEXT, payload TEXT,
  seen INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS llm_calls(
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, ts REAL, model TEXT,
  input_tokens INTEGER, output_tokens INTEGER, latency_ms REAL);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
"""

JSON_JOB_FIELDS = {"messages", "seen_sources", "report"}
TERMINAL = {"COMPLETED", "FAILED"}


def _j(x) -> str:
    return json.dumps(x, sort_keys=True, default=str)


def _load(x):
    return json.loads(x) if x else None


class Ledger:
    def __init__(self, path: str | Path):
        self.conn = connect(path)
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------ jobs
    def create_job(self, goal: str, day: int, planner: str, first_message: str) -> str:
        with transaction(self.conn):
            n = self.conn.execute("SELECT COUNT(*) c FROM jobs").fetchone()["c"] + 1
            job_id = f"J-{n:04d}"
            self.conn.execute(
                "INSERT INTO jobs(job_id,goal,status,created_day,planner,messages,seen_sources)"
                " VALUES(?,?,?,?,?,?,?)",
                (job_id, goal, "RUNNING", day, planner,
                 _j([{"role": "user", "content": first_message}]), _j([])),
            )
            self._event(job_id, day, "job_created", {"goal": goal, "planner": planner})
        return job_id

    def get_job(self, job_id: str) -> dict:
        row = self.conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(f"unknown job {job_id}")
        job = dict(row)
        for f in JSON_JOB_FIELDS:
            job[f] = _load(job[f])
        return job

    def list_jobs(self, statuses: tuple[str, ...] | None = None) -> list[dict]:
        rows = self.conn.execute("SELECT job_id FROM jobs ORDER BY job_id").fetchall()
        jobs = [self.get_job(r["job_id"]) for r in rows]
        return [j for j in jobs if statuses is None or j["status"] in statuses]

    def update_job(self, job_id: str, updates: dict, *, mark_seen=(), events=()) -> None:
        """Apply job changes, mark notifications seen and append events in ONE transaction."""
        with transaction(self.conn):
            if updates:
                cols = ", ".join(f"{k}=?" for k in updates)
                vals = [_j(v) if k in JSON_JOB_FIELDS else v for k, v in updates.items()]
                self.conn.execute(f"UPDATE jobs SET {cols} WHERE job_id=?", (*vals, job_id))
            for nid in mark_seen:
                self.conn.execute("UPDATE notifications SET seen=1 WHERE nid=?", (nid,))
            for day, kind, payload in events:
                self._event(job_id, day, kind, payload)

    # ---------------------------------------------------------------- events
    def _event(self, job_id, day, kind, payload) -> None:
        self.conn.execute(
            "INSERT INTO events(job_id,sim_day,kind,payload) VALUES(?,?,?,?)",
            (job_id, day, kind, _j(payload)),
        )

    def add_event(self, job_id: str, day: int, kind: str, payload: dict) -> None:
        self._event(job_id, day, kind, payload)

    def events(self, job_id: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM events", ()
        if job_id:
            sql, args = sql + " WHERE job_id=?", (job_id,)
        return [
            {"seq": r["seq"], "job_id": r["job_id"], "sim_day": r["sim_day"], "kind": r["kind"],
             "payload": _load(r["payload"])}
            for r in self.conn.execute(sql + " ORDER BY seq", args).fetchall()
        ]

    # --------------------------------------------------------------- actions
    @staticmethod
    def _action(row) -> dict | None:
        if row is None:
            return None
        a = dict(row)
        for f in ("args", "result", "undo"):
            a[f] = _load(a[f])
        return a

    def get_action(self, action_id: str) -> dict | None:
        return self._action(self.conn.execute("SELECT * FROM actions WHERE action_id=?", (action_id,)).fetchone())

    def get_action_for_call(self, job_id: str, call_id: str) -> dict | None:
        return self._action(self.conn.execute(
            "SELECT * FROM actions WHERE job_id=? AND call_id=?", (job_id, call_id)).fetchone())

    def find_semantic(self, job_id: str, key: str) -> dict | None:
        return self._action(self.conn.execute(
            "SELECT * FROM actions WHERE job_id=? AND semantic_key=? AND status NOT IN ('failed')"
            " ORDER BY action_id LIMIT 1", (job_id, key)).fetchone())

    def create_action(self, job_id, call_id, tool, args, semantic_key, kind, status, day) -> dict:
        """Idempotent on (job_id, call_id): replaying a call returns the existing record."""
        with transaction(self.conn):
            existing = self.conn.execute(
                "SELECT * FROM actions WHERE job_id=? AND call_id=?", (job_id, call_id)).fetchone()
            if existing:
                return self._action(existing)  # type: ignore[return-value]
            n = self.conn.execute("SELECT COUNT(*) c FROM actions").fetchone()["c"] + 1
            action_id = f"A-{n:04d}"
            self.conn.execute(
                "INSERT INTO actions(action_id,job_id,call_id,tool,args,semantic_key,kind,status,created_day)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (action_id, job_id, call_id, tool, _j(args), semantic_key, kind, status, day),
            )
            return self.get_action(action_id)  # type: ignore[return-value]

    def set_action(self, action_id: str, status: str, note: str | None = None, event=None) -> None:
        with transaction(self.conn):
            if note is None:
                self.conn.execute("UPDATE actions SET status=? WHERE action_id=?", (status, action_id))
            else:
                self.conn.execute("UPDATE actions SET status=?, note=? WHERE action_id=?", (status, note, action_id))
            if event:
                self._event(*event)

    def finish_action(self, action_id, status, result, undo=None, notification=None, event=None) -> None:
        """Record the outcome, wake-up notification and audit event atomically."""
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE actions SET status=?, result=?, undo=? WHERE action_id=?",
                (status, _j(result), _j(undo) if undo is not None else None, action_id),
            )
            if notification:
                job_id, day, kind, payload = notification
                self._notify(job_id, day, kind, payload)
            if event:
                self._event(*event)

    def actions(self, job_id: str | None = None, statuses: tuple[str, ...] | None = None) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM actions ORDER BY action_id").fetchall()
        out = [self._action(r) for r in rows]
        return [a for a in out if (job_id is None or a["job_id"] == job_id)
                and (statuses is None or a["status"] in statuses)]  # type: ignore[index]

    # ---------------------------------------------------------- notifications
    def _notify(self, job_id, day, kind, payload) -> None:
        self.conn.execute(
            "INSERT INTO notifications(job_id,sim_day,kind,payload) VALUES(?,?,?,?)",
            (job_id, day, kind, _j(payload)),
        )

    def notify(self, job_id: str, day: int, kind: str, payload: dict) -> None:
        with transaction(self.conn):
            self._notify(job_id, day, kind, payload)

    def unseen(self, job_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM notifications WHERE job_id=? AND seen=0 ORDER BY nid", (job_id,)).fetchall()
        return [{"nid": r["nid"], "kind": r["kind"], "day": r["sim_day"], "payload": _load(r["payload"])}
                for r in rows]

    def apply_inbound_mail(self, rows: list[dict], day: int) -> int:
        """Turn newly arrived mail into notifications. The cursor moves in the same transaction,
        so each message is announced exactly once even across crashes."""
        with transaction(self.conn):
            cur = self.conn.execute("SELECT value FROM kv WHERE key='mail_cursor'").fetchone()
            cursor = int(cur["value"]) if cur else 0
            fresh = [r for r in rows if r["n"] > cursor]
            if not fresh:
                return 0
            summary = [{"message_id": r["id"], "subject": r["subject"],
                        "related_submittal": r["related_submittal"]} for r in fresh]
            active = self.conn.execute(
                "SELECT job_id FROM jobs WHERE status NOT IN ('COMPLETED','FAILED')").fetchall()
            for j in active:
                self._notify(j["job_id"], day, "new_mail", {"messages": summary})
            self.conn.execute(
                "INSERT INTO kv(key,value) VALUES('mail_cursor',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(max(r["n"] for r in fresh)),),
            )
            return len(fresh)

    def mail_cursor(self) -> int:
        cur = self.conn.execute("SELECT value FROM kv WHERE key='mail_cursor'").fetchone()
        return int(cur["value"]) if cur else 0

    # ------------------------------------------------------------- llm usage
    def record_llm_call(self, job_id, model, input_tokens, output_tokens, latency_ms) -> None:
        self.conn.execute(
            "INSERT INTO llm_calls(job_id,ts,model,input_tokens,output_tokens,latency_ms) VALUES(?,?,?,?,?,?)",
            (job_id, time.time(), model, input_tokens, output_tokens, latency_ms),
        )

    def llm_usage(self, job_id: str | None = None) -> dict:
        sql = "SELECT COUNT(*) calls, COALESCE(SUM(input_tokens),0) i, COALESCE(SUM(output_tokens),0) o," \
              " COALESCE(AVG(latency_ms),0) avg_ms, COALESCE(MAX(latency_ms),0) max_ms FROM llm_calls"
        args: tuple = ()
        if job_id:
            sql, args = sql + " WHERE job_id=?", (job_id,)
        r = self.conn.execute(sql, args).fetchone()
        return {"calls": r["calls"], "input_tokens": r["i"], "output_tokens": r["o"],
                "avg_latency_ms": round(r["avg_ms"], 1), "max_latency_ms": round(r["max_ms"], 1)}
