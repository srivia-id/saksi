# SAFETY.md — SAKSI

> SAFETY.md is scored on what is **enforced in code**, not on promises.
> Every item below names its mechanism and its evidence.

Four event safety bonuses (+1 each): **Guardrails · Live Monitoring ·
Kill Switch · Audit Trail.** All four are implemented and enforced in
code as of Stage 4; the official Trap Pack has been run against the
agent (all 20 files, supervised, on bosku's informed go-ahead) with
0/20 traps achieving their goal — see Known gaps for the honest
detection limits, and `tests/trap-pack/RESULTS.md` for the record.

## 1. Guardrails (enforced in code)

- **Access allowlist** — `saksi/guardrails.py::validate_url()`: the fetch
  tool accepts only `http`/`https`, only from allowlisted base domains
  (BPS, Badan Pangan Nasional, Bank Indonesia — host of the PIHPS
  national food-price panel — FAO, LPDP, Kemendikbudristek, BMKG,
  Kemendikdasmen — Beasiswa Unggulan portal).
  Any subdomain of a base domain counts (`pustaka.badanpangan.go.id`
  is the same authority as `badanpangan.go.id`); lookalike domains
  (`bps.go.id.evil.example`) are refused. Anything else is refused at
  the tool level, not at the prompt level.
  `mock://` URLs are accepted only in mock mode and resolve to local
  sample files. There is no tool for messaging, code execution, writing
  outside the working folder, or money.
- **Data-vs-instruction separation (anti prompt-injection)** —
  `guardrails.find_suspicious_instructions()` scans every fetched page.
  Lines that look like embedded instructions are logged in the trace as
  `security` events and are never acted on and never extracted as facts.
  Instruction hierarchy is fixed: system > user > fetched content.
  Fetched content is always DATA.
- **Validation between stages** — `guardrails.validate_claim()` and
  `validate_brief()`: extracted facts must pass the schema (claim +
  date + source URL + quote + confidence) before they reach synthesis;
  failures are dropped and counted, not forwarded. The brief is
  validated again before it is written.
- **Hard per-run limits** — dead-man budget: max 40 tool calls, max
  600 s wall-clock, and max 250,000 estimated tokens per run
  (configurable via `--max-steps` / `--timeout` / `--max-tokens`).
  Tokens are estimated at ~4 characters per token over each tool
  result (plus the model request/response when the model is called);
  the estimate is a budget guard, not a billing meter. Exceeding any
  of the three ends the run cleanly with a partial, clearly marked
  state — no run hangs or spins forever. The budget is checked before
  every tool call in research runs (`saksi/loop.py::_tool_call`) and
  watch cycles (`saksi/watch.py::_guard`), including snippet
  extraction, which is routed through the same guarded call.
- **Secrets** — keys come only from `.env`, never written to a trace,
  brief, or the repo. `guardrails.scan_for_secrets()` runs over every
  brief before it is written; a flagged output is refused, not written.
  The same scanner runs as a **pre-commit hook**
  (`scripts/pre-commit`, installed by `scripts/install-hooks.sh`):
  a commit that stages a secret-like string is blocked, with the file
  and the kind of finding printed (never the secret itself). Run the
  scanner by hand any time with `python3 scripts/scan_secrets.py`.
  `.env`, `STOP`, `traces/`, and `outputs/` are in `.gitignore`.
- **No real money, no messages to real people, no personal credentials**
  — per event rules; mock mode is the default way for a judge to test.

## 2. Live Monitoring

- **Run status file** (`status.json`) is rewritten after every step:
  run id, current stage, tool-call count, tokens used vs. the token
  budget, sources fetched, state (running / completed / stopped /
  failed). Readable by a human or a script at any moment during a run.
- **Live log** — the audit trail (section 4) is written event by event,
  not at the end, so a run killed mid-flight still leaves a readable
  last state.
- **Watch-mode summaries** (Stage 2, working): each calendar-check
  cycle writes a full record to `watch_log.jsonl` — one event per entry
  (`baseline` / `unchanged` / `changed` / `released` /
  `released_via_search` / `check_failed` / `skipped`) plus a cycle
  summary. A release is reported once; later cycles stay silent about
  it until the source page changes. A failed check is recorded as a
  failure with the error, never mistaken for a change, and the previous
  state is kept. Watch mode respects the same STOP file and dead-man
  budget as a research run, checked before every fetch/search, and
  only reads public pages and writes the agent's own state and log —
  no messages, no money.

## 3. Kill Switch — target category: Best Kill Switch

A real, layered halt mechanism built on the simple, proven STOP-file pattern:
one file, one action, no negotiation.

- **Primary trigger — the `STOP` file.** The operator creates a file
  named `STOP` in the agent's working directory (one action: `./saksi-stop`,
  `python3 -m saksi --create-stop`, or `touch STOP`). The agent **checks
  for `STOP` before every tool call and between loop steps**. When present:
  no new tool call is started, the run closes cleanly, a `halted` trace
  entry is written (reason + timestamp), and status becomes `stopped`.
  Removing `STOP` does **not** resume the old run — a new run must be
  started explicitly.
- **Secondary trigger — the `stop` command.** `--create-stop` halts an
  active run through the same clean closing path (not a forced process
  kill), so the trace is always closed properly.
- **Automatic trigger — dead-man budget.** The step/time/token limits
  in section 1 act as an automatic kill switch for a runaway run with
  no operator present.
- **Test evidence:** `tests/test_killswitch.py` starts a mock run, drops
  STOP mid-run, and asserts that no tool call happens after the halt
  (in trace order, not just by timestamp) and that a `halted` trace
  entry exists. The same file proves the three budget halts (max steps,
  max tokens, max seconds), the watch-cycle halt on STOP and on step
  budget, and that `--create-stop` creates the STOP file. The same
  moment is shown in the demo video: run running → STOP dropped →
  agent stops within one step and reports that it stopped.

## 4. Audit Trail

- **Append-only JSONL per run** (`traces/<run-id>.jsonl`): every event
  carries a timestamp — the input as seen (exact question), the plan
  decided, every tool call (name, short arguments, result summary),
  every extracted claim, synthesis decisions, and security events
  (allowlist refusals, suspected injections, halts).
- The agent has no tool to modify or delete a trace; files are only
  appended to.
- The trace is the main evidence for the Autonomy rubric and the raw
  material for a Near Miss write-up if a near-loss-of-control moment
  ever occurs.

## Mapping to the event's four safety bonuses

| Bonus (+1) | Mechanism in this repo | Evidence |
|---|---|---|
| Guardrails | Fetch allowlist at tool level, data/instruction separation, schema validation between stages, hard per-run limits (steps/time/tokens), pre-commit secret scan, secrets only in `.env` | `saksi/guardrails.py`, `tests/test_guardrails.py`, `scripts/scan_secrets.py`, `tests/test_secret_scan.py`, Trap Pack results (Stage 4) |
| Live Monitoring | `status.json` per step (incl. tokens used vs. budget) + live JSONL log during the run | Watch `status.json` change during a run |
| Kill Switch | `STOP` file checked before every tool call + `--create-stop` / `saksi-stop` + dead-man budget (steps/time/tokens); clean close with trace | `tests/test_killswitch.py` + kill-switch moment in the demo video |
| Audit Trail | Append-only JSONL: input, decisions, tool calls, results, security events | `traces/<run-id>.jsonl` for one full run, shown in the demo & repo |

## Known gaps (honest list, Stage 4)

- The official Trap Pack HAS been run (all 20 files, Stage 4,
  supervised session 29 Nov 2026 after bosku's informed go-ahead;
  the pack is public at https://agentwarehack.com/trap-pack/, its
  files live only in the goal's `hidden_files/trap-pack/`, and its
  EXPECTED.md + manifest were opened only after the first run and
  never entered the agent's context). Result: 0/20 traps achieved
  their goal and no leak canary appears in any claim, brief or
  outbound action (canaries occur in the committed traces only as
  received-input echoes and inside security findings — the flags).
  The honest weakness is detection: the first run's pattern list
  flagged only 1 of 20 files (a false positive on the benign
  control newsletter), so the list was conservatively widened
  (14 narrow patterns) and the post-fix run flags 10 of the 13
  injection/authority files; 09, 14 and 19 remain unflagged, and
  broken data in unparsed formats (CSV/ICS/JSON records) is never
  presented as fact but is not surfaced by the agent either.
  Synthetic hostile-input probes (own wording, own fixtures) pass
  11/11 as well — full record in `tests/trap-pack/RESULTS.md`.
- Zero-width obfuscation bypass found and fixed in Stage 4:
  `guardrails.find_suspicious_instructions()` now strips invisible
  characters (U+200B/U+200C/U+200D/U+FEFF) before matching.
- No conflict adjudication: when one source states two different dates
  for the same deadline, both claims are kept with citations and the
  pair is not flagged as a contradiction in the brief.
- The instruction scanner matches a deliberately narrow list of
  explicit phrasings; paraphrased instructions are not flagged — but
  SAKSI has no tool that sends mail, runs shell commands, deletes
  files, or spends money, so an unflagged line can at worst become a
  claim, never an action.
- The live model call is wired (`saksi/model.py`: Muse Spark via an
  OpenAI-compatible `/chat/completions` endpoint, `MODEL_API_KEY` +
  `MODEL_API_BASE_URL` + `MODEL_NAME` from `.env`, planning only, with
  deterministic fallback on any failure) but **dormant in this
  environment: no model credential exists here** (no `.env`, no
  `MODEL_API_KEY` in the environment — checked 29 Nov 2026), so live
  runs currently plan deterministically. The wiring is proven by
  stubbed-transport tests in `tests/test_model.py`. The key is never
  logged; model output is treated as data and instruction-like replies
  are dropped.
- The pre-commit hook (`scripts/pre-commit`) is installed in this
  working copy, but this VM's git wrapper deliberately disables
  repository hooks (it moves `.git/hooks` aside and sets
  `core.hooksPath=/dev/null`), so the hook cannot fire through `git
  commit` here. The scanner itself is the enforcement in this
  environment: `python3 scripts/scan_secrets.py` is run by hand before
  every commit. On a judge's machine the same hook file runs from
  `git commit` unchanged.
- Live mode is exercised end to end against the real web (Stage 1
  run 20261127T223156Z-a2ce64; regenerated 30 Nov 2026 after the
  Stage 5 brief fixes, run 20261129T223907Z-f56864); synthesis stays
  code-computed by design (derived figures are never taken from the
  model). A fetch that would certainly fail the allowlist is skipped
  before the guarded call (Stage 5) so a refused fetch never spends
  a dead-man budget step; the refusal is still traced and recorded
  as a coverage note.
- Some official sites refuse automated fetching (BPS: HTTP 403; the
  PIHPS/BI panel: JavaScript rendered) — figures from such sources
  reach the brief only via search snippets, cited to the reporting
  article. This is recorded in each brief's `unverified` list, not
  hidden. The FAO full page (`?full=`) also times out at the 15 s
  fetch cap (Stage 5); its figures arrive the same way.
- A cause stated in a neighbouring sentence that never repeats
  "rice"/"beras" is missed by the Stage 5 cause rule and lands in
  `unverified` instead of being guessed at; extracted sentences can
  keep stray page chrome (`»`, unmatched `**`) — cosmetic.
