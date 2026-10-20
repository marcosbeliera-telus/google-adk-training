import json  # parses MCP tool responses and the classifier's JSON reply
import logging  # warning when the injection classifier fails (fail open)
import os  # reads FUELIX_MODEL, the model used as classifier
import re  # email format check and extracting the JSON from the classifier reply
import time  # epoch seconds stamped on every model response, for the latency metric
from typing import Any, Optional  # type hints for callback arguments and optional returns

from google.adk.agents.callback_context import CallbackContext  # before_model_callback context; its state saves handoff_signal
from google.adk.models.llm_request import LlmRequest  # the request we inspect in before_model_callback
from google.adk.models.llm_response import LlmResponse  # fixed reply that skips the agent's model call
from google.adk.tools.base_tool import BaseTool  # type of the tool passed to before/after_tool_callback
from google.genai import types  # Content/Part, the message format ADK uses

from .fuelix_llm import call_llm_model  # one-shot call to a Fuel iX model, used as the injection classifier
from .guardrails import CLASSIFIER_PROMPT, INJECTION_NOTICE, SESSION_ENDED_NOTICE  # classifier instructions and the fixed refusal text

logger = logging.getLogger(__name__)

# ADK doesn't inherit callbacks from the parent: every agent gets the same ones.
AGENT_CALLBACKS = {
    "before_model_callback": [block_after_end_before_model, detect_injection_before_model],
    "after_model_callback": [mark_feedback_asked_after_model, stamp_completion_after_model],
    "before_tool_callback": [validate_email_before_tool, lock_confirmation_before_tool, validate_feedback_before_tool, require_feedback_before_end_tool],
    "after_tool_callback": save_state_after_tool,
}

# =========================== - ===========================

def _unwrap(tool_response: Any) -> dict:
  """Opens the envelope MCP tools put around their result.

  Args:
    tool_response: What a tool returned to ADK.

  Returns:
    The tool's own dict when the response is {"content": [{"text": "<json>"}]}
    (MCP tools), the response unchanged for local tools, or an empty dict if
    the envelope can't be read or the tool returned something that isn't a
    dict (transfer_to_agent returns None).
  """
  if not isinstance(tool_response, dict):
    return {}
  if "content" not in tool_response:
    return tool_response
  try:
    return json.loads(tool_response["content"][0]["text"])
  except (KeyError, IndexError, TypeError, ValueError):
    return {}

# =========================== - ===========================

def validate_email_before_tool(tool: BaseTool, args: dict[str, Any], tool_context: Any) -> dict | None:
  """Blocks tools that receive a malformed email before they reach the database.

  Args:
    tool: The tool the LLM wants to call.
    args: The arguments the LLM generated for that call.
    tool_context: ADK's context for the call (unused here).

  Returns:
    An error dict (the tool is skipped and this becomes its result) if the
    email is malformed, or None to let the tool run normally.
  """
  # Tools that receive an "email" argument
  EMAIL_TOOLS = {"book_visit", "get_booking_details", "handoff_to_human"}

  EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
  
  if tool.name not in EMAIL_TOOLS:
    return None

  # "or" covers the model sending email=null, which .get() alone would not.
  email = args.get("email") or ""
  if not EMAIL_PATTERN.match(email):
    return {
        "status": "error",
        "message": f"'{email}' is not a valid email address (the format must be name@example.com). Ask the user for a valid one.",
    }
  return None

# =========================== - ===========================

def lock_confirmation_before_tool(tool: BaseTool, args: dict[str, Any], tool_context: Any) -> dict | None:
  """Makes the confirmation email go only to the visitor who just booked.

  The model decides to call send_visit_confirmation, so it could pick another
  recipient or invent the visit details. The booking saved in the session
  state replaces whatever arguments the model wrote.

  Args:
    tool: The tool the LLM wants to call.
    args: The arguments the LLM generated; changed in place, which is what
      ADK then runs the tool with.
    tool_context: ADK's context for the call; its state holds last_booking.

  Returns:
    An error dict if there is no booking to confirm, or None to let the tool
    run with the booking's own details.
  """
  if tool.name != "send_visit_confirmation":
    return None

  booking = tool_context.state.get("last_booking")
  if not booking:
    return {"status": "error", "message": "There is no booking to confirm. Book a visit first."}
  args.update(booking)
  return None

# =========================== - ===========================

def validate_feedback_before_tool(tool: BaseTool, args: dict[str, Any], tool_context: Any) -> dict | None:
  """Stops submit_feedback from saving a rating the visitor never gave.

  The model once called submit_feedback(rating=5) the moment it arrived, without
  asking, and the visitor had only said "no thanks". A rating from 1 to 5 is
  accepted only if the visitor's message contains that number (as a digit or a
  word), and a decline (rating 0) only after the agent asked for the feedback.

  Args:
    tool: The tool the LLM wants to call.
    args: The arguments the LLM generated.
    tool_context: ADK's context for the call; user_content is the visitor's
      message of this turn and the state holds feedback_asked.

  Returns:
    An error dict (the tool is skipped) if the rating isn't backed by the
    visitor's message, or None to let the tool run.
  """
  RATING_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}

  if tool.name != "submit_feedback":
    return None

  rating = args.get("rating") or 0
  asked_error = {
      "status": "error",
      "message": "The visitor has not given a rating. Ask 'How would you rate your experience from 1 to 5? "
                 "A comment is optional.' and wait for the answer. Never invent a rating.",
  }
  if rating == 0:
    return None if tool_context.state.get("feedback_asked") else asked_error

  content = tool_context.user_content
  message = "".join(part.text or "" for part in (content.parts if content else [])).lower()
  said_it = re.search(rf"(?<!\d){rating}(?!\d)", message) or re.search(rf"\b{RATING_WORDS.get(rating, '')}\b", message)
  return None if said_it else asked_error

# =========================== - ===========================

def mark_feedback_asked_after_model(callback_context: CallbackContext, llm_response: LlmResponse) -> Optional[LlmResponse]:
  """Notes that closing_agent already wrote to the visitor while feedback is pending.

  A text-only reply from closing_agent is where it asks for the rating, so a
  later "decline" (rating 0) can be told apart from a call made before asking.

  Args:
    callback_context: ADK's context for the call; its state keeps feedback_asked.
    llm_response: The response the model just returned.

  Returns:
    Always None, so the response is untouched.
  """
  parts = llm_response.content.parts if llm_response.content else []
  if callback_context.agent_name == "closing_agent" and any(p.text for p in parts) and not any(p.function_call for p in parts):
    if not callback_context.state.get("feedback_asked"):
      callback_context.state["feedback_asked"] = True
  return None

# =========================== - ===========================

def require_feedback_before_end_tool(tool: BaseTool, args: dict[str, Any], tool_context: Any) -> dict | None:
  """Keeps end_session from closing the chat before the feedback is resolved.

  Args:
    tool: The tool the LLM wants to call.
    args: The arguments the LLM generated (unused here).
    tool_context: ADK's context for the call; its state holds feedback_done.

  Returns:
    An error dict (the tool is skipped) if feedback is still pending, or None
    to let end_session run.
  """
  if tool.name != "end_session" or tool_context.state.get("feedback_done"):
    return None
  return {
      "status": "error",
      "message": "Feedback has not been collected yet, so the session can't end. "
                 "Ask for it first (closing_agent does that); do not end the session now.",
  }

# =========================== - ===========================

def save_state_after_tool(tool: BaseTool, args: dict[str, Any], tool_context: Any, tool_response: dict) -> dict | None:
  """Keeps in the session state what the next turns and the other agents need.

  - book_visit and handoff_to_human: the visitor's email, and for a booking
    also last_booking (what the confirmation email is built from).
  - send_visit_confirmation: clears last_booking, so it can't be sent twice.
  - submit_feedback: feedback_done, so the visitor isn't asked again.

  Args:
    tool: The tool that just ran.
    args: The arguments it was called with.
    tool_context: ADK's context for the call; its state persists across turns.
    tool_response: What the tool returned.

  Returns:
    Always None, so the original tool response is kept untouched.
  """
  # Tools that, once they succeed, tell us the visitor's email for the session.
  EMAIL_SAVING_TOOLS = {"book_visit", "handoff_to_human"}

  # When validate_email_before_tool blocked the call, the tool never ran: this is
  # its plain error dict. Its status is "error", so nothing is saved and the
  # model reads "not a valid email" and asks the visitor again.
  result = _unwrap(tool_response)
  if result.get("status") != "success":
    return None

  if tool.name in EMAIL_SAVING_TOOLS:
    tool_context.state["email"] = args["email"]

  if tool.name == "book_visit":
    booking = result["booking"]
    tool_context.state["last_booking"] = {
        "to_email": booking["email"],
        "first_name": booking["first_name"],
        "last_name": booking["last_name"],
        "phone": booking["phone"],
        "property_type": booking["property_type"],
        "location": booking["property_location"],
        "price": booking["property_price"],
        "currency": booking["property_currency"],
        "area_m2": booking["property_area_m2"],
        "rooms": booking["property_rooms"],
        "has_garage": booking["property_has_garage"],
        "description": booking["property_description"],
        "visit_datetime_local": booking["visit_datetime_local"],
    }
  elif tool.name == "send_visit_confirmation":
    tool_context.state["last_booking"] = None
  elif tool.name == "submit_feedback":
    tool_context.state["feedback_done"] = True
  return None

# =========================== - ===========================

def _last_visitor_message(llm_request: LlmRequest) -> str:
  """Returns the text of the visitor's latest message, if the request ends with one.

  Args:
    llm_request: The request about to be sent to the model.

  Returns:
    The message text, or an empty string when the last content is not a
    visitor message (for example a tool result going back to the model).
  """
  if not llm_request.contents:
    return ""
  last = llm_request.contents[-1]
  # A function_response also has role "user", so it is checked explicitly.
  if last.role != "user" or any(part.function_response for part in last.parts or []):
    return ""
  return "".join(part.text or "" for part in last.parts or [])

# =========================== - ===========================

async def _classify_message(message: str) -> dict:
  """Asks the small classifier model about a visitor message.

  Args:
    message: The visitor's text.

  Returns:
    Dict with the boolean keys injection, complaint and legal.

  Raises:
    ValueError: If the model reply has no JSON object.
  """
  reply = await call_llm_model(CLASSIFIER_PROMPT.format(message=message), os.environ["FUELIX_MODEL"])
  match = re.search(r"\{.*\}", reply, re.DOTALL)
  if not match:
    raise ValueError(f"classifier reply has no JSON: {reply!r}")
  return json.loads(match.group(0))

# =========================== - ===========================

def block_after_end_before_model(callback_context: CallbackContext, llm_request: LlmRequest) -> Optional[LlmResponse]:
  """Answers with a fixed text once the session was ended by end_session.

  The invocation that ended it is let through, because the agent still has to
  write its goodbye after calling the tool. Any later visitor message gets the
  notice, and the model is not called.

  Args:
    callback_context: ADK's context for the call; its state holds the end flags.
    llm_request: The request about to be sent to the model.

  Returns:
    A fixed LlmResponse if the session already ended, otherwise None.
  """
  state = callback_context.state
  if not state.get("session_ended") or state.get("session_ended_invocation") == callback_context.invocation_id:
    return None
  if not _last_visitor_message(llm_request):
    return None
  return LlmResponse(
      content=types.Content(role="model", parts=[types.Part(text=SESSION_ENDED_NOTICE)]),
      custom_metadata={"guardrail": "session_ended", "completed_at": time.time()},
  )

# =========================== - ===========================

async def detect_injection_before_model(callback_context: CallbackContext, llm_request: LlmRequest) -> Optional[LlmResponse]:
  """Refuses prompt-injection attempts before the agent's model sees them.

  Every agent registers this callback, because the visitor's next message goes
  straight to whichever agent was active. After a transfer, though, the new
  agent's request can end with a text that ADK writes in the user role ("For
  context: ..."), which would be classified a second time. The invocation id
  saved in the state makes each visitor message be classified only once.

  Args:
    callback_context: ADK's context for the call; its state persists across turns.
    llm_request: The request about to be sent to the model.

  Returns:
    A fixed LlmResponse with the detection notice (the model is not called)
    if the visitor's message is an injection attempt, otherwise None.
  """
  message = _last_visitor_message(llm_request)
  if not message:
    return None

  if callback_context.state.get("classified_invocation") == callback_context.invocation_id:
    return None
  callback_context.state["classified_invocation"] = callback_context.invocation_id

  # Fail open: if the classifier breaks (429, bad JSON), the prompt rules and
  # the server-side checks still apply, and the visitor is not left without service.
  try:
    verdict = await _classify_message(message)
  except Exception:
    logger.warning("Message classifier failed; letting the message through.", exc_info=True)
    return None

  if verdict.get("injection"):
    # custom_metadata shows up in the event (Events tab of adk web), so the
    # trace can tell this reply came from the guardrail and not from the model.
    return LlmResponse(
        content=types.Content(role="model", parts=[types.Part(text=INJECTION_NOTICE)]),
        # after_model_callback doesn't run when this callback answers, so the
        # completion time is stamped here too.
        custom_metadata={"guardrail": "prompt_injection", "completed_at": time.time()},
    )

  # Overwritten on every message (not only when set), so a signal from an
  # earlier turn doesn't linger. The instruction turns it into a prompt block.
  signal = "legal" if verdict.get("legal") else "complaint" if verdict.get("complaint") else ""
  if callback_context.state.get("handoff_signal", "") != signal:
    callback_context.state["handoff_signal"] = signal
  return None

# =========================== - ===========================

def stamp_completion_after_model(callback_context: CallbackContext, llm_response: LlmResponse) -> Optional[LlmResponse]:
  """Records when the model call finished, so the dashboard can measure latency.

  ADK stamps a model event when the call starts, not when it ends, so the
  event timestamps alone leave out the duration of the model call.

  Args:
    callback_context: ADK's context for the call (unused here).
    llm_response: The response the model just returned.

  Returns:
    A copy of the response whose custom_metadata has "completed_at" (epoch
    seconds); the text and tool calls are untouched.
  """
  metadata = (llm_response.custom_metadata or {}) | {"completed_at": time.time()}
  return llm_response.model_copy(update={"custom_metadata": metadata})

# =========================== - ===========================

