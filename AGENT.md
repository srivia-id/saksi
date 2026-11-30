# AGENT.md — SAKSI

## Identity

- **Name:** SAKSI — Sumber-Aware Knowledge & Study Investigator
- **Track:** T3 Research & Study — Agentware Hackathon 2026
- **Function:** Autonomous research agent. It answers a research question
  from primary / official sources as a dated, cited brief, and watches
  deadlines and data releases on a watch list, reporting only changes.
- **Team:** Srivia (solo builder, assisted by AI coding tools — per event rules)

## Model

- **Agent model:** Muse Spark (Muse family, Meta) — runs the agent loop,
  search planning, fact extraction, and brief synthesis.
- The model is called via API; the key comes only from `.env`, never
  from the repo. Mock mode (Stage 0) needs no model call: planning is
  deterministic and synthesis is computed in code, so a mock run is
  free and fully offline. **The live model call is wired since Stage 3**
  (`saksi/model.py`): an OpenAI-compatible `/chat/completions` endpoint
  configured by `MODEL_API_KEY` + `MODEL_API_BASE_URL` + `MODEL_NAME`,
  used for planning only — it splits the question into sub-questions.
  Any failure (no credentials, timeout, HTTP error, unusable reply)
  falls back to the deterministic plan, and `--no-model` forces it.
  Model output is treated as data: instruction-like replies are
  dropped. Synthesis stays code-computed; derived figures are never
  taken from the model. **No model credential exists in the build
  environment** (checked 29 Nov 2026), so live runs there currently
  plan deterministically; the wiring is proven by stubbed-transport
  tests in `tests/test_model.py`.

## Stack

- **Language/runtime:** Python 3.12, standard library only (no third-party
  dependencies — `pip install -e .` is optional, `python3 -m saksi` works
  from a plain checkout).
- **Agent loop:** own structured tool-calling loop (a state machine:
  plan → search → fetch → extract → synthesize → report) in
  `saksi/loop.py`. No agent framework.
- **Search:** Keenable (T3 sponsor — free participant credits) with a
  public web-search fallback. Live since Stage 1: Keenable's keyless
  public endpoint (`GET /v1/search/public`) is the primary provider, an
  optional `KEENABLE_API_KEY` raises its rate limit, and DuckDuckGo
  (Lite + HTML) is the fallback when Keenable fails. Mock mode searches
  a local sample catalogue.
- **Fetching:** HTTP GET with a domain allowlist, timeout, and size cap;
  clean-text extraction before anything reaches the model.
- **Storage:** local files only — deadline calendar (JSON), brief outputs
  (Markdown + JSON), audit trail (append-only JSONL), watch state
  (`watch_state.json`) and watch log (`watch_log.jsonl`). No external
  database, no personal accounts.
- **Safety:** STOP-file kill switch, live run status (`status.json`),
  guardrails (allowlist + data/instruction separation + token budget),
  pre-commit secret scan — see SAFETY.md.

## How to run

```bash
# Mock mode (free, offline, no key needed) — one full research run:
python3 -m saksi --mock

# With your own question:
python3 -m saksi --mock --question "How have Indonesian rice prices changed over the past year?"

# Live mode (Stage 1, working): no key needed — search uses Keenable's
# keyless public endpoint, with a DuckDuckGo fallback. Optional key
# raises the search rate limit; with MODEL_API_KEY + MODEL_API_BASE_URL
# set, planning uses the live model call (Stage 3, planning only).
cp .env.example .env
python3 -m saksi --question "..."

# Watch mode (Stage 2, working): one check cycle over the deadline
# calendar — reports only changes, silent when nothing changed:
python3 -m saksi --watch
# Mock watch (free, offline): same cycle over sample calendar pages:
python3 -m saksi --watch --mock
# Periodic watch: 12 cycles, 30 minutes apart (STOP file or budget
# ends the loop cleanly between cycles):
python3 -m saksi --watch --interval 1800 --cycles 12

# Stop a running agent (creates the STOP file in the working directory):
./saksi-stop
# or: python3 -m saksi --create-stop
```

Every run writes a trace to `traces/<run-id>.jsonl` and a brief to
`outputs/<run-id>/brief.md` + `brief.json`. Run status is visible live
in `status.json`.

## Example uses

All examples are external and public — official data anyone (including
a judge) can verify without credentials:

- **Demo case — food-security brief:** *"How have Indonesian rice
  prices changed over the past year, and what do official releases say
  caused it — in the context of world food prices?"* Answered from
  **BPS** + **Badan Pangan Nasional (PIHPS)** data with **FAO** Food
  Price Index context. The agent computes the percentage changes itself
  and writes the brief in English, citing the original releases. This
  is the run recorded for the demo video.
- **Deadline watch:** registration deadlines for official scholarships
  (**LPDP / Kemendikbudristek**) — the agent checks the official
  announcement pages periodically and reports a new announcement or a
  moved deadline. Live since Stage 2 (`calendar.json`: LPDP Stage 2
  2026 results due 30 Nov 2026; Beasiswa Unggulan 2026 selection
  results, date TBD).
- **Release watch:** periodic outlooks from **BMKG** on the watch list;
  only changes are reported. Live since Stage 2 (rainy-season outlook
  2026/2027, released 22 Sep 2026, watched for updates).
- **Study brief:** a study question answered from official documentation
  of a technology (not blogs/forums), as a cited summary for self-study.

## Tool surface (minimal permissions)

| Tool | Function | Limits |
|---|---|---|
| `web_search` | Search for sources | Text queries only; results are untrusted data |
| `fetch_url` | Fetch page content | http/https only, allowlisted domains, 1 MB cap, 15 s timeout, GET only, no credentials |
| `extract_facts` | Extract dated claims from text | Output must pass the claim schema; failures are dropped and logged |
| `synthesize` | Compute derived figures + assemble the brief | Figures computed in code, not copied from sources |
| `write_brief` | Write brief.md + brief.json | Only into the run's output folder; secret-scanned first |
| `calendar_read` / `calendar_write` | Read/write the deadline calendar | Only the agent's own `calendar.json` |
| `watch_check` | Check one calendar entry's official source | Fetch (allowlisted) or official-host search fallback; a failed check is recorded, never treated as a change; a release is reported once, then silence until the page changes |
| `trace_log` | Append-only audit trail | The agent cannot edit or delete trace entries |

The agent has **no** tool for: sending messages/email to people,
executing arbitrary code, accessing files outside its working folder,
or any money transaction.

## Limits (stated honestly)

- Only public sources reachable without login; paywalled sources are
  not accessed and are recorded as coverage gaps.
- A citation means "this source states X on date T" — not a guarantee
  that X is true. Conflicting sources are shown, not hidden.
- Data freshness is bounded by the watch interval; the agent is not a
  real-time system.
- Questions outside research/study (transactions, messaging people,
  controlling devices) are out of scope — the agent declines and explains.
- Extraction quality is best on English/Indonesian sources.
- **Public output language: English** — README, AGENT.md, SAFETY.md,
  briefs, and the demo video are in English. Research sources remain
  the original Indonesian official releases + FAO; findings are
  presented in English with citations to the originals.
