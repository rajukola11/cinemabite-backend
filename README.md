# CinemaBite backend

FastAPI + async SQLAlchemy 2 + PostgreSQL. This covers the customer ordering flow.
Staff and manager endpoints come next.

## Run it locally

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env

docker compose up -d db          # Postgres 16 on :5432 (also creates cinemabite_test)
alembic upgrade head
python -m scripts.seed           # demo cinema + a showtime running right now
uvicorn app.main:app --reload
```

Open http://localhost:8000/docs.

The demo showtime lasts about 2 hours from when you seed. Run `python -m scripts.seed` again to get a fresh one.

```bash
pytest          # needs the cinemabite_test database
ruff check . && ruff format .
```

## Customer flow

| Step | Call | Auth |
|---|---|---|
| Scan QR | `POST /api/v1/sessions` `{"qr_token": "demo-s2-B12"}` | none |
| Re-check status | `GET /api/v1/session` | `Authorization: Bearer <session_token>` |
| Menu | `GET /api/v1/cinemas/{cinema_id}/menu` | none |
| Place order | `POST /api/v1/orders` | Bearer + `Idempotency-Key: <uuid>` |
| Order status | `GET /api/v1/orders/{id}` | `X-Order-Token` header or `?token=` |
| Live status | `GET /api/v1/orders/{id}/events?token=…` (SSE) | `?token=` |
| Report issue | `POST /api/v1/orders/{id}/issues` | order token |

## Staff flow

| Step | Call |
|---|---|
| Sign in | `POST /api/v1/staff/auth/login` `{"email", "password"}` → `token` |
| Board data | `GET /api/v1/staff/orders` (paid → delivering, plus last 3 h of done) |
| Live board | `GET /api/v1/staff/orders/events` (SSE, `Authorization` header; read with fetch) |
| Move an order | `POST /api/v1/staff/orders/{id}/status` `{"status", "expected_status", "cancel_reason"?}` |
| Resolve an issue | `POST /api/v1/staff/issues/{id}/resolve` |
| Sign out | `POST /api/v1/staff/auth/logout` |

Roles: **kitchen** paid → preparing → ready (and cancel); **runner** ready → delivering → delivered;
**manager** any staff step. Nobody on staff can mark an order paid; only payment does that.
`expected_status` makes a double tap from two tablets fail with `409 status_conflict` instead of skipping a step.

Create a real staff account (asks for the password):

```bash
python -m scripts.create_staff --cinema berlin-cinema --email anna@kino.de --name "Anna" --role kitchen
```

The seed adds `kitchen@`, `runner@` and `manager@demo.cinemabite.de` with password `demo-password` (dev only).

Dev only (`ENV=dev|test`): `POST /api/v1/dev/orders/{id}/simulate-payment`,
`POST /api/v1/dev/orders/{id}/status` `{"status": "preparing"}`.

### Rules the frontend can rely on

- **Errors** always look like `{"error": {"code", "message", "details"?}}`. Switch on `code`.
- **Money** is integer cents, gross (VAT included). Format with `Intl.NumberFormat("de-DE", {style: "currency", currency})`.
- **Prices are never sent by the client.** The server computes them from the database.
- **Ordering closed** → `ordering.open: false` with `reason`: `no_showtime`, `not_open_yet`
  (see `opens_at`), `closed_for_showtime`, `ordering_disabled`, `ordering_paused`.
  `POST /orders` returns `409 ordering_closed` with the same reason.
- **Idempotency:** create one UUID when the user taps Pay and reuse it for retries.
  A retry returns `200` with the same order and token. A new UUID means a new order.
- **Order link:** keep `access_token` (e.g. in localStorage) and `status_url`. The token is the only key to the order.
- **SSE:** every message is `event: order` with the full order as JSON. First a snapshot, then one per change.
  It closes after `delivered` or `cancelled`. Also refetch when the tab becomes visible again.

## Layout

```
app/
  api/deps.py          auth dependencies (session bearer, order token, clock)
  api/routes/          thin HTTP layer
  services/            business rules: ordering window, pricing, orders, status transitions, SSE broker
  models/              SQLAlchemy tables
  schemas/             Pydantic request/response models
  core/                settings, errors, tokens
  seed.py              demo data
alembic/               migrations
tests/                 API tests against Postgres
```

## Known limits (deliberate for now)

- **Payments:** a `dev` provider. Stripe goes in `app/services/payments.py`; the webhook marks orders paid.
- **SSE broker is in-process.** Run one worker until it's moved to Redis pub/sub.
- **Rate limiting:** only failed staff logins (10 per 15 min per email, in-process). `POST /sessions`
  and `POST /orders` still need limits before going public.
- **Combo VAT:** a product has one VAT rate. A combo mixing food (7 %) and a drink (19 %) needs a split.
- **Menu text is single-language.** German/English translations are a later migration.
