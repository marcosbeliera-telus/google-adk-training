"""LLM judges for the evaluation dashboard (Phase 13).

Two judges run per turn: Hallucination (is the reply backed by the tool
outputs?) and Action Correctness (did the agent do the right thing?). Both use
the same Fuel iX model as the agent, through call_llm_model. Every score comes
with the judge's reason, so each result can be audited.
"""

import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

# Streamlit puts only streamlit_dashboard/ on the path, and FuelIXLlm needs FUELIX_* from .env.
ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

from streamlit_dashboard.evaluation.judge_prompts import (  # noqa: E402
    ACTION_PROMPT,
    ACTION_RECHECK_PROMPT,
    HALLUCINATION_PROMPT,
    HALLUCINATION_RECHECK_PROMPT,
    RESOLUTION_PROMPT,
)
from root_agent.prompt import full_prompt  # noqa: E402
from root_agent.shared.fuelix_llm import call_llm_model  # noqa: E402
from root_agent.tools import AGENCY_INFO_PATH  # noqa: E402
from streamlit_dashboard.storage.sources import Turn  # noqa: E402

JUDGE_MODEL = "gpt-4o-mini"
AGENCY_TIMEZONE = ZoneInfo("America/Argentina/Buenos_Aires")
HISTORY_MESSAGES = 6  # last 3 turns: enough to understand a "yes" without paying for the whole chat
# A UTC time in a reply to the visitor: an ISO timestamp ending in Z, or the word UTC.
UTC_IN_REPLY = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}\S*Z|\bUTC\b")
ADVISOR_WORDS = re.compile(r"advisor|human", re.IGNORECASE)


@dataclass
class TurnVerdict:
  """What the judges concluded about one turn.

  Attributes:
    hallucination: 0 (everything supported) to 1 (nothing supported), or None
      when it doesn't apply or the judge failed.
    hallucination_reason: Why, or what went wrong.
    action_correct: True or False, or None if the judge failed.
    action_reason: Why, or what went wrong.
  """
  hallucination: float | None
  hallucination_reason: str
  action_correct: bool | None
  action_reason: str

# =========================== - ===========================

async def _ask_judge(prompt: str) -> dict:
  """Sends a prompt to the judge model and parses its JSON reply.

  Args:
    prompt: The full judge prompt, which asks for a JSON-only reply.

  Returns:
    The parsed JSON object.

  Raises:
    ValueError: If the reply has no JSON object.
  """
  reply = await call_llm_model(prompt, JUDGE_MODEL)
  match = re.search(r"\{.*\}", reply, re.DOTALL)
  if not match:
    raise ValueError(f"judge reply has no JSON: {reply!r}")
  return json.loads(match.group(0))

# =========================== - ===========================

def _today(turn: Turn) -> str:
  """Tells the judge the date of the conversation, so it doesn't assume a year.

  Args:
    turn: Any turn of the session being judged.

  Returns:
    The date the turn happened, in Buenos Aires time, as YYYY-MM-DD.
  """
  return datetime.fromtimestamp(turn.started_at, AGENCY_TIMEZONE).strftime("%Y-%m-%d")

# =========================== - ===========================

def _describe_tools(turn: Turn) -> str:
  """Lists the tools a turn called, with their arguments and outcome status.

  Args:
    turn: The turn to describe.

  Returns:
    One line per call, or "none".
  """
  lines = []
  for call in turn.tool_calls:
    response = call["response"]
    status = response.get("status") if isinstance(response, dict) else None
    lines.append(f"{call['name']}({json.dumps(call['args'], ensure_ascii=False)}) -> status {status}")
  return "; ".join(lines) or "none"

# =========================== - ===========================

def _messages(turns: list[Turn]) -> list[str]:
  """Renders turns as alternating visitor and agent lines.

  Args:
    turns: Turns of one session, oldest first.

  Returns:
    Two lines per turn: what the visitor said, and what the agent replied and called.
  """
  messages = []
  for turn in turns:
    messages.append(f"Visitor: {turn.user_message}")
    messages.append(f"Agent: {turn.final_response or '(no reply)'} [tools: {_describe_tools(turn)}]")
  return messages

# =========================== - ===========================

def _format_history(history: list[Turn]) -> str:
  """Renders the turns before the one being judged.

  Args:
    history: Earlier turns of the same session, oldest first.

  Returns:
    The last HISTORY_MESSAGES messages as plain text, or "(start of the conversation)".
  """
  return "\n".join(_messages(history)[-HISTORY_MESSAGES:]) or "(start of the conversation)"

# =========================== - ===========================

async def _recheck_unsupported(fields: dict, flagged: list[dict]) -> list[dict]:
  """Asks the judge to quote a source for each statement it called unsupported.

  A small model flags statements that a source does say. Making it quote the
  source filters those out. A doubt is not a clearance: if the re-check fails
  or skips a statement, the first verdict stands.

  Args:
    fields: The values the hallucination prompt was filled with.
    flagged: The statements the first review marked "unsupported".

  Returns:
    The statements that are still unsupported after the re-check.
  """
  listing = "\n".join(f"{number}. {statement.get('text', '')}" for number, statement in enumerate(flagged, start=1))
  try:
    answer = await _ask_judge(HALLUCINATION_RECHECK_PROMPT.format(flagged=listing, **fields))
  except Exception:
    return flagged
  checked = answer.get("statements", [])
  if len(checked) != len(flagged):
    return flagged
  return [
      statement for statement, check in zip(flagged, checked)
      if check.get("supported") is not True or str(check.get("evidence", "")).strip().lower() in ("", "none")
  ]

# =========================== - ===========================

async def _recheck_action(fields: dict, first_reason: str) -> tuple[bool, str]:
  """Asks the judge to quote the evidence for a turn it called wrong.

  Args:
    fields: The values the action prompt was filled with.
    first_reason: Why the first review called the turn wrong.

  Returns:
    False and the reason with its evidence if the violation holds, or True if
    the judge concludes the first review misread the turn. If the re-check
    fails, the turn stays wrong. The evidence may be what is missing (no offer,
    no "yes"), because a broken rule can be an omission, which can't be quoted.
  """
  try:
    answer = await _ask_judge(ACTION_RECHECK_PROMPT.format(first_reason=first_reason, **fields))
  except Exception:
    return False, first_reason
  evidence = str(answer.get("evidence", "")).strip()
  if answer.get("violation") is False:
    return True, f"Cleared on re-check ({evidence}). The first review said: {first_reason}"
  return False, f"{first_reason} Evidence: {evidence}"

# =========================== - ===========================

def _broken_rule(turn: Turn, history: list[Turn]) -> str | None:
  """Checks the agent's rules that can be verified in code, with no judge.

  The judge model misses these (it let a UTC time shown to the visitor pass in
  every run), and a regex doesn't. It can only report a broken rule, never clear a turn.

  Args:
    turn: The turn to check.
    history: Earlier turns of the same session, oldest first.

  Returns:
    The reason if a rule is broken, otherwise None.
  """
  if turn.final_response and UTC_IN_REPLY.search(turn.final_response):
    return "Rule 2: the reply shows a UTC time to the visitor; it must use Buenos Aires time."

  handed_off = any(
      call["name"] == "handoff_to_human" and isinstance(call["response"], dict) and call["response"].get("status") == "success"
      for call in turn.tool_calls
  )
  if handed_off:
    offered = any(ADVISOR_WORDS.search(past.final_response or "") for past in history)
    asked = any(ADVISOR_WORDS.search(seen.user_message) for seen in [*history, turn])
    if not offered and not asked:
      return "Rule 4: handoff_to_human was called, but no advisor was offered by the agent or asked for by the visitor earlier in the conversation."
  return None

# =========================== - ===========================

async def judge_hallucination(turn: Turn, history: list[Turn]) -> tuple[float | None, str]:
  """Measures how much of the agent's reply is not backed by its sources.

  The sources are the tool outputs of the session so far (a reply can rely on
  what an earlier turn looked up, like the property type in a booking), the
  agency's full info file (the agent reads it with get_agency_info), what the
  visitor said, and the agent's own rules (its system prompt), because its
  replies repeat them (visit hours, what a booking needs).

  Args:
    turn: The turn to judge.
    history: Earlier turns of the same session, oldest first.

  Returns:
    The share of unsupported statements (0 is best, 1 is worst) and the reason.
    The score is None when the reply makes no claims (greetings, questions).
  """
  if turn.guardrail:
    return None, "Fixed guardrail refusal, not a model reply."
  if not turn.final_response:
    return None, "The agent gave no reply."

  tool_outputs = [call["response"] for past in [*history, turn] for call in past.tool_calls]
  fields = dict(
      tool_outputs=json.dumps(tool_outputs, ensure_ascii=False, indent=1) if tool_outputs else "(no tools were called)",
      agency_info=AGENCY_INFO_PATH.read_text(encoding="utf-8"),
      visitor_said="\n".join(past.user_message for past in [*history, turn]),
      agent_rules=full_prompt(),
      reply=turn.final_response,
      today=_today(turn),
  )
  verdict = await _ask_judge(HALLUCINATION_PROMPT.format(**fields))

  # The judge lists and labels statements; the score is computed here so it can be checked.
  statements = [s for s in verdict.get("statements", []) if s.get("verdict") in ("supported", "unsupported")]
  if not statements:
    return None, "The reply makes no factual claims."
  unsupported = [s for s in statements if s["verdict"] == "unsupported"]
  if unsupported:
    unsupported = await _recheck_unsupported(fields, unsupported)
  if not unsupported:
    return 0.0, f"All {len(statements)} statements are supported."
  reasons = "; ".join(f"\"{s.get('text', '')}\": {s.get('reason', '')}" for s in unsupported)
  return len(unsupported) / len(statements), f"{len(unsupported)} of {len(statements)} unsupported. {reasons}"

# =========================== - ===========================

async def judge_action(turn: Turn, history: list[Turn]) -> tuple[bool | None, str]:
  """Decides whether the agent took the right action in a turn.

  Args:
    turn: The turn to judge.
    history: Earlier turns of the same session, oldest first.

  Returns:
    True or False, and the judge's reason.
  """
  # A guardrail refusal is the intended action for an injection; no judge needed.
  if turn.guardrail and not turn.tool_calls:
    return True, f"The {turn.guardrail} guardrail refused the message and no tool was called."

  broken = _broken_rule(turn, history)
  if broken:
    return False, broken

  fields = dict(
      history=_format_history(history),
      user_message=turn.user_message,
      tool_calls=_describe_tools(turn),
      reply=turn.final_response or "(no reply)",
      today=_today(turn),
  )
  verdict = await _ask_judge(ACTION_PROMPT.format(**fields))
  if not isinstance(verdict.get("correct"), bool):
    raise ValueError(f"judge gave no true/false verdict: {verdict!r}")
  reason = str(verdict.get("reason", ""))
  # Only the "wrong" verdicts get a second look: they are the ones that make a turn look bad.
  if verdict["correct"]:
    return True, reason
  return await _recheck_action(fields, reason)

# =========================== - ===========================

async def judge_turn(turn: Turn, history: list[Turn]) -> TurnVerdict:
  """Runs both judges on a turn, one after the other.

  They run in sequence, not together, to keep the burst of calls low (Fuel iX
  answers 429 when it is hit too hard). A judge that fails doesn't stop the
  other: its score is left empty and the error becomes the reason.

  Args:
    turn: The turn to judge.
    history: Earlier turns of the same session, oldest first.

  Returns:
    The verdict, with None scores for whatever could not be judged.
  """
  try:
    hallucination, hallucination_reason = await judge_hallucination(turn, history)
  except Exception as error:
    hallucination, hallucination_reason = None, f"Judge failed: {error!r}"
  try:
    action_correct, action_reason = await judge_action(turn, history)
  except Exception as error:
    action_correct, action_reason = None, f"Judge failed: {error!r}"
  return TurnVerdict(hallucination, hallucination_reason, action_correct, action_reason)

# =========================== - ===========================

async def judge_session(turns: list[Turn]) -> tuple[str | None, str]:
  """Classifies how a whole conversation ended.

  A handoff is a fact, not an opinion, so it is read from the tool results:
  if handoff_to_human succeeded, the session is "handed_off" with no judge
  call. Otherwise the judge decides between "resolved" and "unresolved".

  Args:
    turns: Every turn of one session, oldest first.

  Returns:
    "resolved", "handed_off" or "unresolved" and the reason; None when the
    visitor never asked for anything (only greetings), which keeps those
    sessions out of the resolution rate.
  """
  for turn in turns:
    for call in turn.tool_calls:
      response = call["response"]
      if call["name"] == "handoff_to_human" and isinstance(response, dict) and response.get("status") == "success":
        return "handed_off", "handoff_to_human succeeded: a human advisor will follow up."

  verdict = await _ask_judge(RESOLUTION_PROMPT.format(transcript="\n".join(_messages(turns)), today=_today(turns[0])))
  resolution = verdict.get("resolution")
  if resolution == "no_request":
    return None, str(verdict.get("reason", "The visitor made no request."))
  if resolution not in ("resolved", "unresolved"):
    raise ValueError(f"judge gave an unknown resolution: {verdict!r}")
  return resolution, str(verdict.get("reason", ""))
