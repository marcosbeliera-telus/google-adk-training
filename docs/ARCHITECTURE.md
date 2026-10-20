# Architecture

How the Realty Agent works end to end, and why it is built this way. For the step-by-step plan see [ROADMAP.md](ROADMAP.md); for the chronological log see the Session log in `CLAUDE.md`.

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
  - [4.6 Sub-agents and feedback](#46-sub-agents-and-feedback)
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
    W --> A[root_agent<br/>root Agent]
    A -- transfer_to_agent --> B[booking_agent]
    A -- transfer_to_agent --> C[closing_agent]
    B -- transfer_to_agent --> C
    B -. next message always goes to the root .-> A
    C -. properties and visits only .-> A
    A -- full_system_prompt --> I[Instruction<br/>XML + agency + visitor + signal + feedback]
    A -- before_model_callback --> G[Injection classifier<br/>detect_injection_before_model]
    G --> M
    A <--> M[FuelIXLlm<br/>BaseLlm connector]
    M <--> F[(Fuel iX<br/>gpt-4o-mini)]
    A --> T1[get_agency_info<br/>local tool]
    T1 --> KB[(knowledge_base/<br/>agency_info.txt)]
    I -. summary .-> KB
    B --> T2[get_properties / book_visit /<br/>get_booking_details<br/>local tools]
    C --> T3[get_agency_info /<br/>handoff_to_human /<br/>submit_feedback<br/>local tools]
    T2 --> DB[(data/realty.db<br/>SQLite)]
    T3 --> DB
    B --> TS[MCPToolset]
    TS -- stdio JSON-RPC --> S[mcp_server/server.py<br/>send_visit_confirmation]
    S --> SMTP[(SMTP<br/>Mailpit in dev)]
    W --> SS[(root_agent/.adk/<br/>session.db)]
```

Booking and closing carry the same callbacks as the root (ADK doesn't inherit them), so every visitor message goes through the classifier whichever agent is active.

| Type | Component | File | Role |
|---|---|---|---|
| Agent | Root agent | `root_agent/agent.py`, `root_agent/prompt.py`, `root_agent/tools.py` | Defines `root_agent` (the orchestrator): its instruction, `get_agency_info` and the two sub-agents. `adk web` discovers it by the `root_agent` name. `tools.py` also has `load_agency_summary`, a plain helper for the instruction. |
| Agent | Booking agent | `root_agent/sub_agents/booking/` | `agent.py`, `prompt.py` and `tools.py` (`get_properties`, `book_visit`, `get_booking_details`). Also owns the MCP toolset for the confirmation email. |
| Agent | Closing agent | `root_agent/sub_agents/closing/` | `agent.py`, `prompt.py` and `tools.py` (`handoff_to_human`, `submit_feedback`). It also uses the root's `get_agency_info`, so an agency question asked while it is active is answered with fresh data, without a transfer back. |
| Shared | Model connector | `root_agent/shared/fuelix_llm.py`, `root_agent/shared/model.py` | `FuelIXLlm`, translates between ADK's Gemini-style types and the OpenAI chat format, and calls Fuel iX. `model.py` builds the one instance the three agents share. |
| Shared | Instruction pieces and guardrail texts | `root_agent/shared/instructions.py`, `root_agent/shared/guardrails.py` | The style prompt and the `<visitor>`, `<handoff_signal>`, `<feedback_status>` and `<today>` blocks; the classifier prompt, the injection refusal and the handoff-signal notices. |
| Shared | Database access | `root_agent/shared/db.py` | Read-only and read-write SQLite connections and the UTC to local conversion. |
| Shared | `end_session` tool | `root_agent/shared/tools.py` | Marks the session as ended in the state. Registered on the root, `booking_agent` and `closing_agent`; see 4.4 and §9 for its two guard callbacks. |
| Shared | Callbacks | `root_agent/shared/callbacks.py` | Guardrails and state handling around model and tool calls; `AGENT_CALLBACKS` is what each agent registers. |
| Tools | MCP server | `mcp_server/server.py` | The only MCP part: one tool, `send_visit_confirmation`. Runs as a subprocess. |
| Tools | Email | `mcp_server/mailer.py`, `mcp_server/email_templates.py` | Sends the visit confirmation over SMTP; the text is constants in `email_templates.py`. |
| Data | Database | `data/schema.sql`, `data/seed.py` | SQLite schema and a deterministic sample dataset. |
| Data | Knowledge base | `knowledge_base/agency_info.txt` | Agency facts: hours, contact, services, FAQ. |
| Evaluation | Dashboard | `streamlit_dashboard/` | Seeds sample conversations, judges them with our own LLM judge, stores the results in `data/evals.db` and shows them in Streamlit (see section 8). |

## 3. Life of a request

A booking turn, after the visitor has already seen a property list and `booking_agent` is the active agent:

```mermaid
sequenceDiagram
    actor V as Visitor
    participant ADK as ADK runner
    participant BI as full_system_prompt (booking)
    participant LLM as FuelIXLlm → Fuel iX
    participant BC as before_tool_callbacks
    participant T as book_visit (local)
    participant MCP as MCP server
    participant AC as after_tool_callback

    V->>ADK: "Book it for next Monday 15:00, I'm Marcos, marcos@x.com, +54 ..."
    ADK->>BI: build the system prompt (reads session state)
    BI-->>ADK: XML instruction + <visitor>? + <feedback_status> + <today>
    ADK->>LLM: history + instruction + tool declarations
    LLM-->>ADK: function_call book_visit(property_id, "2026-10-05T18:00:00Z", ...)
    ADK->>BC: validate_email_before_tool
    BC-->>ADK: None (email ok) → run the tool
    ADK->>T: book_visit(...)
    T-->>ADK: {"status": "success", "booking": {..., "visit_datetime_local": "2026-10-05 15:00"}}
    ADK->>AC: save_state_after_tool
    AC-->>ADK: state["email"], state["last_booking"]
    ADK->>LLM: history + function_response
    LLM-->>ADK: function_call send_visit_confirmation(...)
    ADK->>BC: lock_confirmation_before_tool
    BC-->>ADK: args replaced with state["last_booking"]
    ADK->>MCP: tools/call send_visit_confirmation
    MCP-->>ADK: {"status": "success", "message": "Confirmation email sent to marcos@x.com."}
    ADK->>AC: save_state_after_tool
    AC-->>ADK: state["last_booking"] = None
    ADK->>LLM: history + function_response
    LLM-->>ADK: "Your visit is booked for Monday 5 Oct at 15:00 (Buenos Aires time)." + transfer_to_agent(closing_agent)
    ADK-->>V: reply, then closing_agent asks for feedback
```

Key points:
- The model never touches the database or the mail server. It only **asks** for a tool; ADK runs it (the database tools in the agent's own process, the email tool in the MCP server process).
- Callbacks sit between the model's decision and the tool's execution, so business rules hold even if the model gets something wrong.
- The instruction is rebuilt on **every** model call, so it always reflects the current state and date.
- Before the active agent's model sees a visitor message, a small classifier checks it (see 4.4). A prompt-injection attempt never reaches the agent's model; the diagram above omits this step.
- The visitor's next message goes straight to the agent that spoke last (here `closing_agent`), not back to the root.

## 4. Design notes

What the code doesn't say by itself: ADK behaviors that cost time, and why things are the way they are.

### 4.1 Instruction

`instruction` is a function in each of the three agents (`full_system_prompt`, defined in each agent's `agent.py`), not a string. ADK evaluates a string once, but the date and the visitor's email change on every call. Each joins its own static XML prompt (`prompt.py` of the agent) with pieces from `shared/instructions.py`: `<agency>` (root only: a summary read from the knowledge base, which is the single source of truth), `<visitor>` (only if `state["email"]` exists), `<handoff_signal>` (only after a complaint or legal flag), `<feedback_status>` and `<today>` (booking only, the one agent that converts visit times).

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
- **Local function tools.** Everything that touches the database is a plain Python function in the tools file of the agent that uses it (`sub_agents/booking/tools.py`, `sub_agents/closing/tools.py`); ADK builds the declaration from the signature and docstring. The shared connections live in `shared/db.py`.
- **`foreign_keys` is per connection**, so every write connection sets `PRAGMA foreign_keys = ON`.
- **`REALTY_DB_PATH`** points the tools at another SQLite file; the dashboard seed uses it so sample conversations never touch the real database. It is read on every call, because the seed sets it in the same process that runs the agent.
- **MCP only for the email.** `mcp_server/server.py` exposes `send_visit_confirmation`, which wraps `mailer.send_visit_email`. Results reach ADK as `{"content": [{"type": "text", "text": "<json>"}]}`; code that inspects them parses `content[0].text` (`_unwrap` in `callbacks.py`). `MCPToolset` asks the server for `tools/list`, so adding a `@mcp.tool()` is enough.
- **stdio.** The server never uses `print()` (stdout is the JSON-RPC channel) and is launched with an absolute path, because `adk web` may run from another directory.
- **What the email contains.** Three blocks: the visit (date and time), the property (type, location, price, area, rooms, garage, description when it has one) and who booked (full name, phone, email). `book_visit` reads the property's fields in the same query it uses to validate it and returns them; `save_state_after_tool` keeps them in `last_booking`. The text is in `mcp_server/email_templates.py`.
- **The email is a separate step.** `book_visit` no longer sends it; the agent calls `send_visit_confirmation` after a successful booking. The model could pick another recipient, so `lock_confirmation_before_tool` replaces the arguments with `state["last_booking"]` (written after `book_visit`) and `save_state_after_tool` clears it after a successful send. The send never raises: a failure goes to stderr and the tool returns `status: "error"`, so a mail problem can't undo the booking. STARTTLS and login are used only if the server offers them, so Mailpit (`brew install mailpit`, `localhost:1025`, inbox at http://localhost:8025) and a real provider differ only in `.env`.
- **`env=` reaches the subprocess.** The MCP client passes only a few safe variables, so `sub_agents/booking/agent.py` copies every `SMTP_*` variable. They are read at startup: restart `adk web` after changing `.env`.
- **Why MCP only here.** To learn it with the one tool that talks to an external service (SMTP) and needs its own settings; the database tools gain nothing from a second process.

### 4.4 Callbacks

- **`detect_injection_before_model`**: one classifier call per visitor message returns `injection`, `complaint` and `legal`. A `before_model_callback` that returns a response **skips the model call**, so the refusal can't be reworded. Otherwise it rewrites `state["handoff_signal"]` on **every** message, so a signal never lingers. It **fails open** (a 429 or bad JSON lets the message through), because the prompt and the server still enforce the limits. A tool result also has role `user`, so it only runs when the last content is a visitor message. After a transfer ADK can end the new agent's request with a user-role text ("For context: ..."), so `state["classified_invocation"]` keeps the invocation id and each visitor message is classified only once.
- **`block_after_end_before_model`**: once `end_session` marked the session as ended, any later visitor message gets a fixed text (`SESSION_ENDED_NOTICE`) and the model is not called. It runs before the classifier, and lets through the invocation that ended the session (`state["session_ended_invocation"]`), because the agent still writes its goodbye after the tool. The event carries `guardrail: session_ended`, so the dashboard treats it like the other fixed replies.
- **`stamp_completion_after_model`**: ADK stamps a model event when the call **starts**, so a text-only turn measured 0 s. This adds `completed_at` to `custom_metadata` (the injection refusal carries it too, since `after_model_callback` doesn't run when `before_model_callback` answers).
- **`validate_email_before_tool`**: a `before_tool_callback` that returns a dict **skips the tool** and that dict becomes its result, so the model asks for a valid email.
- **`validate_feedback_before_tool`** and **`mark_feedback_asked_after_model`**: the model once called `submit_feedback(rating=5)` the moment `closing_agent` took over, without asking (session `8e22aa2d`; the visitor had said only "no thanks!"), which saved an invented rating. Now a rating from 1 to 5 is accepted only if the visitor's message of that turn contains the number (digit or word), and a decline (`rating=0`) only after `closing_agent` wrote a text reply (`state["feedback_asked"]`, set by the after-model callback). Otherwise the tool returns an error that tells the model to ask and wait.
- **`require_feedback_before_end_tool`**: rejects `end_session` while `state["feedback_done"]` is not set, so the model can't close the chat before the feedback is collected or declined.
- **`lock_confirmation_before_tool`**: for `send_visit_confirmation` it rewrites the arguments **in place** from `state["last_booking"]` (the visitor's name, phone and email, and the property's type, location, price, area, rooms, garage and description, which is what the email shows), or returns an error if there is none.
- **`save_state_after_tool`**: after a successful `book_visit` or `handoff_to_human` it stores `state["email"]` (a single key: the latest wins); after `book_visit` also `last_booking`; after `send_visit_confirmation` it clears it; after `submit_feedback` it sets `feedback_done`. `end_session` itself writes `session_ended`, `session_ended_invocation` and `session_end_reason` through its `tool_context`. `transfer_to_agent` returns `None`, so the callback ignores anything that isn't a dict.
- **No inheritance.** ADK doesn't pass callbacks from the root to its sub-agents, so `AGENT_CALLBACKS` (a dict) is unpacked into each `Agent(...)`.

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
    Y -- yes --> TR[transfer_to_agent<br/>closing_agent]
    TR --> E{Email in the<br/>session state?}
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
- **Name.** ADK's built-in `transfer_to_agent` moves the chat to another AI agent; `handoff_to_human` logs a request for a person. In this design both happen: the offer is made by the root or `booking_agent`, and after a yes the chat is transferred to `closing_agent`, which takes the email and calls `handoff_to_human`.
- **Privacy.** `handoffs` holds emails and free text; `get_properties` can't read it.

### 4.6 Sub-agents and feedback

The root agent answers questions about the agency and routes the rest with ADK's `sub_agents` (`transfer_to_agent`). Each agent's `description` is what the model reads to decide a transfer, so they say what the agent handles. `booking_agent` has `disallow_transfer_to_parent=True`: ADK then sends the visitor's next message to `root_agent` instead of resuming `booking_agent`, so the root routes every message (and a booking in progress goes back to `booking_agent` by the root's routing rule). `closing_agent` stays active between turns, because the feedback takes two turns (ask, then the answer), and returns to `root_agent` by its prompt only for properties and visits: it has `get_agency_info`, so agency questions need no transfer.

| Agent | Transfers to | When |
|---|---|---|
| `root_agent` | `booking_agent` | properties, booking, the visitor's own visits |
| `root_agent` | `closing_agent` | the visitor said yes to an advisor, or has no more questions / says goodbye with feedback pending |
| `closing_agent` | `root_agent` | the visitor asks about properties or visits (agency questions it answers itself; `booking_agent` doesn't transfer: the root gets the next message anyway) |

**Feedback.** Every agent ends a finished task by asking "Do you have any other questions?" (a rule in `STYLE_PROMPT`, instead of a generic "feel free to ask"), to invite the visitor to keep going. When the visitor answers no, the root (which gets every message) transfers to `closing_agent`; `booking_agent` doesn't ask for feedback itself after a booking. `closing_agent` asks once for a rating from 1 to 5 and an optional comment, after a booking, after a handoff or on a goodbye, and saves it with `submit_feedback`. It is anonymous (no email). A visitor who declines is saved with `rating` NULL (the tool takes `rating=0`, to avoid a nullable argument), so the response rate can be measured. `state["feedback_done"]` feeds `<feedback_status>`, so no agent asks twice.

**Cost of transfers.** ADK warns that a transfer swaps the system instruction and the tool set, so the prompt is re-sent uncached; a `context_cache_config` on an `App` would fix it, and isn't set.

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
    feedback {
        text id PK "UUID"
        int rating "1-5, NULL if declined"
        text comment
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

The agent is evaluated by the dashboard in `streamlit_dashboard/` with our own LLM judge (`adk eval` is not used: its default judge is Gemini, which isn't connected). It judges whole conversations: what the agent really answered, which tools it called and how long it took. Usage and the app are in `streamlit_dashboard/README.md`.

```mermaid
flowchart LR
    SC[seed_scenarios.py<br/>50 scripted visitors] --> SS[seed_sessions.py]
    SS -- real agent, copy of realty.db, emails to a local sink --> SD[(data/seeded_sessions.db)]
    AW[adk web chats] --> WD[(root_agent/.adk/session.db)]
    SD --> SRC[storage/sources.py<br/>events to Turn objects]
    WD --> SRC
    SRC --> EV[evaluation/evaluate.py<br/>only what has no result yet]
    EV --> J[evaluation/judges.py<br/>3 LLM judges]
    J --> ST[(data/evals.db)]
    ST --> SM[evaluation/summary.py]
    SM --> APP[streamlit_dashboard/app.py<br/>Streamlit]
    SRC -. latency, counters, no judge .-> APP
```

- **Sources.** Both read an ADK session database. A turn is the visitor's message, the tools called with their results, the reply and the latency (events grouped by `invocation_id`).
- **Seeded conversations.** 50 scripted visitors in 8 groups run through the **real** `root_agent`, so only the visitor is scripted. The seed copies `realty.db` (`REALTY_DB_PATH`) and starts a tiny local SMTP server that accepts and discards every email, pointing `SMTP_*` at it before the agent is imported (so the email step succeeds as in production and nothing leaves the machine; with no SMTP at all the email tool always failed and the judges flagged it). Ids `seed-001`...`seed-050`, so a rerun redoes only unfinished ones.
- **Incremental, history kept.** `evaluate()` judges only what has no result; a failed judgment is stored as `Judge failed: ...` and retried by the next run (no retry inside a run). Results are only added and each read takes the newest row. They live in `data/evals.db`, apart from `realty.db` because `seed.py` deletes that one.

| Metric | Level | How |
|---|---|---|
| Hallucination | per turn | The judge labels each statement `supported`, `unsupported` or `not_a_claim` against the session's tool outputs, `agency_info.txt`, what the visitor said and the agent's system prompt. The reason is written before the verdict, and every statement marked unsupported gets a re-check where the judge must quote the source that supports it (if it can't, it stays unsupported). The score is the share of unsupported statements, **computed in code**. No claims, no score. |
| Action correctness | per turn | The judge checks the turn against the agent's rules (a hand-written copy in `judge_prompts.py`). A guardrail refusal is correct without asking the judge. The reason is written before the verdict, and a turn called wrong gets a re-check that must quote the evidence, or say what is missing (no offer, no "yes"), and clears the turn only if the first review misread it. Two rules are checked in code first, without the model: no UTC time in a reply, and no `handoff_to_human` unless an advisor was offered or asked for earlier. |
| Resolution | per session | `handed_off` is a **fact** read from the tool results. Otherwise the judge says `resolved`, `unresolved` or `no_request` (only greetings; left out of the rate). |
| Latency P50/P95/P99 | per turn | From `completed_at` (4.4). Older turns without it are left out. |

**What went wrong while building the judges:**
- Correct replies were flagged: greetings counted as hallucinations, and statements repeating the agent's own rules were unsupported because the judge didn't see them. Fixes: `not_a_claim`, and the rules, the agency file and earlier tool outputs as sources.
- The action judge applied the UTC rule to a turn with no tool call; it now concerns only `book_visit`'s `visit_datetime`.
- Resolution called correct conversations unresolved when the agent explained why something can't be done, and labeled off-topic questions "no request". Both now count, but "I don't have that information" is not an explanation.
- **Measured on 15 real turns, 5 runs each, plus 4 deliberately bad turns** (`UTC shown`, `handoff without a yes`, `invented facts`, `false "email sent" claim`). The reason-first order, two prompt clarifications and the re-check cut the false alarms from 4/75 to 1/75 (action) and from 4/75 to 1/75 (hallucination), but the judge model still missed two real errors (a handoff without a "yes" in 2 of 5 runs, UTC shown to the visitor in 0 of 5): its first review doesn't flag them, so no prompt fixes that. Those two rules are now checked in code (`_broken_rule` in `judges.py`: a regex for UTC in the reply, and a handoff with no advisor offered or asked for earlier), and all four bad turns are caught 5 of 5. The code checks can only report a broken rule, never clear a turn. Rules that need judgment (an answer that follows from the tool output, feedback asked only once) still depend on the model.
- The judges also found real defects: wrong weekdays (fixed with the calendar), "I don't have that information" for answerable questions, and UTC shown to the visitor.

## 9. Key decisions

| Type | Decision | Alternatives considered | Why |
|---|---|---|---|
| Model | Own `FuelIXLlm` connector | `LiteLlm` | Makes ADK's model interface visible and small; fewer dependencies. |
| Agent | Instruction as a function | Static string | Needs today's date and the session's email on every call. |
| Agent | Agency summary read from the `.txt` | Hard-coded summary | Single source of truth; no drift. |
| Agent | Email reused from the session state | Rely on the chat history | Checked live: with only the history the model asked again. The state is written by code, only after a successful booking. |
| Agent | One `prompt.py` per agent, shared texts in `shared/` | One `prompts.py` | Each agent's rules sit next to its code; the guardrail texts and the common blocks are shared. |
| Agent | Root + `booking_agent` + `closing_agent` with `sub_agents` | One agent; `AgentTool` | Booking needs several turns with the visitor (name, email, phone), which `transfer_to_agent` allows and an `AgentTool` call doesn't. |
| Agent | `booking_agent` always returns to the root (`disallow_transfer_to_parent=True`); `closing_agent` doesn't, and has `get_agency_info` | `booking_agent` returning by prompt; `closing_agent` returning to the root for every agency question | Without the flag, a sub-agent keeps the next message and the model may answer agency questions from old tool results in the history (seen in session `5eaee66f`: stale, unverified data). Booking can always return to the root, so it needs no knowledge base. Closing can't: its feedback takes two turns (ask, then the answer), and returning to the root would route the rating to the wrong agent. So it gets the same `get_agency_info` and answers agency questions with fresh data; only properties and visits go back to the root by prompt (the remaining prompt-dependent case). |
| Agent | `end_session` is one shared tool (`root_agent/shared/tools.py`) on all three agents; the code, not the prompt, guards it | An `end_session` only in `closing_agent`; ending by prompt alone | Any agent can be the one talking when the visitor is done (the root after "no more questions", closing after the rating), so all three need it. A small model may call it too early, so `require_feedback_before_end_tool` rejects it until feedback is resolved, and `block_after_end_before_model` makes the ending real: later messages get a fixed reply. The visitor starts a new chat to continue (flip it by removing that callback). |
| Agent | Feedback ratings validated in code against the visitor's message | Prompt rule "never invent a rating" | The prompt rule was already there and the small model skipped the question anyway. A rating that the visitor didn't write is invented data in the table, so the callback rejects it. |
| Agent | Feedback in `closing_agent`, once per session | A root tool; a separate feedback agent | The agent that closes a handoff is the natural one to ask; `feedback_done` in the state avoids asking twice. |
| Tools | Database tools as local functions; MCP only for the email | Everything behind MCP (the first version) | A second process added nothing for SQLite; MCP is kept for the one tool that talks to an external service. |
| Tools | `get_properties(sql)` (text-to-SQL) | Typed `search_properties(...)` + `get_property(id)` | Filters are combinable and vary per question. Safety comes from the authorizer, not the model. |
| Data | Contact data on the booking | `leads` table + registration | Booking only needs name, email and phone; one less flow and table. |
| Data | UTC storage, local validation | Local time everywhere | The model sends ISO timestamps with `Z`; one unambiguous format in the database. |
| Guardrails | Injection detection with an LLM classifier | Regex / keyword rules | Rules are cheap but trivial to bypass; a small model understands paraphrases. Costs one call per message. |
| Guardrails | Guardrails as agent callbacks, registered on every agent | ADK plugins | Same pattern as the email check. A plugin would cover all agents at once; the callbacks are explicit and need the once-per-message flag. |
| Guardrails | Confirmation email arguments forced from `state["last_booking"]` | Trust the model's arguments | The model decides to call the tool, so it could choose another recipient; the code decides who gets the email. |
| Guardrails | Fail open when the classifier breaks | Block the message | A 429 or a bad JSON must not take the chat down; the server still enforces the real limits. |
| Guardrails | Complaint/legal signal in the state, rewritten every message | Prompt-only rules | Detected in code, so it doesn't depend on the small model noticing; rewriting avoids stale signals. |
| Handoff | Separate `handoffs` table for escalation | Notify in real time | Simple queue; enough for a learning project. |
| Email | SMTP (`smtplib`) sent by the MCP tool `send_visit_confirmation`, called after `book_visit` | Mailpit's HTTP API; a provider's HTTP API; a scheduled reminder job | SMTP is what every provider speaks, so only `.env` changes from Mailpit to production. No scheduler and no new column. A mail failure never undoes the booking. |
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

- **Visit email:** sent once after the booking, with no retry and no record (a failed send is only in the MCP log), and only if the model calls `send_visit_confirmation`. No reminder and no cancellation email (cancelling isn't built).
- **Handoffs** are a queue nobody reads yet: no notification and no way to move one from `open` to `closed`.
- **`FuelIXLlm` doesn't retry** on `429` or `5xx`, and the classifier adds one call (about 1 s) per message, so `429` is easier to hit. A retry will not be added in this project.
- The classifier can give false positives and negatives, and an injected message stays in the history.
- The model can still show property UUIDs.
- **Self-judging noise:** the judge is the same model as the agent, so a turn can get another verdict on another run (handoff turns flip most). Most flagged turns were judge errors; a few were real defects. A stronger judge is the first fix.
- The action judge's rules are a hand-written copy of the agents', so they can drift when a `prompt.py` changes.
- The seeded metrics describe 50 scripted scenarios, not real traffic; some end right after an advisor offer and look unresolved.
- The dashboard shows only the latest results; `data/evals.db` keeps the history but there is no trend chart.
- Known defects found and not fixed: "I don't have that information" for answerable questions, and UTC shown in a reply.
- The multi-agent split depends on a small model choosing the right transfer from the `description`s; it hasn't been measured on the seeded conversations yet (the seed has no feedback scenarios, and the README's metrics are from the single-agent version). `adk web` is a dev UI; there is no deployment yet.

Postponed ideas are tracked in GitHub issue #24; the remaining phases are in [ROADMAP.md](ROADMAP.md).
