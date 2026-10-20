-- Data model of data/evals.db, the evaluation dashboard's own database (Phase 13).
-- Separate from realty.db because seed.py deletes realty.db every time it runs.
-- store.py runs this file each time it opens the database, so every statement
-- is IF NOT EXISTS.

CREATE TABLE IF NOT EXISTS eval_runs (
  id          TEXT PRIMARY KEY,
  -- sessions: saved by adk web. seeded: made by seed_sessions.py. evalset: the evalset cases.
  source      TEXT NOT NULL CHECK (source IN ('sessions', 'seeded', 'evalset')),
  judge_model TEXT NOT NULL,
  -- UTC, ISO 8601: "YYYY-MM-DDTHH:MM:SSZ".
  created_at  TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS turn_results (
  id              TEXT PRIMARY KEY,
  run_id          TEXT NOT NULL REFERENCES eval_runs(id),
  session_id      TEXT NOT NULL,
  invocation_id   TEXT NOT NULL,
  user_message    TEXT NOT NULL,
  final_response  TEXT,
  -- JSON list of {name, args, response} for every tool the agent called in the turn.
  tool_calls      TEXT NOT NULL DEFAULT '[]',
  latency_s       REAL,
  -- Share of the reply not supported by the tool outputs: 0 is best, 1 is worst.
  hallucination   REAL CHECK (hallucination BETWEEN 0 AND 1),
  -- The judge's reasons, kept next to each score so every result can be audited.
  hallucination_reason TEXT,
  action_correct  INTEGER CHECK (action_correct IN (0, 1)),
  action_reason   TEXT,
  created_at      TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS session_results (
  id                TEXT PRIMARY KEY,
  run_id            TEXT NOT NULL REFERENCES eval_runs(id),
  session_id        TEXT NOT NULL,
  resolution        TEXT CHECK (resolution IN ('resolved', 'handed_off', 'unresolved')),
  resolution_reason TEXT,
  created_at        TIMESTAMP NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_turn_results_run ON turn_results(run_id);
CREATE INDEX IF NOT EXISTS idx_session_results_run ON session_results(run_id);
