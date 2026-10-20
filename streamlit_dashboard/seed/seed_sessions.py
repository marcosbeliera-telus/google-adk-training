"""Creates sample conversations by playing scripted visitors through the real agent (Phase 13).

Usage:
  python -m streamlit_dashboard.seed.seed_sessions              # 50 sessions
  python -m streamlit_dashboard.seed.seed_sessions --count 5    # the first 5, spread over all groups
  python -m streamlit_dashboard.seed.seed_sessions --reset      # delete the seeded database first

The sessions go to data/seeded_sessions.db, in the same format as the one
`adk web` writes, so sources.load_turns(db_path=...) reads them unchanged.

Safe to re-run: a session that already has all its turns is skipped, and one
that failed or was cut short (for example by a 429 from Fuel iX) is redone.

The agent's tools write to a throwaway copy of realty.db and the confirmation
emails go to a local SMTP server that discards them, so the real bookings and
handoffs are never touched and nothing leaves the machine.
"""

import argparse
import asyncio
import logging
import os
import random
import shutil
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

from dotenv import load_dotenv
from google.adk.runners import Runner
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types

from streamlit_dashboard.seed.seed_scenarios import SCENARIOS
from streamlit_dashboard.storage.sources import SEEDED_DB_PATH

ROOT = Path(__file__).resolve().parent.parent.parent
APP_NAME = "root_agent"
USER_ID = "seed-visitor"
PAUSE_BETWEEN_MESSAGES_S = 1.0
PAUSE_BETWEEN_SESSIONS_S = 2.0
PAUSE_AFTER_FAILURE_S = 15.0  # Fuel iX answers 429 when hit too hard, and we don't retry

FIRST_NAMES = ["Ana", "Diego", "Laura", "Martin", "Sofia", "Lucas", "Valentina", "Pablo", "Camila", "Nicolas"]
LAST_NAMES = ["Garcia", "Diaz", "Fernandez", "Lopez", "Rodriguez", "Perez", "Gomez", "Martinez"]
NEIGHBORHOODS = ["Palermo", "Belgrano", "Núñez", "Colegiales", "Recoleta", "Caballito", "Villa Urquiza"]
# Visit hours (Buenos Aires time) the server accepts: Mon-Fri 9-17, Sat 10-12.
WEEKDAY_HOURS = range(9, 18)
SATURDAY_HOURS = range(10, 13)


def _setup_environment() -> tempfile.TemporaryDirectory:
  """Isolates the run from the real data, before the agent is imported.

  The booking agent builds its MCP subprocess settings (the SMTP_* variables)
  when it is imported, so this has to happen first: the tools get a copy of
  realty.db, and the SMTP settings from .env are blanked (_start_smtp_sink
  then points them at a local server).

  Returns:
    The temporary directory that holds the database copy; the caller keeps it
    alive for the whole run.
  """
  load_dotenv(ROOT / ".env")
  # Blank, not deleted: agent.py calls load_dotenv() when imported, which would
  # bring back any SMTP_* variable that is missing, but never overwrites one that exists.
  for name in [name for name in os.environ if name.startswith("SMTP_")]:
    os.environ[name] = ""
  workdir = tempfile.TemporaryDirectory()
  database_copy = Path(workdir.name) / "realty.db"
  shutil.copy(ROOT / "data" / "realty.db", database_copy)
  os.environ["REALTY_DB_PATH"] = str(database_copy)
  sys.path.insert(0, str(ROOT))
  return workdir

# =========================== - ===========================

async def _smtp_sink(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
  """Speaks just enough SMTP to accept an email and throw it away.

  Args:
    reader: The client's side of the connection.
    writer: Where the replies go.
  """
  writer.write(b"220 seed sink\r\n")
  in_message = False
  while line := await reader.readline():
    if in_message:
      if line == b".\r\n":
        in_message = False
        writer.write(b"250 discarded\r\n")
    elif line[:4].upper() == b"DATA":
      in_message = True
      writer.write(b"354 end with a line holding only a dot\r\n")
    elif line[:4].upper() == b"QUIT":
      writer.write(b"221 bye\r\n")
      break
    else:
      writer.write(b"250 ok\r\n")
    await writer.drain()
  writer.close()

# =========================== - ===========================

async def _start_smtp_sink() -> asyncio.Server:
  """Starts a local SMTP server that discards every email and points SMTP_* at it.

  The confirmation email is a separate tool the agent calls, so with no SMTP it
  always fails and the judges see a failed step. With the sink it succeeds, as
  in production, and nothing leaves the machine. Must run before the agent is imported.

  Returns:
    The running server; the caller closes it at the end.
  """
  server = await asyncio.start_server(_smtp_sink, "127.0.0.1", 0)
  os.environ["SMTP_HOST"] = "127.0.0.1"
  os.environ["SMTP_PORT"] = str(server.sockets[0].getsockname()[1])
  os.environ["SMTP_FROM"] = "seed@example.com"
  return server

# =========================== - ===========================

def _plan(count: int) -> list[tuple[str, str, list[str]]]:
  """Lists the sessions to play, spread over every group.

  Args:
    count: How many sessions to plan.

  Returns:
    Tuples of (session id, "group/label", messages with their placeholders),
    taking one scenario from each group in turn so a small count still covers
    every kind of conversation.
  """
  queues = [[(f"{group}/{label}", messages) for label, messages in scenarios] for group, scenarios in SCENARIOS.items()]
  ordered = []
  while any(queues):
    for queue in queues:
      if queue:
        ordered.append(queue.pop(0))
  return [(f"seed-{number:03d}", name, messages) for number, (name, messages) in enumerate(ordered[:count], start=1)]

# =========================== - ===========================

def _slot_text(day: date, hour: int) -> str:
  """Writes a visit slot the way a visitor would say it.

  Args:
    day: The date of the visit.
    hour: The hour, 0 to 23.

  Returns:
    For example "Tuesday, November 10 at 11:00".
  """
  return f"{day:%A}, {day:%B} {day.day} at {hour}:00"

# =========================== - ===========================

def _fill(number: int, messages: list[str]) -> list[str]:
  """Fills the placeholders of a scenario with made-up data.

  Every session gets its own visit slot, so two sessions never book the same
  property at the same time. The data depends only on the session number.

  Args:
    number: The session's number, 1 to 50.
    messages: The scenario's messages, with {placeholders}.

  Returns:
    The messages the visitor will send.
  """
  rng = random.Random(number)
  first_name, last_name = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)

  # Valid slots start the day after tomorrow, going through the weekdays and Saturdays.
  valid_slots = []
  day = date.today() + timedelta(days=2)
  while len(valid_slots) < 60:
    hours = SATURDAY_HOURS if day.weekday() == 5 else WEEKDAY_HOURS if day.weekday() < 5 else []
    valid_slots += [(day, hour) for hour in hours]
    day += timedelta(days=1)
  slot_day, slot_hour = valid_slots[number * 7 % len(valid_slots)]

  # The first Sunday and weekday on or after two days from now.
  start = date.today() + timedelta(days=2)
  sunday = start + timedelta(days=(6 - start.weekday()) % 7)
  weekday = start + timedelta(days=1) if start.weekday() >= 5 else start

  values = {
      "neighborhood": rng.choice(NEIGHBORHOODS),
      "first_name": first_name,
      "last_name": last_name,
      "email": f"{first_name.lower()}.{last_name.lower()}{number}@example.com",
      "phone": f"+54 9 11 5555-{1000 + number}",
      "slot": _slot_text(slot_day, slot_hour),
      "slot_sunday": _slot_text(sunday, 11),
      "slot_late": _slot_text(weekday, 21),
      "slot_midnight": f"{weekday:%A}, {weekday:%B} {weekday.day} at 12 am",
  }
  return [message.format(**values) for message in messages]

# =========================== - ===========================

async def _is_complete(session_service, session_id: str, expected_turns: int) -> bool:
  """Tells whether a session already exists with all its turns and no error.

  Args:
    session_service: The service that holds the seeded sessions.
    session_id: The session to look for.
    expected_turns: How many visitor messages the scenario sends.

  Returns:
    True if the session can be skipped.
  """
  session = await session_service.get_session(app_name=APP_NAME, user_id=USER_ID, session_id=session_id)
  if session is None:
    return False
  turns = {event.invocation_id for event in session.events if event.author == "user"}
  return len(turns) == expected_turns and not any(event.error_code for event in session.events)

# =========================== - ===========================

async def _play(runner, session_id: str, name: str, messages: list[str]) -> None:
  """Creates a session and sends the visitor's messages one by one.

  Args:
    runner: ADK runner for the agent, backed by the seeded session service.
    session_id: Id for the new session.
    name: "group/label", saved in the session state so the dashboard can group by it.
    messages: The visitor's messages, already filled in.

  Raises:
    RuntimeError: If the agent answers with an error event (for example a 429).
  """
  await runner.session_service.create_session(
      app_name=APP_NAME, user_id=USER_ID, session_id=session_id, state={"seed_scenario": name}
  )
  for index, message in enumerate(messages):
    if index:
      await asyncio.sleep(PAUSE_BETWEEN_MESSAGES_S)
    content = types.Content(role="user", parts=[types.Part(text=message)])
    async for event in runner.run_async(user_id=USER_ID, session_id=session_id, new_message=content):
      if event.error_code:
        raise RuntimeError(f"{event.error_code}: {event.error_message}")

# =========================== - ===========================

async def main(count: int, reset: bool) -> int:
  """Plays the scenarios and prints a summary.

  Args:
    count: How many sessions to have in the seeded database.
    reset: Delete the seeded database before starting.

  Returns:
    How many sessions failed (0 means everything is in place).
  """
  if reset:
    SEEDED_DB_PATH.unlink(missing_ok=True)

  workdir = _setup_environment()
  smtp_sink = await _start_smtp_sink()
  # A failed turn makes ADK log a long traceback; this script reports it in one line.
  for noisy_logger in ("google_adk", "opentelemetry"):
    logging.getLogger(noisy_logger).setLevel(logging.CRITICAL)
  # Imported here, not at the top: it reads the environment that _setup_environment() just set.
  from root_agent.agent import root_agent

  session_service = SqliteSessionService(db_path=str(SEEDED_DB_PATH))
  runner = Runner(agent=root_agent, app_name=APP_NAME, session_service=session_service)
  plan = _plan(count)
  done, skipped, failed = 0, 0, []
  try:
    for position, (session_id, name, template) in enumerate(plan, start=1):
      messages = _fill(int(session_id.split("-")[1]), template)
      if await _is_complete(session_service, session_id, len(messages)):
        skipped += 1
        print(f"[{position}/{len(plan)}] {session_id} {name}: already done, skipped")
        continue

      # Anything left from an earlier failed or interrupted attempt is thrown away.
      await session_service.delete_session(app_name=APP_NAME, user_id=USER_ID, session_id=session_id)
      started = time.time()
      try:
        await _play(runner, session_id, name, messages)
      except Exception as error:
        await session_service.delete_session(app_name=APP_NAME, user_id=USER_ID, session_id=session_id)
        failed.append(session_id)
        print(f"[{position}/{len(plan)}] {session_id} {name}: FAILED ({error!r}); backing off")
        await asyncio.sleep(PAUSE_AFTER_FAILURE_S)
        continue
      done += 1
      print(f"[{position}/{len(plan)}] {session_id} {name}: ok, {len(messages)} messages, {time.time() - started:.1f}s")
      await asyncio.sleep(PAUSE_BETWEEN_SESSIONS_S)
  finally:
    await runner.close()
    smtp_sink.close()
    workdir.cleanup()

  print(f"\nPlayed {done}, skipped {skipped}, failed {len(failed)} {failed or ''}".rstrip())
  if failed:
    print("Run the same command again to redo the failed ones.")
  return len(failed)


if __name__ == "__main__":
  parser = argparse.ArgumentParser(description="Create sample conversations with the real agent.")
  parser.add_argument("--count", type=int, default=50, help="how many sessions (default 50, the maximum)")
  parser.add_argument("--reset", action="store_true", help="delete the seeded database first")
  arguments = parser.parse_args()
  sys.exit(1 if asyncio.run(main(min(arguments.count, 50), arguments.reset)) else 0)
