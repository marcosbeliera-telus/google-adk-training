# Roadmap: Realty Agent

Each phase has: **goal → concepts → steps → checkpoint ✅**. Claude implements each step and Marcos approves it before moving on.
The data model, tools and business rules are in the [README](README.md).

**Current phase: 2**

---

## Phase 0: Environment
- **Goal**: have Python 3.11+, ADK installed and the Fuel iX key validated.
- **Concepts**: virtual environments, `pip`, environment variables.
- **Steps**:
  - [x] Create the virtual environment with `python3.12 -m venv .venv` and activate it.
  - [x] Install `google-adk` and `mcp` with `pip`, and generate `requirements.txt` (`pip freeze > requirements.txt`).
  - [x] Find the **base URL** (`https://api.fuelix.ai/v1`) and the available **models** in the Fuel iX portal (chosen: `gpt-4o-mini`).
  - [x] Test the key with `curl` against `<base_url>/models`.
- ✅ `adk --version` works and the `curl` returns 200.

## Phase 1: Hello agent
- **Goal**: have a minimal agent that replies in the ADK UI.
- **Concepts**: `LlmAgent`, `instruction`, `root_agent`, how `adk web` discovers agents, `BaseLlm` (the class you inherit from to connect a non-Gemini model), Session/Runner.
- **Steps**:
  - [x] Create `.env` at the root with `FUELIX_API_KEY`, `FUELIX_BASE_URL` and `FUELIX_MODEL`.
  - [x] Define `root_agent` in `agent.py` using `FuelIXLlm` (`realty_agent/fuelix_llm.py`), a custom connector that inherits from `BaseLlm` and calls Fuel iX's `/v1/chat/completions` directly with `httpx` (scope: plain text, no tool calling or streaming).
  - [x] Run `adk web` from the root, and also `adk run realty_agent`.
- ✅ The agent greets you at `http://localhost:8000`.
- 🤔 Why is `adk web` run from the agent's *parent* folder?

## Phase 2: Local tool `get_agency_info`
- **Goal**: let the LLM decide on its own when to call a Python function.
- **Concepts**: function calling; the signature, type hints and docstring form the tool's schema; returning a `dict` with `status`.
- **Steps**:
  - [x] Write `knowledge_base/agency_info.txt` with name, address, hours, contact, services and FAQ.
  - [x] Implement `get_agency_info()` in `tools.py` and register it on the agent (includes adding tool calling to `FuelIXLlm`).
  - [ ] Check the events tab in `adk web`: the `function_call` and the `function_response`.
- ✅ "What time do you open?" triggers the tool and the reply comes from the `.txt` file.
- 🤔 What happens if the user asks something that isn't in the file?

## Phase 3: Database
- **Goal**: have a SQLite database with the 3 tables and sample data.
- **Concepts**: PK/FK, `PRAGMA foreign_keys = ON`, `CHECK` as an ENUM replacement, `UNIQUE`, dates in ISO 8601.
- **Steps**:
  - [ ] Write `data/schema.sql` with `properties`, `leads` and `bookings`.
  - [ ] Write `data/seed.py` to create `data/realty.db` with about 20–30 varied properties (types, areas, statuses) and a few leads and bookings.
- ✅ With `sqlite3 data/realty.db` you can list the `available` properties in an area.
- 🤔 What happens if you insert a booking with a `lead_id` that doesn't exist? What if you don't enable `foreign_keys`?

## Phase 4: MCP server (read-only)
- **Goal**: expose the database as MCP tools, independent of ADK.
- **Concepts**: what MCP is (client/server, tools), stdio transport, `FastMCP` and `@mcp.tool()`.
- **Steps**:
  - [ ] Create `mcp_server/server.py` with `search_properties(...)` (optional filters) and `get_property(property_id)`.
  - [ ] Test it with `npx @modelcontextprotocol/inspector python mcp_server/server.py`.
- ✅ The Inspector lists the tools and returns properties.
- 🤔 Why can't a stdio MCP server use `print()` for logging?

## Phase 5: Connect MCP to the agent
- **Goal**: have the agent use the MCP tools.
- **Concepts**: `MCPToolset`, `StdioConnectionParams`, `tool_filter`, the subprocess lifecycle.
- **Steps**:
  - [ ] Add an `MCPToolset` to the agent that launches `server.py` (with an absolute path).
  - [ ] Adjust the `instruction` so it presents properties clearly.
- ✅ "What houses with a garage are there in Palermo?" uses `search_properties`.

## Phase 6: Leads and session state
- **Goal**: register and identify the user.
- **Concepts**: `session.state`, `tool_context.state`, `after_tool_callback`, `{lead_id?}` placeholders in the `instruction`.
- **Steps**:
  - [ ] Add `register_lead(...)` and `get_lead(email)` to the MCP server.
  - [ ] Write an `after_tool_callback` that stores `lead_id` in the state when either of those two tools succeeds.
- ✅ After registering, "what info do you have on me?" replies without asking for the email again. The state is visible in `adk web`.
- 🤔 Why store `lead_id` in the state instead of trusting the LLM to remember it?

## Phase 7: Booking visits (conditional rule)
- **Goal**: make it impossible to book a visit without being registered.
- **Concepts**: `before_tool_callback`, blocking a tool by returning a `dict`, modifying the args, server-side validations.
- **Steps**:
  - [ ] Add `book_visit(lead_id, property_id, visit_datetime)` to the MCP server, with these validations: the property is `available`, the date is in the future and within business hours, and the slot isn't already booked.
  - [ ] Write a `before_tool_callback` that blocks `book_visit` when there's no `state["lead_id"]`, and injects it into the args when there is.
- ✅ If you try to book without registering, the bot asks for your details first. Once registered, the booking is created.
- 🤔 If the callback already blocks it, why also validate on the server?

## Phase 8: Read-only text-to-SQL
- **Goal**: answer free-form questions about properties ("average price per m² in Belgrano").
- **Concepts**: text-to-SQL, prompting with the schema, defense in depth.
- **Steps**:
  - [ ] Add `describe_properties_schema()` and `run_select(query)` to the server, with a `mode=ro` connection and a default `LIMIT`.
  - [ ] In the `before_tool_callback`, allow `run_select` only if it's a single `SELECT` on `properties`.
- ✅ Free-form questions work. "Show me all the leads' emails" is refused.
- 🤔 When does a typed tool make more sense than text-to-SQL?

## Phase 9: Evaluation
- **Goal**: measure the agent in a repeatable way.
- **Concepts**: evalsets, `tool_trajectory_avg_score` vs `response_match_score`, thresholds.
- **Steps**:
  - [ ] Build cases for: search, agency info, register and book, booking without registration (must be refused), and SQL over leads (must be refused).
  - [ ] Run `adk eval realty_agent evals/realty.evalset.json`.
- ✅ The evaluation passes the thresholds.

## Phase 10: Extras (optional)
- [ ] Multi-agent: a receptionist that delegates to a `property_search_agent` and a `booking_agent`.
- [ ] `adk api_server` with a minimal client.
- [ ] Cancel or reschedule visits (`cancel_booking`).
- [ ] Deploy with `adk deploy cloud_run`.
