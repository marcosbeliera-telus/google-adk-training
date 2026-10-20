# Planning: Realty Agent (real estate chatbot with Google ADK)

Log of the steps done so far. The full detail of each decision lives in the session log inside `CLAUDE.md`; this is a quick-read summary.

## 1) Initial project definition
- An educational mini-project with Google ADK was proposed.
- The docs structure was set up: `CLAUDE.md`, `ROADMAP.md`, `rules/` (later merged into `CLAUDE.md`).
- A GitHub Project board was created to track phases as issues.

## 2) Domain pivot
- The project moved from "customers/e-commerce" to a customer-support chatbot for a real estate agency.
- The 3 tables of the data model were defined: `properties`, `leads`, `bookings`.
- Rule set: code and names in English.
- The README was rewritten with the architecture (Mermaid diagrams) and the ROADMAP with phases 0 to 10.
- The agent folder was renamed to `realty_agent/` and `sub_agents/` was removed (kept as an optional future extra; Phase 12 brought it back).
- GitHub: the issues from the previous domain were closed as "not planned" and new ones were created, one per phase.

## 3) Working mode change
- Moved from "teacher mode" (Claude only explains, Marcos writes the code) to "Claude implements step by step, Marcos reviews and approves each one".
- `rules/` was removed and its content merged into `CLAUDE.md` (working mode, conventions, session log).
- Switched from `uv` to `venv` + `pip` (`requirements.txt`).

## 4) Phase 0: Environment
- Virtual environment (`.venv`) created with Python 3.12.
- Required dependencies installed (`google-adk`, `mcp`) and `requirements.txt` generated.
- Fuel iX base URL confirmed: `https://api.fuelix.ai/v1` (OpenAI-compatible API, auth via the `Authorization: Bearer` header).
- `.env` created at the project root with `FUELIX_API_KEY`, `FUELIX_BASE_URL` and `FUELIX_MODEL`.
- Security incidents: an API key was exposed twice while checking `.env` with careless commands (`grep`/`cat`). Both keys were flagged as compromised and regenerated. Since then, any check on `.env` is done by format and length, never printing the full value.
- Chosen model: `gpt-4o-mini` (confirmed against the real Fuel iX account via `/v1/models`).

## 5) Phase 1: Hello agent
- `root_agent` uses `FuelIXLlm` (`root_agent/shared/fuelix_llm.py`), our own connector that inherits from `BaseLlm` and calls Fuel iX's `/v1/chat/completions` directly with `httpx`.
- Connector scope at that point: plain text only, no tool calling or streaming. Phase 2 extends it to support tools.
- The connector maps Fuel iX token usage to ADK's `usage_metadata`, and every method has a docstring (see `.claude/rules/code_format.md`).
- Tested end-to-end: `adk web` starts, the agent replies in Spanish, and the log confirms the call reached Fuel iX (`modelVersion: gpt-4o-mini-2024-07-18`).

## 6) Phase 2: Local tool `get_agency_info`
- `knowledge_base/agency_info.txt` written with fictional agency data (hours, contact, visit hours, services, FAQ).
- `get_agency_info()` in `root_agent/tools.py` returns the whole file.
- `FuelIXLlm` extended with tool calling: ADK tool declarations are sent as OpenAI `tools`, and `tool_calls` come back as ADK `function_call` parts.
- The agent's instruction and replies moved to English.

## 7) Phase 3: Database
- `data/schema.sql`: `properties`, `leads`, `bookings`. UUID ids stored as `TEXT`, `CHECK` instead of ENUM, `UNIQUE(property_id, visit_datetime)`, `created_at` as `DATE` with `CURRENT_TIMESTAMP` (UTC) on `properties` and `leads`.
- `data/seed.py` rebuilds `data/realty.db` from scratch with random sample data. It's a manual step, never run by the agent.
- Lesson: `PRAGMA foreign_keys = ON` is per connection, not stored in the `.db` file.

## 8) Phase 4: MCP server
- `mcp_server/server.py` with `search_properties` and `get_property`, read-only connection (`mode=ro`), parameterized queries, `LIMIT 20`.
- `mcp` 2.x renamed `FastMCP` to `MCPServer`; docs were updated.
- Tested with the MCP Inspector (`tools/list` and `tools/call`).

## 9) Phase 5: MCP connected to the agent
- `MCPToolset` in `root_agent/sub_agents/booking/agent.py` launches `server.py` as a subprocess (`sys.executable` + absolute path).
- The agent mixes the local tool and the MCP tools transparently.

## 10) Scope decisions
- The project targets 5 queries (see `ROADMAP.md`, "Target queries"):
  1. Agency question answered from the knowledge base.
  2. Properties in a given area.
  3. Booking a visit: the bot asks for name, email and phone, then calls `book_visit`.
  4. "What are the details of my visit?": only if the email matches a booking (email format checked by a `before_tool_callback` first).
  5. A question outside the knowledge base/database: the bot offers a human advisor and calls `handoff_to_agent`.
- Visitors are identified by email only (no DNI).
- Read-only text-to-SQL (old Phase 8) was dropped at this point, then brought back as `get_properties` (see section 12). Evaluation is now Phase 8 and Extras Phase 9.

## 11) Schema redesign: `leads` table dropped
- The `leads` table was removed. A visitor's contact data (`first_name`, `last_name`, `email`, `phone`) now lives directly on the booking row instead of a separate registration step.
- New `handoffs` table (`id`, `email`, `question`, `status`, `created_at`) to back `handoff_to_agent`: when the agent can't answer a question from the knowledge base or the database, it asks for the user's email and logs the question for a human advisor.
- Typed tools: `book_visit`, `get_booking_details(email)`, `handoff_to_agent(email, question)`.
- Phase 3 (Database) was reopened to apply the new schema; ROADMAP phases 6 and 7 were rewritten around booking + session state and the handoff, respectively.

## 12) Properties search and evaluation metrics
- `search_properties` and `get_property` were replaced by `get_properties(sql)`: the LLM writes a `SELECT`. Guardrails live in the server: a read-only connection, a SQLite authorizer that only allows reading the `properties` table (`bookings` holds personal data), and a 10-row cap. The agent instruction (XML sections) tells it to list properties neatly without ids and to book with `book_visit`.
- `seed.py` now uses `random.seed(42)` so evalset references are stable.
- `evals/test_config.json` uses `tool_trajectory_avg_score` (args ignored, since the SQL varies), `hallucinations_v1` (Faithfulness), and our own `context_recall` / `context_precision` (`evals/eval_metrics.py`). The judge is `gpt-4o-mini` through `FuelIXLlm`, registered in ADK's `LLMRegistry` as `fuelix:<model>`. Run with `PYTHONPATH=.`.

## 13) Visit timestamps in UTC
- `bookings.visit_datetime` is a `TIMESTAMP` in UTC (`YYYY-MM-DDTHH:MM:SSZ`). Business hours are checked in Buenos Aires time; tools also return `visit_datetime_local` for the agent to show.

## 14) `created_at` in UTC ISO 8601
- `created_at` on `properties`, `bookings` and `handoffs` is a `TIMESTAMP` with default `strftime('%Y-%m-%dT%H:%M:%SZ', 'now')`, matching `visit_datetime`.

## 15) Instruction as a function: agency summary and today's date
- The agent instruction is XML sections (role, style, properties, booking) and is built by `build_instruction` on every model call.
- It adds an `<agency>` block read from `knowledge_base/agency_info.txt` (title, ABOUT US, AREAS WE COVER) through `load_agency_summary` in `tools.py`, so the `.txt` stays the single source of truth. Details (hours, contact, FAQ) still come from the `get_agency_info` tool.
- It also adds today's date and time in Buenos Aires: without it the model invented dates ("next Tuesday" became 2023-10-17, seen in a real session). Greetings now name the agency.
- Postponed ideas live in GitHub issue #24.

## 16) Phase 6 closed: the agent reuses the email kept in the state
- `build_instruction` reads `state["email"]` (written by the `after_tool_callback` after a successful `book_visit`) and adds a `<visitor>` block. ADK does not substitute `{email?}` when the instruction is a function, so the state is read directly.
- Checked live: after booking, "What are the details of my visit?" calls `get_booking_details` with the saved email without asking; a new session asks for it.

## 17) Phase 7 closed: handoff to a human
- New MCP tool `handoff_to_human(email, question)` (renamed from the planned `handoff_to_agent`, because ADK already has a built-in `transfer_to_agent` that hands off to another AI agent). It inserts an `open` row in `handoffs`, validates the question (not empty, at most 1000 characters) and is idempotent for an identical open question.
- Callbacks: the email of `handoff_to_human` is validated like the booking ones, and a successful handoff saves the email in the state. `args.get("email") or ""` also covers a `null` email from the model.
- Instruction: new `<handoff>` section. The agent calls the tools first, answers only from their output, says "I don't have that information" and offers a human advisor, and calls the tool only after a yes. Off-topic questions are declined without a handoff.
- Lesson: the first, softer wording failed twice with `gpt-4o-mini`. It invented that the agency "does not accept cryptocurrency" and it denied offering mortgage advice without consulting the tool. Numbered, prohibitive rules fixed both.
- Checked live: crypto → offer → yes → handoff; with the email already in the state it doesn't ask again; mortgage answered from the knowledge base; weather declined; "no thanks" creates nothing.
- Handoff eval cases are part of Phase 8.

## 18) Phase 8 closed: evaluation as a demonstration
- The evalset has 11 cases and lives in `root_agent/realty.evalset.json` so the `adk web` Eval tab lists it. Metrics: Tool Trajectory, Faithfulness and our own Context Recall and Context Precision (`evals/eval_metrics.py`), all judged by `gpt-4o-mini` through `FuelIXLlm`.
- `adk eval` stays a **demonstration**: ADK's own judge is Gemini, which isn't connected. The evaluation done properly became the Phase 13 dashboard. The phase was closed without a full clean run, because Fuel iX answered `429` and no retry will be added.
- Found by the eval: `booking_details_unknown_email` failed because the agent asked again for an email the visitor had given. The `<booking>` section was fixed.

## 19) Phase 9 closed: guardrails and handoff criteria
- `detect_injection_before_model` (`before_model_callback`) makes one classifier call per visitor message. An injection gets a fixed refusal and the chat continues; a complaint or a legal topic sets `state["handoff_signal"]`, which `build_instruction` turns into a `<handoff_signal>` block. If the classifier fails, the message goes through (fail open).
- All prompt texts moved to one `prompts.py` (later split into a `prompt.py` per agent).

## 20) Phases 10 and 11 closed: handoff summary and visit email
- `handoffs.summary` (nullable) and `handoff_to_human(email, question, summary)`: the model writes a short summary for the advisor. Three closed demo handoffs were added to `seed.py`.
- Phase 11 changed scope twice, from a reminder one day before the visit to an email when the booking is made. `book_visit` sends one email over SMTP (`mcp_server/mailer.py`, text in `email_templates.py`); a mail failure never undoes the booking. Mailpit is the development inbox. The `SMTP_*` variables reach the MCP subprocess through `env=`.

## 21) Phase 13: evaluation dashboard (Streamlit)
- Built in `dashboard/` with three folders that follow the pipeline: `seed/` (50 sample conversations from the real agent, run against a copy of `realty.db` through `REALTY_DB_PATH`, no emails), `storage/` (read sessions, save results in `data/evals.db`) and `evaluation/` (three LLM judges, an incremental run and the summary). `app.py` shows it in a dark theme: indicator cards with a traffic light, charts and donuts, filters, and a chat viewer that reads a conversation as a chat with the judge's verdict on each reply.
- Metrics: hallucination and action correctness per turn, resolution per session (`handed_off` read from the tool results) and latency P50/P95/P99. Latency needed a new `after_model_callback` (`stamp_completion_after_model`), because ADK stamps an event when the model call starts.
- The first results showed that many flagged turns were judge errors, so the judges were tuned several times (the agent's rules and the agency file as sources, earlier tool outputs, what counts as resolved). The judge is the same model as the agent, so some noise stays.
- It also found agent defects: wrong weekdays (fixed: `<today>` now lists the next 14 days), "I don't have that information" for questions that have an answer, and UTC shown to the visitor (both pending).
- The evalset as a dashboard source was dropped: the 50 seeded scenarios cover the same ground. `eval_metrics.py` moved from `root_agent/` to `evals/`.
- Left: check in the UI that each metric can drop.

## 22) Phase 12: multi-agent split
- The single agent became a tree: `root_agent` (the root, with `get_agency_info`) and two `sub_agents`, `booking_agent` and `closing_agent`, with `transfer_to_agent` (not `AgentTool`: a booking takes several turns with the visitor). A Profile agent for candidate info was considered and dropped as too small to justify an agent.
- One folder per agent (`agent.py`, `prompt.py`, `tools.py`), and `shared/` for what all use. `prompts.py` was split; the dashboard judges get the three prompts through `full_prompt()`.
- MCP now covers only the visit email (`send_visit_confirmation`); the database tools are local functions. Because the model now decides to send the email, a before-tool callback forces its arguments from `state["last_booking"]`.
- ADK doesn't inherit callbacks, so all three agents register the same `AGENT_CALLBACKS`. The injection classifier runs once per visitor message (invocation id in the state), because after a transfer the new agent's request can end with a user-role "For context" text.
- Feedback is new: `submit_feedback` and a `feedback` table (anonymous, rating NULL when declined), asked once per session by `closing_agent` (`feedback_done` in the state).
- The `realty_agent/` folder was renamed to `root_agent/`, so `adk web` lists the app as `root_agent`; sessions saved before the rename belong to the old app name (a copy is in `data/realty_agent.session.backup.db`) and the old `realty_agent/` folder was deleted. The entries above write file paths with the current `root_agent/` names, even though at the time the folder was `realty_agent/` and the tools lived elsewhere (for example, the database tools were MCP tools).
- Checked offline with a scripted model, a fake SMTP server and the real MCP subprocess; not yet checked with the real model or on the seeded conversations. `realty.evalset.json` (local only) still has the single-agent trajectories.

## Current status
Phases 0 to 11 done and all 7 target queries work. Phase 13 is built and only its last check remains. Phase 12 (extras) is optional: its multi-agent split is done and not yet measured; the rest is not started. Pending agent fixes (over-refusal, UTC shown to the visitor) are tracked for a pass over the `prompt.py` files, and postponed ideas in issue #24.
