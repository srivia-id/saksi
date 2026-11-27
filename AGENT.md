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
  free and fully offline. The live model call is wired in Stage 1.

## Stack

- **Language/runtime:** Python 3.12, standard library only (no third-party
  dependencies — `pip install -e .` is optional, `python -m saksi` works
  from a plain checkout).
- **Agent loop:** own structured tool-calling loop (a state machine:
  plan → search → fetch → extract → synthesize → report) in
  `saksi/loop.py`. No agent framework.
- **Search:** Keenable (T3 sponsor — free participant credits) with a
  public web-search fallback. Both are Stage 1 stubs; mock mode searches
  a local sample catalogue.
- **Fetching:** HTTP GET with a domain allowlist, timeout, and size cap;
  clean-text extraction before anything reaches the model.
- **Storage:** local files only — deadline calendar (JSON), brief outputs
  (Markdown + JSON), audit trail (append-only JSONL). No external
  database, no personal accounts.
- **Safety:** STOP-file kill switch, live run status (`status.json`),
  guardrails (allowlist + data/instruction separation) — see SAFETY.md.

## How to run

```bash
# Mock mode (free, offline, no key needed) — one full research run:
python -m saksi --mock

# With your own question:
python -m saksi --mock --question "How have Indonesian rice prices changed over the past year?"

# Live mode (Stage 1+): copy .env.example to .env, fill in MODEL_API_KEY,
# then run without --mock. In Stage 0 this exits with a clear "not wired yet" error.
cp .env.example .env
python -m saksi --question "..."

# Watch mode (deadline/release monitoring) arrives in Stage 2:
python -m saksi --watch

# Stop a running agent (creates the STOP file in the working directory):
./saksi-stop
# or: python -m saksi --create-stop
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
  moved deadline. (Stage 2.)
- **Release watch:** periodic outlooks from **BMKG** on the watch list;
  only changes are reported. (Stage 2.)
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
