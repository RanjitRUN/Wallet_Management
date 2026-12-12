# 1. Create and activate a virtual environment
python -m venv venv
source venv/bin/activate            # Windows: venv\Scripts\activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. (Optional) Point to PostgreSQL
export POSTGRES_DB=consult_billing
export POSTGRES_USER=postgres
export POSTGRES_PASSWORD=postgres
export POSTGRES_HOST=localhost
export POSTGRES_PORT=5432
#   createdb consult_billing

# 4. Apply migrations
python manage.py migrate

# 5. (Optional) Create an admin login for /admin/
python manage.py createsuperuser

# 6. Run the server
python manage.py runserver


# Wallet-based per-minute consultation billing (Django + DRF + PostgreSQL)

Run: `pip install -r requirements.txt && python manage.py migrate && python manage.py test`
PostgreSQL: set `POSTGRES_DB/USER/PASSWORD/HOST` env vars (SQLite fallback otherwise).
Periodic billing: `python manage.py bill_active_sessions --loop 15` (or cron).

## API (`/api/`)
- `auth/register/` {username,password,role: USER|PROVIDER,per_minute_rate?}, `auth/token/` (JWT)
- `wallet/` GET balance · `wallet/recharge/` POST {amount} · `wallet/recharge/webhook/` POST {reference,status}
  with header `X-Webhook-Secret`
- `sessions/` GET (cursor paginated) / POST {provider_id?} · `sessions/<id>/`
- `sessions/<id>/{assign,accept,start,end,bill,cancel}/`

## Billing rules
Minute 1 is charged at start; minute N+1 is charged once elapsed time exceeds N minutes
(`due = max(1, ceil(elapsed/60))`). Ending mid-minute bills that started minute. If the next minute(s)
can't be paid, the affordable ones are charged and the session is ended by `system` with reason
`insufficient_balance`; `duration_seconds` = paid talk time. Rate is copied from the provider on assign
and never changes after start.

## Scalability / correctness design
- Row locks (`select_for_update`), fixed order session -> wallet (no deadlocks).
- DB constraints as backstop: balance >= 0, one in_progress session per user (partial unique),
  unique (session, minute_to) ledger row, one-to-one recharge->ledger.
- Billing is O(1) per session: one ledger row per batch of minutes, no per-minute loops.
- Periodic job queries a partial index on `next_bill_at` (only live sessions) => cost ~ due sessions.
- State machine = dict of frozensets: O(1) transition validation.
- Cursor (keyset) pagination, `*_id` serializer fields => no JOINs on list endpoints.

