# ClipSave Deployment Guide

> **Deployment Status:** ClipSave is **not** deployed publicly. The Docker Compose + Smokescreen + Caddy stack has been verified in Linux CI (`ubuntu-latest`) using a staging overlay (`deploy/caddy/Caddyfile.staging` and self-signed TLS), not on an internet-facing VPS.

## 1. Local Run with Docker Compose

> **Machine Verification Note:** Implemented and verified in CI (`ubuntu-latest`); **not run on this Windows machine** because the local Docker Desktop daemon is not running. Windows is supported for CLI/unit tests and local desktop development only — production deployments require **Linux**.

### Prerequisites (Linux / Docker Engine with Compose v2)

Create a `.env` file (or export the required variables in your shell) before starting Compose:

```bash
cp .env.example .env
```

Generate ephemeral secrets for local testing:

```bash
export CLIPSAVE_REDIS_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
export CLIPSAVE_SIGNING_SECRET=$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')
export CLIPSAVE_ENV=staging
export CLIPSAVE_TURNSTILE_ENABLED=1
# Cloudflare always-passes test keys (rejected in CLIPSAVE_ENV=production, allowed in staging)
export CLIPSAVE_TURNSTILE_SECRET=1x0000000000000000000000000000000AA
export NEXT_PUBLIC_TURNSTILE_SITE_KEY=1x00000000000000000000AA
```

Start the backend stack (`egress-proxy`, `redis`, `api`, `worker`, `worker-offline`):

```bash
docker compose up --build -d
curl -fsS http://127.0.0.1:8000/api/health
```

To tear down containers and volumes:

```bash
docker compose down -v
```

---

## 2. Production Overlay (`deploy/docker-compose.prod.yml`)

The production overlay removes host port `8000` from `api`, adds the Next.js `frontend` container, puts `caddy` on ports `80`/`443`, and connects `caddy` (`172.28.0.10`), `api` (`172.28.0.20`), and `frontend` (`172.28.0.30`) on `edge-net` (`172.28.0.0/24`).

```bash
docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml up --build -d
```

### Environment Variables

| Variable | Purpose | Required in Production | Example Placeholder |
| --- | --- | --- | --- |
| `CLIPSAVE_ENV` | Mode (`development`, `staging`, `production`) | Yes (`production`) | `production` |
| `CLIPSAVE_REDIS_PASSWORD` | Password for Redis `--requirepass` & `CLIPSAVE_REDIS_URL` | Yes | `<REDIS_PASSWORD>` |
| `CLIPSAVE_SIGNING_SECRET` | HMAC-SHA256 key (`>= 32` chars) for download/thumb/session tokens | Yes | `<48_CHAR_RANDOM_SECRET>` |
| `CLIPSAVE_DOMAIN` | Public domain served by Caddy | Yes | `<YOUR_DOMAIN>` |
| `CLIPSAVE_FRONTEND_ORIGIN` | Exact CORS origin and frontend `NEXT_PUBLIC_API_BASE_URL` | Yes | `https://<YOUR_DOMAIN>` |
| `CLIPSAVE_FORWARDED_ALLOW_IPS` | Trusted proxy IP for Uvicorn `--proxy-headers` (never `*`) | Yes | `172.28.0.10` |
| `CLIPSAVE_EGRESS_PROXY_URL` | `http://` Smokescreen proxy URL for `api` & online `worker` | Yes | `http://egress-proxy:4750` |
| `CLIPSAVE_TURNSTILE_ENABLED` | Enable server-side Turnstile verification (`1`) | Yes (`1`) | `1` |
| `CLIPSAVE_TURNSTILE_SECRET` | Real Cloudflare Turnstile secret (test keys `1x...` fail closed) | Yes | `<TURNSTILE_SECRET>` |
| `NEXT_PUBLIC_TURNSTILE_SITE_KEY` | Public Turnstile site key baked into frontend build | Yes | `<TURNSTILE_SITE_KEY>` |
| `CLIPSAVE_CADDY_MAX_BODY` | Caddy `/api/*` request body limit | Optional (default `102MB`) | `102MB` |
| `CLIPSAVE_UPLOAD_MAX_MB` | FastAPI streaming upload cap | Optional (default `100`) | `100` |
| `CLIPSAVE_DISK_CAP_MB` | Hard cap for `/var/lib/clipsave/jobs` | Optional (default `2048`) | `2048` |
| `CLIPSAVE_MAX_QUEUED_JOBS` | RQ backlog limit before returning `503` | Optional (default `25`) | `25` |
| `CLIPSAVE_DEBUG` | Must be `0`/unset (`1` fails closed) | No (`0`) | `0` |

### Fail-Closed Startup Guarantees (`CLIPSAVE_ENV=production`)

`Settings.from_env()` in `clipsave/config.py` refuses to boot the API or online worker if:
- `CLIPSAVE_SIGNING_SECRET` is `< 32` characters
- `CLIPSAVE_REDIS_URL` has no password
- `CLIPSAVE_EGRESS_PROXY_URL` is unset (or set on `worker-offline`)
- `CLIPSAVE_FORWARDED_ALLOW_IPS` is `*`
- `CLIPSAVE_TURNSTILE_ENABLED` is not `1`, `CLIPSAVE_TURNSTILE_SECRET` is empty, or either Turnstile key matches Cloudflare's `1x`/`2x`/`3x` test keys
- `CLIPSAVE_DEBUG` is enabled

### Caddy, Cloudflare & Firewall Roles

- **Caddy (`deploy/caddy/Caddyfile`):** Terminates HTTPS (`8443` mapped to host `443`), redirects HTTP (`8080` mapped to host `80`) to HTTPS, returns `403` on `/api/metrics*`, enforces `102MB` `request_body` cap on `/api/*`, trusts `Cf-Connecting-Ip` / `X-Forwarded-For` **only** from Cloudflare's static IPv4/IPv6 CIDR list, and sets security headers (`HSTS`, `nosniff`, `DENY`, `no-referrer`, `COOP`, `CORP`). An alternative Nginx config is in [deploy/nginx/clipsave.conf](../deploy/nginx/clipsave.conf).
- **Host Firewall (`ufw` + `fail2ban`):** On a real VPS, block all incoming traffic except SSH (key-only, `fail2ban` enabled) and TCP `80`/`443` strictly from Cloudflare IPv4/IPv6 ranges (`https://www.cloudflare.com/ips-v4` and `ips-v6`) so attackers cannot bypass Cloudflare WAF or spoof `CF-Connecting-Ip` directly against the origin. Never expose ports `8000`, `3000`, `6379`, or `4750` on public interfaces. See [deploy/docs/PRODUCTION_RUNBOOK.md](../deploy/docs/PRODUCTION_RUNBOOK.md) for the exact `ufw` and `sshd_config` commands.

---

## 3. Cloudflare Notes & Planned Grey-Cloud Download Subdomain

- **DNS & SSL:** Point `<YOUR_DOMAIN>` (`A`/`AAAA`) through Cloudflare proxy (orange cloud) and set Cloudflare SSL/TLS mode to **Full (strict)** so traffic between Cloudflare and Caddy is TLS-encrypted with a valid certificate.
- **Turnstile Keys:** Create a Cloudflare Turnstile widget for `<YOUR_DOMAIN>` and configure `NEXT_PUBLIC_TURNSTILE_SITE_KEY` (build-time frontend arg) and `CLIPSAVE_TURNSTILE_SECRET` (runtime backend env).
- **Cloudflare Plan Restrictions on Media Serving:**
  - **Upload body limits:** Cloudflare Free and Pro plans cap proxied HTTP request bodies at **100 MB** (`413 Payload Too Large`), matching `CLIPSAVE_UPLOAD_MAX_MB=100` and `CLIPSAVE_CADDY_MAX_BODY=102MB`.
  - **Large video downloads & Terms of Service:** Serving large non-HTML binary video streams through Cloudflare's orange-cloud CDN proxy can conflict with Cloudflare's Self-Serve Subscription Agreement limits on serving disproportionate non-HTML/video traffic on Free/Pro plans.
- **PLANNED Design — "Option A" Grey-Cloud Download Subdomain (Not Implemented):**
  - Status: **Planned** (not implemented in current code or Caddy config).
  - Design idea: Keep `<YOUR_DOMAIN>` (web UI + `/api/info`, `/api/jobs`, `/api/uploads`) orange-clouded behind Cloudflare WAF/Turnstile, and serve signed single-use `/api/download/{token}` streams directly from a dedicated DNS-only (grey-cloud) subdomain such as `dl.<YOUR_DOMAIN>` terminating TLS at Caddy with Let's Encrypt.

---

## 4. Low-Cost / Demo Hosting Options

For personal demos or portfolio walkthroughs without provisioning a public VPS:
- **Local Stack + Cloudflare Tunnel (`cloudflared`):** Run the Compose stack on a local Linux machine (or WSL2) and expose `https://127.0.0.1` via an authenticated Cloudflare Tunnel for temporary demos without opening router ports. *(Note: `cloudflared` is not bundled in this repository and was not tested here; keep `CLIPSAVE_TURNSTILE_ENABLED=1` and rate limits active if exposing a demo.)*
- **IP Blocking Consideration:** Residential/home IPs typically succeed more often with `yt-dlp` extractors than cheap datacenter VPS IPs, which platforms frequently challenge or block.

---

## 5. Pre-Launch Staging Verification Checklist

Before pointing public DNS to a real server, verify every item below on the target VPS (these cannot be fully proved in local CI):

- [ ] **Origin bypass test:** From an external machine not in Cloudflare's IP list, confirm `curl -I https://<ORIGIN_IP>` and `curl -I http://<ORIGIN_IP>:8000/api/health` time out / are refused by `ufw`.
- [ ] **Real client IP preservation:** Send requests through Cloudflare and confirm `api` logs and Redis rate-limit buckets key on the real visitor IP rather than `172.28.0.10` or a Cloudflare edge IP, and that spoofed `X-Forwarded-For` / `CF-Connecting-Ip` headers are ignored.
- [ ] **Let's Encrypt / Full (strict) TLS:** Confirm Caddy obtains and serves a valid certificate for `<YOUR_DOMAIN>` with SSL mode set to **Full (strict)**.
- [ ] **`ufw` + `fail2ban` active:** Verify `sudo ufw status verbose`, `sudo fail2ban-client status sshd`, and SSH password auth disabled.
- [ ] **Production fail-closed keys:** Confirm `CLIPSAVE_ENV=production` with real Turnstile keys (non-test), >= 32-char `CLIPSAVE_SIGNING_SECRET`, strong `CLIPSAVE_REDIS_PASSWORD`, and `CLIPSAVE_DEBUG=0`.
- [ ] **Acceptable-use & DMCA compliance:** Configure `<DMCA_CONTACT_EMAIL>` on `/dmca` / `DISCLAIMER.md`, verify `python -m clipsave.ops block-url` returns `451`, and confirm your hosting provider's and Cloudflare's acceptable-use policies.
