import os

from dotenv import load_dotenv
from google.adk.agents import LlmAgent

from .fuelix_llm import FuelIXLlm
from .tools import get_agency_info

# Phase 1: load FUELIX_* vars from the project's .env (root folder).
# ADK also auto-loads it, but we keep this as a safety net for non-adk runs.
load_dotenv()

model = FuelIXLlm(
    model=os.environ["FUELIX_MODEL"],
    api_base=os.environ["FUELIX_BASE_URL"],
    api_key=os.environ["FUELIX_API_KEY"],
)

root_agent = LlmAgent(
    name="realty_agent",
    model=model,
    instruction=(
        "You are the customer support assistant of a real estate agency. "
        "Reply in English, briefly and kindly."
    ),
    # Phase 5: add the MCPToolset (search_properties, get_property, etc.)
    tools=[get_agency_info],
)
