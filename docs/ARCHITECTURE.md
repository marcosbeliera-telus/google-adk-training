# Architecture

How the Realty Agent works end to end, and why it is built this way. For the step-by-step plan see [ROADMAP.md](ROADMAP.md); for the chronological log see [planning.md](planning.md).

## Index

- [1. Overview](#1-overview)
- [2. Components](#2-components)
- [3. Life of a request](#3-life-of-a-request)
- [4. Components in detail](#4-components-in-detail)
  - [4.1 Agent and instruction (`realty_agent/agent.py`)](#41-agent-and-instruction-realty_agentagentpy)
  - [4.2 Model connector (`realty_agent/fuelix_llm.py`)](#42-model-connector-realty_agentfuelix_llmpy)
  - [4.3 Tools](#43-tools)
  - [4.4 MCP server (`mcp_server/server.py`)](#44-mcp-server-mcp_serverserverpy)
  - [4.5 Callbacks (`realty_agent/callbacks.py`)](#45-callbacks-realty_agentcallbackspy)
  - [4.6 Knowledge base](#46-knowledge-base)
  - [4.7 Handoff to a human](#47-handoff-to-a-human)
- [5. Data model](#5-data-model)
- [6. Time handling](#6-time-handling)
- [7. Security and privacy](#7-security-and-privacy)
- [8. Evaluation](#8-evaluation)
- [9. Key decisions](#9-key-decisions)
- [10. Limitations and next steps](#10-limitations-and-next-steps)

## 1. Overview

The Realty Agent is a customer-support chatbot for a fictional real estate agency in Buenos Aires, built with **Google ADK** as a learning project. The features, the 7 target queries, the business rules, the tools and the stack are in the [README](../README.md); this document explains how they work and why. No Gemini and no Vertex AI: the model is `gpt-4o-mini` through Fuel iX, with our own connector.

## 2. Components

```mermaid
flowchart LR
    U[Visitor] --> W[adk web<br/>dev UI]
    W --> A[root_agent<br/>LlmAgent]
    A -- build_instruction --> I[Instruction<br/>XML + agency + visitor + signal + today]
    A -- before_model_callback --> G[Injection classifier<br/>detect_injection_before_model]
    G --> M
    A <--> M[FuelIXLlm<br/>BaseLlm connector]
    M <--> F[(Fuel iX<br/>gpt-4o-mini)]
    A --> CB{{Tool callbacks<br/>validate email / save email}}
    CB --> T1[get_agency_info<br/>local tool]
    T1 --> KB[(knowledge_base/<br/>agency_info.txt)]
    I -. summary .-> KB
    CB --> TS[MCPToolset]
    TS -- stdio JSON-RPC --> S[mcp_server/server.py<br/>MCPServer subprocess]
    S --> DB[(data/realty.db<br/>SQLite)]
    W --> SS[(realty_agent/.adk/<br/>session.db)]
```

| Type | Component | File | Role |
|---|---|---|---|
| Agent | Agent | `realty_agent/agent.py` | Defines `root_agent`, its instruction, tools and callbacks. `adk web` discovers it by the `root_agent` name. |
| Model | Model connector | `realty_agent/fuelix_llm.py` | `FuelIXLlm`, translates between ADK's Gemini-style types and the OpenAI chat format, and calls Fuel iX. |
| Prompts | Prompts | `realty_agent/prompts.py` | Every text the model reads (system prompt, classifier prompt, handoff-signal notices) and the fixed injection refusal. Constants only. |
| Tools | Local tool | `realty_agent/tools.py` | `get_agency_info` (an ADK tool) and `load_agency_summary` (a plain helper for the instruction). |
| Tools | MCP server | `mcp_server/server.py` | The only access point to the database. Runs as a subprocess. |
| Tools | Email | `mcp_server/mailer.py`, `mcp_server/email_templates.py` | Sends the visit confirmation over SMTP from inside `book_visit`; the text is constants in `email_templates.py`. |
| Guardrails | Callbacks | `realty_agent/callbacks.py` | Guardrails and state handling around model and tool calls. |
| Data | Database | `data/schema.sql`, `data/seed.py` | SQLite schema and a deterministic sample dataset. |
| Data | Knowledge base | `knowledge_base/agency_info.txt` | Agency facts: hours, contact, services, FAQ. |
| Evaluation | Dashboard | `dashboard/` | Seeds sample conversations, judges them with our own LLM judge, stores the results in `data/evals.db` and shows them in Streamlit (see section 8). |

## 3. Life of a request

A booking turn, after the visitor has already seen a property list:

```mermaid
sequenceDiagram
    actor V as Visitor
    participant ADK as ADK runner
    participant BI as build_instruction
    participant LLM as FuelIXLlm → Fuel iX
    participant BC as before_tool_callback
    participant MCP as MCP server
    participant AC as after_tool_callback

    V->>ADK: "Book it for next Monday 15:00, I'm Marcos, marcos@x.com, +54 ..."
    ADK->>BI: build the system prompt (reads session state)
    BI-->>ADK: XML instruction + <agency> + <visitor>? + <today>
    ADK->>LLM: history + instruction + tool declarations
    LLM-->>ADK: function_call book_visit(property_id, "2026-10-05T18:00:00Z", ...)
    ADK->>BC: validate_email_before_tool
    BC-->>ADK: None (email ok) → run the tool
    ADK->>MCP: tools/call book_visit
    MCP-->>ADK: {"status": "success", "booking": {..., "visit_datetime_local": "2026-10-05 15:00"}}
    ADK->>AC: save_email_after_tool
    AC-->>ADK: state["email"] = "marcos@x.com"
    ADK->>LLM: history + function_response
    LLM-->>ADK: "Your visit is booked for Monday 5 Oct at 15:00 (Buenos Aires time)."
    ADK-->>V: reply
```

Key points:
- The model never touches the database. It only **asks** for a tool; ADK runs it, and every MCP tool runs in the server process.
- Callbacks sit between the model's decision and the tool's execution, so business rules hold even if the model gets something wrong.
- The instruction is rebuilt on **every** model call, so it always reflects the current state and date.
- Before the agent's model sees a visitor message, a small classifier checks it (see 4.5). A prompt-injection attempt never reaches the agent's model; the diagram above omits this step.

## 4. Components in detail

### 4.1 Agent and instruction (`realty_agent/agent.py`)

`root_agent` is an `LlmAgent` with two tool sources (`get_agency_info` and the `MCPToolset`) and three callbacks. Its `instruction` is a function, `build_instruction(context)`, that returns:

1. `SYSTEM_PROMPT` (`prompts.py`): static XML sections (`<role>`, `<style>`, `<properties>`, `<booking>`, `<handoff>`) with the tone, the property list format (never show ids), the booking steps, the local-time→UTC rule and the escalation rules (see 4.7).
2. `<agency>`: a summary read by `load_agency_summary()` (title, "ABOUT US", "AREAS WE COVER"), so the agent knows the agency from the first message. Details still come from `get_agency_info`.
3. `<visitor>`: only if `state["email"]` exists; the model reuses it for `get_booking_details` and `handoff_to_human`.
4. `<handoff_signal>`: only if `state["handoff_signal"]` is `"complaint"` or `"legal"` (see 4.7).
5. `<today>`: the current date and hour in Buenos Aires, and a calendar of the next 14 days.

Considerations:
- **Why a function.** A string is evaluated once at import; the date and the email change on every call.
- **`{email?}` doesn't work here.** For an instruction function ADK sets `bypass_state_injection=True`, so the state is read directly with `context.state.get("email")`.
- **Prompt caching.** Stable content goes first and the volatile blocks last. The time has hour granularity (`%H:00`), so `<today>` changes at most once per hour.
- **Why a calendar.** With only today's date, the model told a visitor that "Monday, October 12" was not a Monday and booked the Friday before. Now the code lists the next 14 days and the instruction says to take weekdays and dates only from that list. It changes once per day, so caching is unaffected.
- **No curly braces** in the instruction text, so it stays safe as a plain string.

### 4.2 Model connector (`realty_agent/fuelix_llm.py`)

ADK talks to models through `BaseLlm`. `FuelIXLlm` inherits from it and implements `generate_content_async`:

- **Request**: ADK `Content` becomes OpenAI messages (`user`, `assistant` with `tool_calls`, `tool`), the system instruction becomes a `system` message, and tool declarations become OpenAI `tools`.
- **Response**: the first choice becomes an ADK `Content` (text part, plus a `function_call` part per `tool_call`). OpenAI `usage` maps to `usage_metadata`, so token counts show in `adk web`.
- **Transport**: one `httpx.AsyncClient` call per request, 30 s timeout. No streaming and no retries (a retry on `429` will not be added in this project).
- **Eval judge**: it registers in ADK's `LLMRegistry` for `fuelix:.*` and reads `api_base`/`api_key` from the environment, so ADK can build it from `"fuelix:gpt-4o-mini"`. It strips the `fuelix:` prefix before calling Fuel iX.
- **One-shot helper**: `call_llm_model(prompt, model)` sends one prompt and returns the text. The injection classifier and the dashboard judges use it.

**Why not `LiteLlm`.** It would work with Fuel iX, but our own connector keeps the translation between both formats visible and small, which is the point of the project. It also avoids `litellm`'s dependency tree (the `google-adk[eval]` extra brings it back anyway).

### 4.3 Tools

The tool list is in the [README](../README.md#tools). What each one does:

| Tool | Where | Purpose |
|---|---|---|
| `get_agency_info()` | local (`tools.py`) | Returns the whole knowledge base text. |
| `get_properties(sql)` | MCP | Text-to-SQL over the `properties` table. |
| `book_visit(...)` | MCP | Creates a booking after server-side validation. |
| `get_booking_details(email)` | MCP | Visits booked with that email. |
| `handoff_to_human(email, question, summary)` | MCP | Logs the question and a model-written summary for an advisor, after the visitor accepted. Idempotent for an identical open question. |

Conventions:
- **The docstring is the tool description.** The model decides when to call a tool from its signature and docstring, so docstrings say *when* to use it, not only what it does.
- Every tool returns a `dict` with `status` (`"success"` or `"error"`) and the data or a `message`. Business errors travel inside that dict so the model can react (for example, ask for another time).
- **MCP envelope.** Results reach ADK as `{"content": [{"type": "text", "text": "<json>"}], "isError": false}`; `isError` is always `false` for us. Code that inspects results parses `content[0].text`.
- **Discovery.** `agent.py` never names the MCP tools: `MCPToolset` asks the server for `tools/list`, so adding a `@mcp.tool()` function is enough.

### 4.4 MCP server (`mcp_server/server.py`)

- `MCPServer(name="realty-db")` (`mcp` 2.x; `FastMCP` in 1.x) over **stdio**. The agent launches it with `sys.executable` and an absolute path, because `adk web` may run from another directory.
- **No `print()`**: stdout is the JSON-RPC channel. Logs go to stderr.
- Two connection helpers: `_read_only_connection()` (`mode=ro`) and `_read_write_connection()` for `book_visit`, which sets `PRAGMA foreign_keys = ON` (it is per connection).
- `book_visit` checks, in order: the timestamp (format, future, business hours), that the property exists and is `available`, and the insert. A slot clash is caught as `sqlite3.IntegrityError` from the `UNIQUE` constraint.
- **Visit email.** After a successful insert, `book_visit` calls `send_visit_email` (`mailer.py`): one email per booking, none for a rejected one. STARTTLS and login are used only if the server offers them, so the same code works with Mailpit and a real provider. It never raises: a failure goes to stderr and `book_visit` returns `email_sent: false`, so a mail problem can't undo the booking. The agent mentions the email only when `email_sent` is true.
- **`env=` reaches the subprocess.** The MCP client passes only a few safe variables, so `agent.py` copies every `SMTP_*` and `REALTY_*` variable into `StdioServerParameters(env=...)`. They are read when `adk web` starts, so restart it after changing `.env`.
- **Mailpit** is not a pip package: `brew install mailpit`. It catches emails in a web inbox (http://localhost:8025). Set `SMTP_HOST=localhost`, `SMTP_PORT=1025` and `SMTP_FROM` (no login). A real provider only changes those variables. The text is in `email_templates.py`.
- **`REALTY_DB_PATH`** (optional) points the server at another SQLite file. The dashboard seed uses it so sample conversations never write to the real database.

**Why MCP at all.** The tools could be local functions. It was chosen to learn MCP, and it gives a clean boundary: the database is reachable only through a separate process with a small, typed surface.

### 4.5 Callbacks (`realty_agent/callbacks.py`)

- **`detect_injection_before_model`** (`before_model_callback`, async): one classifier call per visitor message (`gpt-4o-mini`, prompt in `prompts.py`) returns `injection`, `complaint` and `legal`.
  - It runs only when the last content is a visitor message (a tool result also has role `user`, so it is skipped explicitly).
  - If `injection` is true, it returns an `LlmResponse` with the fixed refusal. In ADK a `before_model_callback` that returns a response **skips the model call**, so the refusal can't be reworded. It carries `custom_metadata={"guardrail": "prompt_injection"}`, visible in the Events tab.
  - Otherwise it overwrites `state["handoff_signal"]` (`"legal"`, `"complaint"` or `""`) on **every** message, so a signal never lingers.
  - **Fail open**: if the classifier fails (429, timeout, no JSON) it logs a warning and lets the message through; the prompt rules and server checks still apply.
- **`stamp_completion_after_model`** (`after_model_callback`): adds `completed_at` to `custom_metadata`. ADK stamps a model event when the call **starts**, so without it a text-only turn measures 0 s. The injection refusal carries the same stamp, because `after_model_callback` doesn't run when `before_model_callback` answers.
- **`validate_email_before_tool`** (`before_tool_callback`): for `book_visit`, `get_booking_details` and `handoff_to_human` it checks the `email` format. A `before_tool_callback` that returns a dict **skips the tool** and that dict becomes its result, so the model asks for a valid email.
- **`save_email_after_tool`** (`after_tool_callback`): after `book_visit` or `handoff_to_human`, it parses the MCP envelope and, only on `"success"`, stores `state["email"]`. It returns `None`, so the response is kept.
- ADK passes callback arguments by name (`tool`, `args`, `tool_context`, `tool_response`), falling back to that order by position.

### 4.6 Knowledge base

`knowledge_base/agency_info.txt` is the single source of truth for agency facts: used in full by `get_agency_info`, and in part by `load_agency_summary` for `<agency>`. It is organized in blocks separated by a blank line, each starting with an uppercase heading; the summary parser relies on that.

### 4.7 Handoff to a human

When the agent can't answer, it escalates to a human advisor instead of guessing. The rules are in the `<handoff>` section of the instruction, and the action is the MCP tool `handoff_to_human(email, question, summary)`. The model writes the summary (rule 4), so the advisor, who can't see the chat, gets the context.

```mermaid
flowchart TD
    Q[Question about the agency,<br/>properties or visits] --> T[Call get_agency_info /<br/>get_properties first]
    T --> F{Answer in the<br/>tool output?}
    F -- yes --> A[Answer only with that output]
    F -- no --> O["Say 'I don't have that information'<br/>and offer a human advisor"]
    O --> Y{Visitor says yes?}
    Y -- no --> N[Accept it, offer other help]
    Y -- yes --> E{Email in the<br/>session state?}
    E -- yes --> H[handoff_to_human]
    E -- no --> AE[Ask for the email] --> H
    H --> R["Row in handoffs (status open)<br/>+ email saved in the state"]
    OT[Off-topic question<br/>weather, jokes] --> D[Decline kindly,<br/>no handoff]
    CL[Complaint or legal topic<br/>flagged by the classifier] --> O
```

Besides "the answer isn't there", two triggers come from the classifier of 4.5 (code, not prompt): a **complaint** (the agent apologizes briefly, without arguing) and a **legal** topic (no legal opinions). Both go through `<handoff_signal>` and end in the same offer; `handoff_to_human` is still called only after a yes. A trigger for repeated tool failures was considered and dropped.

Considerations:
- **Consent first.** The agent offers and waits for a yes; it never creates a ticket nobody asked for.
- **Tools first, answer only from them.** A softer first version failed twice: the model invented that the agency "does not accept cryptocurrency" and denied offering mortgage advice without calling the tool. The final rules are numbered, forbid inferring anything the output doesn't say, and tell the model to say "I don't have that information".
- **Off-topic is not a handoff.** The queue is for agency questions the knowledge base doesn't cover, not for weather or jokes.
- **Name.** `handoff_to_human`, because ADK's built-in `transfer_to_agent` moves the chat to another AI agent.
- **Idempotent.** An identical open handoff (same email, case-insensitive, same question) is returned instead of duplicated, because the model sometimes repeats a call.
- **Server-side checks.** The question is trimmed, non-empty and capped at 1000 characters; the email format is checked by the `before_tool_callback`.
- **Privacy.** `handoffs` stores emails and free text; `get_properties` can't read it (the authorizer allows only `properties`).
- **The visitor's email only.** An early version called `handoff_to_human` at once with the agency's contact email. Rule 4 now forbids any email from `<agency>`, and the signal block says to wait for the yes.
- **Email in the state.** A successful handoff saves the email like a booking; the single `email` key means the latest wins.

## 5. Data model

The ER diagram is in the [README](../README.md#data-model). Columns and constraints:

**`properties`**

| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | TEXT | primary key | UUID, generated in Python |
| `type` | TEXT | not null; `house`, `building`, `ph` or `land` | |
| `price` | REAL | not null; greater than 0 | |
| `currency` | TEXT | not null; default `USD` | |
| `area_m2` | REAL | not null; greater than 0 | |
| `has_garage` | INTEGER | not null; default 0; `0` or `1` | boolean |
| `rooms` | INTEGER | not null; 0 or more | |
| `location` | TEXT | not null | neighborhood; indexed |
| `status` | TEXT | not null; default `available`; `available`, `reserved` or `sold` | |
| `description` | TEXT | nullable | |
| `created_at` | TIMESTAMP | not null; default now | UTC, ISO 8601 |

**`bookings`**

| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | TEXT | primary key | UUID |
| `property_id` | TEXT | not null; foreign key to `properties(id)` | |
| `first_name` | TEXT | not null | |
| `last_name` | TEXT | not null | |
| `email` | TEXT | not null | indexed; identifies the visitor |
| `phone` | TEXT | not null | |
| `visit_datetime` | TIMESTAMP | not null | UTC, ISO 8601; hours are checked in Buenos Aires time |
| `status` | TEXT | not null; default `scheduled`; `scheduled`, `cancelled` or `done` | |
| `created_at` | TIMESTAMP | not null; default now | UTC, ISO 8601 |

Also `UNIQUE (property_id, visit_datetime)`: a property can't have two visits at the same time.

**`handoffs`**

| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | TEXT | primary key | UUID |
| `email` | TEXT | not null | the visitor's email |
| `question` | TEXT | not null | what the agent couldn't answer |
| `summary` | TEXT | nullable | conversation summary for the advisor |
| `status` | TEXT | not null; default `open`; `open` or `closed` | |
| `created_at` | TIMESTAMP | not null; default now | UTC, ISO 8601 |
| `last_updated_at` | TIMESTAMP | not null; default now | UTC, ISO 8601 |

Considerations:
- **UUID primary keys** (`uuid4`, `TEXT`), so ids can't be guessed.
- **Enums and booleans** use `CHECK` constraints and `INTEGER 0/1`, because SQLite has neither type.
- **No `leads` table.** The contact data lives on the booking; a registration step was dropped.
- **`UNIQUE(property_id, visit_datetime)`** prevents double booking even under a race, which the server's own check can't guarantee.
- **`handoffs`** stands alone: it is the queue of questions for a human advisor.
- **Indexes** on `bookings(email)` and `properties(location)` (the most common filters).
- **Deterministic seed.** `data/seed.py` rebuilds the database with `random.seed(42)`: 25 properties, a fixed booking for `ana.garcia@example.com` (so query 4 always has data) and a few random ones. UUIDs still change.

## 6. Time handling

- **Storage**: every timestamp (`visit_datetime`, `created_at`) is a `TIMESTAMP` in UTC, ISO 8601 `YYYY-MM-DDTHH:MM:SSZ`.
- **Validation in local time**: visit hours (Mon–Fri 9–18, Sat 10–13, on the hour) are in Buenos Aires time. `_validate_visit_datetime` converts the UTC value to `America/Argentina/Buenos_Aires` before checking weekday and hour.
- **Conversion by the model**: visitors speak local time; the instruction and the `book_visit` docstring tell the model to convert to UTC (15:00 local → `T18:00:00Z`).
- **Back to the visitor**: `book_visit` and `get_booking_details` also return `visit_datetime_local`, and the instruction says to show that, never UTC.
- **Today's date**: the model doesn't know it. Without `<today>` it turned "next Tuesday" into a date in 2023, and with only today's date it got weekdays wrong, hence the 14-day calendar.

## 7. Security and privacy

- **Secrets**: the Fuel iX key lives in `.env` (git-ignored) and is never printed.
- **Text-to-SQL guardrails** (rule 3 in the README), enforced by the server, not the model: a read-only connection; a SQLite **authorizer** (`_properties_only_authorizer`) that refuses everything but `SELECT` on `properties`, while compiling the statement; and the SQL is wrapped as `SELECT * FROM (<sql>) LIMIT 10`, which caps the output and breaks multi-statement payloads.
- **Input guardrail**: the classifier flags prompt injection before the agent's model sees it (4.5). It is a heuristic; the real limits are enforced by the server.
- **Booking privacy**: an unknown email returns an error with no data, and the state email exists only after a successful booking in that session.
- **Defense in depth**: callbacks guard the model's calls and the server re-validates everything, so a wrong model decision can't create an invalid booking.
- **Known gap**: the model sometimes shows a property UUID. It is cosmetic (a UUID gives no access); tracked in issue #24.

## 8. Evaluation

The agent is evaluated by the dashboard in `dashboard/`, with our own LLM judge (`adk eval` is not used: its default judge is Gemini, which isn't connected here). It judges whole conversations: what the agent really answered, which tools it called and how long it took.

```mermaid
flowchart LR
    SC[seed_scenarios.py<br/>50 scripted visitors] --> SS[seed_sessions.py]
    SS -- real agent, copy of realty.db, no emails --> SD[(data/seeded_sessions.db)]
    AW[adk web chats] --> WD[(realty_agent/.adk/session.db)]
    SD --> SRC[storage/sources.py<br/>events to Turn objects]
    WD --> SRC
    SRC --> EV[evaluation/evaluate.py<br/>only what has no result yet]
    EV --> J[evaluation/judges.py<br/>3 LLM judges]
    J --> ST[(data/evals.db)]
    ST --> SM[evaluation/summary.py]
    SM --> APP[dashboard/app.py<br/>Streamlit]
    SRC -. latency, counters, no judge .-> APP
```

**Layout.** `seed/` creates conversations, `storage/` reads them and saves results, `evaluation/` judges and summarizes, and `app.py` draws it. Run everything from the project root as modules (`python -m dashboard...`); see `dashboard/README.md`.

**Sources.** Both read an ADK `SqliteSessionService` database. `load_turns` groups events by `invocation_id`: a turn is the visitor's message, the tools called with their results, the reply and the latency. Function responses arrive with role `user`, so they are told apart by content.

**Metrics** (judge: `gpt-4o-mini` through `FuelIXLlm` and `call_llm_model`):

| Metric | Level | How |
|---|---|---|
| Hallucination | per turn | The judge labels each statement `supported`, `unsupported` or `not_a_claim`. Sources: tool outputs of the **whole session so far**, the full `agency_info.txt`, what the visitor said and the agent's system prompt (its replies repeat its rules). The score is the share of unsupported statements, **computed in code**. A reply with no claims has no score. |
| Action correctness | per turn | The judge checks the turn against the agent's rules (tool before answering, arguments such as UTC time and email, handoff only after a yes, off-topic declined). The rules are a hand-written copy in `judge_prompts.py`. A guardrail refusal with no tool call is correct without asking the judge. |
| Resolution | per session | `handed_off` is a **fact** read from the tool results (`handoff_to_human` succeeded). Otherwise the judge says `resolved`, `unresolved` or `no_request` (only greetings; left out of the rate). |
| Latency P50/P95/P99 | per turn | From `completed_at` (see 4.5). Turns saved before that stamp have no exact time and are left out. |

**Storage** (`storage/evals_schema.sql`, separate from `realty.db` because `seed.py` deletes it): `eval_runs` (one row per Evaluate click), `turn_results` and `session_results`, each score with the judge's reason. Results are only added and each read takes the newest row, so re-judging keeps the history.

**Incremental evaluation.** `evaluate()` judges only what has no result. A failed judgment (timeout, `429`) is stored as `Judge failed: ...` with no verdict and retried by the next run. There is no retry inside a run.

**Seeded conversations.** `seed_sessions.py` plays 50 scripted scenarios in 8 groups through the **real** `root_agent` with an ADK `Runner`, so only the visitor is scripted. It copies `realty.db` to a temporary file (`REALTY_DB_PATH`) and blanks the `SMTP_*` variables (blank, not deleted, because `agent.py` calls `load_dotenv()`). Session ids are `seed-001`...`seed-050`, so a rerun redoes only the unfinished ones.

**The app** (`dashboard/app.py`, dark theme in `.streamlit/config.toml`):
- **Sidebar:** source selector (`seeded` or `sessions`), the Evaluate button (progress bar; pressing it again retries failures) and a "How to read this" note.
- **Always visible:** five counters (sessions, turns, waiting for the judge, latency P50/P95 and P99) in an `st.fragment(run_every=5)`, so they follow an `adk web` chat with no judge call.
- **Overview tab:** cards for hallucination, action correctness and resolution rate with a traffic-light badge (limits are constants in `app.py`, my choice, not a standard); charts (sessions by group, latency histogram, hallucination buckets), percentage donuts and the table by group.
- **Conversations tab:** filters (group and action as buttons, hallucination as a slider) and three views: *Turns* (one row per turn with the judge's reasons), *Sessions* (turns, how it ended and why, with its own resolution filter) and *Chat* (read a session as a chat, with collapsible tools, the SQL as code, verdict badges and reasons; works before judging).

**What went wrong while building the judges:**
- Correct replies were flagged: greetings counted as hallucinations, and statements repeating the agent's own rules were unsupported because the judge didn't see them. Fixes: `not_a_claim`, and the rules, the agency file and earlier tool outputs as sources.
- The action judge applied the UTC rule to a turn with no tool call; the rule now concerns only `book_visit`'s `visit_datetime`.
- Resolution called correct conversations unresolved when the agent explained why something can't be done, and labeled off-topic questions "no request". Both now count, but "I don't have that information" is not an explanation.
- The judges also found real agent defects: wrong weekdays (fixed with the calendar), "I don't have that information" for answerable questions, and UTC shown to the visitor.

## 9. Key decisions

| Type | Decision | Alternatives considered | Why |
|---|---|---|---|
| Model | Own `FuelIXLlm` connector | `LiteLlm` | Makes ADK's model interface visible and small; fewer dependencies. |
| Agent | Instruction as a function | Static string | Needs today's date and the session's email on every call. |
| Agent | Agency summary read from the `.txt` | Hard-coded summary | Single source of truth; no drift. |
| Agent | Email reused from the session state | Rely on the chat history | Checked live: with only the history the model asked again. The state is written by code, only after a successful booking. |
| Agent | All prompt texts in `prompts.py` | Strings next to the code | One place to review and tune the texts, and the code files stay short. |
| Tools | Database behind an MCP server | Local Python tools | Learn MCP; clean process boundary with a small, typed surface. |
| Tools | `get_properties(sql)` (text-to-SQL) | Typed `search_properties(...)` + `get_property(id)` | Filters are combinable and vary per question. Safety comes from the authorizer, not the model. |
| Data | Contact data on the booking | `leads` table + registration | Booking only needs name, email and phone; one less flow and table. |
| Data | UTC storage, local validation | Local time everywhere | The model sends ISO timestamps with `Z`; one unambiguous format in the database. |
| Guardrails | Injection detection with an LLM classifier | Regex / keyword rules | Rules are cheap but trivial to bypass; a small model understands paraphrases. Costs one call per message. |
| Guardrails | Guardrails as agent callbacks | ADK plugins | One agent, so a global plugin adds nothing; same pattern as the email check. |
| Guardrails | Fail open when the classifier breaks | Block the message | A 429 or a bad JSON must not take the chat down; the server still enforces the real limits. |
| Guardrails | Complaint/legal signal in the state, rewritten every message | Prompt-only rules | Detected in code, so it doesn't depend on the small model noticing; rewriting avoids stale signals. |
| Handoff | Separate `handoffs` table for escalation | Notify in real time | Simple queue; enough for a learning project. |
| Email | SMTP (`smtplib`) sent from `book_visit` | Mailpit's HTTP API; a provider's HTTP API; a scheduled reminder job | SMTP is what every provider speaks, so only `.env` changes from Mailpit to production. No scheduler and no new column. A mail failure never undoes the booking. |
| Handoff | Offer the advisor and wait for a yes | Create the handoff as soon as the agent doesn't know | Avoids tickets the visitor didn't ask for. |
| Handoff | `handoff_to_human` | `handoff_to_agent` | ADK already has `transfer_to_agent` (agent-to-agent); the name says it's a person. |
| Handoff | Numbered, prohibitive `<handoff>` rules | Short, soft guidance | The small model invented answers and skipped tools with the soft version. |
| Evaluation | Own dashboard that judges whole conversations | ADK's `adk eval` | `adk eval` needs Gemini as its judge and scores fixed reference cases; the dashboard judges what the agent really did, with our model, and keeps the reason of every score. |
| Evaluation | Sample conversations from the real agent, visitor scripted | An LLM playing the visitor; faked replies | The metrics measure the real agent, and scripted visitors keep the inputs controlled and cheap. Run against a copy of the database. |
| Evaluation | `handed_off` read from the tool results | Ask the judge | A handoff is a fact (`handoff_to_human` succeeded); a judge could only get it wrong. |
| Evaluation | Hallucination score computed in code from the judge's labels | Ask the judge for a number | The labels can be audited statement by statement, and the arithmetic is exact. |
| Evaluation | Latency from `completed_at` stamped by a callback | ADK event timestamps | ADK stamps events when the call starts, so text-only turns came out as 0 s. |
| Evaluation | Separate `data/evals.db`, results only added | Columns in `realty.db`; overwrite results | `seed.py` deletes `realty.db` on every run, and keeping every run lets a re-judgment be compared with the old one. |

## 10. Limitations and next steps

- **Visit email:** sent once at booking time, with no retry and no record (a failed send is only in the MCP log). No reminder and no cancellation email (cancelling isn't built).
- **Handoffs** are a queue nobody reads yet: no notification and no way to move one from `open` to `closed`.
- **`FuelIXLlm` doesn't retry** on `429` or `5xx`, and the classifier adds one call (about 1 s) per message, so `429` is easier to hit. A retry will not be added in this project.
- The classifier can give false positives and negatives, and an injected message stays in the history.
- The model can still show property UUIDs.
- **Self-judging noise:** the judge is the same model as the agent, so a turn can get another verdict on another run (handoff turns flip most). Most flagged turns were judge errors; a few were real defects. A stronger judge is the first fix.
- The action judge's rules are a hand-written copy of the agent's, so they can drift when `prompts.py` changes.
- The seeded metrics describe 50 scripted scenarios, not real traffic; some end right after an advisor offer and look unresolved.
- The dashboard shows only the latest results; `data/evals.db` keeps the history but there is no trend chart.
- Known defects found and not fixed: "I don't have that information" for answerable questions, and UTC shown in a reply.
- A single agent: the multi-agent split is an optional extra (Phase 12). `adk web` is a dev UI; there is no deployment yet.

Postponed ideas are tracked in GitHub issue #24; the remaining phases are in [ROADMAP.md](ROADMAP.md).
