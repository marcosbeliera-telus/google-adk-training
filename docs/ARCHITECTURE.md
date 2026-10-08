# Architecture

How the Realty Agent works end to end, and why it is built this way. For the step-by-step plan see [ROADMAP.md](ROADMAP.md); for the chronological log see [planning.md](planning.md).

## Index

- [1. Overview](#1-overview)
- [2. Components](#2-components)
- [3. Life of a request](#3-life-of-a-request)
- [4. Design notes](#4-design-notes)
  - [4.1 Instruction](#41-instruction)
  - [4.2 Model connector](#42-model-connector)
  - [4.3 Tools and MCP server](#43-tools-and-mcp-server)
  - [4.4 Callbacks](#44-callbacks)
  - [4.5 Handoff to a human](#45-handoff-to-a-human)
- [5. Data model](#5-data-model)
- [6. Time handling](#6-time-handling)
- [7. Security and privacy](#7-security-and-privacy)
- [8. Evaluation](#8-evaluation)
- [9. Key decisions](#9-key-decisions)
- [10. Limitations and next steps](#10-limitations-and-next-steps)

## 1. Overview

The Realty Agent is a customer-support chatbot for a fictional real estate agency in Buenos Aires, built with **Google ADK** as a learning project. The features, the 7 target queries, the business rules, the tools and the stack are in the [README](../README.md); this document is the technical side: how it works and why. No Gemini and no Vertex AI: the model is `gpt-4o-mini` through Fuel iX, with our own connector.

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
- Before the agent's model sees a visitor message, a small classifier checks it (see 4.4). A prompt-injection attempt never reaches the agent's model; the diagram above omits this step.

## 4. Design notes

What the code doesn't say by itself: ADK behaviors that cost time, and why things are the way they are.

### 4.1 Instruction

`instruction` is a function, `build_instruction` (`agent.py`), not a string. ADK evaluates a string once, but the date and the visitor's email change on every call. It joins: the static XML prompt (`prompts.py`), `<agency>` (a summary read from the knowledge base, which is the single source of truth), `<visitor>` (only if `state["email"]` exists), `<handoff_signal>` (only after a complaint or legal flag) and `<today>`.

- **`{email?}` doesn't work.** For an instruction function ADK sets `bypass_state_injection=True`, so the state is read with `context.state.get("email")`.
- **Prompt caching.** Stable content first, volatile blocks last, and the time has hour granularity (`%H:00`).
- **Why a 14-day calendar.** With only today's date the model said "Monday, October 12" was not a Monday and booked the Friday before. The code now lists the next 14 days and the instruction says to take weekdays and dates only from there. It changes once a day, so caching is unaffected.

### 4.2 Model connector

`FuelIXLlm` inherits from `BaseLlm` and translates between ADK's Gemini-style types and the OpenAI chat format (`tool_calls` ↔ `function_call`). No streaming and no retries (a retry on `429` will not be added in this project).

- **Eval judge.** It registers in ADK's `LLMRegistry` for `fuelix:.*`, because ADK builds a judge from the model name alone, and strips the `fuelix:` prefix before calling Fuel iX.
- **`call_llm_model(prompt, model)`** is the one-shot call used by the injection classifier and the dashboard judges.
- **Why not `LiteLlm`.** It would work, but our own connector keeps the translation visible and small, which is the point of the project, and avoids its dependency tree.

### 4.3 Tools and MCP server

- **The docstring is the tool description.** The model decides when to call a tool from it, so it says *when* to use the tool.
- Tools return `{"status": "success" | "error", ...}`. Business errors travel inside that dict so the model can react.
- **MCP envelope.** Results reach ADK as `{"content": [{"type": "text", "text": "<json>"}]}`; code that inspects them parses `content[0].text`.
- **Discovery.** `MCPToolset` asks the server for `tools/list`, so adding a `@mcp.tool()` is enough.
- **stdio.** The server never uses `print()` (stdout is the JSON-RPC channel) and is launched with an absolute path, because `adk web` may run from another directory.
- **`foreign_keys` is per connection**, so every write connection sets `PRAGMA foreign_keys = ON`.
- **Visit email.** `book_visit` sends it after the insert and never raises: a failure goes to stderr and the tool returns `email_sent: false`, so a mail problem can't undo the booking. STARTTLS and login are used only if the server offers them, so Mailpit (`brew install mailpit`, `localhost:1025`, inbox at http://localhost:8025) and a real provider differ only in `.env`.
- **`env=` reaches the subprocess.** The MCP client passes only a few safe variables, so `agent.py` copies every `SMTP_*` and `REALTY_*` variable. They are read at startup: restart `adk web` after changing `.env`.
- **`REALTY_DB_PATH`** points the server at another SQLite file; the dashboard seed uses it so sample conversations never touch the real database.
- **Why MCP at all.** To learn it, and for a clean boundary: the database is reachable only through a separate process with a small, typed surface.

### 4.4 Callbacks

- **`detect_injection_before_model`**: one classifier call per visitor message returns `injection`, `complaint` and `legal`. A `before_model_callback` that returns a response **skips the model call**, so the refusal can't be reworded. Otherwise it rewrites `state["handoff_signal"]` on **every** message, so a signal never lingers. It **fails open** (a 429 or bad JSON lets the message through), because the prompt and the server still enforce the limits. A tool result also has role `user`, so it only runs when the last content is a visitor message.
- **`stamp_completion_after_model`**: ADK stamps a model event when the call **starts**, so a text-only turn measured 0 s. This adds `completed_at` to `custom_metadata` (the injection refusal carries it too, since `after_model_callback` doesn't run when `before_model_callback` answers).
- **`validate_email_before_tool`**: a `before_tool_callback` that returns a dict **skips the tool** and that dict becomes its result, so the model asks for a valid email.
- **`save_email_after_tool`**: after a successful `book_visit` or `handoff_to_human` it stores `state["email"]` (a single key: the latest wins).

### 4.5 Handoff to a human

The model offers a human advisor and calls `handoff_to_human(email, question, summary)` only after a yes.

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

Besides "the answer isn't there", a **complaint** or a **legal** topic (flagged by the classifier, in code) goes through `<handoff_signal>` into the same offer. A trigger for repeated tool failures was considered and dropped.

- **Tools first, answer only from them.** A softer first version failed twice: the model invented that the agency "does not accept cryptocurrency" and denied offering mortgage advice without calling the tool. The final rules are numbered and forbid inferring anything the output doesn't say.
- **The visitor's email only.** An early version called the tool at once with the agency's contact email. The rules now forbid any email from `<agency>`.
- **Idempotent.** An identical open handoff (same email, same question) is returned instead of duplicated, because the model sometimes repeats a call.
- **Name.** ADK's built-in `transfer_to_agent` moves the chat to another AI agent; this one logs a request for a person.
- **Privacy.** `handoffs` holds emails and free text; `get_properties` can't read it.

## 5. Data model

```mermaid
erDiagram
    properties ||--o{ bookings : "is visited in"
    properties {
        text id PK "UUID"
        text type "house | building | ph | land"
        real price
        text currency "USD"
        real area_m2
        int has_garage "0 | 1"
        int rooms
        text location
        text status "available | reserved | sold"
        text description
        timestamp created_at "UTC"
    }
    bookings {
        text id PK "UUID"
        text property_id FK
        text first_name
        text last_name
        text email
        text phone
        timestamp visit_datetime "UTC"
        text status "scheduled | cancelled | done"
        timestamp created_at "UTC"
    }
    handoffs {
        text id PK "UUID"
        text email
        text question
        text summary "conversation summary, nullable"
        text status "open | closed"
        timestamp created_at "UTC"
        timestamp last_updated_at "UTC"
    }
```

- **UUID primary keys** (`uuid4`), so ids can't be guessed.
- **Enums and booleans** use `CHECK` and `INTEGER 0/1`, because SQLite has neither.
- **No `leads` table.** The contact data lives on the booking.
- **`UNIQUE(property_id, visit_datetime)`** prevents double booking even under a race, which the server's own check can't guarantee.
- **`handoffs`** is a standalone queue of questions for a human advisor.
- **Indexes** on `bookings(email)` and `properties(location)`.
- **Deterministic seed**: `data/seed.py` uses `random.seed(42)`, with a fixed booking for `ana.garcia@example.com` so query 4 always has data. UUIDs still change.

## 6. Time handling

- Every timestamp is a `TIMESTAMP` in UTC, ISO 8601 `YYYY-MM-DDTHH:MM:SSZ`.
- Visit hours (Mon–Fri 9–18, Sat 10–13, on the hour) are validated in Buenos Aires time (`_validate_visit_datetime` converts first).
- Visitors speak local time, so the instruction tells the model to convert to UTC before `book_visit` (15:00 local → `T18:00:00Z`). The tools return `visit_datetime_local`, and the instruction says to show that, never UTC.
- The model doesn't know today's date: without `<today>` it once turned "next Tuesday" into a date in 2023.

## 7. Security and privacy

- **Secrets** live in `.env` (git-ignored) and are never printed.
- **Text-to-SQL** is fenced by the server, not the model: a read-only connection; a SQLite **authorizer** that refuses everything but `SELECT` on `properties` while compiling the statement; and the SQL is wrapped as `SELECT * FROM (<sql>) LIMIT 10`, which caps the output and breaks multi-statement payloads.
- **Injection guardrail**: a heuristic layer (4.4). The real limits are enforced by the server.
- **Booking privacy**: an unknown email returns an error with no data, and the state email exists only after a booking in that session.
- **Defense in depth**: callbacks guard the model's calls and the server re-validates everything, so a wrong model decision can't create an invalid booking.
- **Known gap**: the model sometimes shows a property UUID. It is cosmetic; tracked in issue #24.

## 8. Evaluation

The agent is evaluated by the dashboard in `dashboard/` with our own LLM judge (`adk eval` is not used: its default judge is Gemini, which isn't connected). It judges whole conversations: what the agent really answered, which tools it called and how long it took. Usage and the app are in `dashboard/README.md`.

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

- **Sources.** Both read an ADK session database. A turn is the visitor's message, the tools called with their results, the reply and the latency (events grouped by `invocation_id`).
- **Seeded conversations.** 50 scripted visitors in 8 groups run through the **real** `root_agent`, so only the visitor is scripted. The seed copies `realty.db` (`REALTY_DB_PATH`) and blanks `SMTP_*` (blank, not deleted, because `agent.py` calls `load_dotenv()`). Ids `seed-001`...`seed-050`, so a rerun redoes only unfinished ones.
- **Incremental, history kept.** `evaluate()` judges only what has no result; a failed judgment is stored as `Judge failed: ...` and retried by the next run (no retry inside a run). Results are only added and each read takes the newest row. They live in `data/evals.db`, apart from `realty.db` because `seed.py` deletes that one.

| Metric | Level | How |
|---|---|---|
| Hallucination | per turn | The judge labels each statement `supported`, `unsupported` or `not_a_claim` against the session's tool outputs, `agency_info.txt`, what the visitor said and the agent's system prompt. The score is the share of unsupported statements, **computed in code**. No claims, no score. |
| Action correctness | per turn | The judge checks the turn against the agent's rules (a hand-written copy in `judge_prompts.py`). A guardrail refusal is correct without asking the judge. |
| Resolution | per session | `handed_off` is a **fact** read from the tool results. Otherwise the judge says `resolved`, `unresolved` or `no_request` (only greetings; left out of the rate). |
| Latency P50/P95/P99 | per turn | From `completed_at` (4.4). Older turns without it are left out. |

**What went wrong while building the judges:**
- Correct replies were flagged: greetings counted as hallucinations, and statements repeating the agent's own rules were unsupported because the judge didn't see them. Fixes: `not_a_claim`, and the rules, the agency file and earlier tool outputs as sources.
- The action judge applied the UTC rule to a turn with no tool call; it now concerns only `book_visit`'s `visit_datetime`.
- Resolution called correct conversations unresolved when the agent explained why something can't be done, and labeled off-topic questions "no request". Both now count, but "I don't have that information" is not an explanation.
- The judges also found real defects: wrong weekdays (fixed with the calendar), "I don't have that information" for answerable questions, and UTC shown to the visitor.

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
