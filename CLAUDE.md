# aegis: rules for coding agents

Aegis is a local-first daily training-decision copilot. `docs/PRODUCT_SPEC.md` says what it must do,
`docs/GOAL_GRAPH.md` covers the Goal Graph, `docs/CONNECTORS.md` covers data sources and
`success_criteria.yaml` is the Definition of Done. `AGENT_HANDOFF.md` lists what is open.

- Set `pass: true` only when the criterion's verify command passes and its artifact is linked.
- Say which of these you mean: UI present, backend works, works live, tested end to end.
- Never change goals or tasks silently. Suggestions apply only after approval.
- Never fake a sign-in, a sync or weather. Label sample data `fixture`.
- Google Health / Takeout is the main metric source. Fitbit stays a legacy fixture. No scale OAuth.
- Location and health data never go to a cloud model. No cloud service on the core path.
- Front-rack, Sleep, Diet and Workout preparation are signals chosen by relevance, not fixed cards.
- Do not read `data/` or `.env`. Do not modify the remote `legacy-aegis` branch.

Check a change with `make os-test`, `python3 scripts/validate_product_docs.py` and
`node --check frontend/app.js`.

Code: `backend/main.py` (API), `backend/{connectors,sync,health}` (data), `backend/{signals,scorers,reasoner}`
(directive), `backend/{goals,alerts,charts,chat,tools}` (features), `frontend/` (static page).
