# Realty Agent: chatbot inmobiliario con Google ADK

Chatbot de atención al cliente para una inmobiliaria, construido con **[Google Agent Development Kit (ADK)](https://google.github.io/adk-docs/)** y conectado a una base de datos mediante **MCP**.

> Proyecto educativo. El objetivo es aprender ADK: agentes, tools, MCP, estado de sesión, callbacks y evaluación.

## Qué hace

- 🏠 **Consultar propiedades disponibles**: filtros por tipo, zona, precio, ambientes o cochera, y también preguntas libres.
- ℹ️ **Informar sobre la inmobiliaria**: horarios, dirección, servicios y preguntas frecuentes.
- 👤 **Registrar al usuario y consultar sus datos**: el lead se identifica por email.
- 📅 **Agendar una visita** a una propiedad. **Solo si el usuario está registrado.**

## Arquitectura

```mermaid
flowchart LR
    U[Usuario] --> W[adk web]
    W --> A[realty_agent<br/>LlmAgent]
    A <--> LLM[LLM vía Fuel iX<br/>conector propio FuelIXLlm]
    A --> T[get_agency_info]
    T --> KB[(knowledge_base/<br/>agency_info.txt)]
    A --> CB{{Callbacks<br/>guardrails + state}}
    CB --> MCP[MCP Server<br/>FastMCP · stdio]
    MCP --> DB[(SQLite<br/>realty.db)]
```

- El **agente** decide qué tool usar. El LLM se consume vía Fuel iX con `FuelIXLlm`, un conector propio (`realty_agent/fuelix_llm.py`, hereda de `BaseLlm`) que llama directo a `/v1/chat/completions`.
- El **servidor MCP** es el único punto de acceso a la base de datos.
- Los **callbacks** controlan las reglas de negocio antes y después de cada tool.

## Modelo de datos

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

| Tool | Tipo | Acceso |
|---|---|---|
| `get_agency_info()` | Function tool local | lectura |
| `search_properties(...)`, `get_property(id)` | MCP | lectura |
| `describe_properties_schema()`, `run_select(query)` | MCP (text-to-SQL) | solo lectura, solo `properties` |
| `register_lead(...)`, `get_lead(email)` | MCP | escritura / lectura |
| `book_visit(property_id, visit_datetime)` | MCP | escritura |

## Reglas de negocio

1. **Sin registro no hay visita.** `book_visit` se bloquea si no hay un `lead_id` en el estado de la sesión. El `lead_id` lo inyecta el callback, nunca lo inventa el LLM.
2. **Visitas válidas**: la propiedad tiene que estar `available`, la fecha tiene que ser futura y en horario laboral, y no puede haber dos visitas a la misma propiedad en el mismo horario.
3. **Text-to-SQL seguro**: solo se permite un `SELECT` sobre `properties`. Los datos de `leads` y `bookings` no se consultan libremente.

## Stack

Python 3.11+ · `venv` + `pip` · `google-adk` · `mcp` (FastMCP) · `httpx` → Fuel iX · SQLite

## Estructura

```
├── realty_agent/      # agente ADK: agent.py, tools.py, callbacks.py, .env
├── mcp_server/        # servidor MCP (server.py)
├── data/              # schema.sql, seed.py, realty.db
├── knowledge_base/    # agency_info.txt
└── evals/             # casos de evaluación (adk eval)
```

## Quickstart

```bash
python3.12 -m venv .venv && source .venv/bin/activate  # crear y activar el entorno
pip install -r requirements.txt                        # instalar dependencias
# crear .env en la raíz con FUELIX_API_KEY, FUELIX_BASE_URL y FUELIX_MODEL
python data/seed.py                                     # crear y poblar realty.db
adk web                                                 # abrir http://localhost:8000
```

Para evaluar: `adk eval realty_agent evals/realty.evalset.json`

## Roadmap

El paso a paso está en [ROADMAP.md](ROADMAP.md).
