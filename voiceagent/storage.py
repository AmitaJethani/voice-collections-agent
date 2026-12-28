"""SQLite persistence: data/calls.db.

Tables: calls, turns, waterfalls, tool_calls, promises, payment_links,
callbacks, escalations, events, verification_attempts, wrong_number_claims.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional

from .models import ToolCallRecord, TurnRecord, TurnWaterfall

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
  call_id TEXT PRIMARY KEY,
  scenario TEXT,
  mode TEXT,
  account_id TEXT,
  started_at REAL,
  ended_at REAL,
  outcome TEXT,
  verified INTEGER,
  language TEXT,
  llm_input_tokens INTEGER,
  llm_output_tokens INTEGER,
  llm_calls INTEGER,
  template_turns INTEGER,
  tts_chars INTEGER,
  duration_s REAL
);
CREATE TABLE IF NOT EXISTS turns (
  call_id TEXT,
  turn_index INTEGER,
  role TEXT,
  text TEXT,
  ts REAL,
  template TEXT,
  language TEXT,
  ignored INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS waterfalls (
  call_id TEXT,
  turn_index INTEGER,
  vad_end_of_speech REAL,
  asr_final REAL,
  llm_first_token REAL,
  tts_first_audio_sent REAL,
  template INTEGER,
  barge_in INTEGER
);
CREATE TABLE IF NOT EXISTS tool_calls (
  call_id TEXT,
  seq INTEGER,
  ts REAL,
  name TEXT,
  args_json TEXT,
  ok INTEGER,
  error_code TEXT,
  result_json TEXT,
  latency_ms REAL
);
CREATE TABLE IF NOT EXISTS promises (
  call_id TEXT PRIMARY KEY,
  account_id TEXT,
  date_iso TEXT,
  amount_cents INTEGER,
  created_at REAL,
  supervisor_exception INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'open'
);
CREATE TABLE IF NOT EXISTS payment_links (
  call_id TEXT PRIMARY KEY,
  account_id TEXT,
  link TEXT,
  channel TEXT,
  language TEXT,
  created_at REAL,
  expires_at REAL
);
CREATE TABLE IF NOT EXISTS callbacks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  call_id TEXT,
  account_id TEXT,
  callback_at TEXT,
  reason TEXT,
  created_at REAL
);
CREATE TABLE IF NOT EXISTS escalations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  call_id TEXT,
  account_id TEXT,
  reason TEXT,
  note TEXT,
  created_at REAL,
  verified INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
  call_id TEXT,
  ts REAL,
  kind TEXT,
  detail TEXT
);
CREATE TABLE IF NOT EXISTS verification_attempts (
  account_id TEXT PRIMARY KEY,
  fail_count INTEGER NOT NULL,
  window_started_at REAL NOT NULL,
  last_failed_at REAL
);
CREATE TABLE IF NOT EXISTS wrong_number_claims (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id TEXT,
  call_id TEXT,
  claimed_at REAL,
  status TEXT NOT NULL DEFAULT 'pending_review'
);
"""

# Columns added after the first schema release. SQLite cannot add a column
# with CREATE TABLE IF NOT EXISTS on an existing file, so ALTER on startup.
MIGRATIONS: dict[str, list[tuple[str, str]]] = {
    "promises": [
        ("supervisor_exception", "INTEGER NOT NULL DEFAULT 0"),
        ("status", "TEXT NOT NULL DEFAULT 'open'"),
    ],
    "payment_links": [
        ("expires_at", "REAL"),
    ],
    "escalations": [
        ("verified", "INTEGER NOT NULL DEFAULT 0"),
    ],
}


class Storage:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._migrate()
            self._conn.commit()

    def _migrate(self) -> None:
        """Add columns introduced after the first schema release (RT-03/06/08)."""
        for table, columns in MIGRATIONS.items():
            existing = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            for name, decl in columns:
                if name not in existing:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- calls ------------------------------------------------------------
    def start_call(self, call_id: str, scenario: str, mode: str, account_id: Optional[str],
                   started_at: float) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO calls(call_id, scenario, mode, account_id, started_at) VALUES (?,?,?,?,?)",
                (call_id, scenario, mode, account_id, started_at),
            )
            self._conn.commit()

    def finish_call(self, call_id: str, *, ended_at: float, outcome: str, verified: bool,
                    language: str, llm_input_tokens: int, llm_output_tokens: int,
                    llm_calls: int, template_turns: int, tts_chars: int, duration_s: float) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE calls SET ended_at=?, outcome=?, verified=?, language=?, llm_input_tokens=?, "
                "llm_output_tokens=?, llm_calls=?, template_turns=?, tts_chars=?, duration_s=? WHERE call_id=?",
                (ended_at, outcome, int(verified), language, llm_input_tokens, llm_output_tokens,
                 llm_calls, template_turns, tts_chars, duration_s, call_id),
            )
            self._conn.commit()

    # -- turns / waterfalls ----------------------------------------------
    def add_turn(self, call_id: str, t: TurnRecord) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO turns(call_id, turn_index, role, text, ts, template, language, ignored) VALUES (?,?,?,?,?,?,?,?)",
                (call_id, t.index, t.role, t.text, t.ts, t.template, t.language, int(t.ignored)),
            )
            self._conn.commit()

    def add_waterfall(self, call_id: str, w: TurnWaterfall) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO waterfalls(call_id, turn_index, vad_end_of_speech, asr_final, llm_first_token, "
                "tts_first_audio_sent, template, barge_in) VALUES (?,?,?,?,?,?,?,?)",
                (call_id, w.turn_index, w.vad_end_of_speech, w.asr_final, w.llm_first_token,
                 w.tts_first_audio_sent, int(w.template), int(w.barge_in)),
            )
            self._conn.commit()

    # -- tool calls -------------------------------------------------------
    def add_tool_call(self, call_id: str, rec: ToolCallRecord) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO tool_calls(call_id, seq, ts, name, args_json, ok, error_code, result_json, latency_ms) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (call_id, rec.seq, rec.ts, rec.name, json.dumps(rec.args, ensure_ascii=False),
                 int(rec.ok), rec.error_code, json.dumps(rec.result, ensure_ascii=False), rec.latency_ms),
            )
            self._conn.commit()

    def add_event(self, call_id: str, ts: float, kind: str, detail: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO events(call_id, ts, kind, detail) VALUES (?,?,?,?)",
                (call_id, ts, kind, detail),
            )
            self._conn.commit()

    # -- idempotent promise-to-pay ---------------------------------------
    _PROMISE_COLS = ("call_id, account_id, date_iso, amount_cents, created_at, "
                     "supervisor_exception, status")

    def insert_promise_if_absent(self, call_id: str, account_id: str, date_iso: str,
                                  amount_cents: int, created_at: float,
                                  supervisor_exception: bool = False) -> tuple[dict, bool]:
        """Insert one promise per call_id; returns (row, created). Idempotent per call.

        RT-07: one open promise per account is enforced by the tool layer via
        get_open_promise_for_account; this method keeps the per-call key."""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._PROMISE_COLS} FROM promises WHERE call_id=?",
                (call_id,),
            ).fetchone()
            if row is not None:
                return dict(row), False
            self._conn.execute(
                "INSERT INTO promises(call_id, account_id, date_iso, amount_cents, created_at, "
                "supervisor_exception, status) VALUES (?,?,?,?,?,?,?)",
                (call_id, account_id, date_iso, amount_cents, created_at,
                 int(bool(supervisor_exception)), "open"),
            )
            self._conn.commit()
            row = self._conn.execute(
                f"SELECT {self._PROMISE_COLS} FROM promises WHERE call_id=?",
                (call_id,),
            ).fetchone()
            return dict(row), True

    def get_promise(self, call_id: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._PROMISE_COLS} FROM promises WHERE call_id=?",
                (call_id,),
            ).fetchone()
            return dict(row) if row else None

    def get_open_promise_for_account(self, account_id: str,
                                     exclude_call_id: Optional[str] = None) -> Optional[dict]:
        """RT-07: the account's current open promise, if any."""
        with self._lock:
            if exclude_call_id is None:
                row = self._conn.execute(
                    f"SELECT {self._PROMISE_COLS} FROM promises "
                    "WHERE account_id=? AND status='open' ORDER BY created_at ASC LIMIT 1",
                    (account_id,),
                ).fetchone()
            else:
                row = self._conn.execute(
                    f"SELECT {self._PROMISE_COLS} FROM promises "
                    "WHERE account_id=? AND status='open' AND call_id<>? ORDER BY created_at ASC LIMIT 1",
                    (account_id, exclude_call_id),
                ).fetchone()
            return dict(row) if row else None

    def count_promises(self, call_id: str) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM promises WHERE call_id=?", (call_id,)).fetchone()
            return int(row["n"])

    def reset_promises(self) -> None:
        """Clear promise rows (eval/cost/demo isolation between synthetic calls, RT-07)."""
        with self._lock:
            self._conn.execute("DELETE FROM promises")
            self._conn.commit()

    # -- payment links ----------------------------------------------------
    _LINK_COLS = "call_id, account_id, link, channel, language, created_at, expires_at"

    def insert_link_if_absent(self, call_id: str, account_id: str, link: str, channel: str,
                              language: str, created_at: float,
                              expires_at: Optional[float] = None) -> tuple[dict, bool]:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._LINK_COLS} FROM payment_links WHERE call_id=?",
                (call_id,),
            ).fetchone()
            if row is not None:
                return dict(row), False
            self._conn.execute(
                "INSERT INTO payment_links(call_id, account_id, link, channel, language, created_at, "
                "expires_at) VALUES (?,?,?,?,?,?,?)",
                (call_id, account_id, link, channel, language, created_at, expires_at),
            )
            self._conn.commit()
            row = self._conn.execute(
                f"SELECT {self._LINK_COLS} FROM payment_links WHERE call_id=?",
                (call_id,),
            ).fetchone()
            return dict(row), True

    def get_link_for_call(self, call_id: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._LINK_COLS} FROM payment_links WHERE call_id=?",
                (call_id,),
            ).fetchone()
            return dict(row) if row else None

    def get_active_link_for_account(self, account_id: str, now: float) -> Optional[dict]:
        """RT-08: the account's unexpired link, if one exists (expires_at is epoch seconds)."""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._LINK_COLS} FROM payment_links "
                "WHERE account_id=? AND expires_at IS NOT NULL AND expires_at > ? "
                "ORDER BY created_at DESC LIMIT 1",
                (account_id, now),
            ).fetchone()
            return dict(row) if row else None

    # -- callbacks / escalations -----------------------------------------
    def add_callback(self, call_id: str, account_id: str, callback_at: str, reason: str,
                     created_at: float) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO callbacks(call_id, account_id, callback_at, reason, created_at) VALUES (?,?,?,?,?)",
                (call_id, account_id, callback_at, reason, created_at),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def add_escalation(self, call_id: str, account_id: Optional[str], reason: str, note: str,
                       created_at: float, verified: bool = False) -> int:
        """RT-03: record whether the caller had verified when the escalation was raised."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO escalations(call_id, account_id, reason, note, created_at, verified) "
                "VALUES (?,?,?,?,?,?)",
                (call_id, account_id, reason, note, created_at, int(bool(verified))),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    # -- wrong-number claims (RT-04) --------------------------------------
    def add_wrong_number_claim(self, call_id: str, account_id: Optional[str], claimed_at: float,
                               status: str = "pending_review") -> int:
        """Record a caller's wrong-number claim for human review; no auto-suppression."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO wrong_number_claims(account_id, call_id, claimed_at, status) "
                "VALUES (?,?,?,?)",
                (account_id, call_id, claimed_at, status),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    # -- verification attempts (cross-call lockout, RT-02) -----------------
    def get_verification_attempts(self, account_id: str, now: float, window_s: float) -> dict:
        """Current failure count for the account inside its rolling window."""
        with self._lock:
            row = self._conn.execute(
                "SELECT account_id, fail_count, window_started_at, last_failed_at "
                "FROM verification_attempts WHERE account_id=?",
                (account_id,),
            ).fetchone()
        if row is None:
            return {"fail_count": 0, "window_started_at": None, "last_failed_at": None}
        if now - float(row["window_started_at"]) >= window_s:
            return {"fail_count": 0, "window_started_at": None,
                    "last_failed_at": row["last_failed_at"]}
        return dict(row)

    def record_verification_failure(self, account_id: str, now: float, window_s: float) -> int:
        """Persist one failed verification attempt; returns the count in the window."""
        with self._lock:
            row = self._conn.execute(
                "SELECT fail_count, window_started_at FROM verification_attempts WHERE account_id=?",
                (account_id,),
            ).fetchone()
            if row is None or now - float(row["window_started_at"]) >= window_s:
                fail_count = 1
                self._conn.execute(
                    "INSERT OR REPLACE INTO verification_attempts"
                    "(account_id, fail_count, window_started_at, last_failed_at) VALUES (?,?,?,?)",
                    (account_id, fail_count, now, now),
                )
            else:
                fail_count = int(row["fail_count"]) + 1
                self._conn.execute(
                    "UPDATE verification_attempts SET fail_count=?, last_failed_at=? WHERE account_id=?",
                    (fail_count, now, account_id),
                )
            self._conn.commit()
            return fail_count

    def clear_verification_attempts(self, account_id: str) -> None:
        """Reset the account's window after a successful verification."""
        with self._lock:
            self._conn.execute("DELETE FROM verification_attempts WHERE account_id=?", (account_id,))
            self._conn.commit()

    def reset_verification_attempts(self) -> None:
        """Clear all lockout state (eval/bench isolation between synthetic calls)."""
        with self._lock:
            self._conn.execute("DELETE FROM verification_attempts")
            self._conn.commit()

    # -- read helpers -----------------------------------------------------
    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def count_rows(self, table: str, call_id: str) -> int:
        assert table in {"turns", "waterfalls", "tool_calls", "promises", "payment_links",
                         "callbacks", "escalations", "events", "wrong_number_claims"}
        with self._lock:
            row = self._conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE call_id=?", (call_id,)).fetchone()
            return int(row["n"])

    def reset_calls(self) -> None:
        """Clear per-call tables (used by bench/eval for clean runs)."""
        with self._lock:
            for table in ("calls", "turns", "waterfalls", "tool_calls", "promises", "payment_links",
                          "callbacks", "escalations", "events", "verification_attempts",
                          "wrong_number_claims"):
                self._conn.execute(f"DELETE FROM {table}")
            self._conn.commit()


def new_call_id(prefix: str = "call") -> str:
    return f"{prefix}-{int(time.time()*1000)}-{time.monotonic_ns() % 1000000:06d}"
