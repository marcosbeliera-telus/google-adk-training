# Dashboard (Phase 13)

Evaluates the agent's conversations with our own LLM judge and shows the results in Streamlit. Run everything **from the project root**, as modules (`python -m ...`).

The folders follow the order of the pipeline:

```
streamlit_dashboard/
├── seed/         1. create sample conversations
│   ├── seed_scenarios.py   scripted visitor scenarios (constants only)
│   └── seed_sessions.py    plays them through the real agent -> data/seeded_sessions.db
├── storage/      2. read conversations, save results
│   ├── sources.py          adk web / seeded sessions -> Turn objects
│   ├── store.py            data/evals.db (eval_runs, turn_results, session_results)
│   └── evals_schema.sql    the tables of evals.db
├── evaluation/   3. judge and summarize
│   ├── judge_prompts.py    the judge prompts
│   ├── judges.py           Hallucination, Action Correctness, Resolution
│   ├── evaluate.py         incremental run: judges what has no result yet
│   └── summary.py          metrics from evals.db (no LLM calls)
└── app.py        4. Streamlit UI (theme in ../.streamlit/config.toml)
```

## What the app has
- **Sidebar:** source selector (`seeded` or `sessions`), the Evaluate button and a "How to read this" note.
- **Top, always visible:** live counters and latency (no judge needed), refreshed every 5 seconds.
- **Overview tab:** three indicator cards with a traffic light, three charts (resolution by group, latency histogram with P50/P95/P99, hallucination buckets), three donuts (sessions by group, action verdicts, hallucination) and the table by group.
- **Conversations tab:** filters by scenario group, hallucination range and action verdict, and three views: *Turns*, *Sessions* and *Chat* (a conversation read as a chat, with tool calls and the judge's verdict on each reply).
- The traffic-light limits are constants at the top of `app.py`.

## Commands
```bash
python -m streamlit_dashboard.seed.seed_sessions --count 5     # sample sessions (--reset starts clean)
python -m streamlit_dashboard.evaluation.evaluate --source seeded   # judge them (--source sessions for adk web ones)
streamlit run streamlit_dashboard/app.py                       # the dashboard, at http://localhost:8501
```

Databases (all in `data/`, gitignored): `seeded_sessions.db` (sample conversations), `evals.db` (judge results).
