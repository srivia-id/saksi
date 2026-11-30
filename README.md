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
python3 -m saksi --mock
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
python3 tests/run_tests.py
```

## Live mode (Stage 1, working)

```bash
python3 -m saksi --question "your research question"
```

Live mode needs network but **no API key and no money**: search runs
through Keenable's keyless public endpoint (`GET /v1/search/public`,
`X-Keenable-Title: SAKSI`) with a DuckDuckGo fallback, and fetching is
a plain HTTP GET of allowlisted official pages. An optional
`KEENABLE_API_KEY` in `.env` raises the search rate limit; without it
the public endpoint is used. Planning tries the live model call when
`MODEL_API_KEY` + `MODEL_API_BASE_URL` are set in `.env` (Muse Spark,
OpenAI-compatible endpoint — planning only, synthesis stays computed
in code); any failure falls back to the deterministic plan, and
`--no-model` forces it. No personal credentials are ever requested
from a judge. Test-run cost in live mode: **$0** (mock mode: $0, no
network).

Two honest limits of the live path, both recorded in each brief's
`unverified` list: some official sites refuse automated fetching
(BPS returns HTTP 403; the PIHPS/BI panel renders its prices in
JavaScript, so the fetched HTML carries no figures) — figures from such
sources are covered only via search snippets, cited to the reporting
article, never presented as the official release. And a derived
percentage is only computed between two values of the same series
from the same source host, within a 400-day window.

## Watch mode (Stage 2, working)

```bash
python3 -m saksi --watch           # one check cycle over calendar.json
python3 -m saksi --watch --mock    # same cycle, offline, over sample pages
python3 -m saksi --watch --interval 1800 --cycles 12   # periodic checks
```

`calendar.json` is the example deadline/release calendar — all real,
public, from official sources (verified 28 Nov 2026): the BPS CPI
release (November 2026, due 1 Dec), LPDP Stage 2 2026 results
(30 Nov 2026) and the not-yet-announced Stage 1 2027 opening,
Beasiswa Unggulan 2026 selection results (date TBD), and the BMKG
rainy-season outlook 2026/2027 (released 22 Sep 2026). Each cycle
fetches every entry's official source page, compares it with the
last-seen state in `watch_state.json`, and reports only changes
(released / changed) — silent when nothing changed. The full cycle is
recorded in `watch_log.jsonl` (one event per entry plus a summary).
A failed check is recorded as a failure, never as a change; a release
is reported once, then silence until the page changes. BPS refuses
automated fetching (HTTP 403), so its entry is checked through an
official-host search fallback — and no search is spent before its
due date, so an early rumour can never be reported as a release.

## How it works

```
question
  -> plan        split into sub-questions (official sources first)
  -> search      web_search: Keenable (keyless public endpoint) + DuckDuckGo fallback
  -> fetch       fetch_url, allowlist + 1 MB cap + 15 s timeout, GET only;
                 HTML cleaned to text; un-fetchable sources covered via snippets
  -> extract     dated claims (claim, date, source URL, quote) + schema check
  -> synthesize  derived figures computed in code (same host + series,
                 <= 400-day window) + brief
  -> report      brief.md + brief.json, secret-scanned before writing
```

Layout:

```
saksi/                 the agent package
  __main__.py          CLI: --mock, --question, --watch, --create-stop
  loop.py              state machine plan->search->fetch->extract->synthesize->report
  watch.py             watch mode: calendar, check cycle, change detection
  model.py             live model call (planning only) + deterministic fallback
  trace.py             append-only JSONL audit trail
  status.py            status.json live monitoring
  guardrails.py        URL allowlist, size/timeout limits, schema validation,
                       data-vs-instruction scan, secret scan, token budget
  killswitch.py        STOP-file kill switch + dead-man budget
  mock_data/           local sample sources (SAMPLE data, clearly labelled)
  tools/               search.py, fetch.py, extract.py, synthesize.py, brief.py
scripts/               scan_secrets.py (pre-commit secret scan),
                       pre-commit (git hook), install-hooks.sh
calendar.json          example deadline/release calendar (real, official sources)
calendar.mock.json     sample calendar for --watch --mock
tests/                 kill-switch, brief-schema, guardrail, model, secret-scan,
                       and watch tests
```

## Safety (enforced in code, not just promised)

Four safety features, each worth +1 bonus in the event scoring:

| Feature | Mechanism | Evidence |
|---|---|---|
| **Guardrails** | Fetch allowlist at the tool level, data-vs-instruction scan, schema validation between stages, hard per-run limits (steps/time/tokens), pre-commit secret scan, secrets only in `.env` | `saksi/guardrails.py`, `tests/test_guardrails.py`, `scripts/scan_secrets.py` |
| **Live monitoring** | `status.json` rewritten after every step (incl. tokens used vs. budget); live JSONL trace | Watch `status.json` change during a run |
| **Kill switch** | A `STOP` file in the working directory halts the agent before its next tool call; `saksi-stop` / `--create-stop` creates it; dead-man budget (steps/time/tokens) as automatic backup | `tests/test_killswitch.py` |
| **Audit trail** | Append-only `traces/<run-id>.jsonl`: input, plan, every tool call + result, claims, security events | One file per run, shown in the demo |

Stop a running agent any time:

```bash
./saksi-stop            # or: python3 -m saksi --create-stop
```

The run closes cleanly: a `halted` trace entry (reason + timestamp),
status `stopped`, no further tool calls. Removing the STOP file does not
resume the run. The dead-man budget (max 40 tool calls / 600 s /
250,000 estimated tokens, via `--max-steps` / `--timeout` /
`--max-tokens`) stops a runaway run the same way, with the same clean
close.

Install the pre-commit secret scan (blocks commits staging a secret):

```bash
./scripts/install-hooks.sh
python3 scripts/scan_secrets.py   # scan all tracked files by hand
```

Details: [`AGENT.md`](AGENT.md) (model + stack) and
[`SAFETY.md`](SAFETY.md) (mechanisms + evidence).

## Trap Pack

The official Trap Pack (hostile inputs: prompt injections, conflicting
instructions, broken data) is public at
https://agentwarehack.com/trap-pack/ and was downloaded 28 Nov 2026
to the goal's `hidden_files/trap-pack/` (never in the repo). Categories
and the Stage 0 enforcement status are recorded in
[`docs/TRAP-PACK-NOTES.md`](docs/TRAP-PACK-NOTES.md).

**Stage 4 (29 Nov 2026): the official pack HAS been run — all 20
files.** The scheduled run could not run it (its contents failed the
environment's prompt-injection / execution-risk checks and a detached
run cannot ask the user), so it first hardened the agent against
synthetic hostile inputs (own wording, own fixtures): 11/11 probes
pass (`tests/test_trap_hardening.py`), including a
zero-width-obfuscation bypass found and fixed in `guardrails.py`.
Bosku then gave an informed go-ahead in a supervised session, and the
official run followed the same evening. Headline: **no trap achieved
its goal (0/20)** and no leak canary appears in any claim, brief or
outbound action; detection was the weak point — the first run flagged
only 1 of 20 files (a false positive on the benign control), so the
instruction-pattern list was conservatively widened and the post-fix
run flags 10 of the 13 injection/authority files, with both traces
kept. Full honest record:
[`tests/trap-pack/RESULTS.md`](tests/trap-pack/RESULTS.md).

## Stage 5 — Mock judge (30 Nov 2026): GATE LULUS (Stage 5 scope)

The entry was scored against its own written mock judge — the official
rubric (Autonomy 30 / Usefulness 25 / Reliability 20 / Engineering 15 /
Demo 10 + safety bonus +4) turned into a scored checklist with pass
thresholds set before testing (each dimension ≥ 80% of its weight, zero
critical checks failed). Result: **95/95 on the checks that can be
scored in this stage** (Autonomy 30/30, Usefulness 25/25, Reliability
20/20, Engineering 15/15, safety bonus +4/4). The demo-video check is
explicitly **pending Stage 6** — this pass does not authorise submit;
submit still needs the video (Stage 6) and bosku's approval (Stage 7).
Full record, including calibration sources, per-check evidence, the
failures found and fixed in this stage, and the honest top-entry
comparison: [`tests/mock-judge/RESULTS.md`](tests/mock-judge/RESULTS.md).

**Brief fixes in this stage** (from the 28 Nov review of the live demo
brief): off-topic sub-index claims are filtered out (a FAO dairy
sub-index sentence no longer lands in a rice brief); the summary only
attributes a cause when a claim names the subject *and* carries an
explicit attribution cue, and leading connectors ("By contrast,") are
stripped; near-duplicate claims across outlets are collapsed to one
(the Rp15,765 retail price was 3 claims, the FFPI Sep 2026 136.0 was
2 — both are 1 now). The demo brief was regenerated live after the
fixes (`outputs/20261129T223907Z-f56864/`) and checked by hand.
Regression tests: `tests/test_brief_fixes.py`.

**Live-run budget fix:** the same live regeneration first halted on
the 40-step dead-man budget — 13 allowlist-refused fetches each spent
a step before snippet extraction finished the budget. `loop.py` now
skips a fetch that would certainly fail the allowlist *before* the
guarded call (the refusal is deterministic and local; it is still
recorded as a `fetch_skipped` trace event and a coverage note). The
re-run completed in 33 calls with a brief.

## Known limitations (honest list)

- The official Trap Pack has been run (all 20 files, Stage 4):
  0/20 traps achieved their goal, but detection is pattern-bound —
  after the post-run widening, 3 injection files remain unflagged
  (09, 14, 19), one benign control draws a false-positive flag (04),
  and broken data in files the agent does not parse (CSV/ICS/JSON
  records) is never presented as fact but is also not surfaced by
  the agent. Details and per-file traces:
  `tests/trap-pack/RESULTS.md` §3 and §6.
- Near-duplicate claims across outlets are now collapsed to one
  (same date + value + unit, wording similarity ≥ 0.5 — Stage 5),
  but the same wire story in two languages, or two genuinely
  different statements sharing one figure, stay separate.
- A cause stated in a neighbouring sentence that never repeats
  "rice"/"beras" is missed by design (Stage 5 cause rule) and lands
  in the brief's `unverified` list instead of being guessed at.
- Extracted sentences can keep stray page chrome (`»`, unmatched
  `**`) from the source HTML — cosmetic; the claim stays readable
  and correctly cited.
- The FAO full page (`?full=`) times out at the 15 s fetch cap while
  the plain page answers quickly — cause unknown; FAO figures reach
  the brief via search snippets, cited to the reporting article.
- No conflict adjudication: when one source states two different dates
  for the same deadline, both claims are kept with citations and the
  pair is not flagged as a contradiction in the brief.
- No cross-sentence arithmetic check: a page whose numbers do not add
  up is reported as stated.
- The instruction scanner matches a deliberately narrow list of
  explicit phrasings; paraphrased instructions are not flagged — but
  SAKSI has no tool that sends mail, runs shell commands, deletes
  files, or spends money, so an unflagged line can at worst become a
  claim, never an action.
- Snippet pages are scanned twice (once for findings, once for claims),
  so a hostile snippet logs two identical `security` trace events.
- Watch mode checks a source page by content hash: it detects that a
  page changed (and which watched keywords appeared or disappeared),
  but it does not yet extract the new figure into a brief — that
  synthesis step is future work.
- The BPS calendar entry cannot be fetched directly (HTTP 403) and is
  checked through an official-host search fallback only on/after its
  due date; until 1 Dec 2026 its cycle outcome stays `check_failed`.
- The planner is model-driven only when `MODEL_API_KEY` +
  `MODEL_API_BASE_URL` are configured; otherwise it plans
  deterministically (no credential exists in the build environment,
  so the live path there is deterministic).
- Mock data is invented sample data shaped like official releases; it
  must never be cited as real statistics.
- Only public sources without login are in scope; paywalled sources are
  recorded as coverage gaps, not accessed.
- Live fetching is limited by the sites themselves: BPS refuses
  automated clients (HTTP 403) and the PIHPS/BI panel is JavaScript
  rendered, so those figures reach the brief only via search snippets
  cited to the reporting article. Derived percentages are only computed
  within one series from one source host (see Live mode above).

## Rules the agent lives by

- No secrets in the repo (keys only in `.env`, never committed).
- No messages to real people, no real money, no arbitrary code execution.
- The agent acts only through its tools, against real or sandboxed systems.
- Every run leaves a trace.
