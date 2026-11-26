# RTK CRM

Internal **B2B sales CRM** — a sanitized portfolio version of a real internal project.  
No production data, no client database, no real credentials.

The system was built for a sales department with 70+ users: connection requests, employee schedules, accounts/IP resources, training, chats, documents, tariffs and reporting.

> This is a portfolio/demo repository. The original deployment is not running. Excel files in `src/excel_tables/` are price tables only.

## Stack

- **FastAPI** + Uvicorn
- **PostgreSQL** + SQLAlchemy 2 async (`asyncpg`)
- **Jinja2** templates, server-side UI
- **JWT** auth in cookies (`python-jose`), role-based access
- **pandas / openpyxl** for price tables and documents
- **Docker / Docker Compose**

## Roles

- **Creator** — superuser; bootstrapped from env.
- **Admin** — accounts, resources, requests, schedules, training, interviews, meetings, docs, chat.
- **User** — dashboard, connection requests, resources, training, docs, chat, personal cabinet, TXV checker.
- **Zavodchik** — separate manufacturer panel.

## Features

- Login/logout for all roles; JWT cookies and password hashing.
- Connection request workflow and approval.
- Admin panel: accounts, IP/account resources, schedules, requests, training, interviews, meetings.
- User cabinet: personal data, requests, resource page, training progress, docs, chat.
- Tariffs and price tables from Excel.
- Internal chat/shoutbox and knowledge base.
- TXV checker.
- Docker Compose for app + PostgreSQL.

## Project layout

```text
src/
├── database/          # engine, session, models
├── excel_tables/      # price tables (no personal data)
└── frontend/
    ├── app.py         # FastAPI app
    ├── secur.py       # JWT/auth helpers
    └── routers/       # creator/admin/user/zavodchik routers + templates
```

## Quick start

```bash
cp .env.example .env
# edit SECRET_KEY and CREATOR_PASSWORD
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r src/frontend/requirements_front.txt
uvicorn --app-dir src/frontend app:app --reload --port 8000
```

PostgreSQL must be running and `DATABASE_URL` must point to it.

### Docker Compose

```bash
cp .env.example .env
docker compose up --build
```

App: `http://localhost:8000`

## Environment variables

| Variable | Required | Description |
| --- | --- | --- |
| `DATABASE_URL` | yes | `postgresql+asyncpg://user:password@host:5432/db` |
| `SECRET_KEY` | yes | JWT signing key; generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `CREATOR_USERNAME` | no | Creator login; default `creator` |
| `CREATOR_PASSWORD` | no | Creator bootstrap password; if empty, bootstrap is skipped |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | compose | PostgreSQL container settings |

## Security

- No production credentials are stored in the repository.
- `.env` is ignored; use `.env.example` as a template.
- If you deploy this, generate a new `SECRET_KEY`, set a strong `CREATOR_PASSWORD`, and use a dedicated database user.
- The original internal deployment used separate secrets; they were rotated/removed before publication.

## Data

- `src/excel_tables/*.xlsx` — price tables only (МО, МСК, equipment).
- No client names, phone numbers, passports or payment data are included.
- Any demo accounts are created from environment variables.

## License

MIT
