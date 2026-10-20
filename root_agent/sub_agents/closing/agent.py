from google.adk.agents import Agent  # the agent itself
from google.adk.agents.readonly_context import ReadonlyContext  # read-only session view passed to the instruction function

from ...shared.callbacks import AGENT_CALLBACKS  # callbacks every agent registers
from ...shared.instructions import STYLE_PROMPT, feedback_block, signal_block, visitor_block  # instruction pieces
from ...shared.model import model  # the shared Fuel iX model
from ...shared.tools import end_session  # tool shared by the three agents
from ...tools import get_agency_info  # the root's knowledge-base tool, shared so questions asked here need no transfer
from .prompt import CLOSING_PROMPT  # this agent's rules
from .tools import handoff_to_human, submit_feedback  # local tools

# =========================== - ===========================

def full_system_prompt(context: ReadonlyContext) -> str:
  """Builds the closing agent's instruction from the session state.

  Args:
    context: ADK's read-only view of the session.

  Returns:
    The style and closing prompts plus the visitor, handoff-signal and
    feedback blocks.
  """
  return (
      STYLE_PROMPT
      + CLOSING_PROMPT
      + visitor_block(context.state)
      + signal_block(context.state)
      + feedback_block(context.state)
  )

# =========================== - ===========================

closing_agent = Agent(
    name="closing_agent",
    model=model,
    description=(
        "Closes the conversation: passes a visitor's question to a human advisor "
        "(only after the visitor accepted one), collects the visitor's feedback "
        "after a booking, after a handoff, or when the visitor says goodbye, and "
        "answers questions about the agency while doing so."
    ),
    instruction=full_system_prompt,
    tools=[get_agency_info, handoff_to_human, submit_feedback, end_session],
    **AGENT_CALLBACKS,
)
