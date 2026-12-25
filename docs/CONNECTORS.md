# Connector auth & sync policy (operator note 2026-09-08)

Authoritative product decisions for external health sync. Do **not** reintroduce Fitbit-as-primary or scale OAuth.

## Primary metric sync — Google Health

- **Google Health / Fit Takeout (and future Google Health API)** is the **primary** wearable/metric sync path.
- Prefer Takeout ZIP / Google Health import for historical + bulk metrics.

## Google sign-in (Calendar and Health)

Both are read-only and use one OAuth client of your own:

1. In Google Cloud, enable the Google Calendar API and the Google Health API, and add yourself as a
   test user.
2. Create a web OAuth client with these redirect addresses:
   - `http://127.0.0.1:8000/api/google/calendar/callback`
   - `http://127.0.0.1:8000/api/google/health/callback`
3. Put `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in `.env`, restart, and sign in under Settings.

| | Google Calendar | Google Health API |
|---|---|---|
| Reads | Up to 100 upcoming events | The last 30 days, one value per day |
| Before sign-in | Sample events, labelled | Nothing; use Takeout |
| Code | `backend/connectors/google_oauth.py` | `backend/connectors/google_health.py` |

- Each sign-in uses a single-use code that expires in 10 minutes. Access tokens refresh by themselves.
- Signing out withdraws access at Google and deletes the local token.
- The Health API replaces Google Fit, which is closed to new apps. Its scopes are restricted: beyond
  your own test users, Google must review the app. It has no stress data.
- None of this has been run with a real account; the tests use mocked responses.

## Takeout

Export Google Fit or Health data as a ZIP and upload it under Settings. Daily CSV totals are used
first and JSON samples fill the gaps. A later export updates days already imported.
JSON samples are grouped by day in this computer's time zone. Importing real data turns the sample source off.

## FITINDEX / body scale — no scale OAuth

- Scale vendor OAuth has **never been used** and is **out of scope**.
- Stick with:
  - **CSV export** upload (all rows, kg or lb) + user review before save
  - **Screenshot / image OCR** (local llava optional) → draft → user confirm
  - Manual metric entry
- Do not build or fake FITINDEX/scale OAuth.

## Fitbit — not primary (deprecated path)

- **Do not use Fitbit API as the primary sync metric.**
- Fitbit OAuth refresh cadence is too aggressive for this product’s local-first loop.
- Keep fixture / legacy scaffold only for compatibility tests (`PHC-FITBIT-01` fixture-verified).
- UI should label Fitbit as **legacy fixture / not primary**, not as the main connect button.

## Honesty rules

- Never fake OAuth success.
- Never claim live Fitbit pull when using fixtures.
- Token storage security checklist still applies to **Google** OAuth (Calendar / future Health), not to inventing Fitbit live.
