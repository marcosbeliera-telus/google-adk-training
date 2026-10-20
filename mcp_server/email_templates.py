"""Text of the emails the MCP server sends. Constants only, like root_agent/prompt.py.

Placeholders are filled by mailer.py with str.format, so they must be spelled
exactly, and literal braces can't be used in the text:
  {first_name}     visitor's first name
  {full_name}      visitor's first and last name
  {email}          visitor's email
  {phone}          visitor's phone number
  {property_type}  house, building, ph or land
  {location}       neighborhood of the property
  {price}          price with currency, e.g. "150,682 USD"
  {area_m2}        area in square meters
  {rooms}          number of rooms
  {garage}         "yes" or "no"
  {description_line}  the "  Description: ..." line, or empty if the property has none
  {date}           visit date in Buenos Aires time, YYYY-MM-DD
  {time}           visit time in Buenos Aires time, HH:MM
  {agency_name}    agency name (set in mailer.py)
"""

VISIT_CONFIRMATION_SUBJECT = "Your visit is booked: {date} at {time}"

VISIT_CONFIRMATION_BODY = """\
Hi {first_name},

Your visit is booked. Here are the details:

Visit
  Date: {date}
  Time: {time} (Buenos Aires time)

Property
  Type: {property_type} in {location}
  Price: {price}
  Area: {area_m2} m2
  Rooms: {rooms}
  Garage: {garage}
{description_line}
Booked by
  Name: {full_name}
  Phone: {phone}
  Email: {email}

If you need to change or cancel it, please contact the agency.

See you soon,
{agency_name}
"""
