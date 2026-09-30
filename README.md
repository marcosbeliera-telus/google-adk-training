# Realty Agent: real estate chatbot with Google ADK

Customer-support chatbot for a real estate agency, built with **[Google Agent Development Kit (ADK)](https://google.github.io/adk-docs/)** and connected to a database through **MCP**.

> Educational project. Use ADK: agents, tools, MCP, session state, callbacks and evaluation.

## How to use it

```bash
python3.12 -m venv .venv && source .venv/bin/activate  # create and activate the environment
pip install -r requirements.txt                        # install dependencies
# create .env at the project root with FUELIX_API_KEY, FUELIX_BASE_URL and FUELIX_MODEL
python data/seed.py                                     # create and seed data/realty.db
adk web                                                 # start the ADK dev UI
```

Open `http://localhost:8000`, pick `realty_agent` in the dropdown and try these queries in order:

| # | Query | What happens | Status |
|---|---|---|---|
| 1 | *What time do you open on Saturdays?* | Answers from the knowledge base (`get_agency_info`). | ✅ |
| 2 | *What properties do you have in Palermo?* | Lists properties in that area (`search_properties`). | ✅ |
| 3 | *Book a visit to that property for next Monday at 11:00.* | Asks for your name, email and phone. A `before_tool_callback` checks the email format, then `book_visit` saves the booking and your email is kept in the session state. | 🚧 In dev |
| 4 | *What are the details of my visit?* | Asks for your email (unless it's already in the session state), then `get_booking_details(email)` looks it up. If no booking matches, the agent reveals nothing. Try it with `ana.garcia@example.com`. | 🚧 In dev |
| 5 | *Can I pay with crypto?* | Not in the knowledge base, so the agent offers a human advisor, asks for your email and calls `handoff_to_agent`. | 🚧 In dev |

## What it does

- 🏠 **Browse available properties**: filters by type, area, price, rooms or garage.
- ℹ️ **Answer questions about the agency**: hours, address, services and FAQs.
- 📅 **Book a visit** to a property with just your name, email and phone, and look up your visit later by email.
- 🙋 **Hand off to a human advisor** when the agent can't answer a question.

## Architecture

```mermaid
flowchart LR
    U[User] --> W[adk web]
    W --> A[realty_agent<br/>LlmAgent]
    A <--> LLM[LLM via Fuel iX<br/>custom FuelIXLlm connector]
    A --> T[get_agency_info]
    T --> KB[(knowledge_base/<br/>agency_info.txt)]
    A --> CB{{Callbacks<br/>guardrails + state}}
    CB --> MCP[MCP Server<br/>MCPServer · stdio]
    MCP --> DB[(SQLite<br/>realty.db)]
    MCP -->|handoff_to_agent| H[/Human advisor<br/>handoffs table/]
```

- The **agent** decides which tool to use. The LLM is consumed through Fuel iX with `FuelIXLlm`, a custom connector (`realty_agent/fuelix_llm.py`, inherits from `BaseLlm`) that calls `/v1/chat/completions` directly.
- The **MCP server** is the only access point to the database.
- **Callbacks** enforce business rules before and after each tool call.
- **Handoff**: when the agent can't answer from the knowledge base or the database, `handoff_to_agent` logs the question in `handoffs` for a human advisor to pick up — it doesn't notify anyone in real time, it's just a queue.

## Data model

```mermaid
erDiagram
    properties ||--o{ bookings : "is visited in"

    properties {
        string  id PK
        text    type "house | building | ph | land"
        real    price
        text    currency
        real    area_m2
        bool    has_garage
        int     rooms
        text    location
        text    status "available | reserved | sold"
        text    description
        date    created_at
    }
    bookings {
        string  id PK
        string  property_id FK
        text    first_name
        text    last_name
        text    email
        text    phone
        text    visit_datetime
        text    status "scheduled | cancelled | done"
        text    created_at
    }
    handoffs {
        string  id PK
        text    email
        text    question
        text    status "open | closed"
        date    created_at
    }
```

`handoffs` stands alone: it's the queue of questions a human advisor has to answer.

## Tools

| Tool | Type | Access |
|---|---|---|
| `get_agency_info()` | Local function tool | read |
| `search_properties(...)`, `get_property(id)` | MCP | read |
| `book_visit(property_id, visit_datetime, first_name, last_name, email, phone)` | MCP | write |
| `get_booking_details(email)` | MCP | read |
| `handoff_to_agent(email, question)` | MCP | write |

## Business rules

1. **Valid email first.** A `before_tool_callback` checks the email format before `book_visit`, `get_booking_details` or `handoff_to_agent` reach the database.
2. **Your visits only.** `get_booking_details` returns data only for bookings that match the given email; otherwise the agent reveals nothing.
3. **Valid visits**: the property must be `available`, the date must be in the future and within business hours, and no two visits can be booked for the same property at the same time.
4. **Hand off instead of guessing.** If the answer isn't in the knowledge base or the database, the agent offers a human advisor and calls `handoff_to_agent`.

## Stack

Python 3.11+ · `venv` + `pip` · `google-adk` · `mcp` (MCPServer) · `httpx` → Fuel iX · SQLite

## Structure

```
├── realty_agent/      # ADK agent: agent.py, tools.py, callbacks.py, fuelix_llm.py
├── mcp_server/        # MCP server (server.py)
├── data/              # schema.sql, seed.py, realty.db
├── knowledge_base/    # agency_info.txt
├── evals/             # evaluation cases (adk eval)
└── .env               # FUELIX_API_KEY, FUELIX_BASE_URL, FUELIX_MODEL
```

## Evaluation

`adk eval realty_agent evals/realty.evalset.json`

## Roadmap

The step-by-step plan is in [ROADMAP.md](ROADMAP.md).
