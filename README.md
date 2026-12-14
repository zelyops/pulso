# Pulso

[![CI](https://github.com/zelyops/pulso/actions/workflows/ci.yml/badge.svg)](https://github.com/zelyops/pulso/actions/workflows/ci.yml)

**Uptime monitoring SaaS with Free and Pro plans.** Pulso checks your websites, records latency, and emails you when they go down and when they recover. Each user gets a public status page.

**Live demo:** [pulso.steadyops.me](https://pulso.steadyops.me)

![Dashboard](docs/screenshots/dashboard.png)

## Architecture

```mermaid
flowchart LR
    user([User]) -->|HTTPS| cf[Cloudflare<br/>DNS + TLS]
    cf -->|encrypted tunnel| cfd

    subgraph vm[Oracle Cloud VM · Ubuntu 24.04 · Ampere Arm · no inbound ports]
        cfd[cloudflared] -->|HTTP| api[API<br/>FastAPI + web UI]
        api --> db[(PostgreSQL)]
        checker[Checker] -->|XADD check events| redis[(Redis Streams)]
        redis -->|group: recorders| recorder[Recorder<br/>state, incidents, alerts]
        redis -->|group: anomaly-detectors| anomaly[Anomaly detector<br/>rolling z-score]
        recorder --> db
        anomaly --> db
    end

    checker -->|HTTP checks| sites([Monitored websites])
    recorder -->|SMTP| mail([Email alerts])
    recorder -->|incident data only| gemini([Gemini API])
    db -.->|daily pg_dump| os[(Oracle Object Storage)]
```

- **No inbound ports for the app.** `cloudflared` opens an outbound connection to Cloudflare, so the server's public IP never serves web traffic. Only SSH (port 22) is open, and only to my IP.
- **Event-driven:** the checker only checks URLs and publishes one event per check to a Redis Stream. Two consumer groups read it independently: the recorder (saves results, opens and closes incidents, sends alerts) and the anomaly detector. Events are acknowledged only after they are processed, so a crash never loses one, and a redelivered event is never saved twice.
- **Everything runs in Docker Compose:** API, checker, recorder, anomaly detector, PostgreSQL, Redis and the tunnel, with health checks and automatic restarts.
- **Infrastructure cost: $0.** Oracle Always Free VM and Object Storage, Cloudflare free plan, free domain.

## Features

| Feature | Free | Pro |
| --- | --- | --- |
| Monitors | 5 | 50 |
| Check interval | Every 5 min | Every 1 min |
| History | 7 days | 90 days |
| Status page | "Powered by Pulso" | Unbranded |

Limits are enforced by the backend, which returns `402 Payment Required` when a limit is exceeded. The frontend only displays them.

## How outage detection works

1. Every 15 s the checker picks the monitors whose interval has elapsed, checks them in parallel (up to 20 at a time) and publishes each result to the `pulso:checks` Redis Stream.
2. A monitor is marked **down only after 2 consecutive failures**, to avoid false alarms from a single network blip.
3. Going down opens an incident and sends one email; recovering closes it and sends another. No repeated alerts while a site stays down.
4. The recorder saves each result to PostgreSQL **before** sending any email, then acknowledges the event. If it crashes first, another recorder claims the event after 1 minute; the stream id is a unique key on the `checks` table, so a retried event is never stored twice.
5. **Rule-based diagnosis:** the cause is classified (DNS failure, connection refused, expired or invalid TLS certificate, timeout, HTTP status) with a suggested next step, shown in the dashboard and the alert email.
6. **Latency anomalies:** the anomaly detector keeps the last 30 latencies of each monitor in Redis and flags a response 3 standard deviations (and at least 100 ms) above the recent mean, an early warning while the site is still up.
7. **AI incident summary (Pro):** when an incident closes, Gemini writes a short report from the incident data only (never URLs, emails or secrets). It is labeled as AI-generated, and if the API fails the incident closes normally.

## Tech stack

| Area | Tools |
| --- | --- |
| Backend | Python 3.13, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL 17 |
| Workers | asyncio, httpx, Redis Streams (consumer groups), SMTP, Gemini API |
| Frontend | HTML, CSS, vanilla JavaScript (light and dark themes) |
| Infrastructure | Docker Compose, Oracle Cloud (Ampere A1 VM, Object Storage), Cloudflare (DNS, TLS, Tunnel) |
| Analytics | SQL view, CTEs, window functions, `percentile_cont` (uptime %, p95 latency, MTTR, SLA breaches) |
| Testing | pytest, httpx `MockTransport`, integration tests on real PostgreSQL and Redis, GitHub Actions CI |

## Security

- Passwords hashed with **bcrypt**; sessions in a cookie **signed** with `SECRET_KEY`, HTTPS-only in production.
- Every query filters by the owner's `user_id`, so users cannot read or edit each other's monitors.
- Login returns the same error for a wrong email or a wrong password, so it does not reveal which emails exist.
- User-provided text is escaped before rendering (prevents XSS). The public status page never shows monitored URLs.
- Containers run as an **unprivileged user**. Interactive API docs (`/docs`) are disabled in production.
- Server: SSH with keys only (no passwords, no root login), automatic security updates, SSH restricted to one IP.
- Backups authenticate with an Oracle **instance principal**: no cloud API keys are stored on the server.

## Operations

- **Structured logs:** in production every log line is a JSON object with an `event` field (`request`, `tick`, `monitor_down`, `alert`...), so they can be filtered with `jq` or shipped to any log platform. Each HTTP response carries an `X-Request-ID` that appears in the logs. Logs never contain emails, monitored URLs or secrets.
- **Runbook:** [docs/RUNBOOK.md](docs/RUNBOOK.md) covers triage, reading the logs, the most likely failures, restoring from a backup and rolling back a deploy.

## Backups

- `scripts/backup.sh` runs daily via cron: `pg_dump` → gzip → upload to a private Object Storage bucket. It refuses to upload an empty dump.
- A bucket lifecycle rule deletes backups older than **14 days**.
- `scripts/restore-test.sh` restores the latest backup into a throwaway database and prints row counts, proving the backup is usable without touching production data.

## Run locally

Requirements: Docker and Docker Compose.

```bash
cp .env.example .env        # then change the secrets
docker compose up -d --build
curl http://localhost:8000/health
```

- Dashboard: http://localhost:8000
- Interactive API docs (development only): http://localhost:8000/docs

Run the tests:

```bash
docker compose run --rm api pytest -v -p no:cacheprovider
```

## Deploy (production)

On the server, with a Cloudflare Tunnel token in `.env` (`CLOUDFLARE_TUNNEL_TOKEN`) and `ENVIRONMENT=prod`:

```bash
git pull
docker compose --profile prod up -d --build
```

The `prod` profile adds the `cloudflared` service, which only runs in production.

## Project structure

| Path | Contents |
| --- | --- |
| `app/core/` | Settings, database connection, models and plan limits |
| `app/api/` | API (FastAPI): auth, monitors, public status |
| `app/web/` | Frontend: login, dashboard and public status page |
| `app/worker/` | Checker (publishes events), recorder (state, incidents, alerts), anomaly detector, AI summaries |
| `app/tests/` | Unit tests (pytest) |
| `app/migrations/` | Alembic migrations |
| `scripts/` | Backup and restore-test scripts |
| `docs/` | Production runbook, troubleshooting guide and screenshots |
| `compose.yaml` | Services for local development and production |

## Problems I solved

- **Alembic could not import app modules inside the container** (`ModuleNotFoundError: No module named 'core'`). Fixed by setting `PYTHONPATH=/app` in the Dockerfile.
- **The API crashed on every start after renaming a migration.** Two files had the same revision id (`0001`), so Alembic could not resolve the history. Fixed by keeping a single file per revision.
- **Alerts seemed not to fire during tests.** By design, a monitor goes down only after 2 consecutive failed checks, so detection takes about 2 × the check interval. Documented it and tested with a 60-second interval.
- **The VM could not get a public IP.** The subnet created from the instance form was private. Fixed by creating the network with Oracle's VCN wizard (public subnet + Internet Gateway) and attaching the VM to it.
- **A generated database password would have broken the connection URL.** Base64 secrets can contain `/` and `+`, which are special characters inside `postgresql://user:password@host`. Caught it before deploying and switched to hex secrets (`openssl rand -hex`).
- **Backup upload returned `BucketNotFound` (404)** although authentication worked. Oracle returns 404 both for a missing bucket and for one you cannot access. Fixed by recreating the bucket with the exact name used in the IAM policy and the default namespace scope.

More errors and how to fix them: [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).
