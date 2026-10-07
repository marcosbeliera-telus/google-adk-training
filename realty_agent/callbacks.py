import json  # parses the MCP tool response and the classifier's JSON reply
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
from .prompts import CLASSIFIER_PROMPT, INJECTION_NOTICE  # classifier instructions and the fixed refusal text

logger = logging.getLogger(__name__)

# Tools that receive an "email" argument and must get a well-formed one.
EMAIL_TOOLS = {"book_visit", "get_booking_details", "handoff_to_human"}
# Tools that, once they succeed, tell us the visitor's email for the session.
EMAIL_SAVING_TOOLS = {"book_visit", "handoff_to_human"}
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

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

def save_email_after_tool(tool: BaseTool, args: dict[str, Any], tool_context: Any, tool_response: dict) -> dict | None:
  """Stores the visitor's email in the session state after a successful booking or handoff.

  Args:
    tool: The tool that just ran.
    args: The arguments it was called with.
    tool_context: ADK's context for the call; its state persists across turns.
    tool_response: What the tool returned.

  Returns:
    Always None, so the original tool response is kept untouched.
  """
  if tool.name not in EMAIL_SAVING_TOOLS:
    return None

  # When validate_email_before_tool blocked the call, the tool never ran: this is
  # its plain error dict, not an MCP envelope. Returning None keeps it, so the
  # model reads "not a valid email" and asks the visitor again.
  if "content" not in tool_response:
    return None

  # MCP tools arrive wrapped as {"content": [{"type": "text", "text": "<json>"}]}.
  result = json.loads(tool_response["content"][0]["text"])
  if result.get("status") == "success":
    tool_context.state["email"] = args["email"]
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

async def detect_injection_before_model(callback_context: CallbackContext, llm_request: LlmRequest) -> Optional[LlmResponse]:
  """Refuses prompt-injection attempts before the agent's model sees them.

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
  # earlier turn doesn't linger. build_instruction turns it into a prompt block.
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
