from google.adk.agents import Agent  # the agent itself (root_agent)
from google.adk.agents.readonly_context import ReadonlyContext  # read-only session view passed to full_system_prompt (state["email"])

from .prompt import ROOT_PROMPT  # the root agent's rules
from .shared.callbacks import AGENT_CALLBACKS  # callbacks every agent registers
from .shared.instructions import STYLE_PROMPT, feedback_block, signal_block, visitor_block  # instruction pieces
from .shared.model import model  # the shared Fuel iX model
from .shared.tools import end_session  # tool shared by the three agents
from .sub_agents.booking.agent import booking_agent  # properties and visits
from .sub_agents.closing.agent import closing_agent  # human handoff and feedback
from .tools import get_agency_info, load_agency_summary  # local tool, and the summary injected in <agency>

# =========================== - ===========================

def full_system_prompt(context: ReadonlyContext) -> str:
  """Builds the root agent's instruction, adding the agency summary and the session state.

  Args:
    context: ADK's read-only view of the session; its state holds the email
      saved after a successful booking or handoff.

  Returns:
    The style and root prompts plus an <agency> block (summary read from the
    knowledge base), and the visitor, handoff-signal and feedback blocks.
  """
  agency_block = (
      "\n<agency>\n"
      + load_agency_summary()
      + "\n\nThis is only a summary. For hours, contact details, services,\n"
      + "commissions or FAQs, call get_agency_info.\n"
      + "</agency>\n"
  )
  # An instruction function gets no "{email?}" substitution from ADK, so the
  # state is read here directly.
  return (
      STYLE_PROMPT
      + ROOT_PROMPT
      + agency_block
      + visitor_block(context.state)  # email collected
      + signal_block(context.state)   # legal topic flagged
      + feedback_block(context.state) # feedback was collected
  )

# =========================== - ===========================

# --- Agent Definition ---

root_agent = Agent(
    name="root_agent",
    model=model,
    description="Main assistant of the real estate agency: greets visitors, answers questions about the agency and routes the rest.",
    instruction=full_system_prompt,
    tools=[get_agency_info, end_session],
    sub_agents=[booking_agent, closing_agent],
    **AGENT_CALLBACKS,
)
