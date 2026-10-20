"""Judges the saved conversations and stores the results (Phase 13).

Usage:
  python -m streamlit_dashboard.evaluation.evaluate --source seeded            # the 50 seeded sessions
  python -m streamlit_dashboard.evaluation.evaluate --source sessions          # the ones made in adk web
  python -m streamlit_dashboard.evaluation.evaluate --source seeded --limit 3  # only the first 3 sessions

Incremental: a turn or session that already has a result is skipped, and one
whose judge failed (a 429 or a timeout from Fuel iX) is judged again. The
Streamlit app calls evaluate() too, so both share this logic.
"""

import argparse
import asyncio
import sqlite3
from typing import Callable

from streamlit_dashboard.evaluation import judges
from streamlit_dashboard.storage import sources, store
from streamlit_dashboard.evaluation.summary import JUDGE_FAILED_PREFIX, summarize

PAUSE_BETWEEN_TURNS_S = 0.5  # Fuel iX answers 429 when hit too hard, and we don't retry

# =========================== - ===========================

def _group_by_session(turns: list[sources.Turn]) -> dict[str, list[sources.Turn]]:
  """Groups turns by session, keeping their order.

  Args:
    turns: Turns oldest first, as sources.load_turns returns them.

  Returns:
    Session id to its turns, with the session that started first first.
  """
  grouped: dict[str, list[sources.Turn]] = {}
  for turn in turns:
    grouped.setdefault(turn.session_id, []).append(turn)
  return grouped

# =========================== - ===========================

async def evaluate(
    source: str,
    conn: sqlite3.Connection,
    limit_sessions: int | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict:
  """Judges what has no result yet, and stores it under a new run.

  Args:
    source: "sessions" (adk web) or "seeded" (seed_sessions.py).
    conn: Open connection from store.connect().
    limit_sessions: Only look at this many sessions, the oldest ones; None means all.
    progress: Called after each item with (done, total, description).

  Returns:
    Dict with run_id (None if there was nothing to judge) and the counts of
    judged_turns, judged_sessions and failed judgments.
  """
  by_session = _group_by_session(sources.load_turns(db_path=sources.SOURCE_DB_PATHS[source]))
  selected = dict(list(by_session.items())[:limit_sessions])
  done_turns = store.latest_turn_results(conn)
  done_sessions = store.latest_session_results(conn)

  # A failed judgment has no verdict, so it is retried; a "no request" session is final.
  def turn_pending(turn: sources.Turn) -> bool:
    row = done_turns.get((turn.session_id, turn.invocation_id))
    return row is None or row["action_correct"] is None

  def session_pending(session_id: str) -> bool:
    row = done_sessions.get(session_id)
    return row is None or (row["resolution"] is None and (row["resolution_reason"] or "").startswith(JUDGE_FAILED_PREFIX))

  total = sum(turn_pending(turn) for turns in selected.values() for turn in turns) + sum(session_pending(sid) for sid in selected)
  report = {"run_id": None, "judged_turns": 0, "judged_sessions": 0, "failed": 0}
  if total == 0:
    return report

  run_id = report["run_id"] = store.create_run(conn, source, judges.JUDGE_MODEL)
  done = 0
  for session_id, turns in selected.items():
    for index, turn in enumerate(turns):
      if not turn_pending(turn):
        continue
      verdict = await judges.judge_turn(turn, turns[:index])
      store.save_turn_result(
          conn, run_id, session_id, turn.invocation_id, turn.user_message, turn.final_response, turn.tool_calls,
          turn.latency_s if turn.latency_exact else None,
          verdict.hallucination, verdict.hallucination_reason, verdict.action_correct, verdict.action_reason,
      )
      report["judged_turns"] += 1
      report["failed"] += verdict.action_correct is None or verdict.hallucination_reason.startswith(JUDGE_FAILED_PREFIX)
      done += 1
      if progress:
        progress(done, total, f"{session_id}: {turn.user_message[:40]}")
      await asyncio.sleep(PAUSE_BETWEEN_TURNS_S)

    if session_pending(session_id):
      try:
        resolution, reason = await judges.judge_session(turns)
      except Exception as error:
        resolution, reason = None, f"{JUDGE_FAILED_PREFIX}: {error!r}"
        report["failed"] += 1
      store.save_session_result(conn, run_id, session_id, resolution, reason)
      report["judged_sessions"] += 1
      done += 1
      if progress:
        progress(done, total, f"{session_id}: session -> {resolution}")
      await asyncio.sleep(PAUSE_BETWEEN_TURNS_S)
  return report

# =========================== - ===========================

def _format(value: float | None, scale: float = 1.0, suffix: str = "") -> str:
  """Formats a number for the terminal, showing "n/a" when there is none.

  Args:
    value: The number, or None.
    scale: Multiplier, 100 to show a rate as a percentage.
    suffix: Text after the number.

  Returns:
    For example "87.5%".
  """
  return "n/a" if value is None else f"{value * scale:.1f}{suffix}"

# =========================== - ===========================

def print_summary(summary: dict) -> None:
  """Prints the indicators and a table by scenario group.

  Args:
    summary: What summary.summarize returned.
  """
  overall = summary["overall"]
  latency = overall["latency"]
  print("\n=== OVERALL ===")
  print(f"turns judged: {overall['turns'] - overall['turns_failed']}/{overall['turns']}  |  sessions judged: {overall['sessions'] - overall['sessions_failed']}/{overall['sessions']}")
  print(f"hallucination (0 is best): mean {_format(overall['hallucination_mean'])}  |  {overall['turns_with_unsupported']} of {overall['hallucination_turns']} turns with claims have an unsupported statement")
  print(f"action correctness: {_format(overall['action_correct_rate'], 100, '%')} of {overall['action_turns']} turns")
  print(f"resolution: {overall['resolutions']}  |  resolved rate {_format(overall['resolved_rate'], 100, '%')}  |  no request: {overall['sessions_without_request']}")
  print(f"latency (s): P50 {_format(latency['p50'])}  P95 {_format(latency['p95'])}  P99 {_format(latency['p99'])}  (n={latency['n']}, {latency['n_without_exact']} without exact time)")

  print("\n=== BY GROUP ===")
  print(f"{'group':16} {'sessions':>8} {'turns':>6} {'halluc':>7} {'action':>7} {'resolved':>9} {'handed':>7} {'unres':>6}")
  for group, row in summary["by_group"].items():
    resolutions = row["resolutions"]
    print(
        f"{group:16} {row['sessions']:>8} {row['turns']:>6} {_format(row['hallucination_mean']):>7} "
        f"{_format(row['action_correct_rate'], 100, '%'):>7} {resolutions['resolved']:>9} {resolutions['handed_off']:>7} {resolutions['unresolved']:>6}"
    )

# =========================== - ===========================

def print_findings(conn: sqlite3.Connection, session_ids: set[str], labels: dict[str, str]) -> None:
  """Prints the turns and sessions that scored badly, with the judge's reason.

  Args:
    conn: Open connection from store.connect().
    session_ids: The sessions being reported.
    labels: Session id to "group/label".
  """
  print("\n=== TURNS WITH A WRONG ACTION, OR UNSUPPORTED STATEMENTS ===")
  for (session_id, _), row in store.latest_turn_results(conn).items():
    if session_id not in session_ids:
      continue
    if row["action_correct"] == 0:
      print(f"- {session_id} [{labels.get(session_id, '')}] ACTION: {row['user_message'][:50]!r}\n    {row['action_reason']}")
    if row["hallucination"]:
      print(f"- {session_id} [{labels.get(session_id, '')}] HALLUCINATION {row['hallucination']:.2f}: {row['user_message'][:50]!r}\n    {row['hallucination_reason'][:300]}")

  print("\n=== UNRESOLVED SESSIONS ===")
  for session_id, row in store.latest_session_results(conn).items():
    if session_id in session_ids and row["resolution"] == "unresolved":
      print(f"- {session_id} [{labels.get(session_id, '')}]: {row['resolution_reason']}")

# =========================== - ===========================

async def main(source: str, limit: int | None) -> None:
  """Evaluates a source from the terminal and prints the results.

  Args:
    source: "sessions" or "seeded".
    limit: Only judge this many sessions; None means all.
  """
  conn = store.connect()
  try:
    report = await evaluate(source, conn, limit, progress=lambda done, total, text: print(f"[{done}/{total}] {text}"))
    print(f"\nJudged {report['judged_turns']} turns and {report['judged_sessions']} sessions, {report['failed']} judgments failed.")
    if report["failed"]:
      print("Run the same command again to judge the failed ones.")

    db_path = sources.SOURCE_DB_PATHS[source]
    labels = sources.load_session_labels(db_path)
    session_ids = {turn.session_id for turn in sources.load_turns(db_path=db_path)}
    print_summary(summarize(conn, session_ids, labels))
    print_findings(conn, session_ids, labels)
  finally:
    conn.close()


if __name__ == "__main__":
  parser = argparse.ArgumentParser(description="Judge the saved conversations and show the metrics.")
  parser.add_argument("--source", choices=sorted(sources.SOURCE_DB_PATHS), default="seeded")
  parser.add_argument("--limit", type=int, help="only judge the first N sessions")
  arguments = parser.parse_args()
  asyncio.run(main(arguments.source, arguments.limit))
