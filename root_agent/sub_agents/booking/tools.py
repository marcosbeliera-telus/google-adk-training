"""Tools of the booking agent: search properties, book a visit, look up visits."""

import sqlite3  # database errors and the authorizer constants
import uuid  # ids of new bookings
from datetime import datetime, timezone  # checks the visit slot against the present and business hours

from ...shared.db import AGENCY_TIMEZONE, UTC_FORMAT, read_only_connection, read_write_connection, to_local  # database access and time helpers

SEARCH_RESULTS_LIMIT = 10

# Visit hours (agency local time) from knowledge_base/agency_info.txt: Mon-Fri
# 9-18 (last slot 17:00), Sat 10-13 (last slot 12:00), closed Sundays.
# weekday(): 0=Monday.
VISIT_HOURS = {
    **{day: range(9, 18) for day in range(0, 5)},
    5: range(10, 13),
}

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
  conn = read_only_connection()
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
  bookings = [dict(row) | {"visit_datetime_local": to_local(row["visit_datetime"])} for row in rows]
  return {"status": "success", "bookings": bookings}

# =========================== - ===========================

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

  conn = read_only_connection()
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
  that exact property and time. It does not send any email.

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
    Dict with status "success" and the created booking (with the property's
    type, location, price, area, rooms, garage and description), or status "error" and a message explaining why it
    was rejected.
  """
  datetime_error = _validate_visit_datetime(visit_datetime)
  if datetime_error is not None:
    return {"status": "error", "message": datetime_error}

  conn = read_write_connection()
  try:
    property_row = conn.execute(
        "SELECT status, type, location, price, currency, area_m2, rooms, has_garage, description "
        "FROM properties WHERE id = ?", (property_id,)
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

  return {
      "status": "success",
      "booking": {
          "id": booking_id,
          "property_id": property_id,
          "property_type": property_row["type"],
          "property_location": property_row["location"],
          "property_price": property_row["price"],
          "property_currency": property_row["currency"],
          "property_area_m2": property_row["area_m2"],
          "property_rooms": property_row["rooms"],
          "property_has_garage": bool(property_row["has_garage"]),
          "property_description": property_row["description"] or "",
          "first_name": first_name,
          "last_name": last_name,
          "email": email,
          "phone": phone,
          "visit_datetime": visit_datetime,
          "visit_datetime_local": to_local(visit_datetime),
      },
  }
