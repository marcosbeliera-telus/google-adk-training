"""Storage for the evaluation dashboard (Phase 13): data/evals.db.

A separate database from realty.db, because seed.py deletes realty.db every
time it runs and the results of past evaluations must survive that.

Three tables, defined in evals_schema.sql: eval_runs (one row per click on
"Evaluate"), turn_results (one row per judged turn) and session_results (one
row per judged session).
"""

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "evals.db"
SCHEMA_PATH = Path(__file__).resolve().parent / "evals_schema.sql"
UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

# =========================== - ===========================

def _now() -> str:
  """Returns the current time as a UTC ISO 8601 string.

  Returns:
    Timestamp formatted as "YYYY-MM-DDTHH:MM:SSZ".
  """
  return datetime.now(timezone.utc).strftime(UTC_FORMAT)

# =========================== - ===========================

def connect(db_path: Path = DB_PATH) -> sqlite3.Connection:
  """Opens evals.db, creating the file and the tables if they don't exist.

  Args:
    db_path: Where the database lives. Tests pass a temporary path.

  Returns:
    Open connection whose rows can be read by column name.
  """
  conn = sqlite3.connect(db_path)
  conn.row_factory = sqlite3.Row
  # Per connection, not stored in the file (same as in the MCP server).
  conn.execute("PRAGMA foreign_keys = ON")
  conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
  return conn

# =========================== - ===========================

def create_run(conn: sqlite3.Connection, source: str, judge_model: str) -> str:
  """Registers a new evaluation run.

  Args:
    conn: Open connection from connect().
    source: "evalset" or "sessions".
    judge_model: The model that judged this run.

  Returns:
    The id of the new run, to pass to save_turn_result and save_session_result.
  """
  run_id = str(uuid.uuid4())
  conn.execute(
      "INSERT INTO eval_runs (id, source, judge_model, created_at) VALUES (?, ?, ?, ?)",
      (run_id, source, judge_model, _now()),
  )
  conn.commit()
  return run_id

# =========================== - ===========================

def save_turn_result(
    conn: sqlite3.Connection,
    run_id: str,
    session_id: str,
    invocation_id: str,
    user_message: str,
    final_response: str | None,
    tool_calls: list[dict],
    latency_s: float | None,
    hallucination: float | None,
    hallucination_reason: str | None,
    action_correct: bool | None,
    action_reason: str | None,
) -> None:
  """Stores the result of one judged turn.

  Args:
    conn: Open connection from connect().
    run_id: The run this turn belongs to.
    session_id: ADK session the turn comes from.
    invocation_id: ADK invocation id, one per user message.
    user_message: What the visitor wrote.
    final_response: The agent's final reply, if there was one.
    tool_calls: Tools the agent called, as dicts with name, args and response.
    latency_s: Seconds between the user message and the last event of the turn.
    hallucination: Judge score from 0 (supported) to 1 (not supported), or None if not judged.
    hallucination_reason: The judge's explanation of the hallucination score.
    action_correct: Whether the agent did the right thing, or None if not judged.
    action_reason: The judge's explanation of the action verdict.
  """
  conn.execute(
      """
      INSERT INTO turn_results (id, run_id, session_id, invocation_id, user_message,
                                final_response, tool_calls, latency_s, hallucination,
                                hallucination_reason, action_correct, action_reason,
                                created_at)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      """,
      (
          str(uuid.uuid4()),
          run_id,
          session_id,
          invocation_id,
          user_message,
          final_response,
          json.dumps(tool_calls),
          latency_s,
          hallucination,
          hallucination_reason,
          None if action_correct is None else int(action_correct),
          action_reason,
          _now(),
      ),
  )
  conn.commit()

# =========================== - ===========================

def save_session_result(
    conn: sqlite3.Connection,
    run_id: str,
    session_id: str,
    resolution: str | None,
    resolution_reason: str | None,
) -> None:
  """Stores the result of one judged session.

  Args:
    conn: Open connection from connect().
    run_id: The run this session belongs to.
    session_id: ADK session that was judged.
    resolution: "resolved", "handed_off" or "unresolved".
    resolution_reason: The judge's explanation of the verdict.
  """
  conn.execute(
      """
      INSERT INTO session_results (id, run_id, session_id, resolution,
                                   resolution_reason, created_at)
      VALUES (?, ?, ?, ?, ?, ?)
      """,
      (str(uuid.uuid4()), run_id, session_id, resolution, resolution_reason, _now()),
  )
  conn.commit()

# =========================== - ===========================

def latest_turn_results(conn: sqlite3.Connection) -> dict[tuple[str, str], sqlite3.Row]:
  """Reads the newest stored result of every turn.

  A turn whose judge failed is judged again in a later run, so it can have
  more than one row; the last one inserted wins.

  Args:
    conn: Open connection from connect().

  Returns:
    (session_id, invocation_id) to its row in turn_results.
  """
  rows = conn.execute("SELECT * FROM turn_results ORDER BY rowid").fetchall()
  return {(row["session_id"], row["invocation_id"]): row for row in rows}

# =========================== - ===========================

def latest_session_results(conn: sqlite3.Connection) -> dict[str, sqlite3.Row]:
  """Reads the newest stored result of every session.

  Args:
    conn: Open connection from connect().

  Returns:
    session_id to its row in session_results.
  """
  rows = conn.execute("SELECT * FROM session_results ORDER BY rowid").fetchall()
  return {row["session_id"]: row for row in rows}
