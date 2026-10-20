"""Sends the visit confirmation email over SMTP (Phase 11).

The text of the email lives in email_templates.py; this file fills it in and sends it.

Like server.py, this runs inside the MCP subprocess: no print() (stdout is the
JSON-RPC channel), only logging, which goes to stderr.

Settings come from the environment (.env):
  SMTP_HOST, SMTP_PORT, SMTP_FROM        required
  SMTP_USER, SMTP_PASSWORD               optional; the login is used only if the server offers it
STARTTLS is also used only if the server offers it.
Mailpit (local test server) needs no user or password: host localhost, port 1025.
"""

import logging
import os
import smtplib
from email.message import EmailMessage

from email_templates import VISIT_CONFIRMATION_BODY, VISIT_CONFIRMATION_SUBJECT

logger = logging.getLogger(__name__)

AGENCY_NAME = "Sur Norte Real Estate"

# =========================== - ===========================

def build_visit_email(
    to_email: str,
    first_name: str,
    last_name: str,
    phone: str,
    property_type: str,
    location: str,
    price: float,
    currency: str,
    area_m2: float,
    rooms: int,
    has_garage: bool,
    description: str,
    visit_datetime_local: str,
    sender: str,
) -> EmailMessage:
  """Fills the visit template.

  Args:
    to_email: The visitor's email.
    first_name: The visitor's first name.
    last_name: The visitor's last name.
    phone: The visitor's phone number.
    property_type: Type of the property (house, building, ph, land).
    location: Neighborhood of the property.
    price: The property's price.
    currency: The price's currency.
    area_m2: The property's area in square meters.
    rooms: Number of rooms.
    has_garage: Whether the property has a garage.
    description: The property's description; may be empty.
    visit_datetime_local: Visit in Buenos Aires time, "YYYY-MM-DD HH:MM".
    sender: Value of the From header.

  Returns:
    The message, ready to send.
  """
  date, time = visit_datetime_local.split(" ")
  values = {
      "first_name": first_name,
      "full_name": f"{first_name} {last_name}".strip(),
      "email": to_email,
      "phone": phone,
      "property_type": property_type,
      "location": location,
      "price": f"{price:,.0f} {currency}",
      "area_m2": f"{area_m2:g}",
      "rooms": rooms,
      "garage": "yes" if has_garage else "no",
      "date": date,
      "time": time,
      "agency_name": AGENCY_NAME,
  }
  # The description is optional: its line is left out when the property has none.
  values["description_line"] = f"  Description: {description.strip()}\n" if description.strip() else ""
  message = EmailMessage()
  message["Subject"] = VISIT_CONFIRMATION_SUBJECT.format(**values)
  message["From"] = sender
  message["To"] = to_email
  message.set_content(VISIT_CONFIRMATION_BODY.format(**values))
  return message

# =========================== - ===========================

def send_visit_email(
    to_email: str,
    first_name: str,
    last_name: str,
    phone: str,
    property_type: str,
    location: str,
    price: float,
    currency: str,
    area_m2: float,
    rooms: int,
    has_garage: bool,
    description: str,
    visit_datetime_local: str,
) -> bool:
  """Sends the visit confirmation email, without ever raising.

  A mail problem must not undo a booking that is already saved, so every
  failure is logged and reported as False.

  Args:
    to_email: The visitor's email.
    first_name: The visitor's first name.
    last_name: The visitor's last name.
    phone: The visitor's phone number.
    property_type: Type of the property (house, building, ph, land).
    location: Neighborhood of the property.
    price: The property's price.
    currency: The price's currency.
    area_m2: The property's area in square meters.
    rooms: Number of rooms.
    has_garage: Whether the property has a garage.
    description: The property's description; may be empty.
    visit_datetime_local: Visit in Buenos Aires time, "YYYY-MM-DD HH:MM".

  Returns:
    True if the SMTP server accepted the message, False otherwise (including
    when the SMTP settings are missing).
  """
  host = os.environ.get("SMTP_HOST")
  port = os.environ.get("SMTP_PORT")
  sender = os.environ.get("SMTP_FROM")
  if not (host and port and sender):
    logger.warning("SMTP_HOST, SMTP_PORT or SMTP_FROM is not set; visit email not sent.")
    return False

  user = os.environ.get("SMTP_USER")
  password = os.environ.get("SMTP_PASSWORD", "")
  try:
    message = build_visit_email(
        to_email, first_name, last_name, phone, property_type, location, price, currency,
        area_m2, rooms, has_garage, description, visit_datetime_local, sender)
    with smtplib.SMTP(host, int(port), timeout=10) as smtp:
      # Use TLS and login only when the server offers them: Gmail or Resend do,
      # Mailpit doesn't, even if SMTP_USER is set in .env.
      smtp.ehlo()
      if smtp.has_extn("starttls"):
        smtp.starttls()
        smtp.ehlo()
      if user and smtp.has_extn("auth"):
        smtp.login(user, password)
      smtp.send_message(message)
  except Exception:
    logger.warning("Could not send the visit email.", exc_info=True)
    return False
  return True