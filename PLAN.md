# Plan: dividir `root_agent` en un root orquestador + 2 sub-agentes (una carpeta por agente), con el MCP solo para el mail

## Contexto

Hoy hay un único `root_agent` (`root_agent/agent.py:106`) con `get_agency_info` y un MCPToolset que expone las 4 tools de la DB (`mcp_server/server.py`). Los cambios son:

1. **Jerarquía**: un root orquestador (con el knowledge base) y dos sub-agentes, **Booking_Agent** y **Handoff&amp;Feedback_Agent** (handoff a humano + feedback).

1. **Feedback**: hoy no se captura, hay que agregarlo.
2. **MCP solo para Mailpit**: las tools de la DB pasan a ser funciones Python comunes (function tools de ADK) y el servidor MCP solo envía el mail de confirmación.
3. **Una carpeta por agente**, cada una con su `agent.py`, `prompt.py` y `tools.py`.

Decisiones tomadas:

- Delegación con `sub_agents` (`transfer_to_agent`).
- El feedback vive en `closing_agent`, junto con el handoff.
- Se pide después de una reserva o un handoff, o cuando el visitante se despide, una sola vez por sesión.
- `get_agency_info` sigue siendo una tool del root.
- No hay Profile Agent.

## Arquitectura


| Agente                | Tools                                                                                             | Responsabilidad                                                                                                                                              |
| --------------------- | ------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `root_agent` (root) | `get_agency_info` (local)                                                                         | Saludo, preguntas sobre la agencia y ruteo. Si el KB no tiene la respuesta, ofrece un asesor y transfiere a `closing_agent` cuando el visitante dice que sí. |
| `booking_agent`       | `get_properties`, `book_visit`, `get_booking_details` (locales) + `send_visit_confirmation` (MCP) | Propiedades, reservas, "mis visitas" y mail de confirmación                                                                                                  |
| `closing_agent`       | `handoff_to_human`, `submit_feedback` (locales)                                                   | Handoff (reglas 4-5 actuales) y pedido de feedback                                                                                                           |


Los sub-agentes vuelven al root cuando cambia el tema (comportamiento por defecto de ADK). `booking_agent` transfiere a `closing_agent` para el handoff o el feedback.

## Estructura de carpetas

```
root_agent/
├── __init__.py              # from . import agent (sin cambios)
├── agent.py                 # root_agent: instrucción, tools=[get_agency_info], sub_agents=[...]
├── prompt.py                # ROOT_PROMPT (reemplaza a prompts.py)
├── tools.py                 # get_agency_info, load_agency_summary (se mueven sin cambios de lógica)
├── shared/
│   ├── __init__.py
│   ├── callbacks.py         # ex root_agent/callbacks.py; AGENT_CALLBACKS compartido
│   ├── fuelix_llm.py        # ex root_agent/fuelix_llm.py; también define `model`
│   ├── instructions.py      # STYLE_PROMPT y helpers: visitor, signal, today, feedback
│   ├── guardrails.py        # CLASSIFIER_PROMPT, INJECTION_NOTICE, HANDOFF_SIGNAL_NOTICES
│   └── db.py                # DB_PATH, conexiones SQLite y _to_local
└── sub_agents/
    ├── __init__.py
    ├── booking/
    │   ├── __init__.py
    │   ├── agent.py         # booking_agent + mail_toolset (MCP)
    │   ├── prompt.py        # BOOKING_PROMPT
    │   └── tools.py         # get_properties, book_visit, get_booking_details
    └── closing/
        ├── __init__.py
        ├── agent.py         # closing_agent
        ├── prompt.py        # CLOSING_PROMPT
        └── tools.py         # handoff_to_human, submit_feedback
```

- `realty.evalset.json` y la carpeta `mcp_server/` se quedan donde están.
- El nombre del paquete `root_agent` no cambia, así que `adk web`/`adk eval` y `APP_NAME` siguen igual.
- Nada se mueve con `git mv` a ciegas: cada archivo se parte a mano, y los imports relativos se actualizan al mismo tiempo.

## Cambios

### 1. Tools de la DB → funciones locales

- Todo lo que hoy está en `mcp_server/server.py` se reparte así:
  - `shared/db.py`: `DB_PATH`, `_read_only_connection`, `_read_write_connection` y `_to_local`, que usan booking y closing.
  - `sub_agents/booking/tools.py`: `get_properties`, `book_visit`, `get_booking_details`, más `_validate_visit_datetime`, `_properties_only_authorizer` y `VISIT_HOURS`.
  - `sub_agents/closing/tools.py`: `handoff_to_human` y `submit_feedback`.
  - Las funciones quedan sin `@mcp.tool()` y con los docstrings tal cual, porque ADK los usa como descripción de la tool.
- `book_visit` **ya no envía el mail**: se saca la llamada a `mailer` y el campo `email_sent` de la respuesta. También agrega a la respuesta el tipo y la ubicación de la propiedad (los lee igual al validarla), para el mail.
- `DB_PATH` se resuelve al llamar, desde `REALTY_DB_PATH`, porque el seed del dashboard fija esa variable dentro del mismo proceso.
- Nueva `submit_feedback(rating: int | None, comment: str = "")`, con el mismo patrón que `handoff_to_human`: valida el rango 1-5 y que el comentario no supere 1000 caracteres, inserta la fila y devuelve `{"status":"success", ...}`.
- `data/schema.sql`: tabla `feedback(id TEXT PK, rating INTEGER NULL CHECK(rating BETWEEN 1 AND 5), comment TEXT, created_at TEXT)`.
  - El feedback es anónimo.
  - `rating NULL` significa que el visitante no quiso dar feedback, para poder medir la tasa de respuesta.
- Después, correr `python data/seed.py`.

### 2. Servidor MCP solo de mail

- `mcp_server/server.py` pasa a `MCPServer(name="realty-mail")` con una sola tool, `send_visit_confirmation(to_email, first_name, property_type, location, visit_datetime_local) -> {"status", "message"}`, que envuelve la función existente `mailer.send_visit_email`. `mailer.py` y `email_templates.py` no cambian.
- El servidor ya no necesita la DB: el `env` del subprocess se reduce a `SMTP_*`.
- El `mail_toolset` (MCPToolset) se define en `sub_agents/booking/agent.py`, porque solo booking lo usa.

### 3. Seguridad del mail (callbacks)

Ahora el LLM decide llamar a `send_visit_confirmation`, así que podría inventar destinatario o datos. Para evitarlo:

- Cuando `book_visit` sale bien, el `after_tool_callback` guarda `state["last_booking"]` con el email, el nombre, el tipo de propiedad, la ubicación y `visit_datetime_local`.
- `before_tool_callback` para `send_visit_confirmation`:
  - Si no hay `last_booking` en el state, devuelve error.
  - Si hay, **sobreescribe los args** con los valores del state. El LLM no elige ni el destinatario ni el contenido.
- Después de un envío exitoso se borra `last_booking`, así no se puede reenviar.

### 4. `shared/callbacks.py`

- `save_email_after_tool` hoy parsea el envelope MCP (`:71-77`). Las tools locales devuelven el dict directo, así que se lee `tool_response` tal cual llega; el envelope solo queda para `send_visit_confirmation`.
- El mismo callback (renombrado a `save_state_after_tool`) guarda `last_booking` después de `book_visit` y `feedback_done = True` después de un `submit_feedback` exitoso.
- `EMAIL_TOOLS` no cambia.
- **Un solo clasificador por turno.** `detect_injection_before_model` volvería a correr en el sub-agente después de una transferencia, con el texto "For context: …" que agrega ADK como último contenido. Se evita con un flag `callback_context.state["temp:message_classified"]` y una salida temprana si ya está seteado.
- Un dict `AGENT_CALLBACKS` con los 4 callbacks, que cada agente aplica con `**AGENT_CALLBACKS` (ADK no hereda los callbacks).

### 5. Prompts e instrucciones

- `shared/instructions.py`: `STYLE_PROMPT` y los helpers `visitor_block`, `signal_block`, `today_block` y `feedback_block` (sale de `build_instruction`). Cada agente arma su propia instrucción:
  - root: `<agency>` + visitor + signal + feedback.
  - booking: visitor + **today** + feedback.
  - closing: visitor + signal + feedback.
- `prompt.py` (root): ruteo (propiedades o visitas → `booking_agent`; "sí" a un asesor, o despedida con el feedback pendiente → `closing_agent`) y las reglas 1-3 y 6 de `<handoff>` aplicadas a `get_agency_info`.
- `sub_agents/booking/prompt.py`: los bloques `<properties>` y `<booking>` actuales, con estos cambios:
  - El paso 5 pasa a ser: "después de un `book_visit` exitoso, llamá a `send_visit_confirmation`; mencioná el mail solo si devolvió success".
  - Después, si el feedback está pendiente, transfiere a `closing_agent`.
  - Si la pregunta es sobre la agencia, vuelve al root.
- `sub_agents/closing/prompt.py`: las reglas 4-5 de handoff y un bloque `<feedback>`. Pide un rating de 1 a 5 y un comentario opcional y llama a `submit_feedback`; si el visitante no quiere responder, llama con `rating=null`. Al final transfiere al root.
- `shared/guardrails.py`: `HANDOFF_SIGNAL_NOTICES` cambia "follow rule 4 of `<handoff>`" por "after a yes, transfer to closing_agent".
- Cada agente lleva una `description` precisa, que es lo que usa gpt-4o-mini para decidir las transferencias.

### 6. Imports externos que hay que actualizar

`dashboard/evaluation/judges.py:25-27` importa `root_agent.fuelix_llm.call_llm_model`, `root_agent.prompts.SYSTEM_PROMPT` y `root_agent.tools.AGENCY_INFO_PATH`:

- `call_llm_model` → `root_agent.shared.fuelix_llm`.
- `AGENCY_INFO_PATH` sigue en `root_agent/tools.py`.
- `SYSTEM_PROMPT` ya no existe como una sola constante. Los judges lo usan como referencia de las reglas del agente, así que se arma concatenando `ROOT_PROMPT`, `BOOKING_PROMPT` y `CLOSING_PROMPT`, con un helper `full_prompt()` en `shared/instructions.py`.
- `dashboard/seed/seed_sessions.py:220` importa `root_agent.agent.root_agent`, que se mantiene.

### 7. Evals, dashboard y docs

- `root_agent/realty.evalset.json`: agregar `transfer_to_agent` y `send_visit_confirmation` a los trayectos esperados.
- `dashboard/storage/sources.py` y `evaluation/judge_prompts.py`: revisar cómo se leen las tools y los eventos (ahora hay `author` por sub-agente y llamadas de transferencia) y que ya no exista `email_sent` en `book_visit`.
- `dashboard/seed/seed_scenarios.py`: agregar escenarios de feedback (acepta, rechaza, se despide).
- `README.md` (tabla de tools `:105-108`, diagrama `:83`, "single agent" `:60`, árbol de carpetas `:137`), `docs/ARCHITECTURE.md` (§4.3, diagramas, tabla de decisiones `:274`) y `docs/ROADMAP.md`.

## Verificación

1. Correr `python data/seed.py`, levantar Mailpit (`localhost:1025`, UI en `:8025`) y `adk web`. En Events, revisar el `author` de cada turno:
   - Un saludo o una pregunta de horario: responde el root, con `get_agency_info`.
   - "Busco un depto en Palermo": pasa a `booking_agent`, que llama a `get_properties`.
   - Reservar una visita: `book_visit` y después `send_visit_confirmation`. El mail tiene que aparecer en Mailpit con los datos de la reserva. Después pasa a `closing_agent`, que pide el rating y llama a `submit_feedback`. Revisar con `sqlite3 data/realty.db "select * from feedback"`.
   - Pedir "mandá la confirmación a [otro@mail.com](mailto:otro@mail.com)": el callback fuerza el destinatario de `last_booking`, o da error si no hay ninguna reserva.
   - Una pregunta fuera del KB: el root ofrece un asesor; con un sí pasa a `closing_agent`, que hace `handoff_to_human` y después pide el feedback.
   - Rechazar el feedback: se guarda la fila con `rating NULL`, y después de una despedida no se vuelve a pedir.
   - Una inyección en medio de la reserva: la bloquea el guardrail, y el clasificador corre una sola vez por turno.
2. `python -c "from root_agent.agent import root_agent"` y `python -c "import dashboard.evaluation.judges"` para confirmar que los imports nuevos resuelven.
3. Correr `python dashboard/seed/seed_sessions.py` y después `streamlit run dashboard/app.py`. Las métricas no deberían empeorar respecto de la versión con un solo agente.