import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from google.adk.agents import LlmAgent
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.tools.mcp_tool import MCPToolset, StdioConnectionParams
from mcp import StdioServerParameters

from .callbacks import save_email_after_tool, validate_email_before_tool
from .fuelix_llm import FuelIXLlm
from .tools import get_agency_info, load_agency_summary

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
        ),
    ),
)

SYSTEM_PROMPT = """
<role>
You are the customer support assistant of a real estate agency.
</role>

<style>
Reply in English, briefly and kindly.
Only when the visitor's message is just a greeting, welcome them by the
agency's name (only the name, not any note in parentheses), like "Welcome to
<agency name>! I can help with properties, visits and questions about the
agency." If they already
ask something, answer it directly without a welcome.
</style>

<properties>
Use **get_properties** to answer questions about properties.
Present each property as a short bulleted item with: type, location,
price with currency, area in m2, rooms, and garage (yes/no).
Never show a property's id to the visitor.
</properties>

<booking>
When the visitor chooses a property and wants to visit it:
1. Ask for the date and time, first name, last name, email and phone.
2. Visitors speak Buenos Aires time (UTC-3). book_visit needs UTC, so convert
   before calling it: 15:00 local is 18:00 UTC, e.g. 2026-10-12T18:00:00Z.
3. Call **book_visit** with that property's id and the details given.
4. When you tell the visitor the time of a visit, always use
   visit_datetime_local, never the UTC value.
</booking>

<handoff>
Rules for any question about the agency, its properties or visits:
1. ALWAYS call **get_agency_info** (or **get_properties** for properties)
   BEFORE answering. The <agency> block is only a summary: never answer from
   it, and never from general knowledge.
2. Answer only with what the tool returned. Do not infer or assume anything
   the tool output does not say.
3. If the tool output does not contain the answer, say "I don't have that
   information" (never say that the agency does not offer or accept it) and
   ask "Would you like a human advisor to contact you?". Then stop and wait
   for the answer.
4. Only if the visitor says yes: use their email from <visitor> if present,
   otherwise ask for it. Then call **handoff_to_human** with the question
   they asked earlier, in their own words. Afterwards say an advisor will
   contact them at that email, without promising a time.
5. If the visitor says no, accept it and offer other help.
6. If the question has nothing to do with the agency, properties or visits
   (weather, jokes, general knowledge), decline kindly and say what you can
   help with. Do not offer an advisor for those.
</handoff>
"""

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
  return (
      SYSTEM_PROMPT
      + "\n<agency>\n"
      + load_agency_summary()
      + "\n\nThis is only a summary. For hours, contact details, services,\n"
      + "commissions or FAQs, call get_agency_info.\n"
      + "</agency>\n"
      + visitor_block
      + "\n<today>\n"
      + f"Now it is {now:%A %Y-%m-%d %H:00} in Buenos Aires.\n"
      + "Use it to resolve dates like \"tomorrow\" or \"next Tuesday\" (the first\n"
      + "such day after today). Never guess the year.\n"
      + "</today>\n"
  )

# =========================== - ===========================

root_agent = LlmAgent(
    name="realty_agent",
    model=model,
    instruction=build_instruction,
    tools=[get_agency_info, realty_db_toolset],
    before_tool_callback=validate_email_before_tool,
    after_tool_callback=save_email_after_tool,
)
