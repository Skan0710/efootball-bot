# eFootball Co-op Hub (Vercel + Supabase Web App)

## 1. Set Up Supabase (Free, No Card)
1. Create a free project on [supabase.com](https://supabase.com).
2. Open **SQL Editor** and run [`supabase/schema.sql`](supabase/schema.sql).
3. Go to **Project Settings → API** and copy your **Project URL** (`SUPABASE_URL`) and **service_role** key (`SUPABASE_SERVICE_ROLE_KEY`).

## 2. Import Your Current `data/matches.xlsx` Matches
Add `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` to your root `.env` (or `web/.env.local`), then run from the repo root:
```powershell
python scripts/sync_supabase.py push
```
All existing matches from `data/matches.xlsx` are now in Supabase.

## 3. Deploy to Vercel (Free, No Card)
1. Push your repo to GitHub and import it on [vercel.com](https://vercel.com).
2. Set **Root Directory** to `web`.
3. Add **Environment Variables** in Vercel:
   - `SUPABASE_URL`
   - `SUPABASE_SERVICE_ROLE_KEY`
   - `GROQ_API_KEY` (and optional `GROQ_API_KEY_SECONDARY`, `GROQ_VISION_MODEL=qwen/qwen3.8-27b`)
   - `DELETE_PASSWORD` (e.g. `Skan6243`)
4. Click **Deploy**.

## 4. Sync / Club Back Into `data/matches.xlsx` When You Return
```powershell
python scripts/sync_supabase.py pull
```
This backs up `data/matches.xlsx`, merges all matches from Supabase, and recalculates `PlayerStats`, `Leaderboard`, and `TeamLeaders`.
