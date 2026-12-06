# CinemaBite backend

API for seat-side food ordering in cinemas. A guest scans the QR code on their seat and orders. The kitchen prepares
the order and a runner brings it to the seat. The manager runs the menu, showtimes, screens and team.

FastAPI · async SQLAlchemy 2 · PostgreSQL 16 · Alembic · Pydantic 2 · argon2 · segno (QR codes)

The frontend lives in a separate repo, `cinemabite-frontend`.

## Run it locally

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env

docker compose up -d db          # Postgres 16 on :5432 (also creates cinemabite_test)
alembic upgrade head             # create / update tables
python -m scripts.seed           # demo cinema, menu, staff, and a screening running now
uvicorn app.main:app --reload
```

API docs: http://localhost:8000/docs

The seed **deletes all data** and creates the demo cinema again. Its screening runs for 12 hours from the moment you
seed. When guests see "no screening right now", run the seed again.

### Demo accounts and QR codes (dev only)

| What | Value |
|---|---|
| Staff logins | `kitchen@demo.cinemabite.de`, `runner@…`, `manager@…`; password `demo-password` |
| Seat with ordering open | `demo-s2-B12` → frontend link `http://localhost:5173/s/demo-s2-B12` |
| Aisle-delivery seat | `demo-s2-C3` |
| Screen without a screening | `demo-s1-A1` |

### Tests and lint

```bash
pytest                           # 72 tests; needs the cinemabite_test database
ruff check . && ruff format .
```

## Configuration (`.env`)

| Variable | Default | Notes |
|---|---|---|
| `ENV` | `dev` | `dev` / `test` / `prod`. `prod` turns off `/docs` and the `/dev` routes. |
| `DATABASE_URL` | `postgresql+asyncpg://postgres:postgres@localhost:5432/cinemabite` | |
| `SECRET_KEY` | `dev-insecure-change-me` | Derives order access tokens. Must be random and ≥ 32 characters in prod. Changing it breaks existing order links. |
| `CORS_ORIGINS` | `["http://localhost:5173"]` | JSON list |
| `CUSTOMER_APP_URL` | `http://localhost:5173` | Used in QR code URLs and order status links |
| `STAFF_SESSION_HOURS` | `14` | One shift |

Generate a secret: `python -c "import secrets; print(secrets.token_urlsafe(48))"`

## API overview

All routes are under `/api/v1`. Full request and response schemas are in `/docs`.

### Guests

| Step | Call | Auth |
|---|---|---|
| Scan QR | `POST /sessions` `{"qr_token"}` | none |
| Re-check status | `GET /session` | `Authorization: Bearer <session_token>` |
| Menu | `GET /cinemas/{cinema_id}/menu` | none |
| Place order | `POST /orders` | Bearer + `Idempotency-Key: <uuid>` |
| Order status | `GET /orders/{id}` | `X-Order-Token` header or `?token=` |
| Live status | `GET /orders/{id}/events?token=…` (SSE) | `?token=` |
| Report a problem | `POST /orders/{id}/issues` | order token |

### Staff (kitchen, runner, manager)

| Step | Call |
|---|---|
| Sign in / out | `POST /staff/auth/login` `{"email", "password"}` → `token` · `POST /staff/auth/logout` |
| Who am I | `GET /staff/me` |
| Board data | `GET /staff/orders` (paid → delivering, done in the last 3 h, and done orders with open issues) |
| Live board | `GET /staff/orders/events` (SSE with `Authorization` header; read with `fetch`) |
| Move an order | `POST /staff/orders/{id}/status` `{"status", "expected_status", "cancel_reason"?}` |
| Resolve a problem | `POST /staff/issues/{id}/resolve` |

Who may do what:

| Role | Allowed steps |
|---|---|
| kitchen | paid → preparing → ready, and cancel (with reason) |
| runner | ready → delivering → delivered |
| manager | every staff step, plus all `/manager` routes |

No staff member can mark an order as paid; only the payment does that. `expected_status` makes a double tap from two
tablets fail with `409 status_conflict` instead of skipping a step.

### Manager only (`/manager`)

| Area | Calls |
|---|---|
| Settings | `GET/PATCH /cinema`: kitchen open/closed (`ordering_enabled`), ordering window, name |
| Menu | `GET /menu` · `POST /categories` · `PATCH/DELETE /categories/{id}` · `POST /products` · `PUT/DELETE /products/{id}` · `PATCH /products/{id}/availability` · `PATCH /variants/{id}/availability` |
| Screens | `GET/POST /auditoriums` · `PATCH /auditoriums/{id}` (name, delivery mode, pause ordering) |
| Seats & QR | `GET/POST /auditoriums/{id}/seats` · `PATCH /seats/{id}` · `GET /auditoriums/{id}/qr-codes` (SVG for printing) · `POST /seats/{id}/qr/rotate` |
| Showtimes | `GET /showtimes?day=YYYY-MM-DD&days=N` · `POST /showtimes` (with `repeat_days`) · `PATCH/DELETE /showtimes/{id}` |
| Team | `GET/POST /staff` · `PATCH /staff/{id}` (role, active) · `POST /staff/{id}/password` |

### Dev only (`ENV=dev|test`)

`POST /dev/orders/{id}/simulate-payment` and `POST /dev/orders/{id}/status` `{"status"}` stand in for Stripe and
the staff board while testing.

### Create a staff account from the command line

```bash
python -m scripts.create_staff --cinema berlin-cinema --email anna@kino.de --name "Anna" --role manager
```

It asks for the password, so the password never lands in your shell history. Use this to create the first manager
of a real cinema; everyone else can then be added in the Team page.

## Rules the frontend relies on

- **Errors** always look like `{"error": {"code", "message", "details"?}}`. Switch on `code`, never on `message`.
- **Money** is integer cents, gross (VAT included). The client never sends prices; the server computes them.
- **Times** are ISO 8601 with a time zone. Showtime input without a time zone is rejected.
- **Ordering closed:** `ordering.open: false` with `reason` set to `no_showtime`, `not_open_yet` (see `opens_at`),
  `closed_for_showtime`, `ordering_disabled` (kitchen closed) or `ordering_paused` (this screen).
  `POST /orders` then returns `409 ordering_closed` with the same reason.
- **Idempotency:** one UUID per tap on Pay, reused for retries. A retry returns `200` with the same order.
- **Live updates:** the guest stream sends `event: order` (full order) and closes when delivered or cancelled.
  The staff stream sends `event: snapshot` first, then `event: order` per change.

## How it fits together

```
app/
  api/deps.py            auth dependencies: guest session, order token, staff, manager, clock
  api/routes/            thin HTTP layer: sessions, menu, orders, staff, manager, dev
  services/              business rules
    ordering_window.py     when a seat may order
    orders.py              pricing, VAT, idempotent order creation, issues
    order_status.py        the ONLY place an order's status changes (+ role rules)
    staff_auth.py          login, sessions
    staff_orders.py        board queries and staff actions
    manage_*.py            manager features (menu, venue/QR, showtimes, staff)
    events.py              in-process pub/sub for live updates
    payments.py            payment boundary (dev provider now, Stripe next)
  models/                SQLAlchemy tables
  schemas/               Pydantic request/response models
  core/                  settings, errors, tokens, passwords, rate limit
  seed.py                demo data
alembic/                 migrations
scripts/                 seed.py, create_staff.py
tests/                   API tests against a real Postgres
```

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `password authentication failed` | Another Postgres (e.g. installed on Ubuntu) holds port 5432 | `sudo ss -ltnp \| grep 5432`; stop and disable it, or map Docker to 5433 |
| `Connection refused` | Database container not running | `docker compose up -d db` |
| `relation "…" does not exist` | Migrations not applied | `alembic upgrade head` |
| Seed says "another connection is holding them" | uvicorn or a DB tool has open transactions | Stop uvicorn / close DBeaver, run the seed again |
| Guests see "no screening right now" | Demo screening ended | `python -m scripts.seed` |

To see what is blocking the database:

```bash
docker compose exec db psql -U postgres -d cinemabite -c \
  "select pid, state, wait_event_type, now()-xact_start as tx_age, left(query,60)
   from pg_stat_activity where datname='cinemabite';"
```

## Known limits

- **Payments:** a `dev` provider only. Stripe, plus automatic refunds on cancel, is next.
- **Live updates and the login limiter run in-process.** Use one worker until they move to Redis.
- **Rate limiting:** only failed staff logins (10 per 15 min per email). `POST /sessions` and `POST /orders` need
  limits before going public.
- **Combo VAT:** a product has one VAT rate, so a combo of food (7 %) and a drink (19 %) isn't split.
- **Menu text is in one language.** Translations are a later migration.
- **Showtimes are entered by hand.** There's no import from ticketing systems yet.
- **Sold-out switches are manager-only.** Kitchen access is planned.