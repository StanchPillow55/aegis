# aegis

A **local-first** health and training journal for one person. You write a daily update, import your
health data, and get one training directive that shows the evidence behind it. You can also track
goals, set alerts and ask questions about your own data.

Aegis is not a medical device and does not give medical advice. It does not diagnose or treat
anything. Alerts and scores are observations on data that may be incomplete or out of date.

## Stack

- Backend: Python 3.12, FastAPI, SQLite files in `data/`
- Frontend: plain HTML, CSS and JavaScript in `frontend/`, served by FastAPI. There is no Node build.
- Optional: [Ollama](https://ollama.com) for text (`llama3.2`) and images (`llava`). Without it, a
  rule-based parser is used and images are reported as not read.

## Run

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # optional; every value has a default
make os-dev               # http://127.0.0.1:8000/
```

Open that address, with the port, in a browser on the same machine. For a phone or another computer,
see [docs/TAILSCALE.md](docs/TAILSCALE.md).

Until you add your own data the app loads a small sample set, labelled `fixture`.

## Getting data in

| Source | How |
|---|---|
| Google Health / Fit | Google Takeout ZIP (preview, then confirm), or the Google Health API with your own OAuth client |
| Google Calendar | Read-only sign-in with the same OAuth client |
| FITINDEX scale | CSV export, screenshot (needs `llava`) or manual entry; you review before anything is saved |
| Weather and air quality | Open-Meteo, no key needed |
| Anything else | Manual log, or the daily journal entry |

Details and setup: [docs/CONNECTORS.md](docs/CONNECTORS.md). Backups: [docs/BACKUP.md](docs/BACKUP.md).

## Test

```bash
make os-test                               # full suite; no network, keys or real data needed
python3 scripts/validate_product_docs.py
make os-demo
```

Tests use a temporary data folder and never read `.env`. Two browser tests are skipped unless you
install Playwright and set `AEGIS_PLAYWRIGHT=1`.

## Privacy and access

- Health data stays in `data/`, which git ignores. No cloud model or database is used.
- The API answers only on this machine. Other hosts must be listed in `AEGIS_ALLOWED_HOSTS` and need
  `AEGIS_API_TOKEN`. Requests from other websites are refused.
- Google tokens are encrypted on disk and left out of backups.
- Location is off by default. When on, it is rounded to about 1 km, sent to Open-Meteo for weather,
  and not stored.
- Outside requests the app can make: Google (only after you sign in) and Open-Meteo. The web page
  loads nothing from other hosts and uses fonts already on your device. FastAPI's own API pages,
  `/docs` and `/redoc`, do load files from other hosts, and `/redoc` uses Google Fonts. Browser
  dictation may send audio to the browser's maker.

## Limits

- Google sign-in, Google Health and Calendar sync are tested against mocked responses only. They
  have not been run with a real account. Google classes the Health scopes as restricted, so an app
  used beyond your own test users needs Google's review.
- Google's API has no stress data; stress comes only from Takeout.
- Image reading and rewording of answers need Ollama and are tested with a fake model.
- Installing the page on an iPhone and access over Tailscale have not been tested.
- The SQLite files are not encrypted. Use disk encryption.
- `backend/memory`, `backend/agents`, `council` and `importer` are leftovers from an earlier cloud
  version. The app does not use them.

## Documentation

- [docs/PRODUCT_SPEC.md](docs/PRODUCT_SPEC.md): what the product must do, and what exists
- [docs/GOAL_GRAPH.md](docs/GOAL_GRAPH.md): goals, tasks and reviewed suggestions
- [success_criteria.yaml](success_criteria.yaml): automated acceptance checks, with their evidence
  levels in [docs/SC_MATURITY.md](docs/SC_MATURITY.md)

## License

[MIT](LICENSE)
