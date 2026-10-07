"""MCP server exposing the realty database as tools (stdio transport).

Runs as a subprocess launched by the agent (Phase 5). Never write to
stdout directly (no print()) — stdout is the JSON-RPC channel for the
stdio transport, and any stray text there corrupts the protocol framing.
If logging is ever needed, it must go to stderr instead.

Phase 4: get_properties (read-only text-to-SQL, restricted to the properties table).
Phase 6: book_visit, get_booking_details (server-side validations).
Phase 7: handoff_to_human (logs a question for a human advisor).
"""

import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer

from mailer import send_visit_email

# REALTY_DB_PATH lets the evaluation seed point the server at a throwaway copy,
# so the conversations it plays don't create bookings in the real database.
DB_PATH = Path(os.environ.get("REALTY_DB_PATH") or Path(__file__).resolve().parent.parent / "data" / "realty.db")
SEARCH_RESULTS_LIMIT = 10
MAX_QUESTION_LENGTH = 1000
MAX_SUMMARY_LENGTH = 1000

# Visits are stored in UTC, but the agency's hours are in its own local time.
AGENCY_TIMEZONE = ZoneInfo("America/Argentina/Buenos_Aires")
UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

# Visit hours (agency local time) from knowledge_base/agency_info.txt: Mon-Fri
# 9-18 (last slot 17:00), Sat 10-13 (last slot 12:00), closed Sundays.
# weekday(): 0=Monday.
VISIT_HOURS = {
    **{day: range(9, 18) for day in range(0, 5)},
    5: range(10, 13),
}

mcp = MCPServer(name="realty-db")

# =========================== - ===========================

def _read_only_connection() -> sqlite3.Connection:
  """Opens a fresh read-only connection to the realty database.

  Returns:
    A sqlite3 connection that raises on any write attempt (defense in
    depth: the tools below only issue SELECTs anyway).
  """
  conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
  conn.row_factory = sqlite3.Row
  return conn

# =========================== - ===========================

def _read_write_connection() -> sqlite3.Connection:
  """Opens a fresh read-write connection to the realty database.

  Returns:
    A sqlite3 connection with foreign key enforcement enabled (it's a
    per-connection setting, not stored in the database file).
  """
  conn = sqlite3.connect(DB_PATH)
  conn.execute("PRAGMA foreign_keys = ON")
  conn.row_factory = sqlite3.Row
  return conn

# =========================== - ===========================

def _to_local(visit_datetime_utc: str) -> str:
  """Converts a stored UTC visit timestamp to the agency's local time.

  Args:
    visit_datetime_utc: UTC timestamp, "YYYY-MM-DDTHH:MM:SSZ".

  Returns:
    Local time as "YYYY-MM-DD HH:MM".
  """
  parsed = datetime.strptime(visit_datetime_utc, UTC_FORMAT).replace(tzinfo=timezone.utc)
  return parsed.astimezone(AGENCY_TIMEZONE).strftime("%Y-%m-%d %H:%M")

# =========================== - ===========================

def _validate_visit_datetime(visit_datetime: str) -> str | None:
  """Checks a visit timestamp against the format, the future rule and business hours.

  Args:
    visit_datetime: Requested visit slot in UTC, "YYYY-MM-DDTHH:MM:SSZ".

  Returns:
    An error message if the slot is invalid, or None if it's valid.
  """
  try:
    parsed = datetime.strptime(visit_datetime, UTC_FORMAT).replace(tzinfo=timezone.utc)
  except ValueError:
    return f"Invalid visit_datetime '{visit_datetime}'; expected UTC format 'YYYY-MM-DDTHH:MM:SSZ'."

  if parsed <= datetime.now(timezone.utc):
    return "The visit datetime must be in the future."

  # Business hours are defined in the agency's local time, not in UTC.
  local = parsed.astimezone(AGENCY_TIMEZONE)
  hours = VISIT_HOURS.get(local.weekday())
  if hours is None or local.minute != 0 or local.second != 0 or local.hour not in hours:
    return "The agency doesn't offer visits at that day or time."

  return None

# =========================== - ===========================

def _properties_only_authorizer(
    action: int, arg1: str | None, arg2: str | None, db_name: str | None, source: str | None
) -> int:
  """Lets SQLite run only SELECTs that read the properties table.

  SQLite calls this for every operation while it compiles a statement, so
  a query that touches anything else (bookings hold visitors' personal
  data), or tries PRAGMA, ATTACH or any write, is refused by SQLite itself.

  Args:
    action: SQLite action code (SQLITE_SELECT, SQLITE_READ, ...).
    arg1: For SQLITE_READ, the table being read.
    arg2: For SQLITE_READ, the column being read.
    db_name: Name of the database ("main").
    source: Innermost trigger or view responsible for the access, if any.

  Returns:
    sqlite3.SQLITE_OK to allow the operation, sqlite3.SQLITE_DENY otherwise.
  """
  if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION):
    return sqlite3.SQLITE_OK
  if action == sqlite3.SQLITE_READ and arg1 == "properties":
    return sqlite3.SQLITE_OK
  return sqlite3.SQLITE_DENY

# =========================== - ===========================

@mcp.tool()
def get_booking_details(email: str) -> dict:
  """Lists the visits booked with a given email.

  Use this when a visitor asks about their visits ("what are the details of
  my visit?"). Ask for their email first if you don't have it. It only
  returns bookings whose email matches exactly, so never reveal anything
  else if there's no match.

  Args:
    email: The email the visits were booked with.

  Returns:
    Dict with status "success" and a "bookings" list (each with
    visit_datetime in UTC, visit_datetime_local, status, first_name,
    last_name, phone and the property's type, location and price), or status "error" if no
    booking matches that email.
  """
  conn = _read_only_connection()
  try:
    rows = conn.execute(
        """
        SELECT b.visit_datetime, b.status, b.first_name, b.last_name,
               b.phone, p.type AS property_type,
               p.location AS property_location, p.price AS property_price
        FROM bookings b JOIN properties p ON p.id = b.property_id
        WHERE lower(b.email) = lower(?)
        ORDER BY b.visit_datetime
        """,
        (email,),
    ).fetchall()
  finally:
    conn.close()

  if not rows:
    return {"status": "error", "message": "No bookings found for that email."}
  bookings = [dict(row) | {"visit_datetime_local": _to_local(row["visit_datetime"])} for row in rows]
  return {"status": "success", "bookings": bookings}

# =========================== - ===========================

@mcp.tool()
def get_properties(sql: str) -> dict:
  """Lists properties by running a read-only SELECT that you write.

  Use this whenever a visitor asks for properties, with any combination of
  filters (area, type, price, size, rooms, garage, status). Write ONE
  SELECT on the table below; nothing else is allowed (other tables,
  PRAGMA and any write are refused). At most 10 rows are returned, so add
  ORDER BY and filters that fit the request. If the result is "error",
  read the message, fix the SQL and try again.

  Table properties:
    id TEXT, type TEXT ('house','building','ph','land'), price REAL,
    currency TEXT (always 'USD'), area_m2 REAL, has_garage INTEGER (1 or 0),
    rooms INTEGER, location TEXT (one of 'Palermo','Belgrano','Núñez',
    'Colegiales','Recoleta','Caballito','Villa Urquiza'),
    status TEXT ('available','reserved','sold'), description TEXT.

  Rules:
    - Always select id (it is needed later to book a visit) and the columns
      you'll show.
    - Unless the visitor asks for another status, add status = 'available'.
    - Use the exact location names above.

  Example:
    SELECT id, type, location, price, area_m2, rooms, has_garage
    FROM properties
    WHERE location = 'Palermo' AND has_garage = 1 AND price <= 300000
      AND status = 'available'
    ORDER BY price

  Args:
    sql: A single SELECT statement on the properties table.

  Returns:
    Dict with status "success" and a "properties" list (one dict per row,
    with has_garage as a boolean when selected), or status "error" and a
    message if the SQL was refused or invalid.
  """
  # Wrap in a subquery to force the row cap; the newlines keep a trailing
  # "-- comment" in the LLM's SQL from swallowing the closing parenthesis.
  query = f"SELECT * FROM (\n{sql.strip().rstrip(';')}\n) LIMIT ?"

  conn = _read_only_connection()
  conn.set_authorizer(_properties_only_authorizer)
  try:
    rows = conn.execute(query, (SEARCH_RESULTS_LIMIT,)).fetchall()
  except sqlite3.Error as error:
    return {"status": "error", "message": f"The SQL was refused or invalid: {error}"}
  finally:
    conn.close()

  properties = []
  for row in rows:
    property_data = dict(row)
    if "has_garage" in property_data:
      property_data["has_garage"] = bool(property_data["has_garage"])
    properties.append(property_data)
  return {"status": "success", "properties": properties}

# =========================== - ===========================

@mcp.tool()
def book_visit(
    property_id: str,
    visit_datetime: str,
    first_name: str,
    last_name: str,
    email: str,
    phone: str,
) -> dict:
  """Books a visit to a property for a visitor identified by their email.

  Use this once the visitor has picked a property and given their name,
  email and phone. Fails if the property isn't available, the slot is
  outside business hours or in the past, or another visit already uses
  that exact property and time.

  Args:
    property_id: The property's UUID, as returned by get_properties.
    visit_datetime: Requested visit slot in UTC, "YYYY-MM-DDTHH:MM:SSZ".
      Visitors speak Buenos Aires time (UTC-3), so add 3 hours: a visit at
      15:00 local is "T18:00:00Z".
    first_name: Visitor's first name.
    last_name: Visitor's last name.
    email: Visitor's email, used later to look up the booking.
    phone: Visitor's phone number.

  Returns:
    Dict with status "success", the created booking and "email_sent" (True
    if a confirmation email with the date and time went to the visitor), or
    status "error" and a message explaining why it was rejected.
  """
  datetime_error = _validate_visit_datetime(visit_datetime)
  if datetime_error is not None:
    return {"status": "error", "message": datetime_error}

  conn = _read_write_connection()
  try:
    property_row = conn.execute(
        "SELECT status, type, location FROM properties WHERE id = ?", (property_id,)
    ).fetchone()
    if property_row is None:
      return {"status": "error", "message": f"No property found with id {property_id}."}
    if property_row["status"] != "available":
      return {"status": "error", "message": "This property isn't available for visits."}

    booking_id = str(uuid.uuid4())
    try:
      conn.execute(
          """
          INSERT INTO bookings (id, property_id, first_name, last_name,
                                 email, phone, visit_datetime)
          VALUES (?, ?, ?, ?, ?, ?, ?)
          """,
          (booking_id, property_id, first_name, last_name, email, phone, visit_datetime),
      )
    except sqlite3.IntegrityError:
      return {"status": "error", "message": "That property already has a visit booked at that time."}
    conn.commit()
  finally:
    conn.close()

  # Only reached when the booking is saved. A mail failure never undoes it.
  visit_datetime_local = _to_local(visit_datetime)
  email_sent = send_visit_email(
      email, first_name, property_row["type"], property_row["location"], visit_datetime_local
  )

  return {
      "status": "success",
      "email_sent": email_sent,
      "booking": {
          "id": booking_id,
          "property_id": property_id,
          "first_name": first_name,
          "last_name": last_name,
          "email": email,
          "phone": phone,
          "visit_datetime": visit_datetime,
          "visit_datetime_local": visit_datetime_local,
      },
  }

# =========================== - ===========================

@mcp.tool()
def handoff_to_human(email: str, question: str, summary: str) -> dict:
  """Passes a visitor's question to a human advisor of the agency.

  Use this only after you offered a human advisor and the visitor said yes.
  It is for questions about the agency, its properties or visits that
  get_agency_info and get_properties couldn't answer. Never use it for
  off-topic questions (weather, jokes, general knowledge).

  Args:
    email: The visitor's email, where the advisor will contact them.
    question: The visitor's question, in their own words.
    summary: A very short summary of the whole conversation so far (what the
      visitor wanted, what you answered, why you couldn't help), written
      for the advisor who will read it without seeing the chat.

  Returns:
    Dict with status "success", the "handoff" (id, email, question, summary,
    status) and a "message" to relay to the visitor, or status "error" and a
    message if the question or the summary is empty or too long.
  """
  question = question.strip()

  # Reject empty user's question
  if not question:
    return {"status": "error", "message": "The question is empty; ask the visitor what they need."}
  # Reject long user's question
  if len(question) > MAX_QUESTION_LENGTH:
    return {"status": "error", "message": f"The question is too long (max {MAX_QUESTION_LENGTH} characters); summarize it."}

  summary = summary.strip()
  # Reject empty summaries
  if not summary:
    return {"status": "error", "message": "The summary is empty; write a short summary of the conversation."}
  # Reject long summaries
  if len(summary) > MAX_SUMMARY_LENGTH:
    return {"status": "error", "message": f"The summary is too long (max {MAX_SUMMARY_LENGTH} characters); shorten it."}

  email = email.strip()
  conn = _read_write_connection()

  try:
    # The model sometimes repeats an identical call; reuse the open handoff
    # instead of logging the same question twice.
    row = conn.execute(
        """
        SELECT id FROM handoffs
        WHERE lower(email) = lower(?) AND question = ? AND status = 'open'
        """,
        (email, question),
    ).fetchone()

    if row is None:
      handoff_id = str(uuid.uuid4())
      conn.execute(
          "INSERT INTO handoffs (id, email, question, summary) VALUES (?, ?, ?, ?)",
          (handoff_id, email, question, summary),
      )
      conn.commit()
    else:
      handoff_id = row["id"]

  finally:
    conn.close()

  return {
      "status": "success",
      "handoff": {"id": handoff_id, "email": email, "question": question, "summary": summary, "status": "open"},
      "message": f"An advisor will contact the visitor at {email}.",
  }

# =========================== - ===========================

if __name__ == "__main__":
  mcp.run(transport="stdio")