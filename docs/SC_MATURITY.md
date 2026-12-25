# Success criteria maturity map

**Purpose:** `success_criteria.yaml` `pass: true` means the listed `verify` command succeeded in CI/local automation. It does **not** always mean the product requirement is live-complete or E2E-verified.

**Update this file** whenever maturity changes. Prefer raising maturity with evidence over flipping narrative “done.”

## Maturity enums

| Code | Meaning |
|---|---|
| `verified` | Real intended path exercised (live provider or true E2E) |
| `fixture-verified` | Fixtures/tests prove contract + honesty; live provider not claimed |
| `implemented-but-not-E2E-tested` | Code/UI present; missing Playwright/mobile/operator acceptance |
| `blocked-on-secrets` | Implementation present or scaffolded; needs credentials to verify live |
| `planned` | Required by PRODUCT_SPEC / IMPLEMENTATION_PLAN; not shipped |

## Map (2026-12-24)

### Foundation / MVP (generally stronger)

| ID | Maturity | Notes |
|---|---|---|
| AGENT-* / OS-* | `verified` | CI + local scripts |
| MVP-SCORE-01 | `verified` | Scorers remain as signals |
| MVP-EVIDENCE-01 | `verified` | Today/history/conflicts |
| MVP-PERSIST-01 | `verified` | SQLite restart |
| MVP-DISCLAIMER-01 | `implemented-but-not-E2E-tested` | API+UI; browser E2E thin |
| MVP-WOD-01 | `verified` | Negotiation unit/API |
| MVP-FRONTRACK-01 | `verified` | Provider remains |
| MVP-MACRO-01 | `verified` | Wired into diet |
| MVP-VOICE-01 | `implemented-but-not-E2E-tested` | Browser STT/TTS optional |
| MVP-EXTRACT-01 | `fixture-verified` | Heuristic always; Ollama optional |
| MVP-DEMO-01 | `verified` | Script demos |

### PHC expansion

| ID | Maturity | Notes |
|---|---|---|
| PHC-FITBIT-01 | `fixture-verified` | Legacy fixture only — **not primary sync** (see CONNECTORS.md) |
| PHC-OAUTH-01 | `fixture-verified` / `blocked-on-secrets` | Google tokens: state, encryption, refresh and revoke tested with mocks |
| PHC-FITINDEX-01 | `fixture-verified` | CSV + screenshot/OCR + manual + **confirm/discard UI** — **no scale OAuth** |
| PHC-TAKEOUT-01 | `fixture-verified` | Synthetic CSV and JSON exports; no real export tried |
| PHC-CALENDAR-01 | `fixture-verified` / `blocked-on-secrets` | Live read-only sync tested with mocks |
| PHC-GEO-01 | `fixture-verified` | Opt-in; rounded to 1 km; coordinates not stored |
| PHC-ENV-01 | `verified` | Live Open-Meteo smoke + offline labeling |
| PHC-SYNC-01 | `fixture-verified` | Background loop S1 |
| PHC-STALE-01 | `fixture-verified` | Stale flags + UI/chat hints |
| PHC-SQLITE-01 | `verified` | |
| PHC-PROVENANCE-01 | `verified` | |
| PHC-TOOLS-01 | `fixture-verified` | The spec's six example questions are tested |
| PHC-CHARTS-01 | `implemented-but-not-E2E-tested` | Tooltips, gaps and comparison checked by hand in a browser |
| PHC-ALERTS-01 | `implemented-but-not-E2E-tested` | Rule editor and critical banner checked by hand in a browser |
| PHC-GOALS-01 | `implemented-but-not-E2E-tested` | Thin metric goals; **superseded by GG-*** |
| PHC-CHAT-01 | `implemented-but-not-E2E-tested` | Unified composer + search UI |
| PHC-CHAT-02 | `fixture-verified` | S2 SQLite session/message persist + `/api/chat/search` |
| PHC-VISION-01 | `fixture-verified` | Tested with a fake model; real `llava` not run |
| PHC-CONTEXT-01 | `fixture-verified` | Typed screen context and pins |
| PHC-PWA-01 | `fixture-verified` | Manifest + SW + icon; operator install accept still open |
| PHC-TAILSCALE-01 | `implemented-but-not-E2E-tested` | Host and token checks tested; no real Tailscale run |
| PHC-FALLBACK-01 | `fixture-verified` | |
| PHC-SAFETY-01 | `fixture-verified` | Dual modes: training_planning vs health_analysis labeled in API/UI |
| PHC-DOCS-01 | `verified` | Specs/handoff/Goal Graph docs |

### Goal Graph (`GG-*`)

| ID | Maturity | Notes |
|---|---|---|
| GG-SCHEMA-01 | `fixture-verified` | Every suggestion kind takes effect once, after approval |
| GG-SIGNAL-01 | `fixture-verified` | GL1 providers + selection; UI uses selected signals when present; overall optional with goals |
| GG-CONTRIB-01 | `fixture-verified` | Journal to goal contributions |
| GG-SUGGEST-01 | `fixture-verified` | Approve, edit, reject, defer |
| GG-UI-01 | `fixture-verified` | Tree, tasks, full goal editor, suggestion review |
| GG-PROGRESS-01 | `fixture-verified` | Ranges, goal lines, explain, task from chart |
| GG-CONTEXT-01 | `fixture-verified` | GL5 typed ScreenContext + read vs mutate-preview tools; no HTML dumps |
| GG-E2E-01 | `fixture-verified` (+ Playwright when `AEGIS_PLAYWRIGHT=1`) | API fixture + Chromium §12 browser path |
| GG-SAFETY-01 | `fixture-verified` | Observation vs interpretation; insufficient evidence; no-goals directive |

## Rule for next agents

Before calling a PHC/GG feature “done” in handoff prose:

1. Maturity is `verified`, or intentionally `fixture-verified` as the permanent mode.  
2. Evidence path cited (test, artifact, or manual checklist).  
3. `docs/SC_MATURITY.md` updated in the same PR.  
4. Goal Graph additionally requires the human-approval path in `docs/GOAL_GRAPH.md` §12.
