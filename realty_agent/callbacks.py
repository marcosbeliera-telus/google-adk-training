import json
import re
from typing import Any

from google.adk.tools.base_tool import BaseTool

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
        "message": f"'{email}' is not a valid email address. Ask the user for a valid one.",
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

  # MCP tools arrive wrapped as {"content": [{"type": "text", "text": "<json>"}]}.
  result = json.loads(tool_response["content"][0]["text"])
  if result.get("status") == "success":
    tool_context.state["email"] = args["email"]
  return None
