from google.adk.tools import ToolContext  # gives the tool access to the session state


def end_session(tool_context: ToolContext, reason: str = "") -> dict:
  """Ends the conversation with the visitor.

  Call it once, together with your goodbye, when the conversation is over: the
  visitor has no other questions or said goodbye, and the feedback was already
  collected or declined. Never call it while the visitor still has something
  pending, or while feedback has not been collected yet.

  Args:
    reason: Why it ends, in a few words (for example "visitor has no more questions").

  Returns:
    Dict with status "success" once the session is marked as ended.
  """
  tool_context.state["session_ended"] = True
  tool_context.state["session_ended_invocation"] = tool_context.invocation_id
  tool_context.state["session_end_reason"] = reason[:200]
  return {"status": "success", "message": "The session is ended. Say goodbye."}