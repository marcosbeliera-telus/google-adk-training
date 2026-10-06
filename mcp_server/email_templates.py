"""Text of the emails the MCP server sends. Constants only, like realty_agent/prompts.py.

Placeholders are filled by mailer.py with str.format, so they must be spelled
exactly, and literal braces can't be used in the text:
  {first_name}     visitor's first name
  {property_type}  house, building, ph or land
  {location}       neighborhood of the property
  {date}           visit date in Buenos Aires time, YYYY-MM-DD
  {time}           visit time in Buenos Aires time, HH:MM
  {agency_name}    agency name (set in mailer.py)
"""

VISIT_CONFIRMATION_SUBJECT = "Your visit is booked: {date} at {time}"

VISIT_CONFIRMATION_BODY = """\
Hi {first_name},

Your visit is booked. Here are the details:

  Property: {property_type} in {location}
  Date: {date}
  Time: {time} (Buenos Aires time)

If you need to change or cancel it, please contact the agency.

See you soon,
{agency_name}
"""
