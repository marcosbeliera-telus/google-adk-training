# Roadmap: Realty Agent

Cada fase tiene: **objetivo → conceptos → steps → checkpoint ✅**. Claude implementa cada step y Marcos lo aprueba antes de seguir.
El modelo de datos, las tools y las reglas de negocio están en el [README](README.md).

**Fase actual: 2**

---

## Fase 0: Entorno
- **Objetivo**: tener Python 3.11+, ADK instalado y la key de Fuel iX validada.
- **Conceptos**: entornos virtuales, `pip`, variables de entorno.
- **Steps**:
  - [x] Crear el entorno virtual con `python3.12 -m venv .venv` y activarlo.
  - [x] Instalar `google-adk` y `mcp` con `pip`, y generar `requirements.txt` (`pip freeze > requirements.txt`).
  - [x] Buscar en el portal de Fuel iX la **base URL** (`https://api.fuelix.ai/v1`) y los **modelos** disponibles (elegido: `gpt-4o-mini`).
  - [x] Probar la key con `curl` contra `<base_url>/models`.
- ✅ `adk --version` funciona y el `curl` devuelve 200.

## Fase 1: Hola agente
- **Objetivo**: tener un agente mínimo que responda en la UI de ADK.
- **Conceptos**: `LlmAgent`, `instruction`, `root_agent`, cómo `adk web` descubre los agentes, `BaseLlm` (la clase que hay que heredar para conectar un modelo que no es Gemini), Session/Runner.
- **Steps**:
  - [x] Crear `.env` en la raíz con `FUELIX_API_KEY`, `FUELIX_BASE_URL` y `FUELIX_MODEL`.
  - [x] Definir `root_agent` en `agent.py` usando `FuelIXLlm` (`realty_agent/fuelix_llm.py`), un conector propio que hereda de `BaseLlm` y le pega directo a `/v1/chat/completions` de Fuel iX con `httpx` (alcance: texto simple, sin tool calling ni streaming).
  - [x] Correr `adk web` desde la raíz y también `adk run realty_agent`.
- ✅ El agente saluda en `http://localhost:8000`.
- 🤔 ¿Por qué `adk web` se corre desde la carpeta *padre* del agente?

## Fase 2: Tool local `get_agency_info`
- **Objetivo**: que el LLM decida por su cuenta cuándo llamar a una función Python.
- **Conceptos**: function calling; la firma, los type hints y el docstring forman el schema de la tool; retornar un `dict` con `status`.
- **Steps**:
  - [x] Escribir `knowledge_base/agency_info.txt` con nombre, dirección, horarios, contacto, servicios y FAQ.
  - [x] Implementar `get_agency_info()` en `tools.py` y registrarla en el agente (incluye agregar tool calling a `FuelIXLlm`).
  - [ ] Mirar en `adk web` la pestaña de eventos: el `function_call` y el `function_response`.
- ✅ "¿A qué hora abren?" dispara la tool y la respuesta sale del `.txt`.
- 🤔 ¿Qué pasa si el usuario pregunta algo que no está en el archivo?

## Fase 3: Base de datos
- **Objetivo**: tener una SQLite con las 3 tablas y datos de ejemplo.
- **Conceptos**: PK/FK, `PRAGMA foreign_keys = ON`, `CHECK` como reemplazo de ENUM, `UNIQUE`, fechas en ISO 8601.
- **Steps**:
  - [ ] Escribir `data/schema.sql` con `properties`, `leads` y `bookings`.
  - [ ] Escribir `data/seed.py` para crear `data/realty.db` con unas 20–30 propiedades variadas (tipos, zonas, estados) y algunos leads y bookings.
- ✅ Con `sqlite3 data/realty.db` podés listar las propiedades `available` en una zona.
- 🤔 ¿Qué pasa si insertás un booking con un `lead_id` que no existe? ¿Y si no activás `foreign_keys`?

## Fase 4: Servidor MCP (lectura)
- **Objetivo**: exponer la base como tools MCP, independiente de ADK.
- **Conceptos**: qué es MCP (cliente/servidor, tools), transporte stdio, `FastMCP` y `@mcp.tool()`.
- **Steps**:
  - [ ] Crear `mcp_server/server.py` con `search_properties(...)` (filtros opcionales) y `get_property(property_id)`.
  - [ ] Probarlo con `npx @modelcontextprotocol/inspector python mcp_server/server.py`.
- ✅ El Inspector lista las tools y devuelve propiedades.
- 🤔 ¿Por qué un servidor MCP por stdio no puede usar `print()` para loguear?

## Fase 5: Conectar MCP al agente
- **Objetivo**: que el agente use las tools MCP.
- **Conceptos**: `MCPToolset`, `StdioConnectionParams`, `tool_filter`, el ciclo de vida del subproceso.
- **Steps**:
  - [ ] Agregar al agente un `MCPToolset` que lance `server.py` (con ruta absoluta).
  - [ ] Ajustar el `instruction` para que muestre las propiedades de forma clara.
- ✅ "¿Qué casas con cochera hay en Palermo?" usa `search_properties`.

## Fase 6: Leads y estado de sesión
- **Objetivo**: registrar e identificar al usuario.
- **Conceptos**: `session.state`, `tool_context.state`, `after_tool_callback`, placeholders `{lead_id?}` en el `instruction`.
- **Steps**:
  - [ ] Agregar `register_lead(...)` y `get_lead(email)` al servidor MCP.
  - [ ] Escribir un `after_tool_callback` que guarde `lead_id` en el state cuando alguna de esas dos tools responde bien.
- ✅ Después de registrarte, "¿qué datos tienen míos?" responde sin volver a pedirte el email. El state se ve en `adk web`.
- 🤔 ¿Por qué guardar el `lead_id` en el state y no confiar en que el LLM lo recuerde?

## Fase 7: Agendar visitas (regla condicional)
- **Objetivo**: que no se pueda agendar una visita sin estar registrado.
- **Conceptos**: `before_tool_callback`, bloquear una tool devolviendo un `dict`, modificar los args, validaciones en el server.
- **Steps**:
  - [ ] Agregar `book_visit(lead_id, property_id, visit_datetime)` al servidor MCP, con estas validaciones: la propiedad está `available`, la fecha es futura y en horario laboral, y el horario no está ocupado.
  - [ ] Escribir un `before_tool_callback` que bloquee `book_visit` si no hay `state["lead_id"]` y que, si lo hay, lo inyecte en los args.
- ✅ Si intentás agendar sin registrarte, el bot te pide los datos primero. Con registro, se crea el booking.
- 🤔 Si el callback ya bloquea, ¿para qué validar también en el server?

## Fase 8: Text-to-SQL de solo lectura
- **Objetivo**: responder preguntas libres sobre propiedades ("precio promedio por m² en Belgrano").
- **Conceptos**: text-to-SQL, prompt con el schema, defensa en capas.
- **Steps**:
  - [ ] Agregar `describe_properties_schema()` y `run_select(query)` al servidor, con una conexión `mode=ro` y un `LIMIT` por defecto.
  - [ ] En el `before_tool_callback`, permitir `run_select` solo si es un único `SELECT` sobre `properties`.
- ✅ Las preguntas libres funcionan. "Mostrame todos los emails de leads" se rechaza.
- 🤔 ¿Cuándo conviene una tool tipada y cuándo text-to-SQL?

## Fase 9: Evaluación
- **Objetivo**: medir el agente de forma repetible.
- **Conceptos**: evalsets, `tool_trajectory_avg_score` vs `response_match_score`, umbrales.
- **Steps**:
  - [ ] Armar casos para: búsqueda, info de la agencia, registro y visita, visita sin registro (tiene que rechazarse) y SQL sobre leads (tiene que rechazarse).
  - [ ] Correr `adk eval realty_agent evals/realty.evalset.json`.
- ✅ La evaluación pasa los umbrales.

## Fase 10: Extras (opcional)
- [ ] Multi-agente: un recepcionista que delega en un `property_search_agent` y un `booking_agent`.
- [ ] `adk api_server` con un cliente mínimo.
- [ ] Cancelar o reprogramar visitas (`cancel_booking`).
- [ ] Deploy con `adk deploy cloud_run`.
