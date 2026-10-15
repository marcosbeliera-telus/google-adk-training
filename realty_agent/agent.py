import os  # reads the FUELIX_* settings from the environment
import sys  # sys.executable launches the MCP server with the same Python
from datetime import datetime, timedelta  # current time and the calendar of the <today> block
from pathlib import Path  # absolute path to mcp_server/server.py
from zoneinfo import ZoneInfo  # Buenos Aires timezone for <today>

from dotenv import load_dotenv  # loads .env when running outside adk
from google.adk.agents import Agent  # the agent itself (root_agent)
from google.adk.agents.readonly_context import ReadonlyContext  # read-only session view passed to build_instruction (state["email"])
from google.adk.tools.mcp_tool import MCPToolset, StdioConnectionParams  # MCP client toolset and its stdio transport
from mcp import StdioServerParameters  # command and args that start the MCP server subprocess

from .callbacks import detect_injection_before_model, save_email_after_tool, stamp_completion_after_model, validate_email_before_tool  # callbacks registered on the agent
from .fuelix_llm import FuelIXLlm  # our custom Fuel iX model connector
from .prompts import HANDOFF_SIGNAL_NOTICES, SYSTEM_PROMPT  # static instruction, and the extra text for complaint/legal turns
from .tools import get_agency_info, load_agency_summary  # local tool, and the summary injected in <agency>

# ADK also auto-loads it, but we keep this as a safety net for non-adk runs.
load_dotenv()

model = FuelIXLlm(
    model=os.environ["FUELIX_MODEL"],
    api_base=os.environ["FUELIX_BASE_URL"],
    api_key=os.environ["FUELIX_API_KEY"],
)

# Absolute path: adk web may launch this subprocess from a different cwd.
MCP_SERVER_PATH = Path(__file__).resolve().parent.parent / "mcp_server" / "server.py"

realty_db_toolset = MCPToolset(
    connection_params=StdioConnectionParams(
        server_params=StdioServerParameters(
            command=sys.executable, # my path
            args=[str(MCP_SERVER_PATH)],
            # The MCP client only passes a few safe variables (PATH, HOME...) to the
            # subprocess, so the SMTP settings for the visit email (and REALTY_DB_PATH,
            # used by the evaluation seed) are passed explicitly.
            env={name: value for name, value in os.environ.items() if name.startswith(("SMTP_", "REALTY_"))},
        ),
    ),
)

AGENCY_TIMEZONE = ZoneInfo("America/Argentina/Buenos_Aires")

# =========================== - ===========================

def build_instruction(context: ReadonlyContext) -> str:
  """Builds the agent instruction, adding the agency summary and today's date.

  The model doesn't know the current date, so without this it invents one
  (it once booked "next Tuesday" in 2023).

  Args:
    context: ADK's read-only view of the session; its state holds the email
      saved after a successful booking.

  Returns:
    The static instruction plus an <agency> block (summary read from the
    knowledge base), a <visitor> block if the session already has the
    visitor's email, and a <today> block with the current date and time in
    the agency's timezone.
  """
  now = datetime.now(AGENCY_TIMEZONE)
  # An instruction function gets no "{email?}" substitution from ADK, so the
  # state is read here directly.
  email = context.state.get("email")
  visitor_block = (
      f"\n<visitor>\nThe visitor's email in this session is {email}. "
      "Use it for get_booking_details and handoff_to_human without asking for it again.\n</visitor>\n"
      if email
      else ""
  )
  # Set by the injection classifier callback; empty when the last message was normal.
  signal = context.state.get("handoff_signal")
  signal_block = (
      f"\n<handoff_signal>\n{HANDOFF_SIGNAL_NOTICES[signal]}\n</handoff_signal>\n"
      if signal in HANDOFF_SIGNAL_NOTICES
      else ""
  )
  # The model gets weekdays wrong when it works them out from one date (it
  # called Monday, October 12, 2026 "not a Monday"), so the code lists them.
  calendar = "\n".join(f"{now.date() + timedelta(days=offset):%A %Y-%m-%d}" for offset in range(1, 15))
  return (
      SYSTEM_PROMPT
      + "\n<agency>\n"
      + load_agency_summary()
      + "\n\nThis is only a summary. For hours, contact details, services,\n"
      + "commissions or FAQs, call get_agency_info.\n"
      + "</agency>\n"
      + visitor_block
      + signal_block
      + "\n<today>\n"
      + f"Now it is {now:%A %Y-%m-%d %H:00} in Buenos Aires.\n"
      + "The next 14 days:\n"
      + calendar
      + "\nTake weekdays and dates only from this calendar; never compute them yourself.\n"
      + "Resolve \"tomorrow\" or \"next Tuesday\" (the first such day after today) with it.\n"
      + "If the visitor's date and weekday don't match, say so using the calendar. Never guess the year.\n"
      + "</today>\n"
  )

# =========================== - ===========================

# --- Agent Definition ---

root_agent = Agent(
    name="realty_agent",
    model=model,
    instruction=build_instruction,
    tools=[get_agency_info, realty_db_toolset],
    before_model_callback=detect_injection_before_model,
    after_model_callback=stamp_completion_after_model,
    before_tool_callback=validate_email_before_tool,
    after_tool_callback=save_email_after_tool,
)