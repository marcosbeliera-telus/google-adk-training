"""Database access shared by the booking and closing tools."""

import os  # reads REALTY_DB_PATH
import sqlite3  # the realty database
from datetime import datetime, timezone  # converts stored UTC timestamps
from pathlib import Path  # default location of realty.db
from zoneinfo import ZoneInfo  # Buenos Aires timezone

# Visits are stored in UTC, but the agency's hours are in its own local time.
AGENCY_TIMEZONE = ZoneInfo("America/Argentina/Buenos_Aires")
UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

# =========================== - ===========================

def _db_path() -> Path:
  """Locates the realty database.

  REALTY_DB_PATH lets the evaluation seed point the tools at a throwaway
  copy, so the conversations it plays don't create bookings in the real
  database. It is read on every call, not at import, because the seed sets
  it in the same process that runs the agent.

  Returns:
    The path in REALTY_DB_PATH, or data/realty.db if it isn't set.
  """
  return Path(os.environ.get("REALTY_DB_PATH") or Path(__file__).resolve().parent.parent.parent / "data" / "realty.db")

# =========================== - ===========================

def read_only_connection() -> sqlite3.Connection:
  """Opens a fresh read-only connection to the realty database.

  Returns:
    A sqlite3 connection that raises on any write attempt (defense in
    depth: the tools that use it only issue SELECTs anyway).
  """
  conn = sqlite3.connect(f"file:{_db_path()}?mode=ro", uri=True)
  conn.row_factory = sqlite3.Row
  return conn

# =========================== - ===========================

def read_write_connection() -> sqlite3.Connection:
  """Opens a fresh read-write connection to the realty database.

  Returns:
    A sqlite3 connection with foreign key enforcement enabled (it's a
    per-connection setting, not stored in the database file).
  """
  conn = sqlite3.connect(_db_path())
  conn.execute("PRAGMA foreign_keys = ON")
  conn.row_factory = sqlite3.Row
  return conn

# =========================== - ===========================

def to_local(visit_datetime_utc: str) -> str:
  """Converts a stored UTC visit timestamp to the agency's local time.

  Args:
    visit_datetime_utc: UTC timestamp, "YYYY-MM-DDTHH:MM:SSZ".

  Returns:
    Local time as "YYYY-MM-DD HH:MM".
  """
  parsed = datetime.strptime(visit_datetime_utc, UTC_FORMAT).replace(tzinfo=timezone.utc)
  return parsed.astimezone(AGENCY_TIMEZONE).strftime("%Y-%m-%d %H:%M")
