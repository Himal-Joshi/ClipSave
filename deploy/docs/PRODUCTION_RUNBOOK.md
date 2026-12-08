# ClipSave Production Deployment, Monitoring & Incident-Response Runbook

## 1. Architecture & Network Boundaries
- **Edge (Cloudflare)**: DNS proxying (orange cloud), WAF managed rulesets, DDoS protection, rate-limiting rules, and Turnstile CAPTCHA. Set SSL/TLS mode to **Full (strict)**.
- **Origin Reverse Proxy (Caddy / Nginx)**: Only ports `80` (HTTP->HTTPS redirect) and `443` (HTTPS TLS 1.2+/1.3 auto-renewing Let's Encrypt) are exposed publicly. `/api/metrics` returns `403` externally.
- **Application Services (`docker-compose.yml` + `deploy/docker-compose.prod.yml`)**:
  - `frontend` & `api`: non-root (`nextjs` uid `10003`, `clipsave` uid `10001`), `read_only: true`, `cap_drop: [ALL]`, memory/CPU/PID limits. `uvicorn` runs with `--proxy-headers` and `CLIPSAVE_FORWARDED_ALLOW_IPS` scoped strictly to the reverse proxy subnet.
  - `worker`: runs ONLY on `internal: true` networks (`proxy-net`, `backend-net`) — no route to internet, host, or public API; delegates external DNS & SSRF egress enforcement to `egress-proxy` (Smokescreen). Includes background cleanup thread and hard disk cap.
  - `redis`: runs as `999:999` on internal `backend-net` only, password-authenticated, `maxmemory 256mb`, `maxmemory-policy volatile-lru`, dangerous admin commands disabled, TTLs enforced on every key family.

---

## 2. Host Hardening (Ubuntu / Debian VPS)

### Firewall (`ufw` + Cloudflare-Only Origin Access)
Allow ONLY SSH (key-only) and HTTP/HTTPS (`80`/`443`) from Cloudflare's official IPv4 & IPv6 CIDR ranges so attackers cannot bypass Cloudflare WAF or spoof `CF-Connecting-Ip` directly against the origin. Never expose Redis (`6379`), FastAPI (`8000`), or Next.js (`3000`):
```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp comment 'SSH key-only admin'

# Allow ports 80/443 strictly from Cloudflare IPv4 & IPv6 CIDRs
for cidr in $(curl -fsS https://www.cloudflare.com/ips-v4) $(curl -fsS https://www.cloudflare.com/ips-v6); do
  sudo ufw allow proto tcp from "$cidr" to any port 80,443 comment 'Cloudflare edge only'
done

sudo ufw enable
sudo ufw status verbose
```

### Rate-Limiting Trust Model & Upload Limits
- **Primary anti-abuse controls**: verified client IP (`CLIPSAVE_INFO_RATE_LIMIT_*`, `CLIPSAVE_JOBS_RATE_LIMIT_*`, `CLIPSAVE_UPLOAD_RATE_LIMIT_*`, `CLIPSAVE_DOWNLOAD_RATE_LIMIT_*`) backed by Redis plus Cloudflare Turnstile server-side verification (`siteverify`).
- **Session header convenience**: `X-ClipSave-Session` (HMAC-signed anonymous ID) allows users behind a shared NAT to retain separate session tracking; minting new sessions never resets or bypasses the per-IP counter.
- **Upload Body Caps (Cloudflare + Caddy + FastAPI)**:
  - Cloudflare caps proxied HTTP request bodies by plan tier: **Free / Pro = 100 MB** (`413 Payload Too Large` at the edge), **Business = 200 MB**, **Enterprise = 500 MB** (or chunked uploads above plan caps).
  - Caddy enforces `request_body { max_size {$CLIPSAVE_CADDY_MAX_BODY:102MB} }` on `/api/*` so multipart form overhead fits a 100 MB upload while dropping oversized bodies before FastAPI buffers them, matching FastAPI's streaming `CLIPSAVE_UPLOAD_MAX_MB=100` limit.
  - Because Caddy sits in front of both `/` and `/api/*`, `Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Resource-Policy: same-origin` are enforced uniformly alongside `X-Frame-Options: DENY` and `nosniff`.

### SSH Hardening & `fail2ban`
In `/etc/ssh/sshd_config`:
```text
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
PubkeyAuthentication yes
AllowUsers deploy
```
Enable `fail2ban` (`/etc/fail2ban/jail.local`):
```ini
[sshd]
enabled = true
port = ssh
maxretry = 5
bantime = 1h
findtime = 10m
```
Restart services:
```bash
sudo systemctl reload sshd
sudo systemctl enable --now fail2ban
```

---

## 3. Secrets Management & Backups
- **Never commit `.env` or production secrets to git.** CI runs `gitleaks` on every push/PR.
- Inject runtime secrets (`CLIPSAVE_REDIS_PASSWORD`, `CLIPSAVE_SIGNING_SECRET`, `CLIPSAVE_TURNSTILE_SECRET`, real Cloudflare Turnstile `NEXT_PUBLIC_TURNSTILE_SITE_KEY`) via your host secrets manager, Docker secrets, or locked-down `chmod 600 /etc/clipsave/clipsave.env`.
- Production mode (`CLIPSAVE_ENV=production`) fails closed on startup if:
  - `CLIPSAVE_SIGNING_SECRET` < 32 chars
  - `CLIPSAVE_REDIS_URL` lacks a password
  - `CLIPSAVE_EGRESS_PROXY_URL` is unset
  - `CLIPSAVE_FORWARDED_ALLOW_IPS` is `*`
  - `CLIPSAVE_TURNSTILE_ENABLED` != `1`, secret is missing, or any Cloudflare test/dummy key (`1x...`/`2x...`/`3x...`) is present
  - `CLIPSAVE_DEBUG=1`
- **Backups**: ClipSave is stateless and retains **zero user data, cookies, or finished media beyond TTL**. Back up only configuration (`deploy/`, `.env` encrypted in secrets manager, Caddy/Nginx config, and `docker/redis/redis.conf`). Do NOT back up ephemeral `/var/lib/clipsave/jobs`.

---

## 4. Monitoring & Alerting
- **Health endpoint**: Poll `GET /api/health` externally every 30–60s via uptime monitor; alert on non-`200` or non-empty `alerts`.
- **Internal metrics endpoint**: Scrape `GET /api/metrics` internally from the host (`docker compose exec api curl -s http://127.0.0.1:8000/api/metrics`):
  - **Alerts emitted automatically**:
    - `redis_memory_high` (`redis_memory_usage_pct >= CLIPSAVE_REDIS_MEMORY_ALERT_PCT`, default `80%`)
    - `redis_evictions_detected` (`redis_evicted_keys > 0`)
    - `disk_usage_high` (`disk_used_bytes >= 80%` of `CLIPSAVE_DISK_CAP_MB`)
    - `queue_backlog_high` (`queue_depth >= CLIPSAVE_MAX_QUEUED_JOBS`)
- **Structured JSON Logs**: All server containers emit single-line scrubbed JSON logs (`CLIPSAVE_LOG_FORMAT=json`) with URL query strings, credentials, and tokens redacted (`redact_url`, `scrub_sensitive_text`). Ship stdout logs to Loki/Vector/CloudWatch/journald and alert on repeated `ERROR`, `Operational alerts active`, or `5xx` spikes.

---

## 5. Incident Response, Abuse Handling & DMCA Takedown Runbook

### A. Block an Abusive Client IP
1. Block immediately at application tier (hashed Redis key with 30-day TTL — zero raw IP stored in plaintext Redis keys):
   ```bash
   docker compose exec api python -m clipsave.ops block-ip <OFFENDING_IP> --ttl-seconds 604800
   ```
2. For volumetric abuse or DDoS, add an IP/ASN Block or Challenge rule in **Cloudflare WAF -> Security -> WAF -> Custom Rules**, and verify rate-limit alerts via `/api/metrics`.
3. To lift a block after review:
   ```bash
   docker compose exec api python -m clipsave.ops unblock-ip <OFFENDING_IP>
   ```

### B. Take Down a URL / Respond to a DMCA Notice
1. Verify completeness of the DMCA / abuse notice (specific URL(s), complainant authority/signature).
2. Immediately add the canonicalized URL to the Redis takedown blocklist (query string stripped and SHA-256 hashed; subsequent requests receive `HTTP 451 Unavailable For Legal Reasons`):
   ```bash
   docker compose exec api python -m clipsave.ops block-url "https://example.com/path" --reason "dmca-ref-YYYYMMDD" --ttl-seconds 31536000
   ```
3. Purge any in-flight temp directories immediately:
   ```bash
   docker compose exec api python -m clipsave.ops cleanup
   ```
4. Note: Because ClipSave stores no persistent media archive and auto-purges artifacts on download or 30-minute TTL expiry, blocking the URL prevents future fetches and purges any live temp files. Document only the action reference ID and hashed URL receipt in your compliance log.

### C. Inspect Dead-Letter Queue or Storage Pressure
```bash
docker compose exec api python -m clipsave.ops dlq-list
docker compose exec api python -m clipsave.ops cleanup
```
