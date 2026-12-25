# Pilot: agentic work OS (work in progress)

One agentic to-do list over Gmail, Calendar, Outlook and pasted chat messages. New signals re-rank and re-plan
your day, forgotten replies get a nudge with a draft ready, and nothing is ever sent without you.

## Status

| Part | State |
| --- | --- |
| Data model, encrypted token storage, config | Done |
| Extractor (Claude tool-use + rules fallback), date parser | Done |
| Prioritizer with explainable score chips | Done |
| Calendar-aware planner (gaps, blocks, at-risk) | Done |
| Drafter, nudger (owed replies and follow-ups), routines, briefs | Done |
| Gmail / Google Calendar / Outlook connectors | Written, not yet tested against live accounts |
| Demo seed and scenarios | Done |
| FastAPI routes, OAuth login, SSE, background jobs | Not built yet |
| Web frontend | Not built yet |
| Automated tests | Not written yet |

## Run what exists

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # optional; the agent works without an API key
python scripts/smoke.py         # seeds a demo inbox and prints the ranked list, drafts and alerts
```

Set `ANTHROPIC_API_KEY` in `.env` to use Claude for extraction and drafts instead of the rules engine.

## Layout

```
app/config.py, crypto.py, db.py, models.py   settings, token encryption, schema
app/agent/                                   extractor, scoring, planner, drafter, nudger, pipeline, routines, brief
app/connectors/                              gmail, gcal, outlook (Microsoft Graph)
app/demo.py                                  demo inbox + live scenarios
scripts/smoke.py                             end-to-end check
```
