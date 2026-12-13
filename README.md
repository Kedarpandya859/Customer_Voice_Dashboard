# Customer Voice Dashboard

Pulls Play Store reviews for **Meesho** and **Paytm** (plus **Flipkart** and **PhonePe** as
competitors), tags each review with an LLM, ranks pain points, and shows 13 product KPIs with
threshold alerts in a React + D3 dashboard served by a FastAPI backend on Vercel.

## Architecture

```
GitHub Actions (daily)                         Vercel
  scrape -> tag -> score -> report             React + D3 (web/src)  ->  FastAPI (web/api/index.py)
              \                                                              |
               +-------------> Supabase Postgres <---------------------------+
```

1. **Collection**: `src/scrapers/play_store.py` pulls the newest reviews per app (`REVIEWS_PER_RUN`),
   including thumbs-up count, app version and developer reply. Re-runs refresh those fields and never duplicate reviews.
2. **Tagging**: `src/pipeline/tag_reviews.py` asks the LLM (Gemini by default) for sentiment, a -1 to 1
   sentiment score, one complaint category, urgency 0-3, churn intent and any competitor mentioned.
   Every value is validated before it's stored.
3. **Ranking**: `src/pipeline/generate_opportunities.py` scores each category on
   **Frequency × Sentiment × Urgency × Impact** (log-scaled frequency, small-sample shrinkage,
   thumbs-up plus a business weight for impact), then writes a product brief for the top 5.
4. **API**: `web/api/index.py` (FastAPI) computes the KPIs and alerts and serves reviews. Docs at `/api/docs`.
5. **Dashboard**: `web/src` (React + D3): KPI tiles, alerts, rating trend, pain-point matrix,
   category table, ranked opportunities, rating by app version, competitor comparison, review explorer.
6. **Report**: `src/pipeline/generate_report.py` writes a one-pager per company.

The original Streamlit dashboard (`dashboard/app.py`) still works against the same database.

### KPIs

| Group | KPI | Alert when |
|---|---|---|
| Health | Average rating | drops 0.3+ stars vs the previous period |
| Health | Negative review share | above 20%, or up 5 points |
| Health | Net Rating Score (% 4-5 star minus % 1-2 star) | below 0 |
| Health | 1-star share | above 15% (tile turns amber) |
| Issues | Complaint rate | |
| Issues | Top rising issue | a category's share doubles (min 5 reviews) |
| Issues | Trust incidents (fraud, money, account access) | above 3% |
| Issues | High-urgency reviews (urgency 2-3) | above 10% (tile turns amber) |
| Issues | Churn-intent reviews | above 5% |
| Releases & response | Rating on the newest app version | 0.5+ stars below the previous version |
| Releases & response | Agreement-weighted complaint rate | |
| Releases & response | Reply rate on 1-2 star reviews, median reply time | below 30% |
| Competition | Complaint gap vs competitors in the same domain | |

Each period counts back from the app's newest review and is compared with the period before it.
Alerts need a minimum number of reviews so a couple of angry reviews can't trigger one.

## Setup

### 1. Create a free Postgres database (Supabase)
- [supabase.com](https://supabase.com) → New project
- Project Settings → Database → Connection string (URI mode) → copy it

### 2. Get a free Gemini API key
- [aistudio.google.com](https://aistudio.google.com) → Get API key. No credit card needed.
- The pipeline uses Gemini by default (`LLM_PROVIDER=gemini` in `.env`), which is free for this project's volume (~15 calls total).
- Have Anthropic credits instead? Set `LLM_PROVIDER=anthropic` and `ANTHROPIC_API_KEY` in `.env` — nothing else changes.

### 3. Local environment
```bash
git clone <your-repo-url>
cd meesho-review-dashboard
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# edit .env: paste in DATABASE_URL, GEMINI_API_KEY, and optionally GEMINI_MODEL
```

If you see a Gemini model error, set `GEMINI_MODEL=gemini-2.5-flash` in `.env` and retry.
This repo is now compatible with the installed `google-genai` SDK using `client.models.generate_content()`.
If `gemini-2.5-flash` is unavailable, try `gemini-2.5-pro` or `gemini-flash-latest` instead.

### 4. Run the full pipeline, in order
```bash
python -m src.scrapers.play_store           # step 1: collect reviews
python -m src.pipeline.tag_reviews           # step 2: sentiment + category
python -m src.pipeline.generate_opportunities # step 3: score + generate hypotheses
python -m src.pipeline.generate_report        # step 5: report + email snippet
```
The report and email snippet land in `data/reports/`.

### 5. View the dashboard

React dashboard (needs Node 18+):
```bash
cd web
pip install -r requirements.txt
DATABASE_URL=... uvicorn api.index:app --port 8000   # terminal 1
npm install && npm run dev                           # terminal 2, open http://localhost:5173
```

Or the original Streamlit version:
```bash
streamlit run dashboard/app.py
```

## Deploying for free (so you have a live public link)

- **GitHub**: push this repo
- **GitHub Actions**: add repo secrets — `DATABASE_URL`, `LLM_PROVIDER` (set to `gemini`), `GEMINI_API_KEY`
  (Settings → Secrets and
  variables → Actions). The list of apps is set by `TARGET_APPS` at the top of the workflow
  file. `.github/workflows/pipeline.yml` then runs the
  entire pipeline daily for free and uploads the report as a downloadable
  artifact on each run.
- **Streamlit Community Cloud**: connect your GitHub repo at
  [share.streamlit.io](https://share.streamlit.io), set the same secrets in
  its secrets manager, deploy `dashboard/app.py`. You get a public URL —
  this is the link worth putting in a cold email.

### Quick deploy (recommended) — Streamlit Community Cloud

1. Push your repository to GitHub (create a new repo on GitHub and push):

```bash
git remote add origin git@github.com:<your-username>/<repo>.git
git branch -M main
git push -u origin main
```

2. Open https://share.streamlit.io and connect your GitHub account. Select
  the repository and set the app file to `dashboard/app.py`.

3. In Streamlit's Secrets (App settings → Secrets), add the same values you
  would for GitHub Actions: `DATABASE_URL`, `LLM_PROVIDER`, `GEMINI_API_KEY`, and optionally
  `GEMINI_MODEL` (e.g. `gemini-2.5-flash`).

4. Start the app — Streamlit will build the environment using
  `requirements.txt`. If you need more build control, add a `packages.txt`
  or a `apt.txt` at the repo root (Streamlit docs).

### Push + GitHub Actions

The repository already contains a GitHub Actions workflow at
`.github/workflows/pipeline.yml` which runs the scraping + pipeline daily
and uploads the generated report as an artifact. To enable it:

- In your repository on GitHub go to Settings → Secrets and variables → Actions
  and add: `DATABASE_URL`, `LLM_PROVIDER`, `GEMINI_API_KEY`, and `ANTHROPIC_API_KEY` (if using Anthropic).

Once those secrets are set, you can trigger the workflow manually from the
Actions tab or wait for the scheduled run.

### Deploying the React dashboard to Vercel

The `web/` folder is a self-contained Vercel project: Vite builds the React app and
`web/api/index.py` runs as a Python serverless function (`web/vercel.json` routes `/api/*` to it).

1. In Vercel, import this GitHub repo and set **Root Directory** to `web`.
2. In Project Settings → Environment Variables, add `DATABASE_URL`: the same Supabase
   session-pooler URL the pipeline uses.
3. Deploy. Every push to `main` redeploys.

The API only reads data. Responses are cached at Vercel's edge for 5 minutes.

The pipeline turns on Row Level Security for the three tables, which closes Supabase's public REST
API to them. The pipeline, the FastAPI backend and Streamlit connect as the database owner, so
they're unaffected.

## Choosing which companies to analyze

Set `TARGET_APPS` in `.env` and at the top of
`.github/workflows/pipeline.yml`. It's a `;`-separated list of
`Name|play.store.id|domain` entries:

```
TARGET_APPS=Meesho|com.meesho.supply|ecommerce;Paytm|net.one97.paytm|fintech;Flipkart|com.flipkart.android|ecommerce;PhonePe|com.phonepe.app|fintech
```

Every pipeline step loops over all of them, and the dashboard has a company
picker in the sidebar. Find an app id in its Play Store URL:
`play.google.com/store/apps/details?id=THIS_PART`. (The old single-app
`TARGET_APP_ID` / `TARGET_COMPANY_NAME` settings still work if `TARGET_APPS`
isn't set.)

`domain` picks the complaint taxonomy, defined in `TAXONOMIES` in
`src/config.py`:

| Domain | Used for | Categories |
|---|---|---|
| `ecommerce` | Meesho | delivery delay, product quality, refund issues, seller fraud, app bugs/UX, customer support, pricing |
| `fintech` | Paytm | payment failures, refund issues, KYC/account blocks, fraud & security, app bugs/UX, customer support, fees & charges |

For a different kind of product, add a new taxonomy there.
