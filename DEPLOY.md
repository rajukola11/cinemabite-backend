# Deploying CinemaBite

One server runs everything with Docker Compose:

```
internet ──443──▶ web (Caddy: HTTPS, React app, /api proxy)
                    └──▶ api (FastAPI, 2 workers) ──▶ db (Postgres 16)
                                                  └──▶ redis (live updates, rate limits)
          migrate (runs `alembic upgrade head` once on every deploy, then exits)
```

Only ports 80 and 443 are public. Postgres, Redis and the API are reachable only inside Docker.

## 1. Before you start

- **Server:** Ubuntu 24.04, 2 vCPU, 4 GB RAM, 40 GB disk is plenty for one cinema. Choose a provider with an EU
  data centre (e.g. in Germany), because guest orders are personal data.
- **Domain:** for example `order.kino-am-park.de`. Create a DNS **A record** pointing to the server's IP. Caddy can only
  get the HTTPS certificate once this resolves.
- **Stripe:** the account must be activated for live payments (business details, bank account). Collect the **live**
  keys.

## 2. Prepare the server

```bash
# as root or with sudo
apt update && apt upgrade -y
curl -fsSL https://get.docker.com | sh            # Docker + Compose plugin
adduser deploy && usermod -aG docker deploy        # a normal user that may run Docker

ufw allow OpenSSH && ufw allow 80 && ufw allow 443 && ufw enable
```

Log in as `deploy` from now on.

## 3. Get the code

```bash
mkdir ~/cinemabite && cd ~/cinemabite
git clone <your-repo-url>/cinemabite-backend.git
git clone <your-repo-url>/cinemabite-frontend.git
```

The two folders must sit side by side; the compose file builds the frontend from `../../cinemabite-frontend`.

## 4. Configure

```bash
cd ~/cinemabite/cinemabite-backend/deploy
cp .env.prod.example .env.prod
chmod 600 .env.prod
nano .env.prod
```

Fill in `DOMAIN`, `POSTGRES_PASSWORD` (`openssl rand -hex 24`), `SECRET_KEY`
(`python3 -c "import secrets; print(secrets.token_urlsafe(48))"`) and the Stripe live keys. Leave
`STRIPE_WEBHOOK_SECRET` for step 6.

## 5. Start

```bash
docker compose --env-file .env.prod -f docker-compose.prod.yml up -d --build
docker compose --env-file .env.prod -f docker-compose.prod.yml ps
```

Expected: `db`, `redis`, `api` and `web` are `running (healthy)`, and `migrate` has `exited (0)`. Then open
`https://<DOMAIN>/health`; it should show `{"status":"ok","database":"ok","redis":"ok"}`.

Tip: put the long command in an alias:

```bash
echo 'alias cb="docker compose --env-file ~/cinemabite/cinemabite-backend/deploy/.env.prod -f ~/cinemabite/cinemabite-backend/deploy/docker-compose.prod.yml"' >> ~/.bashrc
source ~/.bashrc     # now: cb ps, cb logs -f api, …
```

## 6. Stripe webhook (live)

1. In the Stripe dashboard (live mode), go to **Developers → Webhooks → Add endpoint**.
2. URL: `https://<DOMAIN>/api/v1/payments/stripe/webhook`
3. Events: `payment_intent.succeeded`, `payment_intent.payment_failed`, `refund.created`, `refund.updated`,
   `refund.failed`
4. Copy its **signing secret** (`whsec_…`) into `STRIPE_WEBHOOK_SECRET` in `.env.prod`, then run
   `cb up -d` to apply it.

**Apple Pay:** under **Settings → Payment methods → Apple Pay**, add your domain. Stripe takes care of the
verification file.

## 7. Create the cinema and its first manager

```bash
cb exec api python -m scripts.create_cinema --name "Kino am Park" --slug kino-am-park
cb exec api python -m scripts.create_staff --cinema kino-am-park --email chef@kino-am-park.de --name "Anna" --role manager
```

The manager signs in at `https://<DOMAIN>/staff` and sets up screens, seats, QR codes, menu, showtimes and the team.
**Never run `scripts.seed` in production**: it deletes all data.

## 8. Test before guests use it

- [ ] Place an order from a printed QR code with a **real card** and a small amount, then cancel it on the staff board
      and check the refund in Stripe.
- [ ] The order appears on the staff board live, and status changes appear live on the phone.
- [ ] In the browser console (F12) on the pay page, check for `Content-Security-Policy` report-only warnings. If
      there are none, change `Content-Security-Policy-Report-Only` to `Content-Security-Policy` in the frontend's
      `Caddyfile` and redeploy.

## 9. Backups

```bash
crontab -e
# add:
30 4 * * * /home/deploy/cinemabite/cinemabite-backend/deploy/backup.sh >> /home/deploy/cinemabite/backup.log 2>&1
```

This keeps 14 days of database dumps in `deploy/backups/`. **Copy them off the server too** (another machine or
object storage): a backup on the same disk is lost with it. Restore instructions are at the top of `backup.sh`.
**Test a restore once** before you rely on it.

## 10. Updates

```bash
cd ~/cinemabite/cinemabite-backend && git pull
cd ~/cinemabite/cinemabite-frontend && git pull
cb up -d --build          # migrations run automatically before the new API starts
```

If something breaks, run `git checkout <previous commit>` in the affected repo and `cb up -d --build`. A release
that included a migration may need `cb run --rm migrate alembic downgrade -1` first.

## Day to day

| Task | Command |
|---|---|
| Status | `cb ps` |
| API logs | `cb logs -f api` |
| Web/HTTPS logs | `cb logs -f web` |
| Restart the API | `cb restart api` |
| Database shell | `cb exec db psql -U cinemabite` |
| Add a manager | `cb exec api python -m scripts.create_staff …` |

Set up an uptime monitor (any free one) on `https://<DOMAIN>/health`. It returns 503 when the database or Redis is
down.

## Before the first real guest (not code)

- **Legal pages:** German websites need an **Impressum** and a **Datenschutzerklärung** (privacy policy covering
  Stripe, hosting, order data). They aren't in the app yet; add them, ideally with legal advice.
- **Stripe live account:** activated, with payouts going to the cinema's bank account.
- **VAT:** check the combo pricing (one VAT rate per product) with the cinema's tax advisor.
