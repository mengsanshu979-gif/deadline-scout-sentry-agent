# DeadlineScout — tracing a contest-rules agent with Sentry

Submission project for the DEV **Sentry Agent Tracing Challenge**
(Dec 9–27, 2026, $3,000 across three $1,000 winners, tag `#sentrychallenge`).

## What the agent does
DeadlineScout answers one question about a DEV challenge page —
*"When do submissions close, in Asia/Shanghai time?"* — by:
1. fetching the official challenge page (tool call),
2. extracting the deadline sentence as evidence (tool call),
3. asking an OpenAI-compatible LLM to convert it, **only** from quoted evidence,
4. verifying the quoted sentence actually appears on the fetched page
   (evidence check — this is the fix the traces motivated).

## Tracing
Every run is one Sentry transaction with manual `gen_ai` spans:
- `gen_ai.invoke_agent` (root)
- `gen_ai.execute_tool` per tool call (fetch / extract / verify)
- `gen_ai.chat` per model call, with `gen_ai.usage.input_tokens` /
  `output_tokens` from the API response, model name, and latency.

`VERIFY=0 CONVERT=0` reproduces the v1 agent (no evidence check, no
deterministic timezone conversion) for A/B trace comparison; v2 adds
`verify_evidence`, v3 adds `convert_deadline` (the 0.5B model quoted the
deadline but never converted it — see `runs/`).

Without `SENTRY_DSN` the agent still runs; spans are no-ops and a local
JSON trace summary is printed instead (used for offline development).

## Run
```bash
pip install -r requirements.txt
export SENTRY_DSN="https://...@....ingest.sentry.io/..."   # free Developer plan
# Local open-weight model (what the recorded runs used):
#   llama-server -m qwen2.5-0.5b-instruct-q4_k_m.gguf -a qwen2.5-0.5b-instruct --port 18081
export LLM_BASE_URL="http://127.0.0.1:18081/v1"           # any OpenAI-compatible endpoint
export LLM_API_KEY="..."
export LLM_MODEL="qwen2.5-0.5b-instruct"
python agent.py https://dev.to/challenges/sentry-2026-12-02
```

## Honesty notes
- Built with AI assistance (allowed by challenge rules); all numbers in the
  DEV post come from real runs recorded in `runs/`.
- No fabricated traces, screenshots, or results.

## Screenshots
`screenshots/` holds the Sentry AI Agents dashboard, the AI Spans view of
run 6 (trace `eba8984821dd45d3ad6e9b52c456da8b`, 7.50s, 177+20 tokens),
and the Traces panel (18 spans from runs 6–7).
