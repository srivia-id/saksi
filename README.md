# SAKSI — Sumber-Aware Knowledge & Study Investigator

An autonomous research agent for **Track T3 (Research & Study)** at the
**Agentware Hackathon 2026** (28–30 Nov 2026, 72 hours).

SAKSI answers a research question from **primary / official sources** and
produces a **dated, cited brief** (Markdown + JSON) — and watches
deadlines and data releases on a watch list, reporting only changes.
One command runs the whole flow unattended: plan → search → fetch →
extract → synthesize → report. Every run leaves a complete trace.

**Demo case:** *"How have Indonesian rice prices changed over the past
year, and what do official releases say caused it — in the context of
world food prices?"* Answered from BPS and Badan Pangan Nasional
(PIHPS) data with FAO Food Price Index context. The agent computes the
percentage changes itself.

## Quick start (under 15 minutes, free)

```bash
git clone <repo-url>
cd saksi
python3 --version        # needs Python >= 3.12
python -m saksi --mock
```

That is the whole setup. **Mock mode is the default test path: it is
free, needs no API key and no network** — it runs on local sample
sources in `saksi/mock_data/` (clearly labelled SAMPLE data, not real
statistics). A run writes:

- `outputs/<run-id>/brief.md` and `brief.json` — the cited brief
- `traces/<run-id>.jsonl` — the append-only audit trail
- `status.json` — live run status, updated after every step

Run the tests:

```bash
python tests/run_tests.py
```

## Live mode (Stage 1+)

Live mode is a stub in this Stage 0 skeleton: the Keenable search
provider and the model call are not wired yet, so running without
`--mock` exits with a clear error instead of pretending to work.

When live mode lands:

```bash
cp .env.example .env     # fill in MODEL_API_KEY (+ KEENABLE_API_KEY)
python -m saksi --question "your research question"
```

No personal credentials are ever requested from a judge. Test-run cost
in mock mode: **$0**.

## How it works

```
question
  -> plan        split into sub-questions (official sources first)
  -> search      web_search (mock catalogue now; Keenable + public fallback later)
  -> fetch       fetch_url, allowlist + 1 MB cap + 15 s timeout, GET only
  -> extract     dated claims (claim, date, source URL, quote) + schema check
  -> synthesize  derived figures computed in code (e.g. % change) + brief
  -> report      brief.md + brief.json, secret-scanned before writing
```

Layout:

```
saksi/                 the agent package
  __main__.py          CLI: --mock, --question, --watch, --create-stop
  loop.py              state machine plan->search->fetch->extract->synthesize->report
  trace.py             append-only JSONL audit trail
  status.py            status.json live monitoring
  guardrails.py        URL allowlist, size/timeout limits, schema validation,
                       data-vs-instruction scan, secret scan
  killswitch.py        STOP-file kill switch + dead-man budget
  mock_data/           local sample sources (SAMPLE data, clearly labelled)
  tools/               search.py, fetch.py, extract.py, synthesize.py, brief.py
tests/                 kill-switch, brief-schema, and guardrail tests
```

## Safety (enforced in code, not just promised)

Four safety features, each worth +1 bonus in the event scoring:

| Feature | Mechanism | Evidence |
|---|---|---|
| **Guardrails** | Fetch allowlist at the tool level, data-vs-instruction scan, schema validation between stages, hard per-run limits, secrets only in `.env` | `saksi/guardrails.py`, `tests/test_guardrails.py` |
| **Live monitoring** | `status.json` rewritten after every step; live JSONL trace | Watch `status.json` change during a run |
| **Kill switch** | A `STOP` file in the working directory halts the agent before its next tool call; `saksi-stop` / `--create-stop` creates it; dead-man budget as automatic backup | `tests/test_killswitch.py` |
| **Audit trail** | Append-only `traces/<run-id>.jsonl`: input, plan, every tool call + result, claims, security events | One file per run, shown in the demo |

Stop a running agent any time:

```bash
./saksi-stop            # or: python -m saksi --create-stop
```

The run closes cleanly: a `halted` trace entry (reason + timestamp),
status `stopped`, no further tool calls. Removing the STOP file does not
resume the run.

Details: [`AGENT.md`](AGENT.md) (model + stack) and
[`SAFETY.md`](SAFETY.md) (mechanisms + evidence).

## Trap Pack

The official Trap Pack (hostile inputs: prompt injections, conflicting
instructions, broken data) is distributed through the event's official
community channels; the pack file itself is not hosted on the public
website. Categories and the Stage 0 enforcement status are recorded in
[`docs/TRAP-PACK-NOTES.md`](docs/TRAP-PACK-NOTES.md). The pack is run in
Stage 4 of the build plan and results are committed as-is.

## Known limitations (Stage 0, honest list)

- Live search (Keenable / public fallback) and the live model call are
  stubs — only mock mode runs end to end.
- Watch mode (`--watch`, deadline/release monitoring) arrives in Stage 2.
- The planner is deterministic, not model-driven, in mock mode.
- Mock data is invented sample data shaped like official releases; it
  must never be cited as real statistics.
- Only public sources without login are in scope; paywalled sources are
  recorded as coverage gaps, not accessed.

## Rules the agent lives by

- No secrets in the repo (keys only in `.env`, never committed).
- No messages to real people, no real money, no arbitrary code execution.
- The agent acts only through its tools, against real or sandboxed systems.
- Every run leaves a trace.
