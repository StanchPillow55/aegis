# Implementation plan

What to build next is in `AGENT_HANDOFF.md`; connector policy is in `CONNECTORS.md`.

| Slice | Scope | State |
|---|---|---|
| 0–11 | Schema, sync registry, imports, scores, alerts, goals, tools, charts, page | Done |
| S1 | Background sync | Done |
| S2 | Saved, searchable chat | Done |
| S5 | Google Health sync (not Fitbit) | Built, tested with mocks; needs a real account |
| S5a, S5b | FITINDEX review, Takeout preview and confirm | Done |
| S6 | Google Calendar sign-in, location opt-in | Built, tested with mocks; needs a real account |
| S8 | Browser tests of the goal path | Done; run only with `AEGIS_PLAYWRIGHT=1` |
| S9 | Computed signals, backup and restore | Done |
| GL0, GL1 to GL5 | Goal Graph: schema, signals, contributions, page, progress, chat context | Done |
| GL6 / S7 | Phone install and Tailscale access | Token check built; not tried on a device |

Out of scope: Fitbit as the main source, FITINDEX or scale OAuth, and any required cloud service.
