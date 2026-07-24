# Deployment & Operations

Ads Detector is a **single-user, local-first** tool: one process, SQLite, no
authentication. This guide covers running it locally and in Docker, plus the
operational endpoints and backup/restore procedure.

> **Security note (read first).** There is no authentication, CSRF protection,
> or rate limiting — by design for local use. The default binding is
> `127.0.0.1` (loopback only). A Docker container binds `0.0.0.0` *inside the
> container* and publishes a port on the host; **only expose that port to
> trusted networks.** Multi-user auth is future SaaS scope, not part of this
> release.

---

## Configuration

All settings load with precedence **environment variable > `.env` > database
settings > `config.default.yaml`** (see `src/core/config.py`). Copy
`.env.example` to `.env` for local overrides; `.env` is gitignored.

Server-runtime keys (Phase 6):

| Key | Default | Purpose |
|-----|---------|---------|
| `APP_HOST` | `127.0.0.1` | Bind address. Set `0.0.0.0` to accept non-loopback connections (Docker does this). |
| `APP_PORT` | `8000` | Listen port (1–65535). |
| `APP_LOG_LEVEL` | `INFO` (yaml) | Log level; also drives the uvicorn log level. |

Data locations (defaults, relative to the working directory):

| Key | Default | Contents |
|-----|---------|----------|
| `DATABASE_PATH` | `data/ads_detector.db` | The SQLite database. |
| `DATABASE_BACKUP_DIR` | `data/backups` | Backup files (`VACUUM INTO`). |
| `EXPORT_OUTPUT_DIR` | `data/exports` | Generated CSV exports. |

---

## Local run

```bash
# 1. Install dependencies (Python >= 3.11)
pip install -e ".[dev]"        # or: pip install .
playwright install chromium    # one-time browser download

# 2. (optional) configure
cp .env.example .env           # edit as needed

# 3. run
python -m src.web
```

The server starts on `http://127.0.0.1:8000` by default. The SQLite database
and backups are created under `./data/` on first run.

---

## Docker

The image is based on `python:3.12-slim` with Chromium and its OS dependencies
installed via Playwright. It runs as a non-root user and needs **no**
`--privileged` mode.

### Build

```bash
docker build -t ads-detector:0.5.0 .
```

### Start / stop (Docker Compose)

```bash
docker compose up -d          # build if needed, start in background
docker compose ps             # status (incl. health)
docker compose logs -f app    # follow logs
docker compose down           # stop and remove the container
```

The `app` service publishes `8000:8000` and mounts a named volume `ads-data`
at `/app/data`, so the database, backups, and exports **persist** across
container replacement. `docker compose down` keeps the volume; add `-v` only if
you intend to delete all data.

### Update to a new version

```bash
git pull
docker compose build          # rebuild the image
docker compose up -d          # recreate the container (volume/data preserved)
```

---

## Operations

### Endpoints

| Endpoint | Purpose | Success |
|----------|---------|---------|
| `GET /health` | Liveness (process is up). Used by the container healthcheck. | `{ "status": "success", "data": { "status": "ok" } }` |
| `GET /ready` | Readiness (database reachable). | `{ "status": "success", "data": { "database": "ok" } }` — or `503` with `error_code: "NOT_READY"` |
| `GET /version` | Running application version. | `{ "status": "success", "data": { "version": "0.5.0" } }` |

### Logs

Logging is structured JSON to **stdout** only (no log files) — collect it with
your platform's log driver (`docker compose logs`, journald, etc.). Each HTTP
request emits one line with `method`, `path`, `status_code`, and `duration_ms`.
Request bodies, headers, query strings, and database contents are **never**
logged.

Set verbosity with `APP_LOG_LEVEL` (`DEBUG` / `INFO` / `WARNING` / `ERROR`).

### Backup & restore

**Backup** (consistent, online — uses SQLite `VACUUM INTO`):

- From the UI: **Settings → Create backup**, or
- `POST /api/backup` — writes a timestamped `.db` file into `DATABASE_BACKUP_DIR`.

Backups never overwrite an existing file and are safe to run during a scan.

**Restore** (offline — stop the app first so nothing is mid-write):

```bash
# Docker
docker compose down
# copy the chosen backup over the live DB inside the volume, e.g.:
docker run --rm -v ads-detector_ads-data:/data busybox \
  cp /data/backups/ads_detector_backup_YYYYMMDD_HHMMSS.db /data/ads_detector.db
docker compose up -d

# Local
# (stop the server, then)
cp data/backups/ads_detector_backup_YYYYMMDD_HHMMSS.db data/ads_detector.db
```

Restore is a deliberate manual step (no destructive "restore" API), so an
operator always chooses which backup replaces the live database.

---

## Security notes

- **Default is localhost-only.** `APP_HOST=127.0.0.1` binds the loopback
  interface; nothing off-host can reach it.
- **Docker publishes a port.** The container binds `0.0.0.0` internally and the
  compose file maps `8000:8000` on the host. There is no authentication, so
  restrict exposure with host firewalling, a bound interface
  (`127.0.0.1:8000:8000`), or a trusted private network / VPN.
- **Security headers & CORS** are always on (CSP, `X-Frame-Options: DENY`,
  `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
  `Permissions-Policy`; cross-origin requests are refused).
- **No secrets** are stored in the image or config; `.env` is gitignored and
  excluded from the build context.
- **Authentication, CSRF tokens, rate limiting, and TLS/HSTS** are intentionally
  out of scope for this local-first release and belong to a future hosted/SaaS
  transition.
