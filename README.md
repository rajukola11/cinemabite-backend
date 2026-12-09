# CinemaBite backend

API for seat-side food ordering in cinemas. A guest scans the QR code on their seat and orders. The kitchen prepares
the order and a runner brings it to the seat. The manager runs the menu, showtimes, screens and team.

FastAPI · async SQLAlchemy 2 · PostgreSQL 16 · Alembic · Pydantic 2 · argon2 · segno (QR codes)

The frontend lives in a separate repo, `cinemabite-frontend`.

## Run it locally

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements-dev.txt     # app + test tools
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
pytest                           # 100 tests; needs the cinemabite_test database (and uses Redis if running)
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
| `REDIS_URL` | empty | e.g. `redis://localhost:6379/0`. Shares live updates and rate limits between workers. Required in prod. |
| `RATE_LIMITS_ENABLED` | `true` | |
| `UNPAID_ORDER_TTL_MINUTES` | `30` | Unpaid orders (and their Stripe payment) are cancelled after this |
| `PAYMENT_PROVIDER` | `dev` | `dev` (simulate button, no money) or `stripe`. Must be `stripe` in prod. |
| `STRIPE_SECRET_KEY` / `STRIPE_PUBLISHABLE_KEY` / `STRIPE_WEBHOOK_SECRET` | empty | Required when `PAYMENT_PROVIDER=stripe` |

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
| Payment details | `POST /orders/{id}/payment` → Stripe `client_secret` + `publishable_key` | order token |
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

### Stripe webhook

`POST /payments/stripe/webhook` is called by Stripe, never by the app. It checks the `Stripe-Signature` header and
handles `payment_intent.succeeded` (order → paid, only for the exact amount and currency),
`payment_intent.payment_failed`, and `refund.created/updated/failed`.

### Dev only (`ENV=dev|test`)

`POST /dev/orders/{id}/simulate-payment` and `POST /dev/orders/{id}/status` `{"status"}` stand in for Stripe and
the staff board while testing.

### Create a staff account from the command line

```bash
python -m scripts.create_staff --cinema berlin-cinema --email anna@kino.de --name "Anna" --role manager
```

It asks for the password, so the password never lands in your shell history. Use this to create the first manager
of a real cinema; everyone else can then be added in the Team page.

## Payments with Stripe

How it works: each order gets one Stripe PaymentIntent for its server-computed total. The guest pays on `/o/{id}/pay`
with Stripe's Payment Element. **Only the signed webhook marks an order paid; the browser is never trusted.**
Cancelling a paid order on the staff board refunds it automatically. If the refund fails, the card says so and staff
refund it in the Stripe dashboard.

### Try it locally (test mode, no real money)

1. Create a free Stripe account. Stay in **test mode**, then copy both keys from
   [Developers → API keys](https://dashboard.stripe.com/test/apikeys).
2. Install the [Stripe CLI](https://docs.stripe.com/stripe-cli) and run `stripe login`.
3. Forward webhooks to your machine. Keep this running in its own terminal:
   ```bash
   stripe listen --forward-to localhost:8000/api/v1/payments/stripe/webhook
   ```
   It prints a signing secret `whsec_…`.
4. In `.env`:
   ```env
   PAYMENT_PROVIDER=stripe
   STRIPE_SECRET_KEY=sk_test_…
   STRIPE_PUBLISHABLE_KEY=pk_test_…
   STRIPE_WEBHOOK_SECRET=whsec_…      # from step 3
   ```
5. Restart uvicorn and place an order. Pay with these test cards (any future date, any CVC):

   | Card | Result |
   |---|---|
   | `4242 4242 4242 4242` | Paid immediately |
   | `4000 0027 6000 3184` | Asks for 3-D Secure, then paid |
   | `4000 0000 0000 0002` | Declined: guest sees the error and can try again |

6. Watch the `stripe listen` terminal: `payment_intent.succeeded` arrives, and the order appears on the staff board.
7. Cancel it on the board. A refund appears under Payments in the Stripe dashboard, and the guest page says
   "refunded".

Which payment methods appear (card, Google Pay, Apple Pay, Klarna, …) is set in the Stripe dashboard under
**Settings → Payment methods**. Apple Pay additionally needs HTTPS on a real domain that is registered in Stripe.

### Going live

Use live keys (`sk_live_` / `pk_live_`). In the dashboard, add a webhook endpoint pointing to
`https://<your-api>/api/v1/payments/stripe/webhook` with the events `payment_intent.succeeded`,
`payment_intent.payment_failed`, `refund.created`, `refund.updated` and `refund.failed`, and put its signing secret in
`STRIPE_WEBHOOK_SECRET`.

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
    events.py              live updates: in-process, or Redis pub/sub across workers
    cleanup.py             cancels unpaid orders (background, one worker at a time)
    payments.py            dev/Stripe payments, webhook handling, refunds
  models/                SQLAlchemy tables
  schemas/               Pydantic request/response models
  core/                  settings, errors, tokens, passwords, rate limits
  seed.py                demo data
alembic/                 migrations
scripts/                 seed.py (dev only), create_cinema.py, create_staff.py
deploy/                  production compose, .env.prod.example, backup.sh
Dockerfile               production image (non-root, 2 workers, health check)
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

## Production

See **[DEPLOY.md](DEPLOY.md)**: one server, Docker Compose, Caddy with automatic HTTPS, Redis, nightly backups.
To start a real cinema, use `scripts/create_cinema.py` and then `scripts/create_staff.py`.

Built in for production:
- **Rate limits** (429 `rate_limited` with `retry_after`): QR scans 60/min per address, orders 10/min per guest
  session, problem reports 5/min per order, staff logins 30 per 15 min per address and 10 failures per email.
- **Unpaid orders** are cancelled after 30 minutes by a background job (one worker at a time, through a Postgres
  advisory lock). The Stripe payment is cancelled first, and money that still arrives is refunded automatically.
- **Health check:** `GET /health` returns 503 if the database or Redis is down.

## Known limits

- **Unpaid orders stay `pending_payment` forever** if the guest never pays. They're hidden from staff, and cleanup
  is still to do.
- **Partial refunds aren't supported:** cancelling refunds the whole order.
- **Live updates and the login limiter run in-process.** Use one worker until they move to Redis.
- **Rate limiting:** only failed staff logins (10 per 15 min per email). `POST /sessions` and `POST /orders` need
  limits before going public.
- **Combo VAT:** a product has one VAT rate, so a combo of food (7 %) and a drink (19 %) isn't split.
- **Menu text is in one language.** Translations are a later migration.
- **Showtimes are entered by hand.** There's no import from ticketing systems yet.
- **Sold-out switches are manager-only.** Kitchen access is planned.[text](../../Downloads/cinemabite-golive/cinemabite-backend/requirements-dev.txt)