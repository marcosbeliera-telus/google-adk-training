from pathlib import Path

AGENCY_INFO_PATH = (
    Path(__file__).resolve().parent.parent / "knowledge_base" / "agency_info.txt"
) ## ./knowledge_base/agency_info.txt


def get_agency_info() -> dict:
  """Returns general information about the real estate agency.

  Use this tool whenever the user asks about the agency itself: office
  address, contact details, office hours, property visit hours, areas
  covered, services, commissions, or any frequently asked question.
  Do not use it to search for properties.

  Returns:
    Dict with status "success" and the full agency info text, or status
    "error" and a message if the file can't be read.
  """
  try:
    info = AGENCY_INFO_PATH.read_text(encoding="utf-8")
  except OSError as error:
    return {"status": "error", "message": f"Agency info not available: {error}"}
  return {"status": "success", "agency_info": info}

# =========================== - ===========================

def load_agency_summary() -> str:
  """Reads the short, always-on summary of the agency from the knowledge base.

  Not an ADK tool: the agent's instruction includes it so the model knows
  the agency's name, what it sells and where, even before calling
  get_agency_info for details. Same file, so there is one source of truth.

  Returns:
    The title line plus the "ABOUT US" and "AREAS WE COVER" sections, or an
    empty string if the file can't be read.
  """
  try:
    text = AGENCY_INFO_PATH.read_text(encoding="utf-8")
  except OSError:
    return ""

  # Sections are blocks separated by a blank line; the first line of each
  # block is its heading, and the very first block is the agency's title.
  blocks = [block.strip() for block in text.split("\n\n") if block.strip()]
  wanted = ("ABOUT US", "AREAS WE COVER")
  kept = [blocks[0]] + [b for b in blocks[1:] if b.splitlines()[0] in wanted]
  return "\n\n".join(kept)
