"""Streamlit dashboard of the agent's evaluation (Phase 13).

Run from the project root:
  streamlit run streamlit_dashboard/app.py

It only reads what the pipeline already produced: the conversations
(storage/sources.py) and the judge results in data/evals.db. The Evaluate
button runs the same incremental evaluate() as the terminal command, so it
only judges what has no result yet.
"""

import asyncio
import sys
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

# "streamlit run streamlit_dashboard/app.py" puts streamlit_dashboard/ on the path, not the project root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from streamlit_dashboard.evaluation.evaluate import evaluate  # noqa: E402
from streamlit_dashboard.evaluation.summary import RESOLUTIONS, _percentile, summarize  # noqa: E402  (one definition of "P95" for the whole project)
from streamlit_dashboard.storage import sources, store  # noqa: E402

ACTION_LABELS = ["correct", "wrong", "judge failed"]  # the three verdicts the Turns table can show
RESOLUTION_LABELS = ["resolved", "handed_off", "unresolved", "no request / judge failed", "not judged yet"]  # what _resolution_label can return
# Where "good" and "watch" start for each indicator; anything worse is "needs work". My choice, easy to change.
HALLUCINATION_LIMITS = (0.05, 0.15)  # lower is better
ACTION_LIMITS = (0.90, 0.75)  # higher is better
RESOLUTION_LIMITS = (0.70, 0.50)  # higher is better
RESOLUTION_COLORS = {"resolved": "#2DD4A0", "handed_off": "#8B7BFF", "unresolved": "#F4606C"}
PERCENTILE_COLORS = {"P50": "#2DD4A0", "P95": "#F5A524", "P99": "#F4606C"}
# (label, lowest score, highest score) of the hallucination buckets, in the order they are drawn.
HALLUCINATION_BUCKETS = [("0 (none)", 0.0, 0.0), ("up to 0.25", 0.0001, 0.25), ("up to 0.5", 0.2501, 0.5), ("over 0.5", 0.5001, 1.0)]
RESOLUTION_BADGE_COLORS = {"resolved": "green", "handed_off": "violet", "unresolved": "red"}  # anything else is gray
GROUP_PALETTE = ["#8B7BFF", "#2DD4A0", "#F5A524", "#F4606C", "#4DA3FF", "#E879F9", "#A3E635", "#94A3B8"]
ACTION_COLORS = {"correct": "#2DD4A0", "wrong": "#F4606C", "judge failed": "#6B7280"}
HALLUCINATION_COLORS = {"all supported": "#2DD4A0", "some unsupported": "#F5A524"}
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

def _health(value: float | None, limits: tuple[float, float], lower_is_better: bool = False) -> tuple[str, str]:
  """Turns an indicator into a traffic-light label and badge color.

  Args:
    value: The indicator, or None when there is no data.
    limits: Where "on target" and "watch" start (see the *_LIMITS constants).
    lower_is_better: True for hallucination.

  Returns:
    The label and the color for st.badge.
  """
  if value is None:
    return "no data", "gray"
  good, watch = limits
  if lower_is_better:
    return ("on target", "green") if value <= good else ("watch", "orange") if value <= watch else ("needs work", "red")
  return ("on target", "green") if value >= good else ("watch", "orange") if value >= watch else ("needs work", "red")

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
  columns[0].metric("Sessions", len(session_ids), icon=":material/forum:", border=True)
  columns[1].metric("Turns", len(turns), icon=":material/swap_horiz:", border=True)
  columns[2].metric("Waiting for the judge", pending_turns + pending_sessions, icon=":material/hourglass_top:", border=True, help="Turns and sessions with no result yet. Press Evaluate to judge them.")
  columns[3].metric("Latency P50 / P95", f"{_seconds(_percentile(latencies, 50))} / {_seconds(_percentile(latencies, 95))}", icon=":material/speed:", border=True)
  columns[4].metric("Latency P99", _seconds(_percentile(latencies, 99)), icon=":material/timer:", border=True, help=f"{len(latencies)} turns with an exact time.")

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
  """Shows the three headline indicators as cards with a traffic light.

  Args:
    overall: The "overall" part of summarize().
  """
  hallucination = overall["hallucination_mean"]
  resolutions = overall["resolutions"]
  cards = [
      (
          "Hallucination",
          "n/a" if hallucination is None else f"{hallucination:.3f}",
          ":material/psychology_alt:",
          f"Lower is better. {overall['turns_with_unsupported']} of {overall['hallucination_turns']} replies with claims have an unsupported statement.",
          _health(hallucination, HALLUCINATION_LIMITS, lower_is_better=True),
      ),
      (
          "Action correctness",
          _percent(overall["action_correct_rate"]),
          ":material/task_alt:",
          f"Judged on {overall['action_turns']} turns.",
          _health(overall["action_correct_rate"], ACTION_LIMITS),
      ),
      (
          "Resolution rate",
          _percent(overall["resolved_rate"]),
          ":material/flag:",
          f"resolved {resolutions['resolved']}, handed off {resolutions['handed_off']}, unresolved {resolutions['unresolved']}; {overall['sessions_without_request']} sessions made no request.",
          _health(overall["resolved_rate"], RESOLUTION_LIMITS),
      ),
  ]
  for column, (label, value, icon, help_text, (status, color)) in zip(st.columns(3), cards):
    with column:
      with st.container(border=True):
        st.metric(label, value, icon=icon, help=help_text)
        st.badge(status, color=color)

# =========================== - ===========================

def show_charts(by_group: dict, turns: list[sources.Turn], hallucination_scores: list[float]) -> None:
  """Draws three charts side by side: resolution by group, latency and hallucination.

  Args:
    by_group: The "by_group" part of summarize().
    turns: Every turn of the selected source (for the latency histogram).
    hallucination_scores: The score of each judged turn that made claims.
  """
  resolution_column, latency_column, hallucination_column = st.columns(3)

  with resolution_column, st.container(border=True):
    st.markdown("**How sessions ended, by group**")
    rows = [
        {"group": group, "resolution": name, "sessions": data["resolutions"][name]}
        for group, data in by_group.items()
        for name in RESOLUTIONS
    ]
    st.altair_chart(
        alt.Chart(pd.DataFrame(rows)).mark_bar().encode(
            y=alt.Y("group:N", title=None),
            x=alt.X("sessions:Q", title="Sessions"),
            color=alt.Color(
                "resolution:N",
                scale=alt.Scale(domain=list(RESOLUTION_COLORS), range=list(RESOLUTION_COLORS.values())),
                legend=alt.Legend(orient="bottom", title=None),
            ),
            tooltip=["group", "resolution", "sessions"],
        ),
        width="stretch",
    )

  with latency_column, st.container(border=True):
    st.markdown("**Latency per turn**")
    latencies = sorted(turn.latency_s for turn in turns if turn.latency_exact and turn.latency_s is not None)
    if not latencies:
      st.caption("No turn has an exact latency yet.")
    else:
      histogram = alt.Chart(pd.DataFrame({"seconds": latencies})).mark_bar(color="#8B7BFF").encode(
          x=alt.X("seconds:Q", bin=alt.Bin(maxbins=20), title="Seconds"),
          y=alt.Y("count()", title="Turns"),
      )
      marks = pd.DataFrame({"percentile": list(PERCENTILE_COLORS), "seconds": [_percentile(latencies, p) for p in (50, 95, 99)]})
      lines = alt.Chart(marks).mark_rule(strokeDash=[5, 3], strokeWidth=2).encode(
          x="seconds:Q",
          color=alt.Color(
              "percentile:N",
              scale=alt.Scale(domain=list(PERCENTILE_COLORS), range=list(PERCENTILE_COLORS.values())),
              legend=alt.Legend(orient="bottom", title=None),
          ),
          tooltip=["percentile", alt.Tooltip("seconds:Q", format=".1f")],
      )
      st.altair_chart(histogram + lines, width="stretch")

  with hallucination_column, st.container(border=True):
    st.markdown("**Hallucination score per turn**")
    if not hallucination_scores:
      st.caption("No judged turn made claims yet.")
    else:
      rows = [
          {"score": label, "turns": sum(1 for value in hallucination_scores if low <= value <= high)}
          for label, low, high in HALLUCINATION_BUCKETS
      ]
      st.altair_chart(
          alt.Chart(pd.DataFrame(rows)).mark_bar(color="#F5A524").encode(
              x=alt.X("score:N", sort=[label for label, _, _ in HALLUCINATION_BUCKETS], title=None, axis=alt.Axis(labelAngle=0)),
              y=alt.Y("turns:Q", title="Turns"),
              tooltip=["score", "turns"],
          ),
          width="stretch",
      )

# =========================== - ===========================

def _donut(title: str, counts: dict[str, int], colors: dict[str, str], legend_columns: int = 0) -> None:
  """Draws a donut chart with the percentage of each slice, inside a card.

  Args:
    title: The card title.
    counts: Slice name to how many items it has.
    colors: Slice name to its color.
    legend_columns: Columns of the legend; 0 lets it flow in one row. Many names need 2 to fit the card.
  """
  with st.container(border=True):
    st.markdown(f"**{title}**")
    total = sum(counts.values())
    if total == 0:
      st.caption("No data yet.")
      return
    data = pd.DataFrame({"label": list(counts), "count": list(counts.values())})
    data["percent"] = data["count"] / total
    base = alt.Chart(data).encode(
        theta=alt.Theta("count:Q", stack=True),
        color=alt.Color(
            "label:N",
            scale=alt.Scale(domain=list(colors), range=list(colors.values())),
            legend=alt.Legend(orient="bottom", title=None, columns=legend_columns or alt.Undefined, labelLimit=150),
        ),
        tooltip=["label", "count", alt.Tooltip("percent:Q", format=".1%")],
    )
    ring = base.mark_arc(innerRadius=45, outerRadius=90)
    # Slices under 4% are too thin for a readable label; the tooltip still has them.
    labels = (
        base.mark_text(radius=68, size=12, color="#0B0F19", fontWeight="bold")
        .encode(text=alt.Text("percent:Q", format=".0%"))
        .transform_filter(alt.datum.percent >= 0.04)
    )
    # The same height for every donut keeps the three cards aligned.
    st.altair_chart((ring + labels).properties(height=320), width="stretch")

# =========================== - ===========================

def show_distributions(by_group: dict, action_counts: dict[str, int], hallucination_counts: dict[str, int]) -> None:
  """Draws three donut charts: scenario groups, action verdicts and hallucination.

  Args:
    by_group: The "by_group" part of summarize().
    action_counts: How many judged turns were correct, wrong or failed.
    hallucination_counts: How many turns with claims were fully supported or not.
  """
  groups = sorted(by_group)
  group_column, action_column, hallucination_column = st.columns(3)
  with group_column:
    _donut(
        "Share of sessions by scenario group",
        {group: by_group[group]["sessions"] for group in groups},
        {group: GROUP_PALETTE[index % len(GROUP_PALETTE)] for index, group in enumerate(groups)},
        legend_columns=2,
    )
  with action_column:
    _donut("Action correct (turns)", action_counts, ACTION_COLORS)
  with hallucination_column:
    _donut("Hallucination (turns with claims)", hallucination_counts, HALLUCINATION_COLORS)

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

def show_sessions(conn, turns: list[sources.Turn], session_ids: set[str], labels: dict[str, str]) -> None:
  """Shows one row per judged session, with its length, how it ended and why.

  Args:
    conn: Open connection from store.connect().
    turns: Every turn of the selected source (to count the turns of each session).
    session_ids: The sessions of the selected source.
    labels: Session id to "group/label".
  """
  turn_counts: dict[str, int] = {}
  for turn in turns:
    turn_counts[turn.session_id] = turn_counts.get(turn.session_id, 0) + 1
  rows = [
      {
          "session": session_id,
          "turns": turn_counts.get(session_id, 0),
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
  # Pills show every option as a button that switches on and off, so all the names stay readable.
  chosen_groups = st.pills(
      "Scenario group",
      groups,
      selection_mode="multi",
      default=groups,
      format_func=lambda group: group.replace("_", " "),
  )
  hallucination_column, action_column = st.columns(2)
  hallucination_range = hallucination_column.slider(
      "Hallucination",
      0.0,
      1.0,
      (0.0, 1.0),
      step=0.05,
      help="Turns table only. Replies with no factual claims have no score, so they show only while the full range 0.0 to 1.0 is selected.",
  )
  with action_column:
    chosen_actions = st.pills("Action correct", ACTION_LABELS, selection_mode="multi", default=ACTION_LABELS, help="Turns table only.")
  shown = {sid for sid in session_ids if labels.get(sid, "(no label)").split("/")[0] in chosen_groups}
  return shown, hallucination_range, chosen_actions

# =========================== - ===========================

def show_chat_turn(turn: sources.Turn, result) -> None:
  """Draws one turn as a chat exchange, with the judge's verdict under the reply.

  Args:
    turn: The turn, with the tools the agent called.
    result: The newest stored result of the turn, or None if it was never judged.
  """
  with st.chat_message("user", avatar=":material/person:"):
    st.write(turn.user_message)

  with st.chat_message("assistant", avatar=":material/smart_toy:"):
    for call in turn.tool_calls:
      with st.expander(f":material/build: {call['name']}"):
        # The SQL the model wrote is the most interesting argument, so it is shown as code.
        if "sql" in call["args"]:
          st.code(call["args"]["sql"], language="sql")
        else:
          st.json(call["args"])
        st.caption("Result")
        st.json(call["response"], expanded=False)
    st.write(turn.final_response or "*(no reply)*")

    badges = []
    if turn.guardrail:
      badges.append(f":violet-badge[:material/shield: guardrail: {turn.guardrail}]")
    if result is None:
      badges.append(":gray-badge[not judged yet]")
    else:
      if result["action_correct"] is None:
        badges.append(":gray-badge[action: judge failed]")
      else:
        badges.append(":green-badge[action correct]" if result["action_correct"] else ":red-badge[action wrong]")
      score = result["hallucination"]
      if score is not None:
        badges.append(":green-badge[no hallucination]" if score == 0 else f":orange-badge[hallucination {score:.2f}]")
    if turn.latency_exact:
      badges.append(f":gray-badge[:material/timer: {turn.latency_s:.1f} s]")
    st.markdown(" ".join(badges))

    if result is not None:
      with st.expander("Judge's reasons"):
        st.caption("Action")
        st.write(result["action_reason"] or "-")
        st.caption("Hallucination")
        st.write(result["hallucination_reason"] or "-")

# =========================== - ===========================

def show_chat(conn, turns: list[sources.Turn], session_ids: set[str], labels: dict[str, str]) -> None:
  """Lets the user pick a conversation and reads it as a chat.

  Args:
    conn: Open connection from store.connect().
    turns: Every turn of the selected source, oldest first.
    session_ids: The sessions to offer (after the group filter).
    labels: Session id to "group/label".
  """
  if not session_ids:
    st.info("No session matches the filters.")
    return
  turn_results = store.latest_turn_results(conn)
  session_results = store.latest_session_results(conn)
  options = sorted(session_ids)

  def describe(session_id: str) -> str:
    return f"{session_id}  ·  {labels.get(session_id, '(no label)')}  ·  {_resolution_label(session_results.get(session_id))}"

  session_id = st.selectbox("Conversation", options, format_func=describe)
  verdict = session_results.get(session_id)
  resolution = _resolution_label(verdict)
  st.badge(resolution, color=RESOLUTION_BADGE_COLORS.get(resolution, "gray"))
  if verdict is not None and verdict["resolution_reason"]:
    st.caption(verdict["resolution_reason"])

  for turn in (turn for turn in turns if turn.session_id == session_id):
    show_chat_turn(turn, turn_results.get((turn.session_id, turn.invocation_id)))

# =========================== - ===========================

def draw_sidebar() -> tuple[str, bool]:
  """Draws the controls and the reading notes in the sidebar.

  Returns:
    The selected source ("seeded" or "sessions") and whether Evaluate was pressed.
  """
  st.sidebar.header("Source")
  source = st.sidebar.selectbox(
      "Conversations",
      sorted(sources.SOURCE_DB_PATHS),
      index=sorted(sources.SOURCE_DB_PATHS).index("seeded"),
      help="seeded: the sample conversations made by seed_sessions.py. sessions: the chats made in adk web.",
  )
  evaluate_clicked = st.sidebar.button("Evaluate", type="primary", icon=":material/gavel:", width="stretch", help="Judges only what has no result yet.")
  st.sidebar.divider()
  with st.sidebar.expander("How to read this"):
    st.caption("The judge is the same model as the agent (gpt-4o-mini), so results carry some self-judging noise.")
    if source == "seeded":
      st.caption("Seeded sessions are scripted scenarios played through the real agent: the metrics describe the agent on this mix of scenarios, not on real traffic.")
    st.caption("Traffic lights: on target, watch or needs work. The limits are constants at the top of app.py.")
  return source, evaluate_clicked

# =========================== - ===========================

def show_overview(conn, summary: dict, turns: list[sources.Turn], session_ids: set[str]) -> None:
  """Draws the Overview tab: indicators, charts and the table by group.

  Args:
    conn: Open connection from store.connect().
    summary: What summarize() returned.
    turns: Every turn of the selected source.
    session_ids: The sessions of the selected source.
  """
  if summary["overall"]["turns"] == 0 and summary["overall"]["sessions"] == 0:
    st.info("Nothing judged yet for this source. Press Evaluate in the sidebar.")
    return
  show_indicators(summary["overall"])
  results = [row for (session_id, _), row in store.latest_turn_results(conn).items() if session_id in session_ids]
  scores = [row["hallucination"] for row in results if row["hallucination"] is not None]
  action_counts = {
      "correct": sum(1 for row in results if row["action_correct"] == 1),
      "wrong": sum(1 for row in results if row["action_correct"] == 0),
      "judge failed": sum(1 for row in results if row["action_correct"] is None),
  }
  hallucination_counts = {
      "all supported": sum(1 for score in scores if score == 0),
      "some unsupported": sum(1 for score in scores if score > 0),
  }
  show_charts(summary["by_group"], turns, scores)
  show_distributions(summary["by_group"], action_counts, hallucination_counts)
  st.subheader("By scenario group")
  show_groups(summary["by_group"])

# =========================== - ===========================

def show_conversations(conn, turns: list[sources.Turn], session_ids: set[str], labels: dict[str, str]) -> None:
  """Draws the Conversations tab: the filters and the chat, turns and sessions views.

  Args:
    conn: Open connection from store.connect().
    turns: Every turn of the selected source.
    session_ids: The sessions of the selected source.
    labels: Session id to "group/label".
  """
  shown_ids, hallucination_range, actions = draw_filters(session_ids, labels)
  turns_tab, sessions_tab, chat_tab = st.tabs([":material/table_rows: Turns", ":material/list: Sessions", ":material/chat: Chat"])
  with turns_tab:
    show_turns(conn, shown_ids, labels, hallucination_range, actions)
  with sessions_tab:
    show_sessions(conn, turns, shown_ids, labels)
  with chat_tab:
    show_chat(conn, turns, shown_ids, labels)

# =========================== - ===========================

def main() -> None:
  """Draws the page."""
  st.set_page_config(page_title="Realty Agent evaluation", page_icon=":material/smart_toy:", layout="wide")
  st.title(":material/smart_toy: Realty Agent")
  st.caption("Evaluation console: an LLM judge scores every turn and every conversation of the agent.")

  source, evaluate_clicked = draw_sidebar()
  show_live_metrics(source)
  if evaluate_clicked:
    run_evaluation(source)

  turns, labels = _load_source(source)
  session_ids = {turn.session_id for turn in turns}
  conn = store.connect()
  try:
    summary = summarize(conn, session_ids, labels)
    overview_tab, conversations_tab = st.tabs([":material/dashboard: Overview", ":material/forum: Conversations"])
    with overview_tab:
      show_overview(conn, summary, turns, session_ids)
    with conversations_tab:
      show_conversations(conn, turns, session_ids, labels)
  finally:
    conn.close()


main()
