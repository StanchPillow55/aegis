# Tailscale remote access (security posture)

Aegis is designed to run on a home Apple Silicon M2 host with **local** SQLite and Ollama.

## Allowed exposure

| Surface | How |
|---|---|
| PWA / frontend | Tailscale **Serve** (mesh) to your devices. Funnel (public internet) is not recommended. |
| API (`/api/*`) | Same address. Needs `AEGIS_API_TOKEN` from any host other than this machine. |
| SQLite / Ollama | **localhost only** — never Funnel targets, never public ports. |

## Forbidden

- Public Funnel directly to `uvicorn` without auth
- Exposing SQLite files or Ollama (`11434`) on Tailscale Funnel
- Shipping API keys in the frontend bundle

## Setup

1. In `.env`, set the Mac's Tailscale name and a long random token, then restart:

   ```bash
   AEGIS_ALLOWED_HOSTS=your-mac.your-tailnet.ts.net
   AEGIS_API_TOKEN=            # paste the output of: openssl rand -hex 32
   ```

2. Keep `make os-dev` on 127.0.0.1 and run `tailscale serve 8000`.
3. Open the `https://` address Tailscale prints. The page asks for the token once and keeps a
   30-day session cookie that scripts cannot read.

```
iPhone  --Tailscale HTTPS-->  tailscale serve  -->  127.0.0.1:8000 (checks the token)
```

The token is also required on the Mac itself once it is set. The host and token checks are covered
by `tests/test_security.py`; the Tailscale setup has not been tried on real devices.
