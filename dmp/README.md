# Data Migration Platform — MySQL → Databricks

A reusable data-integration app. **Sources are pluggable** (MySQL is the first connector); **Databricks is the only destination**.
React + TypeScript + Vite + Tailwind (shadcn-style UI) frontend; FastAPI + SQLAlchemy backend; SQLite for app state.

```
backend/   FastAPI app, connectors, transfer engine, tests
frontend/  React UI
docker/    demo MySQL seed
docs/      ARCHITECTURE.md (design, trade-offs, how to add a connector)
```

## What it does
Connect MySQL and Databricks, discover source and destination metadata, profile selected tables, and assess schema compatibility
and migration risk before execution. The platform supports **Full Load / Append / Overwrite / Incremental (watermark) /
Merge (upsert)** transfers, explicit migration-plan approval, execution monitoring, final reports, and an AI migration
assistant associated with the current migration session.

Core capabilities:
- MySQL database, table, column, key, and constraint discovery.
- Databricks catalog, schema, existing-table, and destination-column discovery.
- Deterministic MySQL-to-Databricks type mapping and schema comparison.
- SQL aggregate profiling for row counts, NULLs, distinct values, ranges, string lengths, and primary-key duplicates.
- Migration risk detection for incompatible types, precision loss, NULL conflicts, existing-table mismatches, and incremental limitations.
- Optional LLM-generated explanations, migration recommendations, table priority, and resolution guidance.
- Persisted migration sessions, approved plans, assistant conversations, transfer reports, and transfer history.

## Required software (Windows, macOS, Linux)
| Tool | Version | Notes |
|---|---|---|
| Python | 3.11+ | `py --version` on Windows |
| Node.js | 20+ | includes npm |
| Docker Desktop | optional | only for compose / demo MySQL |
| A Databricks workspace | | SQL Warehouse + personal access token |

## Run locally (Windows PowerShell; use `source .venv/bin/activate` on macOS/Linux)

**1. Backend**
```powershell
cd backend
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
# generate a secret and paste it into DM_APP_SECRET in .env:
python -c "import secrets;print(secrets.token_urlsafe(32))"
uvicorn app.main:app --reload --port 8000
```
**2. Frontend** (new terminal)
```powershell
cd frontend
npm install
npm run dev          # http://localhost:5173  (proxies /api -> localhost:8000)
```
API docs: http://localhost:8000/docs

> `DM_APP_SECRET` is mandatory: it derives the key that encrypts saved passwords/tokens. The app refuses to save credentials without it. If you change it, saved connections can't be decrypted and must be re-created.

## Run with Docker
```powershell
copy .env.example .env      # set DM_APP_SECRET
docker compose up --build                  # UI on http://localhost:8080
docker compose --profile dev up --build    # + demo MySQL: host mysql, port 3306, user demo, password demo-password, db demo
```
(If MySQL runs on your host machine rather than in compose, use `host.docker.internal` as the host.)

## Configure MySQL
Create a read-only user for the migration:
```sql
CREATE USER 'migrator'@'%' IDENTIFIED BY '<strong password>';
GRANT SELECT ON mydb.* TO 'migrator'@'%';
```
In **Connections → Add connection** enter host/port/user/password (+ SSL mode; for *verify_ca* paste the CA PEM). Click **Test connection**, then **Save**.
Grants on `information_schema` are implicit. Reads use a `REPEATABLE READ` consistent snapshot on InnoDB, so a table is read consistently even while it changes.

## Configure Databricks
1. **SQL Warehouse**: *SQL Warehouses → your warehouse → Connection details* → copy **Server hostname** (use `https://<hostname>` as Workspace URL) and **HTTP path**.
2. **Token**: *User settings → Developer → Access tokens → Generate new token*.
3. **Permissions** for that user/principal: `USE CATALOG`, `USE SCHEMA`, `CREATE TABLE`, `SELECT`, `MODIFY` on the target schema; plus the warehouse's *Can use*.
4. **Staging volume (strongly recommended)**: create a Unity Catalog volume and grant `READ VOLUME`, `WRITE VOLUME`:
   ```sql
   CREATE VOLUME IF NOT EXISTS main.default.migration_staging;
   ```
   Enter `main.default.migration_staging` as *Staging volume*. Without it the app falls back to parameterised `INSERT` (works everywhere, but slow for big tables).

## Your first transfer
1. **Connections** → add MySQL and Databricks connections (Test passes → Save).
2. **New transfer** → pick the MySQL connection → pick a database → tick tables (expand a table to see column types / keys / Databricks mapping).
3. Pick the Databricks connection, catalog, schema; adjust destination table names.
4. Choose a mode (see below); set watermark column for Incremental.
5. **Review** validates against the live systems (type mismatches, missing keys, non-empty targets, existing-table compatibility, and other risks).
6. Run the migration assessment, review the deterministic findings and optional AI recommendations, resolve Critical risks, and approve the plan.
7. **Start transfer**. Execution is blocked until the linked migration plan is approved.
8. Watch progress and validation results on the transfer page, use the session assistant for migration questions, and review the final report.

The AI assistant uses the persisted migration session context: selected connections, source database and tables,
destination metadata, schema comparison, profiling, risks, approved plan, and transfer/report results. Credentials
and secrets are not included in its context.

### Transfer modes
| Mode | Behaviour |
|---|---|
| Full Load | Copies everything into a **new or empty** table. Refuses a non-empty target (use Overwrite). |
| Append | `INSERT` rows into an existing/new table; nothing deleted. |
| Overwrite | Atomically replaces table contents (`INSERT OVERWRITE`). |
| Incremental | Reads rows with `watermark > last_successful` and `<= MAX(watermark)` captured at start. Writes by append or merge. Watermark is stored **only after** the load succeeds. **This is watermark extraction, not CDC**: deletes and updates that don't change the watermark are not captured. |
| Merge / Upsert | `MERGE INTO` on primary/unique key. Blocked when the table has no key. |

## Tests
```powershell
cd backend
pip install -r requirements-dev.txt
pytest                                   # unit + API tests (no external services needed)
```
Integration tests against **real** systems (skipped unless configured):
```powershell
# 1. real MySQL: load backend/tests/integration/seed_mysql.sql (MySQL needs the `sequence` engine for it -> MariaDB; or adapt using docker/mysql-seed.sql)
$env:DM_TEST_MYSQL_HOST="127.0.0.1"; $env:DM_TEST_MYSQL_USER="..."; $env:DM_TEST_MYSQL_PASSWORD="..."
pytest tests/integration/test_mysql_live.py
# 2. real MySQL -> real Databricks (creates & drops dm_it_* tables)
$env:DM_TEST_DATABRICKS_URL="https://adb-....azuredatabricks.net"; $env:DM_TEST_DATABRICKS_HTTP_PATH="/sql/1.0/warehouses/..."
$env:DM_TEST_DATABRICKS_TOKEN="dapi..."; $env:DM_TEST_DATABRICKS_CATALOG="main"; $env:DM_TEST_DATABRICKS_SCHEMA="dm_tests"
$env:DM_TEST_DATABRICKS_VOLUME="main.dm_tests.staging"   # optional: also exercises Parquet/Volume loading
pytest tests/integration/test_databricks_live.py
```
Frontend: `npm run build` (strict TypeScript + production build).

## Security summary
Credentials Fernet-encrypted at rest (key = PBKDF2 of `DM_APP_SECRET`) · never returned by any endpoint · log lines and error messages pass through a redaction filter · identifiers validated against `information_schema` / strict regex before quoting, values always parameterised · connect/read/request timeouts · CORS restricted to configured origins · workspace URL must be `https://<host>`.
**This app has no user login.** Run it on localhost or behind your own authenticated reverse proxy/VPN; anyone who can reach the API can use the saved connections.

## AI Migration Intelligence

The backend provides deterministic schema comparison, SQL-based data profiling, risk detection, migration planning,
existing-destination analysis, explicit plan approval, and an assistant context tied to a migration session.

AI is optional and uses the existing local Ollama installation. The mandated default model is
`qwen3-vl:2b-instruct`; no external API or paid provider is used.

Configure it server-side with:

```text
DM_AI_PROVIDER=ollama
DM_AI_MODEL=qwen3-vl:2b-instruct
DM_AI_BASE_URL=http://localhost:11434
DM_AI_TEMPERATURE=0.2
DM_AI_TIMEOUT=60
DM_AI_MAX_TOKENS=1200
```

The backend verifies Ollama availability and checks `/api/tags` for the configured model before generating recommendations.
If Ollama or the model is unavailable, the API returns a clear configuration error while deterministic assessment,
profiling, risk detection, approval, and migration execution remain operational.

The migration wizard automatically runs assessment after live review validation. Its AI Recommendations section
shows generated title, explanation, actual evidence, solution, priority, affected table/column, and Accept, Reject,
or Modify actions. Recommendations never modify the transfer configuration automatically. When Ollama cannot start
or return valid JSON, the UI reports the runtime error and retains deterministic findings.

For Docker, set the AI variables in the shell environment or in `.env` before starting the backend:

```text
DM_AI_PROVIDER=ollama
DM_AI_MODEL=qwen3-vl:2b-instruct
DM_AI_BASE_URL=http://host.docker.internal:11434
DM_AI_TEMPERATURE=0.2
DM_AI_TIMEOUT=60
DM_AI_MAX_TOKENS=1200
```

The Docker Compose backend passes these values to the container. API key and token values remain server-side.

## API areas

The FastAPI service exposes existing discovery and transfer endpoints under `/api`, plus migration-intelligence endpoints:

```text
POST /api/migration/sessions
POST /api/migration/sessions/{session_id}/assess
GET  /api/migration/sessions/{session_id}
POST /api/migration/sessions/{session_id}/approve
POST /api/migration/sessions/{session_id}/assistant
GET  /api/migration/sessions/{session_id}/assistant/history
GET  /api/migration/sessions/{session_id}/report
GET  /api/migration/ai/status
```

Open `http://localhost:8000/docs` for request and response schemas.

## Verification status (be aware)
Verified in development: all unit/API tests; the MySQL connector and engine against a **real MariaDB 10.11** server (types, zero-dates, streaming, incremental, error cases); the live HTTP API; the frontend production build.
AI integration code and structured-response validation are implemented and unit-tested. No external AI provider was called during repository verification.

**Not verified:** execution against a real Databricks workspace (none was available) and the UI in a real browser. The Databricks connector uses the official `databricks-sql-connector` and its generated SQL/Parquet are unit-tested, but run `tests/integration/test_databricks_live.py` with your workspace before relying on it.
