"""Pieces of the instruction that every agent builds from the session state."""

from datetime import datetime, timedelta  # current time and the calendar of the <today> block
from typing import Any  # the state is a read-only mapping from ADK

from .db import AGENCY_TIMEZONE  # Buenos Aires timezone for <today>
from .guardrails import HANDOFF_SIGNAL_NOTICES  # extra text for complaint/legal turns

STYLE_PROMPT = """
<style>
Reply in English, briefly and kindly.
When you finish what the visitor asked (an answer, a list, a booking), end by
asking "Do you have any other questions?". Never end with a generic offer such
as "feel free to ask" or "let me know if you need anything".
</style>

<ending>
When the conversation is over, call **end_session** together with a one-sentence
goodbye. It is over only when the visitor has no other questions (or said
goodbye) AND <feedback_status> says the feedback was already collected. If it
was not collected, don't end: the feedback comes first. Never end while the
visitor has something pending.
</ending>
"""

# =========================== - ===========================

def visitor_block(state: Any) -> str:
  """Tells the agent the visitor's email when the session already has it.

  Args:
    state: The session state; it holds the email saved after a successful
      booking or handoff.

  Returns:
    A <visitor> block, or an empty string if the email isn't known yet.
  """
  email = state.get("email")
  if not email:
    return ""
  return (
      f"\n<visitor>\nThe visitor's email in this session is {email}. "
      "Use it for get_booking_details and handoff_to_human without asking for it again.\n</visitor>\n"
  )

# =========================== - ===========================

def signal_block(state: Any) -> str:
  """Adds the notice for a complaint or legal topic flagged by the classifier.

  Args:
    state: The session state; the classifier callback sets "handoff_signal".

  Returns:
    A <handoff_signal> block, or an empty string when the last message was normal.
  """
  signal = state.get("handoff_signal")
  if signal not in HANDOFF_SIGNAL_NOTICES:
    return ""
  return f"\n<handoff_signal>\n{HANDOFF_SIGNAL_NOTICES[signal]}\n</handoff_signal>\n"

# =========================== - ===========================

def feedback_block(state: Any) -> str:
  """Tells the agent whether the visitor's feedback was already collected.

  Args:
    state: The session state; submit_feedback sets "feedback_done".

  Returns:
    A <feedback_status> block.
  """
  if state.get("feedback_done"):
    return "\n<feedback_status>\nFeedback was already collected in this session: never ask for it again.\n</feedback_status>\n"
  return "\n<feedback_status>\nFeedback was not collected yet in this session.\n</feedback_status>\n"

# =========================== - ===========================

def today_block() -> str:
  """Gives the agent the current date and a calendar of the next 14 days.

  The model doesn't know the current date, so without this it invents one
  (it once booked "next Tuesday" in 2023). It also gets weekdays wrong when
  it works them out from one date (it called Monday, October 12, 2026 "not a
  Monday"), so the code lists them.

  Returns:
    A <today> block with the date and time in the agency's timezone.
  """
  now = datetime.now(AGENCY_TIMEZONE)
  calendar = "\n".join(f"{now.date() + timedelta(days=offset):%A %Y-%m-%d}" for offset in range(1, 15))
  return (
      "\n<today>\n"
      + f"Now it is {now:%A %Y-%m-%d %H:00} in Buenos Aires.\n"
      + "The next 14 days:\n"
      + calendar
      + "\nTake weekdays and dates only from this calendar; never compute them yourself.\n"
      + "Resolve \"tomorrow\" or \"next Tuesday\" (the first such day after today) with it.\n"
      + "If the visitor's date and weekday don't match, say so using the calendar. Never guess the year.\n"
      + "</today>\n"
  )
