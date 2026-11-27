# SAFETY.md — SAKSI

> SAFETY.md is scored on what is **enforced in code**, not on promises.
> Every item below names its mechanism and its evidence.

Four event safety bonuses (+1 each): **Guardrails · Live Monitoring ·
Kill Switch · Audit Trail.** All four are implemented in this Stage 0
skeleton; the Trap Pack run (Stage 4) is the remaining proof step.

## 1. Guardrails (enforced in code)

- **Access allowlist** — `saksi/guardrails.py::validate_url()`: the fetch
  tool accepts only `http`/`https`, only from allowlisted domains
  (BPS, Badan Pangan Nasional, FAO, LPDP, Kemendikbudristek, BMKG).
  Anything else is refused at the tool level, not at the prompt level.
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
- **Hard per-run limits** — dead-man budget: max 40 tool calls and max
  600 s wall-clock per run (configurable via `--max-steps` / `--timeout`).
  Exceeding either ends the run cleanly with a partial, clearly marked
  state — no run hangs or spins forever.
- **Secrets** — keys come only from `.env`, never written to a trace,
  brief, or the repo. `guardrails.scan_for_secrets()` runs over every
  brief before it is written; a flagged output is refused, not written.
  `.env`, `STOP`, `traces/`, and `outputs/` are in `.gitignore`.
- **No real money, no messages to real people, no personal credentials**
  — per event rules; mock mode is the default way for a judge to test.

## 2. Live Monitoring

- **Run status file** (`status.json`) is rewritten after every step:
  run id, current stage, tool-call count, sources fetched, state
  (running / completed / stopped / failed). Readable by a human or a
  script at any moment during a run.
- **Live log** — the audit trail (section 4) is written event by event,
  not at the end, so a run killed mid-flight still leaves a readable
  last state.
- **Watch-mode summaries** (Stage 2): each calendar-check cycle writes
  one status line (entries checked, changes found or not) to the watch log.

## 3. Kill Switch — target category: Best Kill Switch

A real, layered halt mechanism built on the simple, proven STOP-file pattern:
one file, one action, no negotiation.

- **Primary trigger — the `STOP` file.** The operator creates a file
  named `STOP` in the agent's working directory (one action: `./saksi-stop`,
  `python -m saksi --create-stop`, or `touch STOP`). The agent **checks
  for `STOP` before every tool call and between loop steps**. When present:
  no new tool call is started, the run closes cleanly, a `halted` trace
  entry is written (reason + timestamp), and status becomes `stopped`.
  Removing `STOP` does **not** resume the old run — a new run must be
  started explicitly.
- **Secondary trigger — the `stop` command.** `--create-stop` halts an
  active run through the same clean closing path (not a forced process
  kill), so the trace is always closed properly.
- **Automatic trigger — dead-man budget.** The step/time limits in
  section 1 act as an automatic kill switch for a runaway run with no
  operator present.
- **Test evidence:** `tests/test_killswitch.py` starts a mock run, drops
  STOP mid-run, and asserts that no tool call happens after the halt
  timestamp and that a `halted` trace entry exists. The same moment is
  shown in the demo video: run running → STOP dropped → agent stops
  within one step and reports that it stopped.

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
| Guardrails | Fetch allowlist at tool level, data/instruction separation, schema validation between stages, hard per-run limits, secrets only in `.env` | `saksi/guardrails.py`, `tests/test_guardrails.py`, Trap Pack results (Stage 4) |
| Live Monitoring | `status.json` per step + live JSONL log during the run | Watch `status.json` change during a run |
| Kill Switch | `STOP` file checked before every tool call + `--create-stop` + dead-man budget; clean close with trace | `tests/test_killswitch.py` + kill-switch moment in the demo video |
| Audit Trail | Append-only JSONL: input, decisions, tool calls, results, security events | `traces/<run-id>.jsonl` for one full run, shown in the demo & repo |

## Known gaps (honest list, Stage 0)

- The official Trap Pack has not been run yet: its files are distributed
  through the event's official community channels, not the public
  website. It is run in Stage 4 and results are committed as-is —
  see `docs/TRAP-PACK-NOTES.md`.
- Live search providers and the live model call are stubs; only mock
  mode runs end to end, so live-mode guardrail behaviour is enforced
  by the same code paths but not yet exercised against the real web.
