# Handoff

Start with `CLAUDE.md` (rules), then `docs/PRODUCT_SPEC.md`, `docs/GOAL_GRAPH.md` and
`docs/CONNECTORS.md`. Slice 0 through GL5 (GL0 was the Goal Graph schema) are finished; do not
restart them.

## Known limitations

- Google sign-in, Google Health and Calendar are tested against mocks only.
- Ollama text and `llava` image reading are tested with a fake model.
- iPhone install and Tailscale access are untested.
- The browser tests need Playwright, which is not in `requirements.txt`; CI skips them.
- Strength and mobility signals report logged volume but do not grade it.

## Next implementation order

1. Run the Google sign-in and sync with a real account and fix what differs from the mocks.
2. Try the page on an iPhone over Tailscale (GL6).
3. Decide whether to delete the unused cloud modules (`backend/memory`, `backend/agents`, `council`,
   `importer`).
4. Host the two web fonts locally so the page makes no request to Google.
