from pathlib import Path

AGENCY_INFO_PATH = (
    Path(__file__).resolve().parent.parent / "knowledge_base" / "agency_info.txt"
)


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