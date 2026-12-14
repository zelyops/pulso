# Troubleshooting

How to find out what is wrong with Pulso and how to fix it. Every entry follows the same shape: **symptom → cause → fix → how to verify**.

Entries marked **(hit during development)** are real problems I ran into while building the project.

## Contents

- [First steps: diagnose any problem](#first-steps-diagnose-any-problem)
- [Containers and startup](#containers-and-startup)
- [Database and migrations](#database-and-migrations)
- [API responses](#api-responses)
- [Worker and alerts](#worker-and-alerts)
- [Frontend](#frontend)
- [Windows and PowerShell](#windows-and-powershell)
- [Git and GitHub](#git-and-github)

---

## First steps: diagnose any problem

Run these in order. Most problems are explained by the first two.

```bash
docker compose ps                    # Is every service "Up" / "healthy"? Or "Restarting" / "Exited"?
docker compose logs api --tail 30    # The last lines usually contain the error (look for "Traceback")
docker compose logs worker --tail 30
curl.exe http://localhost:8000/health   # {"status":"ok","db":"up"} means API + database are fine
```

| `docker compose ps` shows | Meaning | Next step |
| --- | --- | --- |
| `Up (healthy)` | Running and passing its health check | The problem is elsewhere |
| `Restarting` | The process crashes on startup and Docker keeps restarting it | Read its logs: the error is at the end |
| `Exited` | It stopped and will not restart | Read its logs, fix, then `docker compose up -d` |
| Service missing | It was never created | `docker compose up -d --build` |

**Rule of thumb:** code or `requirements.txt` changed → rebuild with `--build`. Only `.env` changed → `docker compose up -d` is enough (Compose recreates the containers).

---

## Containers and startup

### API keeps restarting: `ModuleNotFoundError: No module named 'core'` (hit during development)

**Symptom:** `docker compose ps` shows the API as `Restarting`; the logs end with `ModuleNotFoundError: No module named 'core'` coming from `migrations/env.py`.

**Cause:** Alembic loads `env.py` as a standalone file, so Python does not know that `/app` (the code root inside the container) is where modules like `core` live.

**Fix:** tell Python where to look, in `app/Dockerfile`:

```dockerfile
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app
```

Then rebuild: `docker compose up -d --build`.

**Verify:** `docker compose ps` shows the API as `Up (healthy)` and `/health` returns `ok`.

### `curl: (52) Empty reply from server` or `(7) Failed to connect` right after starting

**Cause:** usually one of two things: the API is still starting (migrations take a few seconds), or it crashed.

**Fix:** wait ~10 seconds and retry. If it still fails, `docker compose ps`: if the API is `Restarting`, read `docker compose logs api --tail 30`.

### `Bind for 127.0.0.1:8000 failed: port is already allocated`

**Cause:** another program (or an old container) is already using port 8000.

**Fix:** find and stop it, or change the published port in `compose.yaml`:

```powershell
netstat -ano | findstr :8000          # last column = PID of the process using the port
docker ps                             # maybe an old container is using it
```

```yaml
ports:
  - "127.0.0.1:8001:8000"   # then open http://localhost:8001
```

### Changes in the code do not show up

**Cause:** the image was built with the old code. `docker compose up -d` alone reuses the existing image.

**Fix:** `docker compose up -d --build`.

---

## Database and migrations

### API restarts because of a duplicated migration revision (hit during development)

**Symptom:** after renaming the first migration, the API crashed on every start.

**Cause:** two files existed in `app/migrations/versions/` (`0001_tablas_iniciales.py` and `0001_initial_tables.py`) with the **same revision id** `0001`. Alembic cannot decide which one is the real history.

**Fix:** keep only one file per revision id:

```powershell
Remove-Item app\migrations\versions\0001_tablas_iniciales.py
docker compose up -d --build
```

**Verify:** `docker compose exec api alembic heads` shows exactly one head.

### `password authentication failed for user "pulso"`

**Cause:** PostgreSQL stores the password **inside the data volume** the first time it starts. Changing `POSTGRES_PASSWORD` in `.env` later does not change the password of the existing database.

**Fix (keeps your data):** change the password inside the database to match `.env`:

```powershell
docker compose exec db psql -U pulso -d pulso -c "ALTER USER pulso WITH PASSWORD 'the_new_password';"
docker compose up -d
```

**Fix (deletes all data, only in local development):**

```powershell
docker compose down -v     # -v deletes the db_data volume
docker compose up -d --build
```

### Inspect the database directly

```powershell
docker compose exec db psql -U pulso -d pulso -c "\dt"                                   # list tables
docker compose exec db psql -U pulso -d pulso -c "select id, email, plan from users;"
docker compose exec db psql -U pulso -d pulso -c "select id, monitor_id, started_at, resolved_at, cause from incidents;"
```

---

## API responses

| Code | Message | Cause | Fix |
| --- | --- | --- | --- |
| `401` | `Please log in` | No valid session cookie | Log in again (`POST /auth/login` or the `/login` page). Use a normal browser such as Chrome: some embedded browsers drop cookies |
| `401` | `Invalid email or password` | Wrong credentials (the message is the same for both on purpose, so it does not reveal which emails exist) | Check them, or sign up with `POST /auth/register` |
| `402` | `Your plan allows ...` | A Free plan limit was reached (monitors or check interval) | Expected behavior. To test Pro locally: `update users set plan='pro';` |
| `409` | `Email already registered` | That email already has an account | Log in instead |
| `422` | Validation error | The request body is not valid JSON or a field is wrong (bad URL, password under 8 characters, interval outside 60–3600) | Read `detail` in the response: it names the field |

### `422` when creating several monitors at once (hit during development)

**Cause:** `POST /monitors` accepts **one** JSON object. Several objects pasted one after another are not valid JSON.

**Fix:** send one request per monitor:

```json
{ "name": "My site", "url": "https://example.com", "interval_seconds": 300 }
```

---

## Worker and alerts

### A site is down but no alert arrives yet (hit during development)

**Cause:** this is by design. A monitor is marked **down only after 2 consecutive failures**, and checks happen once per interval. With a 5-minute interval, the alert arrives about **10 minutes** after the site goes down.

**Fix:** wait, or test faster with a Pro user and a 60-second interval:

```powershell
docker compose exec db psql -U pulso -d pulso -c "update users set plan='pro';"
```

Then `PATCH /monitors/{id}` with `{"interval_seconds": 60}`.

**Verify:** `docker compose logs -f recorder` shows `[Pulso] ... is DOWN`.

### Stopping and starting the test site right away does nothing (hit during development)

**Cause:** the worker never saw the site down: it checks once per interval, not continuously.

**Fix:** keep the site stopped until the `DOWN` line appears in the logs, then start it again.

### Monitor for a local site is always down: `localhost` inside a container

**Cause:** inside the worker container, `localhost` is the container itself, not your computer.

**Fix:** use `host.docker.internal` to reach your computer from a container:

```json
{ "name": "Local test", "url": "http://host.docker.internal:8081" }
```

A test site you can stop and start: `docker run -d --name target -p 8081:80 nginx`.

### No emails: `Could not send email` in the worker logs

| Error in the logs | Cause | Fix |
| --- | --- | --- |
| `SMTPAuthenticationError (535)` | Wrong password, or your normal Gmail password was used | Create an **App Password** (Google Account → Security → 2-Step Verification → App passwords) and paste it **without spaces** in `.env` |
| `timed out` / `Connection refused` | Wrong host or port, or the network blocks port 587 | `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587` |
| No error, no email | `SMTP_HOST`, `SMTP_USER` or `SMTP_PASSWORD` is empty, so alerts are only logged | Fill them in `.env`, then `docker compose up -d` |

Also check the spam folder.

### `PytestCacheWarning: could not create cache path`

**Cause:** the container runs as an unprivileged user (on purpose, for security) that cannot write to `/app`. Harmless.

**Fix:** disable the cache plugin:

```powershell
docker compose run --rm api pytest -v -p no:cacheprovider
```

---

## Frontend

### The page still looks like the old version

**Cause:** the browser cached the previous CSS/JS.

**Fix:** hard reload with **Ctrl + F5**.

### The dashboard keeps sending me to the login page

**Cause:** `/auth/me` returns `401`: the session cookie is missing or expired (7 days), or `SECRET_KEY` changed (every cookie signed with the old key becomes invalid).

**Fix:** log in again.

---

## Windows and PowerShell

### `curl: A parameter cannot be found that matches parameter name 'fsSL'` (hit during development)

**Cause:** in PowerShell, `curl` is an alias of `Invoke-WebRequest`, which does not understand Linux `curl` flags.

**Fix:** call the real curl with `curl.exe`:

```powershell
curl.exe http://localhost:8000/health
```

### `docker : The term 'docker' is not recognized` (hit during development)

**Cause:** Docker Desktop is not installed, or the terminal was opened before installing it.

**Fix:** install WSL 2 (`wsl --install` in an administrator PowerShell, then reboot), install Docker Desktop with **"Use WSL 2"** enabled, wait for *Engine running*, then **reopen the terminal**.

**Verify:** `docker run hello-world` prints `Hello from Docker!`.

### Pasting a JSON response into the terminal gives `Unexpected token` (hit during development)

**Cause:** the terminal tries to run the pasted text as a command. Only type commands; the JSON is just the expected output.

---

## Git and GitHub

### `fatal: The current branch main has no upstream branch` (hit during development)

**Cause:** first push of the branch.

**Fix:** `git push -u origin main` (afterwards, `git push` is enough).

### `remote: Repository not found` (hit during development)

**Cause:** the repository does not exist yet, or the remote URL has a typo. In this project's case the username ends in a lowercase **L** (`NUINUl`), which looks identical to an uppercase **i** in many fonts.

**Fix:** create the repository (empty, no README) and point the remote at the exact URL GitHub shows:

```powershell
git remote set-url origin https://github.com/NUINUl/pulso.git
git remote -v
git push -u origin main
```

### I committed `.env` by mistake

**Cause:** `.env` was added before `.gitignore` excluded it.

**Fix:** stop tracking it **and change every secret in it** (they are in the Git history now):

```powershell
git rm --cached .env
git commit -m "chore: stop tracking .env"
git push
```

Then generate a new `SECRET_KEY`, change the database password and revoke the Gmail App Password.

**Verify:** `git check-ignore -v .env` prints `.gitignore:1:.env  .env`.
