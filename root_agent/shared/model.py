"""The Fuel iX model instance that the three agents share."""

import os  # reads the FUELIX_* settings from the environment
from dotenv import load_dotenv  # loads .env when running outside adk
from .fuelix_llm import FuelIXLlm  # our custom Fuel iX model connector

# ADK also auto-loads it, but we keep this as a safety net for non-adk runs.
load_dotenv()

model = FuelIXLlm(
    model=os.environ["FUELIX_MODEL"],
    api_base=os.environ["FUELIX_BASE_URL"],
    api_key=os.environ["FUELIX_API_KEY"],
)
