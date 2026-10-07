"""Reads the conversations saved by `adk web` and splits them into turns (Phase 13).

ADK's SqliteSessionService stores every event of a session in
realty_agent/.adk/session.db. A turn is everything that happens for one visitor
message: they all share the same invocation_id. The database is opened
read-only, so reading it never interferes with a running `adk web`.
"""

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent
SESSION_DB_PATH = ROOT / "realty_agent" / ".adk" / "session.db"
SEEDED_DB_PATH = ROOT / "data" / "seeded_sessions.db"
APP_NAME = "realty_agent"

# Where each kind of session lives. The evalset source is added in its own step.
SOURCE_DB_PATHS = {"sessions": SESSION_DB_PATH, "seeded": SEEDED_DB_PATH}


@dataclass
class Turn:
  """One visitor message and everything the agent did to answer it.

  Attributes:
    session_id: ADK session the turn belongs to.
    invocation_id: ADK invocation id, one per visitor message.
    started_at: When the visitor's message was saved, in epoch seconds (UTC).
    user_message: What the visitor wrote.
    final_response: The agent's last text reply, or None if it never replied.
    tool_calls: Tools called in the turn, as dicts with name, args and response.
    latency_s: Seconds from the visitor's message until the agent finished.
    latency_exact: False for sessions saved before the agent stamped
      "completed_at" (see stamp_completion_after_model); their latency leaves
      out the last model call, so it is a lower bound.
    guardrail: Name of the guardrail that answered instead of the model, if any.
  """
  session_id: str
  invocation_id: str
  started_at: float
  user_message: str
  final_response: str | None
  tool_calls: list[dict]
  latency_s: float
  latency_exact: bool
  guardrail: str | None

# =========================== - ===========================

def _text(event: dict) -> str:
  """Joins the text parts of an event.

  Args:
    event: An ADK event, as stored in the events table.

  Returns:
    The text, or an empty string if the event has none.
  """
  parts = (event.get("content") or {}).get("parts") or []
  return "".join(part.get("text") or "" for part in parts)

# =========================== - ===========================

def _unwrap(response: Any) -> Any:
  """Opens the envelope MCP tools put around their result.

  Args:
    response: The "response" of a function_response part.

  Returns:
    The tool's own dict when the response is {"content": [{"text": "<json>"}]},
    otherwise the response unchanged (local tools like get_agency_info).
  """
  try:
    return json.loads(response["content"][0]["text"])
  except (KeyError, IndexError, TypeError, ValueError):
    return response

# =========================== - ===========================

def _build_turn(session_id: str, invocation_id: str, events: list[dict]) -> Turn | None:
  """Builds a Turn from the events of one invocation.

  Args:
    session_id: ADK session the events belong to.
    invocation_id: Their shared invocation id.
    events: The events, sorted by timestamp.

  Returns:
    The turn, or None if the invocation has no visitor text message.
  """
  user_event = next((e for e in events if e.get("author") == "user" and _text(e)), None)
  if user_event is None:
    return None

  calls: dict[str, dict] = {}
  guardrail = None
  final_response = None
  completed_times = []
  for event in events:
    completed_at = (event.get("custom_metadata") or {}).get("completed_at")
    if completed_at:
      completed_times.append(completed_at)

    for part in (event.get("content") or {}).get("parts") or []:
      if "function_call" in part:
        call = part["function_call"]
        calls[call["id"]] = {"name": call["name"], "args": call.get("args", {}), "response": None}
      elif "function_response" in part:
        result = part["function_response"]
        # A response whose call isn't in this turn would be an ADK anomaly; skip it.
        if result.get("id") in calls:
          calls[result["id"]]["response"] = _unwrap(result.get("response"))

    # A function_response event also has text-less parts, so only a reply with text counts.
    if event.get("author") != "user" and _text(event):
      final_response = _text(event)
      guardrail = (event.get("custom_metadata") or {}).get("guardrail") or guardrail

  return Turn(
      session_id=session_id,
      invocation_id=invocation_id,
      started_at=user_event["timestamp"],
      user_message=_text(user_event),
      final_response=final_response,
      tool_calls=list(calls.values()),
      # ADK stamps a model event when the call starts, not when it ends. The
      # agent adds "completed_at" to every model response; without it (older
      # sessions) the last event's timestamp is the best we have.
      latency_s=max(completed_times or [events[-1]["timestamp"]]) - user_event["timestamp"],
      latency_exact=bool(completed_times),
      guardrail=guardrail,
  )

# =========================== - ===========================

def load_turns(db_path: Path = SESSION_DB_PATH, session_ids: list[str] | None = None) -> list[Turn]:
  """Loads the turns of the saved sessions, oldest first.

  Args:
    db_path: ADK's session database.
    session_ids: Only these sessions; None loads all of them.

  Returns:
    The turns of every session, in chronological order. Empty if the
    database doesn't exist yet (adk web hasn't been used).
  """
  if not db_path.exists():
    return []

  conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
  try:
    rows = conn.execute(
        "SELECT session_id, invocation_id, timestamp, event_data FROM events "
        "WHERE app_name = ? ORDER BY timestamp",
        (APP_NAME,),
    ).fetchall()
  finally:
    conn.close()

  grouped: dict[tuple[str, str], list[dict]] = {}
  for session_id, invocation_id, timestamp, event_data in rows:
    if session_ids is not None and session_id not in session_ids:
      continue
    # The timestamp column is the reliable one: it is also what ADK sorts by.
    event = json.loads(event_data) | {"timestamp": timestamp}
    grouped.setdefault((session_id, invocation_id), []).append(event)

  turns = [_build_turn(session_id, invocation_id, events) for (session_id, invocation_id), events in grouped.items()]
  return sorted((turn for turn in turns if turn is not None), key=lambda turn: turn.started_at)

# =========================== - ===========================

def load_session_labels(db_path: Path = SESSION_DB_PATH) -> dict[str, str]:
  """Reads the scenario name that seed_sessions.py saved in each session's state.

  Args:
    db_path: ADK's session database.

  Returns:
    Session id to "group/label" (for example "handoff/crypto_accepted").
    Sessions made by hand in adk web have no label and are left out.
  """
  if not db_path.exists():
    return {}

  conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
  try:
    rows = conn.execute("SELECT id, state FROM sessions WHERE app_name = ?", (APP_NAME,)).fetchall()
  finally:
    conn.close()
  return {session_id: json.loads(state)["seed_scenario"] for session_id, state in rows if "seed_scenario" in json.loads(state)}
