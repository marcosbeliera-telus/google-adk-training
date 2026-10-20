-- Data model for the Realty Agent. See the ER diagram in docs/ARCHITECTURE.md (section 5).
-- SQLite has no native ENUM/BOOLEAN types, so those are simulated with
-- CHECK constraints and INTEGER 0/1 respectively.
-- IDs are UUIDs stored as TEXT (generated in Python with uuid.uuid4()),
-- not auto-increment integers, so property/booking ids can't be guessed.

PRAGMA foreign_keys = ON;

CREATE TABLE properties (
  id          TEXT PRIMARY KEY,
  type        TEXT NOT NULL CHECK (type IN ('house', 'building', 'ph', 'land')),
  price       REAL NOT NULL CHECK (price > 0),
  currency    TEXT NOT NULL DEFAULT 'USD',
  area_m2     REAL NOT NULL CHECK (area_m2 > 0),
  has_garage  INTEGER NOT NULL DEFAULT 0 CHECK (has_garage IN (0, 1)),
  rooms       INTEGER NOT NULL CHECK (rooms >= 0),
  location    TEXT NOT NULL,
  status      TEXT NOT NULL DEFAULT 'available'
              CHECK (status IN ('available', 'reserved', 'sold')),
  description TEXT,
  -- UTC, ISO 8601: "YYYY-MM-DDTHH:MM:SSZ" (plain CURRENT_TIMESTAMP has no T or Z).
  created_at  TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE bookings (
  id             TEXT PRIMARY KEY,
  property_id    TEXT NOT NULL REFERENCES properties(id),
  first_name     TEXT NOT NULL,
  last_name      TEXT NOT NULL,
  email          TEXT NOT NULL,
  phone          TEXT NOT NULL,
  visit_datetime TIMESTAMP NOT NULL,   -- UTC, ISO 8601: "YYYY-MM-DDTHH:MM:SSZ". Business hours are checked in local time by the server.
  status         TEXT NOT NULL DEFAULT 'scheduled'
                 CHECK (status IN ('scheduled', 'cancelled', 'done')),
  -- UTC, ISO 8601, same format as visit_datetime.
  created_at     TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
  UNIQUE (property_id, visit_datetime)
);

CREATE TABLE handoffs (
  id         TEXT PRIMARY KEY,
  email      TEXT NOT NULL,
  question   TEXT NOT NULL,
  summary    TEXT, -- Summary of the conversation
  status     TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
  created_at TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),   -- UTC, ISO 8601: "YYYY-MM-DDTHH:MM:SSZ".
  last_updated_at TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- Anonymous end-of-conversation feedback. A NULL rating means the visitor
-- chose not to rate, so the response rate can be measured.
CREATE TABLE feedback (
  id         TEXT PRIMARY KEY,
  rating     INTEGER CHECK (rating BETWEEN 1 AND 5),
  comment    TEXT,
  created_at TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))   -- UTC, ISO 8601: "YYYY-MM-DDTHH:MM:SSZ".
);

CREATE INDEX idx_bookings_email ON bookings(email);
CREATE INDEX idx_properties_location ON properties(location);
