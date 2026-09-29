# Realty Agent: real estate chatbot with Google ADK

Customer-support chatbot for a real estate agency, built with **[Google Agent Development Kit (ADK)](https://google.github.io/adk-docs/)** and connected to a database through **MCP**.

> Educational project. The goal is to learn ADK: agents, tools, MCP, session state, callbacks and evaluation.

## What it does

- 🏠 **Browse available properties**: filters by type, area, price, rooms or garage, plus free-form questions.
- ℹ️ **Answer questions about the agency**: hours, address, services and FAQs.
- 👤 **Register the user and look up their data**: leads are identified by email.
- 📅 **Book a visit** to a property. **Only if the user is registered.**

## Architecture

```mermaid
flowchart LR
    U[User] --> W[adk web]
    W --> A[realty_agent<br/>LlmAgent]
    A <--> LLM[LLM via Fuel iX<br/>custom FuelIXLlm connector]
    A --> T[get_agency_info]
    T --> KB[(knowledge_base/<br/>agency_info.txt)]
    A --> CB{{Callbacks<br/>guardrails + state}}
    CB --> MCP[MCP Server<br/>FastMCP · stdio]
    MCP --> DB[(SQLite<br/>realty.db)]
```

- The **agent** decides which tool to use. The LLM is consumed through Fuel iX with `FuelIXLlm`, a custom connector (`realty_agent/fuelix_llm.py`, inherits from `BaseLlm`) that calls `/v1/chat/completions` directly.
- The **MCP server** is the only access point to the database.
- **Callbacks** enforce business rules before and after each tool call.

## Data model

```mermaid
erDiagram
    properties ||--o{ bookings : "is visited in"
    leads      ||--o{ bookings : "books"

    properties {
        int     id PK
        text    type "house | building | ph | land"
        real    price
        text    currency
        real    area_m2
        bool    has_garage
        int     rooms
        text    location
        text    status "available | reserved | sold"
        text    description
    }
    leads {
        int     id PK
        text    first_name
        text    last_name
        text    email UK
        text    phone
        text    created_at
    }
    bookings {
        int     id PK
        int     lead_id FK
        int     property_id FK
        text    visit_datetime
        text    status "scheduled | cancelled | done"
        text    created_at
    }
```

## Tools

| Tool | Type | Access |
|---|---|---|
| `get_agency_info()` | Local function tool | read |
| `search_properties(...)`, `get_property(id)` | MCP | read |
| `describe_properties_schema()`, `run_select(query)` | MCP (text-to-SQL) | read-only, `properties` only |
| `register_lead(...)`, `get_lead(email)` | MCP | write / read |
| `book_visit(property_id, visit_datetime)` | MCP | write |

## Business rules

1. **No registration, no visit.** `book_visit` is blocked unless there's a `lead_id` in the session state. `lead_id` is injected by a callback; the LLM never makes it up.
2. **Valid visits**: the property must be `available`, the date must be in the future and within business hours, and no two visits can be booked for the same property at the same time.
3. **Safe text-to-SQL**: only a single `SELECT` on `properties` is allowed. `leads` and `bookings` data can't be queried freely.

## Stack

Python 3.11+ · `venv` + `pip` · `google-adk` · `mcp` (FastMCP) · `httpx` → Fuel iX · SQLite

## Structure

```
├── realty_agent/      # ADK agent: agent.py, tools.py, callbacks.py, fuelix_llm.py
├── mcp_server/        # MCP server (server.py)
├── data/              # schema.sql, seed.py, realty.db
├── knowledge_base/    # agency_info.txt
├── evals/             # evaluation cases (adk eval)
└── .env               # FUELIX_API_KEY, FUELIX_BASE_URL, FUELIX_MODEL
```

## Quickstart

```bash
python3.12 -m venv .venv && source .venv/bin/activate  # create and activate the environment
pip install -r requirements.txt                        # install dependencies
# create .env at the project root with FUELIX_API_KEY, FUELIX_BASE_URL and FUELIX_MODEL
python data/seed.py                                     # create and seed realty.db
adk web                                                 # open http://localhost:8000
```

To evaluate: `adk eval realty_agent evals/realty.evalset.json`

## Roadmap

The step-by-step plan is in [ROADMAP.md](ROADMAP.md).
