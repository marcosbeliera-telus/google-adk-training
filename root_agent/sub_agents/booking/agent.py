import os  # reads the SMTP_* settings from the environment
import sys  # sys.executable launches the MCP server with the same Python
from pathlib import Path  # absolute path to mcp_server/server.py

from google.adk.agents import Agent  # the agent itself
from google.adk.agents.readonly_context import ReadonlyContext  # read-only session view passed to the instruction function
from google.adk.tools.mcp_tool import MCPToolset, StdioConnectionParams  # MCP client toolset and its stdio transport
from mcp import StdioServerParameters  # command and args that start the MCP server subprocess

from ...shared.callbacks import AGENT_CALLBACKS  # callbacks every agent registers
from ...shared.instructions import STYLE_PROMPT, feedback_block, signal_block, today_block, visitor_block  # instruction pieces
from ...shared.model import model  # the shared Fuel iX model
from ...shared.tools import end_session  # tool shared by the three agents
from .prompt import BOOKING_PROMPT  # this agent's rules
from .tools import book_visit, get_booking_details, get_properties  # local tools

# Absolute path: adk web may launch this subprocess from a different cwd.
MCP_SERVER_PATH = Path(__file__).resolve().parents[3] / "mcp_server" / "server.py"

# The only MCP part of the project: sending the visit confirmation by email.
mail_toolset = MCPToolset(
    connection_params=StdioConnectionParams(
        server_params=StdioServerParameters(
            command=sys.executable, # my path
            args=[str(MCP_SERVER_PATH)],
            # The MCP client only passes a few safe variables (PATH, HOME...) to the
            # subprocess, so the SMTP settings are passed explicitly.
            env={name: value for name, value in os.environ.items() if name.startswith("SMTP_")},
        ),
    ),
)

# =========================== - ===========================

def full_system_prompt(context: ReadonlyContext) -> str:
  """Builds the booking agent's instruction from the session state.

  Args:
    context: ADK's read-only view of the session.

  Returns:
    The style and booking prompts plus the visitor, handoff-signal, feedback
    and today blocks (the agent needs today's date to convert visit times).
  """
  return (
      STYLE_PROMPT
      + BOOKING_PROMPT
      + visitor_block(context.state)
      + signal_block(context.state)
      + feedback_block(context.state)
      + today_block()
  )

# =========================== - ===========================

booking_agent = Agent(
    name="booking_agent",
    model=model,
    description=(
        "Handles everything about properties and visits: searching properties, "
        "booking a visit (and emailing its confirmation) and looking up a visitor's booked visits."
    ),
    instruction=full_system_prompt,
    tools=[get_properties, book_visit, get_booking_details, mail_toolset, end_session],
    # The visitor's next message goes back to root_agent, so it routes every message.
    disallow_transfer_to_parent=True,
    **AGENT_CALLBACKS,
)
