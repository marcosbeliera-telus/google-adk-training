"""Streamlit dashboard of the agent's evaluation (Phase 13).

Run from the project root:
  streamlit run dashboard/app.py

It only reads what the pipeline already produced: the conversations
(storage/sources.py) and the judge results in data/evals.db. The Evaluate
button runs the same incremental evaluate() as the terminal command, so it
only judges what has no result yet.
"""

import asyncio
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

# "streamlit run dashboard/app.py" puts dashboard/ on the path, not the project root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dashboard.evaluation.evaluate import evaluate  # noqa: E402
from dashboard.evaluation.summary import _percentile, summarize  # noqa: E402  (one definition of "P95" for the whole project)
from dashboard.storage import sources, store  # noqa: E402

ACTION_LABELS = ["correct", "wrong", "judge failed"]  # the three verdicts the Turns table can show
RESOLUTION_LABELS = ["resolved", "handed_off", "unresolved", "no request / judge failed", "not judged yet"]  # what _resolution_label can return
REFRESH_SECONDS = 5  # how often the free metrics (no judge) update on their own


def _percent(value: float | None) -> str:
  """Formats a rate as a percentage, or "n/a" when there is no data.

  Args:
    value: A number between 0 and 1, or None.

  Returns:
    For example "87.5%".
  """
  return "n/a" if value is None else f"{value * 100:.1f}%"

# =========================== - ===========================

def _seconds(value: float | None) -> str:
  """Formats a duration in seconds, or "n/a" when there is no data.

  Args:
    value: Seconds, or None.

  Returns:
    For example "5.2 s".
  """
  return "n/a" if value is None else f"{value:.1f} s"

# =========================== - ===========================

def _load_source(source: str) -> tuple[list[sources.Turn], dict[str, str]]:
  """Reads the conversations of a source.

  Args:
    source: "sessions" (adk web) or "seeded" (seed_sessions.py).

  Returns:
    Every turn of the source, and the "group/label" of each session.
  """
  db_path = sources.SOURCE_DB_PATHS[source]
  if not db_path.exists():
    return [], {}
  return sources.load_turns(db_path=db_path), sources.load_session_labels(db_path)

# =========================== - ===========================

@st.fragment(run_every=REFRESH_SECONDS)
def show_live_metrics(source: str) -> None:
  """Shows the metrics that need no judge, refreshed every few seconds.

  Counters and latency come straight from the conversations, so they follow
  a chat in adk web without pressing anything.

  Args:
    source: "sessions" or "seeded".
  """
  turns, _ = _load_source(source)
  conn = store.connect()
  try:
    judged_turns = store.latest_turn_results(conn)
    judged_sessions = store.latest_session_results(conn)
  finally:
    conn.close()

  session_ids = {turn.session_id for turn in turns}
  pending_turns = sum(1 for turn in turns if judged_turns.get((turn.session_id, turn.invocation_id)) is None)
  pending_sessions = sum(1 for session_id in session_ids if session_id not in judged_sessions)
  latencies = sorted(turn.latency_s for turn in turns if turn.latency_exact and turn.latency_s is not None)

  columns = st.columns(5)
  columns[0].metric("Sessions", len(session_ids))
  columns[1].metric("Turns", len(turns))
  columns[2].metric("Waiting for the judge", pending_turns + pending_sessions, help="Turns and sessions with no result yet. Press Evaluate to judge them.")
  columns[3].metric("Latency P50 / P95", f"{_seconds(_percentile(latencies, 50))} / {_seconds(_percentile(latencies, 95))}")
  columns[4].metric("Latency P99", _seconds(_percentile(latencies, 99)), help=f"{len(latencies)} turns with an exact time.")

# =========================== - ===========================

def run_evaluation(source: str) -> None:
  """Judges what has no result yet, showing a progress bar.

  Args:
    source: "sessions" or "seeded".
  """
  bar = st.progress(0.0, text="Starting...")

  def show_progress(done: int, total: int, text: str) -> None:
    bar.progress(done / total, text=f"[{done}/{total}] {text}")

  conn = store.connect()
  try:
    report = asyncio.run(evaluate(source, conn, progress=show_progress))
  finally:
    conn.close()

  bar.empty()
  if report["run_id"] is None:
    st.info("Everything in this source is already judged.")
  elif report["failed"]:
    st.warning(f"Judged {report['judged_turns']} turns and {report['judged_sessions']} sessions, but {report['failed']} judgments failed (a timeout or a 429). Press Evaluate again to retry only those.")
  else:
    st.success(f"Judged {report['judged_turns']} turns and {report['judged_sessions']} sessions.")

# =========================== - ===========================

def show_indicators(overall: dict) -> None:
  """Shows the four headline indicators and how the sessions ended.

  Args:
    overall: The "overall" part of summarize().
  """
  columns = st.columns(3)
  hallucination = overall["hallucination_mean"]
  columns[0].metric(
      "Hallucination (lower is better)",
      "n/a" if hallucination is None else f"{hallucination:.3f}",
      help=f"{overall['turns_with_unsupported']} of {overall['hallucination_turns']} replies with claims have an unsupported statement.",
  )
  columns[1].metric("Action correctness", _percent(overall["action_correct_rate"]), help=f"Judged on {overall['action_turns']} turns.")
  resolutions = overall["resolutions"]
  columns[2].metric(
      "Resolution rate",
      _percent(overall["resolved_rate"]),
      help=f"resolved {resolutions['resolved']}, handed off {resolutions['handed_off']}, unresolved {resolutions['unresolved']}; {overall['sessions_without_request']} sessions made no request.",
  )

# =========================== - ===========================

def show_groups(by_group: dict) -> None:
  """Shows one row per scenario group.

  Args:
    by_group: The "by_group" part of summarize().
  """
  rows = [
      {
          "group": group,
          "sessions": data["sessions"],
          "turns": data["turns"],
          "hallucination": data["hallucination_mean"],
          "action correct": data["action_correct_rate"],
          "resolved": data["resolutions"]["resolved"],
          "handed off": data["resolutions"]["handed_off"],
          "unresolved": data["resolutions"]["unresolved"],
      }
      for group, data in by_group.items()
  ]
  st.dataframe(
      pd.DataFrame(rows),
      hide_index=True,
      width="stretch",
      column_config={
          "hallucination": st.column_config.NumberColumn(format="%.3f"),
          "action correct": st.column_config.NumberColumn(format="percent"),
      },
  )

# =========================== - ===========================

def show_turns(conn, session_ids: set[str], labels: dict[str, str], hallucination_range: tuple[float, float], actions: list[str]) -> None:
  """Shows one row per judged turn, with the judge's reasons.

  Args:
    conn: Open connection from store.connect().
    session_ids: The sessions to show.
    labels: Session id to "group/label".
    hallucination_range: Lowest and highest hallucination score to show.
    actions: Action verdicts to show, from ACTION_LABELS.
  """
  low, high = hallucination_range
  rows = []
  for (session_id, _), row in sorted(store.latest_turn_results(conn).items(), key=lambda item: item[1]["created_at"]):
    if session_id not in session_ids:
      continue
    action = {1: "correct", 0: "wrong"}.get(row["action_correct"], "judge failed")
    score = row["hallucination"]
    # A turn with no score has no claims; it only shows when nothing is being filtered out by score.
    in_range = (low <= score <= high) if score is not None else (low, high) == (0.0, 1.0)
    if action not in actions or not in_range:
      continue
    rows.append({
        "session": session_id,
        "scenario": labels.get(session_id, ""),
        "visitor": row["user_message"],
        "agent": row["final_response"],
        "hallucination": score,
        "hallucination reason": row["hallucination_reason"],
        "action": action,
        "action reason": row["action_reason"],
        "latency (s)": row["latency_s"],
    })
  st.caption(f"{len(rows)} turns match.")
  st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

# =========================== - ===========================

def show_sessions(conn, session_ids: set[str], labels: dict[str, str]) -> None:
  """Shows one row per judged session, with how it ended and why.

  Args:
    conn: Open connection from store.connect().
    session_ids: The sessions of the selected source.
    labels: Session id to "group/label".
  """
  rows = [
      {
          "session": session_id,
          "scenario": labels.get(session_id, ""),
          "resolution": _resolution_label(row),
          "reason": row["resolution_reason"],
      }
      for session_id, row in sorted(store.latest_session_results(conn).items())
      if session_id in session_ids
  ]
  # Fixed options: if they followed the rows, changing the group filter would reset this one.
  chosen = st.multiselect("Resolution", RESOLUTION_LABELS, default=RESOLUTION_LABELS)
  rows = [row for row in rows if row["resolution"] in chosen]
  st.caption(f"{len(rows)} sessions match.")
  st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

# =========================== - ===========================

def _resolution_label(row) -> str:
  """Names how a session ended, for the table and the filter.

  Args:
    row: The newest session result, or None if the session was never judged.

  Returns:
    "resolved", "handed_off", "unresolved", or a label for the sessions that
    have no verdict.
  """
  if row is None:
    return "not judged yet"
  return row["resolution"] or "no request / judge failed"

# =========================== - ===========================

def draw_filters(session_ids: set[str], labels: dict[str, str]) -> tuple[set[str], tuple[float, float], list[str]]:
  """Draws the three filters of the conversation tables.

  Args:
    session_ids: The sessions of the selected source.
    labels: Session id to "group/label".

  Returns:
    The sessions in the chosen groups (used by both tables), the chosen
    hallucination range and the chosen action verdicts (both used by the
    Turns table, because they are scored per turn).
  """
  groups = sorted({labels.get(session_id, "(no label)").split("/")[0] for session_id in session_ids})
  group_column, hallucination_column, action_column = st.columns(3)
  chosen_groups = group_column.multiselect("Scenario group", groups, default=groups)
  hallucination_range = hallucination_column.slider(
      "Hallucination",
      0.0,
      1.0,
      (0.0, 1.0),
      step=0.05,
      help="Turns table only. Replies with no factual claims have no score, so they show only while the full range 0.0 to 1.0 is selected.",
  )
  chosen_actions = action_column.multiselect("Action correct", ACTION_LABELS, default=ACTION_LABELS, help="Turns table only.")
  shown = {sid for sid in session_ids if labels.get(sid, "(no label)").split("/")[0] in chosen_groups}
  return shown, hallucination_range, chosen_actions

# =========================== - ===========================

def main() -> None:
  """Draws the page."""
  st.set_page_config(page_title="Realty Agent evaluation", layout="wide")
  st.title("Realty Agent: evaluation")

  source = st.sidebar.selectbox(
      "Conversations",
      sorted(sources.SOURCE_DB_PATHS),
      index=sorted(sources.SOURCE_DB_PATHS).index("seeded"),
      help="seeded: the sample conversations made by seed_sessions.py. sessions: the chats made in adk web.",
  )
  evaluate_clicked = st.sidebar.button("Evaluate", type="primary", help="Judges only what has no result yet.")
  st.sidebar.caption("The judge is the same model as the agent (gpt-4o-mini), so results carry some self-judging noise.")
  if source == "seeded":
    st.caption("These sessions are scripted scenarios played through the real agent: the metrics describe the agent on this mix of scenarios, not on real traffic.")

  show_live_metrics(source)

  if evaluate_clicked:
    run_evaluation(source)

  turns, labels = _load_source(source)
  session_ids = {turn.session_id for turn in turns}
  conn = store.connect()
  try:
    summary = summarize(conn, session_ids, labels)
    if summary["overall"]["turns"] == 0 and summary["overall"]["sessions"] == 0:
      st.info("Nothing judged yet for this source. Press Evaluate.")
      return
    show_indicators(summary["overall"])
    st.subheader("By scenario group")
    show_groups(summary["by_group"])
    st.subheader("Conversations")
    shown_ids, hallucination_range, actions = draw_filters(session_ids, labels)
    turns_tab, sessions_tab = st.tabs(["Turns", "Sessions"])
    with turns_tab:
      show_turns(conn, shown_ids, labels, hallucination_range, actions)
    with sessions_tab:
      show_sessions(conn, shown_ids, labels)
  finally:
    conn.close()


main()
