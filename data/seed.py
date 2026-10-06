"""Creates data/realty.db from schema.sql and fills it with sample data.

Safe to re-run: it deletes any existing realty.db first, so you always get
a clean, predictable dataset.

Usage: python data/seed.py
"""

import random
import sqlite3
import uuid
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent
SCHEMA_PATH = DATA_DIR / "schema.sql"
DB_PATH = DATA_DIR / "realty.db"

PROPERTY_TYPES = ["house", "building", "ph", "land"]
LOCATIONS = [
    "Palermo",
    "Belgrano",
    "Núñez",
    "Colegiales",
    "Recoleta",
    "Caballito",
    "Villa Urquiza",
]
STATUS_WEIGHTS = [("available", 8), ("reserved", 1), ("sold", 1)]

FIRST_NAMES = ["Ana", "Diego", "Laura", "Martin", "Sofia", "Lucas", "Valentina"]
LAST_NAMES = ["Garcia", "Diaz", "Fernandez", "Lopez", "Rodriguez", "Perez"]


def new_id() -> str:
  """Generates a new random id.

  Returns:
    A UUID4 string, used as primary key so ids can't be guessed.
  """
  return str(uuid.uuid4())

# =========================== - ===========================

def create_schema(conn: sqlite3.Connection) -> None:
  """Runs schema.sql against a fresh connection.

  Args:
    conn: Open sqlite3 connection to the target (empty) database.
  """
  conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))

# =========================== - ===========================

def seed_properties(conn: sqlite3.Connection, count: int = 25) -> list[str]:
  """Inserts random properties and returns their ids.

  Args:
    conn: Open sqlite3 connection with foreign_keys enabled.
    count: How many properties to create.

  Returns:
    List of the inserted property ids, in insertion order.
  """
  statuses = [status for status, weight in STATUS_WEIGHTS for _ in range(weight)]
  ids = []
  for _ in range(count):
    property_id = new_id()
    property_type = random.choice(PROPERTY_TYPES)
    area_m2 = round(random.uniform(30, 400), 1)
    conn.execute(
        """
        INSERT INTO properties (id, type, price, area_m2, has_garage, rooms,
                                 location, status, description)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            property_id,
            property_type,
            round(area_m2 * random.uniform(1500, 3000), 2),
            area_m2,
            random.choice([0, 1]),
            random.randint(1, 5),
            random.choice(LOCATIONS),
            random.choice(statuses),
            f"A nice {property_type} with {area_m2} m2.",
        ),
    )
    ids.append(property_id)
  return ids

# =========================== - ===========================

def seed_bookings(conn: sqlite3.Connection, property_ids: list[str]) -> None:
  """Inserts a fixed demo booking plus a handful of random ones.

  Args:
    conn: Open sqlite3 connection with foreign_keys enabled.
    property_ids: Ids returned by seed_properties.
  """
  conn.execute(
      """
      INSERT INTO bookings (id, property_id, first_name, last_name, email,
                             phone, visit_datetime)
      VALUES (?, ?, ?, ?, ?, ?, ?)
      """,
      (
          new_id(),
          property_ids[0],
          "Ana",
          "Garcia",
          # Fixed demo booking so target query 4 ("what are the details of
          # my visit?") always has a match to find.
          "ana.garcia@example.com",
          "+54 9 11 5555-0000",
          "2026-10-05T13:00:00Z",  # 10:00 Buenos Aires
      ),
  )

  bookings_to_create = min(5, len(property_ids) - 1)
  for day in range(bookings_to_create):
    first_name = random.choice(FIRST_NAMES)
    last_name = random.choice(LAST_NAMES)
    # One visit per day at 11:00 local (14:00 UTC), so (property, datetime) pairs never repeat.
    visit_datetime = f"2026-10-{6 + day:02d}T14:00:00Z"
    conn.execute(
        """
        INSERT INTO bookings (id, property_id, first_name, last_name, email,
                               phone, visit_datetime)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            new_id(),
            property_ids[day + 1],
            first_name,
            last_name,
            f"{first_name.lower()}.{last_name.lower()}{day}@example.com",
            f"+54 9 11 5555-{1000 + day}",
            visit_datetime,
        ),
    )

# =========================== - ===========================

def seed_handoffs(conn: sqlite3.Connection) -> None:
  """Inserts three closed demo handoffs, as an advisor's already-answered queue.

  Args:
    conn: Open sqlite3 connection with foreign_keys enabled.
  """
  # Fixed rows (no random calls), so they don't change the properties generated above.
  handoffs = [
      (
          "diego.lopez@example.com",
          "Can I pay with crypto?",
          "Visitor asked about paying with cryptocurrency, which is not in the knowledge base. "
          "He accepted a human advisor.",
          "2026-10-01T15:00:00Z",
          "2026-10-01T18:30:00Z",
      ),
      (
          "laura.fernandez@example.com",
          "Do you offer mortgage advice?",
          "Visitor was looking at properties in Palermo and asked about mortgage advice. "
          "The agency info does not cover it; she accepted an advisor.",
          "2026-10-02T13:20:00Z",
          "2026-10-02T14:05:00Z",
      ),
      (
          "sofia.perez@example.com",
          "I want to file a complaint about a previous visit.",
          "Visitor complained about how a previous visit was handled. "
          "The agent offered an advisor and she accepted.",
          "2026-10-03T16:45:00Z",
          "2026-10-04T12:10:00Z",
      ),
  ]
  for email, question, summary, created_at, last_updated_at in handoffs:
    conn.execute(
        """
        INSERT INTO handoffs (id, email, question, summary, status,
                              created_at, last_updated_at)
        VALUES (?, ?, ?, ?, 'closed', ?, ?)
        """,
        (new_id(), email, question, summary, created_at, last_updated_at),
    )

# =========================== - ===========================

def main() -> None:
  """Rebuilds realty.db from scratch with sample data."""
  # Fixed seed: same properties on every run, so eval references stay valid
  # (UUIDs still differ, since uuid4 doesn't use this generator).
  random.seed(42)
  DB_PATH.unlink(missing_ok=True)
  conn = sqlite3.connect(DB_PATH)
  try:
    # sqlite3 doesn't enforce foreign keys unless you ask for it on every
    # connection; it's not a setting saved in the database file itself.
    conn.execute("PRAGMA foreign_keys = ON")
    create_schema(conn)
    property_ids = seed_properties(conn)
    seed_bookings(conn, property_ids)
    seed_handoffs(conn)
    conn.commit()
  finally:
    conn.close()
  print(f"Created {DB_PATH} with {len(property_ids)} properties.")

# =========================== - ===========================

if __name__ == "__main__":
  main()
