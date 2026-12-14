# Runbook

What to do when Pulso itself has a problem in production. Each entry is **symptom → check → fix → verify**, in the order you should try them. For development problems (Docker on Windows, migrations, PowerShell), see [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

All commands run on the server, in `~/pulso`, unless stated otherwise.

## Contents

- [1. Triage: the first 2 minutes](#1-triage-the-first-2-minutes)
- [2. Reading the logs](#2-reading-the-logs)
- [3. The site does not load](#3-the-site-does-not-load)
- [4. Monitors are not being checked](#4-monitors-are-not-being-checked)
- [4b. Events are piling up in Redis](#4b-events-are-piling-up-in-redis)
- [5. Alert emails are not sent](#5-alert-emails-are-not-sent)
- [6. AI summaries are missing](#6-ai-summaries-are-missing)
- [7. Disk is full or the database is slow](#7-disk-is-full-or-the-database-is-slow)
- [8. A backup failed](#8-a-backup-failed)
- [9. Restore production from a backup](#9-restore-production-from-a-backup)
- [10. A deploy broke something: roll back](#10-a-deploy-broke-something-roll-back)
- [11. SSH times out](#11-ssh-times-out)
- [12. After the incident: postmortem](#12-after-the-incident-postmortem)

---

## 1. Triage: the first 2 minutes

Find out **which layer** is failing before changing anything.

```bash
curl -s https://pulso.steadyops.me/health      # from anywhere: the whole chain
docker compose ps                              # on the server: state of each container
curl -s http://localhost:8000/health           # on the server: API + database, without Cloudflare
df -h /                                        # disk space
```

| Public `/health` | Local `/health` | Layer at fault | Go to |
| --- | --- | --- | --- |
| `{"status":"ok","db":"up"}` | ok | Not the API. Probably the workers, Redis or email | [4](#4-monitors-are-not-being-checked), [5](#5-alert-emails-are-not-sent) |
| Cloudflare error page (1033, 502, 530) | ok | Cloudflare Tunnel | [3](#3-the-site-does-not-load) |
| Error | `"db":"down"` (503) | Database | [7](#7-disk-is-full-or-the-database-is-slow) |
| Error | no answer | API container | [3](#3-the-site-does-not-load) |

## 2. Reading the logs

In production every log line is one JSON object (`ENVIRONMENT=prod`). Each line has `ts`, `level`, `logger`, `msg`, and usually an `event` field to filter on. Install `jq` once: `sudo apt install -y jq`.

The pipeline has three worker services: **worker** (the checker: checks URLs and publishes events to Redis), **recorder** (saves results, incidents, alerts, AI summaries) and **anomaly** (latency anomalies).

| `event` | Service | Meaning |
| --- | --- | --- |
| `request` | api | One HTTP request: `method`, `path`, `status`, `duration_ms`, `request_id` |
| `tick` | worker | One check round: `checked`, `failed`, `duration_ms` |
| `tick_failed` | worker | A whole check round crashed, e.g. Redis unreachable (has `exc`) |
| `cleanup` | worker | Old checks deleted (`deleted_checks`) |
| `monitor_down` / `monitor_recovered` | recorder | A monitor changed state (`monitor_id`, `error`, `down_seconds`) |
| `alert` / `alert_failed` | recorder | An alert was sent, or the email failed |
| `ai_summary_saved` / `ai_summary_failed` | recorder | AI summary of a closed incident |
| `event_failed` | recorder, anomaly | One event could not be processed; it stays pending and is retried |
| `event_duplicate` | recorder | A redelivered event was skipped (already saved) |
| `recorder_failed` / `anomaly_failed` | recorder, anomaly | The consumer loop failed (Redis or database unreachable); it retries every 5 s |
| `latency_anomaly` | anomaly | Latency far above normal (`latency_ms`, `baseline_ms`, `z_score`) |

Useful queries:

```bash
# Everything at WARNING or above, last 2 hours
docker compose logs --since 2h --no-log-prefix api worker recorder anomaly | jq -c 'select(.level != "INFO")'

# Outages and recoveries
docker compose logs --since 24h --no-log-prefix recorder | jq -c 'select(.event | IN("monitor_down", "monitor_recovered"))'

# Server errors and slow requests (over 1 s)
docker compose logs --since 1h --no-log-prefix api | jq -c 'select(.event == "request" and (.status >= 500 or .duration_ms > 1000))'

# Follow one request: every response has an X-Request-ID header (browser DevTools → Network)
docker compose logs --no-log-prefix api | jq -c 'select(.request_id == "PASTE_ID")'
```

Lines that are not JSON (for example from Alembic at startup) make `jq` stop. Add `-R 'fromjson? // empty'` to skip them: `jq -cR 'fromjson? | select(...)'`.

Logs never contain email addresses, monitored URLs, passwords or API keys.

## 3. The site does not load

**Check:** `docker compose ps`.

- **`cloudflared` is not `Up`, or Cloudflare shows error 1033:** the tunnel is down.
  ```bash
  docker compose logs cloudflared --tail 30
  docker compose --profile prod up -d cloudflared
  ```
  If the logs say the token is invalid, copy the token again from Cloudflare (**Zero Trust → Networks → Tunnels → pulso**) into `CLOUDFLARE_TUNNEL_TOKEN` in `.env`, and run the same command.
- **`api` is `Restarting` or `Exited`:** the error is at the end of `docker compose logs api --tail 50` (look for `Traceback` or `exc`). After a fix: `docker compose --profile prod up -d --build`.
- **Everything is `Up` but the page shows old content:** the browser or Cloudflare has an old copy. Asset URLs are versioned (`?v=`), so a normal reload is enough. If not: **Cloudflare → Caching → Configuration → Purge Everything**.

**Verify:** `curl -s https://pulso.steadyops.me/health` returns `ok`.

## 4. Monitors are not being checked

**Symptom:** the dashboard's *Checked* column keeps growing ("20 min ago" on a 5-minute monitor).

**Check:**

```bash
docker compose ps worker
docker compose logs --since 10m --no-log-prefix worker | jq -c 'select(.event | IN("tick", "tick_failed"))'
```

| What you see | Cause | Fix |
| --- | --- | --- |
| Worker not `Up` | It crashed at startup | Read `docker compose logs worker --tail 50`, fix, `docker compose --profile prod up -d --build` |
| No `tick` lines in 10 min | Stuck, or no monitor is due | `docker compose restart worker` |
| `tick_failed` lines | Code or database error | The `exc` field has the traceback. If it says the database is unreachable, go to [7](#7-disk-is-full-or-the-database-is-slow) |
| `tick` with high `duration_ms` (over 15000) | Many slow sites: one round takes longer than the 15 s tick | Expected under load. Checks wait at most 10 s each, 20 at a time |

**Verify:** a new `tick` line appears within 15 s and *Checked* resets on the dashboard.

## 4b. Events are piling up in Redis

**Symptom:** *Checked* updates, but the status, uptime and incidents do not. The checker is publishing events, but the recorder is not consuming them.

**Check:**

```bash
docker compose ps recorder anomaly redis
docker compose exec redis redis-cli XINFO GROUPS pulso:checks   # look at "lag" and "pending" per group
docker compose logs --since 10m --no-log-prefix recorder | jq -cR 'fromjson? | select(.level != "INFO")'
```

| What you see | Meaning | Fix |
| --- | --- | --- |
| `lag` grows for `recorders` | Events are not being read | `docker compose restart recorder`; if it keeps failing, read its logs |
| `pending` stays above 0 | Events were read but failed (`event_failed`) | Read `exc` in the logs. They are retried automatically after 1 minute; fix the cause (usually the database) |
| `redis` not healthy | Redis is down: the checker cannot publish (`tick_failed`) | `docker compose logs redis --tail 30`, then `docker compose --profile prod up -d redis` |

Nothing is lost while the recorder is down: events wait in the stream (it keeps the latest ~100,000, many days at this size) and are processed when it comes back. Redis saves them to disk (append-only file), so they also survive a Redis restart.

## 5. Alert emails are not sent

**Check:**

```bash
docker compose logs --since 24h --no-log-prefix recorder | jq -c 'select(.event | IN("alert", "alert_failed"))'
```

- **`alert` lines with `"email_enabled": false`:** SMTP is not configured. Fill `SMTP_HOST`, `SMTP_USER` and `SMTP_PASSWORD` in `.env`, then `docker compose --profile prod up -d`.
- **`alert_failed`:** read `exc`. `SMTPAuthenticationError` means the Gmail App Password is wrong or was revoked: create a new one and update `.env`.
- **No `alert` line at all:** the monitor never changed state. A monitor goes down only after **2 consecutive failed checks**, and a recovery email is only sent when that same monitor comes back up.
- **`alert` present but nothing in the inbox:** check spam, and check that the account's email is a real mailbox. Gmail's *Sent* folder shows what actually left.

## 6. AI summaries are missing

Summaries are written only when an incident **closes**, only for **Pro** users, and only if `GEMINI_API_KEY` is set.

```bash
docker compose logs --no-log-prefix recorder | jq -c 'select(.event | IN("ai_config", "ai_summary_saved", "ai_summary_failed"))'
```

| What you see | Fix |
| --- | --- |
| `"ai_enabled": false` | Add `GEMINI_API_KEY` to `.env`, then `docker compose --profile prod up -d` |
| `ai_summary_failed` with `429` in `exc` | Free tier quota reached. It resets daily; the incident still closes normally |
| `ai_summary_failed` with `404` | The model name no longer exists. Pick one from **Google AI Studio → Rate limit** and set `GEMINI_MODEL` |
| `ai_summary_failed` with `400` or `403` | Invalid or revoked API key. Create a new one in AI Studio |

A missing summary never blocks alerts or incidents: this is by design.

## 7. Disk is full or the database is slow

**Check:**

```bash
df -h /
docker system df
docker compose exec db psql -U pulso -d pulso -c "select pg_size_pretty(pg_database_size('pulso'));"
docker compose exec db psql -U pulso -d pulso -c "select count(*) from checks;"
```

**Fix, in this order:**

1. Remove old Docker images and build cache (safe: it does not touch volumes): `docker system prune -f`
2. Make sure the hourly cleanup runs: look for `cleanup` events in the worker logs. Checks older than each plan's history (7 or 90 days) are deleted automatically.
3. If the database is down: `docker compose logs db --tail 50`. After freeing disk space, `docker compose --profile prod up -d`.

**Never** run `docker compose down -v` in production: `-v` deletes the database volume.

## 8. A backup failed

`scripts/backup.sh` runs daily from cron and exits with an error (non-zero) if the dump is empty or the upload fails.

**Check:**

```bash
crontab -l                      # shows the schedule and where the output goes
./scripts/backup.sh             # run it by hand and read the error
```

| Error | Cause | Fix |
| --- | --- | --- |
| `ERROR: empty dump` | The `db` container is not running | `docker compose --profile prod up -d`, then run the script again |
| `oci: command not found` | The OCI CLI is not in `~/bin` | Reinstall the OCI CLI |
| `NotAuthorizedOrNotFound` / `BucketNotFound` (404) | The IAM policy or dynamic group changed, or the bucket name differs | Check that the policy allows the instance to manage objects in bucket `pulso-backups`. Oracle returns 404 both for a missing bucket and one you cannot access |

**Verify:** the script prints `OK: uploaded ...`, and `./scripts/restore-test.sh` prints row counts.

## 9. Restore production from a backup

Use this only if the production data is lost or corrupted. **It replaces all current data.**

1. Test the backup first, without touching production: `./scripts/restore-test.sh`
2. Stop everything that writes to the database:
   ```bash
   docker compose stop api worker recorder anomaly
   ```
3. Download the latest backup:
   ```bash
   export PATH="$HOME/bin:$PATH"
   LATEST="$(oci os object list --auth instance_principal --bucket-name pulso-backups --all \
     --query 'sort_by(data, &"time-created")[-1].name' --raw-output)"
   oci os object get --auth instance_principal --bucket-name pulso-backups --name "$LATEST" --file /tmp/restore.sql.gz
   ```
4. Recreate the database and load the dump:
   ```bash
   docker compose exec -T db sh -c 'dropdb -U "$POSTGRES_USER" "$POSTGRES_DB" && createdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
   gunzip -c /tmp/restore.sql.gz | docker compose exec -T db sh -c 'psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
   ```
5. Start the app again. The API applies any newer migrations on startup:
   ```bash
   docker compose --profile prod up -d
   rm /tmp/restore.sql.gz
   ```

**Verify:** `/health` is ok, you can log in, and the monitors are listed. Data written after the backup's timestamp is lost: say so in the postmortem.

## 10. A deploy broke something: roll back

```bash
git log --oneline -5                     # find the last good commit
git checkout <good-commit>
docker compose --profile prod up -d --build
```

When the fix is ready, go back to the branch with `git checkout main && git pull`, and deploy again.

**Careful with migrations:** if the bad deploy added a migration, the old code may not match the new tables. Roll the database back first with `docker compose exec api alembic downgrade -1`, then check out the old code. Restore from a backup only if the downgrade fails.

## 11. SSH times out

**Cause:** SSH (port 22) is only open to one IP address in the Oracle security list. A different network, or a new IP from the internet provider, is rejected silently, so you see a timeout instead of an error.

**Fix:** find the current IP at [ifconfig.me](https://ifconfig.me). Then in **Oracle Cloud → Networking → Virtual Cloud Networks → pulso-net → Security → Default Security List**, update the ingress rule for port 22 to `YOUR_IP/32`. Never use `0.0.0.0/0`.

If the network itself blocks port 22 (common in schools and offices), use another network.

## 12. After the incident: postmortem

Write it within a day, while you still remember. Blameless: describe what happened, not who to blame.

```markdown
## Postmortem: <short title> (<date>)

- **Impact:** what users saw, and for how long (start and end time, UTC)
- **Detection:** how we found out (alert, user report, by chance) and how long that took
- **Timeline:** times and actions, from the first symptom to the fix
- **Root cause:** why it happened, not only what broke
- **What went well / what went badly**
- **Actions:** concrete changes, each with an owner and a date, so it does not happen again
```
