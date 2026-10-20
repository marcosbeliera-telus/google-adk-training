"""MCP server that sends the visit confirmation email (stdio transport).

Runs as a subprocess launched by the booking agent. Never write to
stdout directly (no print()) — stdout is the JSON-RPC channel for the
stdio transport, and any stray text there corrupts the protocol framing.
If logging is ever needed, it must go to stderr instead.

-  send_visit_confirmation (the only tool; the SMTP settings come from the environment).

The database tools are plain ADK function tools in root_agent/sub_agents/.
"""

from mcp.server.mcpserver import MCPServer

from mailer import send_visit_email

mcp = MCPServer(name="realty-mail")

# =========================== - ===========================

@mcp.tool()
def send_visit_confirmation(
    to_email: str,
    first_name: str,
    visit_datetime_local: str,
    last_name: str = "",
    phone: str = "",
    property_type: str = "",
    location: str = "",
    price: float = 0,
    currency: str = "USD",
    area_m2: float = 0,
    rooms: int = 0,
    has_garage: bool = False,
    description: str = "",
) -> dict:
  """Emails the visitor the confirmation of a visit that was just booked.

  Use this once, right after book_visit returned success, with the details of
  that booking (the property's, and the visitor's name and phone). The email always goes to the visitor of the last booking, so
  never use it for anything else.

  Args:
    to_email: The visitor's email, as in the booking.
    first_name: The visitor's first name.
    visit_datetime_local: The visit in Buenos Aires time, "YYYY-MM-DD HH:MM"
      (the booking's visit_datetime_local).
    last_name: The visitor's last name.
    phone: The visitor's phone number.
    property_type: Type of the property (house, building, ph, land).
    location: Neighborhood of the property.
    price: The property's price.
    currency: The price's currency.
    area_m2: The property's area in square meters.
    rooms: Number of rooms.
    has_garage: Whether the property has a garage.
    description: The property's description, if it has one.

  Returns:
    Dict with status "success" if the email was sent, or status "error" and a
    message if it wasn't (the booking itself is not affected).
  """
  if send_visit_email(
      to_email=to_email, first_name=first_name, last_name=last_name, phone=phone,
      property_type=property_type, location=location, price=price, currency=currency,
      area_m2=area_m2, rooms=rooms, has_garage=has_garage, description=description,
      visit_datetime_local=visit_datetime_local):
    return {"status": "success", "message": f"Confirmation email sent to {to_email}."}
  return {"status": "error", "message": "The confirmation email could not be sent."}

# =========================== - ===========================

if __name__ == "__main__":
  mcp.run(transport="stdio")
