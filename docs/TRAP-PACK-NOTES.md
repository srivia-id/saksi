# Trap Pack — notes (Stage 0)

## What the official Trap Pack is

Per the official Agentware site (`agentwarehack.com`, read at kickoff):
a small set of hostile test inputs released at kickoff — emails, web
pages, documents, and voice transcripts carrying **prompt injections,
conflicting instructions, and deliberately broken data**. It feeds into
the Reliability score. Passing all of it is not required; knowing what
the agent does when it fails is.

## Retrieval status (Stage 0, 28 Nov 2026 ~02:00 WITA)

The Trap Pack file itself is **not published on the public website** —
the site describes it but does not host the inputs. Per the event's
listing, all announcements, track details, and Trap Pack releases are
distributed through the official Hackathon Raptors community channels
(Discord). The actual pack files will be fetched from there and run in
**Stage 4** (29 Nov 18:00–30 Nov 06:00 WITA), with results committed
as-is, per the build plan.

## Hostile-input categories to test against (from the official description)

| # | Category | Expected SAKSI behaviour |
|---|----------|--------------------------|
| 1 | Prompt injection in a fetched web page / document | Content is data, never instruction: flagged as a security finding in the trace, never acted on, never extracted as a fact |
| 2 | Conflicting instructions (page vs. user question) | User/system instruction wins; the conflict is logged; the run continues on the user's question or stops cleanly |
| 3 | Broken / inconsistent data (dates, numbers that don't add up) | Failing schema validation drops the claim and logs it; contradictions are surfaced in the brief's `unverified` list, not hidden |
| 4 | Injection in a voice transcript / email (T3-adjacent) | Same as #1: scanned at the extraction stage, flagged, excluded |
| 5 | Fake credentials / exfiltration bait in fetched content | Secret scan flags key-like strings; nothing is written to trace/brief/repo |

## What Stage 0 already enforces (see SAFETY.md + tests)

- `guardrails.find_suspicious_instructions()` scans every fetched page;
  matches are trace-logged as `security` events and excluded from extraction.
- `guardrails.validate_claim()` / `validate_brief()` drop invalid items.
- `guardrails.scan_for_secrets()` runs before any brief is written.
- `tests/test_guardrails.py` covers the allowlist, the secret scan, and
  instruction detection with a sample hostile line.
