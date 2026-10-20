"""Turns the stored judge results into the numbers the dashboard shows (Phase 13).

No LLM calls here, only arithmetic over what evals.db already has, so it is
cheap enough to recompute every few seconds.
"""

import sqlite3

from streamlit_dashboard.storage.store import latest_session_results, latest_turn_results

JUDGE_FAILED_PREFIX = "Judge failed"
RESOLUTIONS = ("resolved", "handed_off", "unresolved")


def _percentile(sorted_values: list[float], percent: float) -> float | None:
  """Computes a percentile by linear interpolation between neighbours.

  Args:
    sorted_values: The values, smallest first.
    percent: 0 to 100.

  Returns:
    The percentile, or None if there are no values.
  """
  if not sorted_values:
    return None
  position = (len(sorted_values) - 1) * percent / 100
  lower = int(position)
  upper = min(lower + 1, len(sorted_values) - 1)
  return sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * (position - lower)

# =========================== - ===========================

def _summarize_rows(turn_rows: list[sqlite3.Row], session_rows: list[sqlite3.Row]) -> dict:
  """Computes every indicator for one set of turns and sessions.

  Args:
    turn_rows: Newest result of each turn in the set.
    session_rows: Newest result of each session in the set.

  Returns:
    Dict with the counts and the four indicators. A mean or a rate is None
    when there is nothing to average, never 0, so "no data" isn't read as "perfect".
  """
  action_rows = [row for row in turn_rows if row["action_correct"] is not None]
  hallucination_values = [row["hallucination"] for row in turn_rows if row["hallucination"] is not None]
  latencies = sorted(row["latency_s"] for row in turn_rows if row["latency_s"] is not None)
  resolutions = {name: sum(1 for row in session_rows if row["resolution"] == name) for name in RESOLUTIONS}
  resolved_total = sum(resolutions.values())

  return {
      "turns": len(turn_rows),
      "turns_failed": sum(1 for row in turn_rows if row["action_correct"] is None),
      "sessions": len(session_rows),
      "sessions_without_request": sum(
          1 for row in session_rows if row["resolution"] is None and not (row["resolution_reason"] or "").startswith(JUDGE_FAILED_PREFIX)
      ),
      "sessions_failed": sum(1 for row in session_rows if (row["resolution_reason"] or "").startswith(JUDGE_FAILED_PREFIX)),
      "hallucination_mean": sum(hallucination_values) / len(hallucination_values) if hallucination_values else None,
      "hallucination_turns": len(hallucination_values),
      "turns_with_unsupported": sum(1 for value in hallucination_values if value > 0),
      "action_correct_rate": sum(row["action_correct"] for row in action_rows) / len(action_rows) if action_rows else None,
      "action_turns": len(action_rows),
      "resolutions": resolutions,
      "resolved_rate": resolutions["resolved"] / resolved_total if resolved_total else None,
      "latency": {
          "p50": _percentile(latencies, 50),
          "p95": _percentile(latencies, 95),
          "p99": _percentile(latencies, 99),
          "n": len(latencies),
          "n_without_exact": sum(1 for row in turn_rows if row["latency_s"] is None),
      },
  }

# =========================== - ===========================

def summarize(conn: sqlite3.Connection, session_ids: set[str], labels: dict[str, str] | None = None) -> dict:
  """Summarizes the stored results of some sessions, overall and by group.

  Args:
    conn: Open connection from store.connect().
    session_ids: The sessions to include (evals.db can hold several sources).
    labels: Session id to "group/label", from sources.load_session_labels.

  Returns:
    The indicators for all of them under "overall", and the same indicators
    per scenario group under "by_group" (sessions without a label go to "(no label)").
  """
  labels = labels or {}
  turn_rows = [row for (session_id, _), row in latest_turn_results(conn).items() if session_id in session_ids]
  session_rows = [row for session_id, row in latest_session_results(conn).items() if session_id in session_ids]

  groups = sorted({labels.get(session_id, "(no label)").split("/")[0] for session_id in session_ids})
  by_group = {}
  for group in groups:
    members = {session_id for session_id in session_ids if labels.get(session_id, "(no label)").split("/")[0] == group}
    by_group[group] = _summarize_rows(
        [row for row in turn_rows if row["session_id"] in members],
        [row for row in session_rows if row["session_id"] in members],
    )
  return {"overall": _summarize_rows(turn_rows, session_rows), "by_group": by_group}
