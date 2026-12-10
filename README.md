# Shopee Affiliate Automation — MVP v1.0

Starter project: Vue 3 + Vite, FastAPI, Supabase PostgreSQL.

## Important scope
This MVP is designed for a Rp0 prototype:
- Product entry/import by pasting an affiliate URL (no Shopee API required).
- Template-based Indonesian copywriting (no paid AI API).
- Content library and scheduling data model.
- Social publishing adapters are intentionally stubs until official API access and permissions exist.
- Analytics stores only metrics returned by authorized platform APIs or entered manually.

It does **not** scrape Shopee, automate website logins, bypass platform limits, or claim to publish without credentials.

## Structure
- `frontend/`: Vue 3 dashboard
- `backend/`: FastAPI application
- `supabase/schema.sql`: database schema and RLS starter policies
- `.env.example`: configuration template

## 1. Supabase
1. Create a Supabase project.
2. Open SQL Editor and run `supabase/schema.sql`.
3. Copy Project URL and anon key into `frontend/.env`.
4. Copy Project URL and service role key into `backend/.env`.
5. Never put the service role key in frontend code or commit real secrets.

## 2. Run backend locally
```bash
cd backend
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload --port 8000
```
API docs: http://localhost:8000/docs

## 3. Run frontend locally
```bash
cd frontend
npm install
cp .env.example .env
npm run dev
```
Set `VITE_API_BASE_URL=http://localhost:8000`.

## 4. Deployment notes
- Deploy `frontend/` to Vercel as a Vite project.
- Deploy FastAPI separately to a Python-compatible host, or adapt it to Vercel Functions after testing its execution limits.
- Supabase Cron can call a secured backend endpoint for due jobs. Do not expose the scheduler endpoint publicly without authentication.
- Vercel Hobby is intended for personal, non-commercial use; review current plan terms before commercial affiliate operation.
- Supabase Free and hosting free tiers have quotas and availability limits.

## MVP next steps
1. Add Supabase Auth and enforce per-user row-level security.
2. Add image upload to Supabase Storage.
3. Add platform OAuth connections and token encryption.
4. Implement each official publishing adapter only after approval.
5. Add cron dispatch, retry policy, idempotency keys, and analytics sync.
