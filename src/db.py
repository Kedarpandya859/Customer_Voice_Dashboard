import psycopg2
from psycopg2.extras import execute_values

from src.config import DATABASE_URL


def get_connection():
    return psycopg2.connect(DATABASE_URL, connect_timeout=15)


def init_db(conn):
    """Create tables and add any missing columns. Safe to run every time."""
    with conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS companies (
                    id SERIAL PRIMARY KEY,
                    name TEXT UNIQUE NOT NULL,
                    play_store_app_id TEXT
                );
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS reviews (
                    id SERIAL PRIMARY KEY,
                    company_id INTEGER REFERENCES companies(id),
                    platform TEXT NOT NULL,
                    external_review_id TEXT NOT NULL,
                    author TEXT,
                    rating INTEGER,
                    review_text TEXT,
                    review_date TIMESTAMP,
                    sentiment TEXT,
                    complaint_category TEXT,
                    scraped_at TIMESTAMP DEFAULT NOW(),
                    UNIQUE(platform, external_review_id)
                );
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS opportunities (
                    id SERIAL PRIMARY KEY,
                    company_id INTEGER REFERENCES companies(id),
                    complaint_category TEXT,
                    review_count INTEGER,
                    avg_rating NUMERIC,
                    score NUMERIC,
                    title TEXT,
                    rationale TEXT,
                    generated_at TIMESTAMP DEFAULT NOW()
                );
            """)

            # v2 columns: added in place so existing data is kept.
            for stmt in [
                "ALTER TABLE companies ADD COLUMN IF NOT EXISTS domain TEXT",
                # Raw Play Store fields
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS thumbs_up INTEGER DEFAULT 0",
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS app_version TEXT",
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS reply_text TEXT",
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS replied_at TIMESTAMP",
                # LLM tags
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS sentiment_score REAL",
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS urgency SMALLINT",
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS churn_intent BOOLEAN",
                "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS competitor_mentioned TEXT",
                # Score breakdown for each opportunity
                "ALTER TABLE opportunities ADD COLUMN IF NOT EXISTS frequency_score REAL",
                "ALTER TABLE opportunities ADD COLUMN IF NOT EXISTS sentiment_score REAL",
                "ALTER TABLE opportunities ADD COLUMN IF NOT EXISTS urgency_score REAL",
                "ALTER TABLE opportunities ADD COLUMN IF NOT EXISTS impact_score REAL",
                "ALTER TABLE opportunities ADD COLUMN IF NOT EXISTS churn_count INTEGER",
                "ALTER TABLE opportunities ADD COLUMN IF NOT EXISTS thumbs_up INTEGER",
                "CREATE INDEX IF NOT EXISTS reviews_company_date_idx ON reviews (company_id, review_date)",
                # Supabase exposes every public table through its REST API. With RLS
                # on and no policies, that API returns nothing; the pipeline and the
                # dashboard API connect as the database owner and are unaffected.
                "ALTER TABLE companies ENABLE ROW LEVEL SECURITY",
                "ALTER TABLE reviews ENABLE ROW LEVEL SECURITY",
                "ALTER TABLE opportunities ENABLE ROW LEVEL SECURITY",
            ]:
                cur.execute(stmt)


def get_or_create_company(conn, name, play_store_app_id=None, domain=None):
    with conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM companies WHERE name = %s", (name,))
            row = cur.fetchone()
            if row:
                cur.execute(
                    "UPDATE companies SET domain = COALESCE(%s, domain), "
                    "play_store_app_id = COALESCE(%s, play_store_app_id) WHERE id = %s",
                    (domain, play_store_app_id, row[0]),
                )
                return row[0]
            cur.execute(
                "INSERT INTO companies (name, play_store_app_id, domain) VALUES (%s, %s, %s) RETURNING id",
                (name, play_store_app_id, domain),
            )
            return cur.fetchone()[0]


def get_company_id(conn, name):
    with conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM companies WHERE name = %s", (name,))
            row = cur.fetchone()
            return row[0] if row else None


def upsert_reviews(conn, company_id, platform, reviews_list):
    """Insert new reviews. For reviews already stored, refresh the fields that
    change over time (thumbs-up count, developer reply). Returns how many were new."""
    if not reviews_list:
        return 0
    rows = [
        (
            company_id,
            platform,
            r["external_review_id"],
            r["author"],
            r["rating"],
            r["review_text"],
            r["review_date"],
            r.get("thumbs_up") or 0,
            r.get("app_version"),
            r.get("reply_text"),
            r.get("replied_at"),
        )
        for r in reviews_list
    ]
    with conn:
        with conn.cursor() as cur:
            results = execute_values(
                cur,
                """
                INSERT INTO reviews
                    (company_id, platform, external_review_id, author, rating, review_text, review_date,
                     thumbs_up, app_version, reply_text, replied_at)
                VALUES %s
                ON CONFLICT (platform, external_review_id) DO UPDATE SET
                    thumbs_up   = EXCLUDED.thumbs_up,
                    app_version = COALESCE(EXCLUDED.app_version, reviews.app_version),
                    reply_text  = COALESCE(EXCLUDED.reply_text, reviews.reply_text),
                    replied_at  = COALESCE(EXCLUDED.replied_at, reviews.replied_at)
                RETURNING (xmax = 0) AS inserted
                """,
                rows,
                fetch=True,
            )
    return sum(1 for (inserted,) in results if inserted)


def get_untagged_reviews(conn, company_id, limit=50):
    """Reviews that haven't been through the current tagger. Reviews tagged by
    the old tagger have no urgency yet, so they get re-tagged once."""
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, review_text, rating FROM reviews
                WHERE company_id = %s AND urgency IS NULL
                  AND review_text IS NOT NULL AND review_text != ''
                ORDER BY review_date DESC
                LIMIT %s
                """,
                (company_id, limit),
            )
            return cur.fetchall()


def update_review_tags(conn, tagged):
    """tagged: list of dicts with id, sentiment, sentiment_score, complaint_category,
    urgency, churn_intent, competitor_mentioned"""
    with conn:
        with conn.cursor() as cur:
            for t in tagged:
                cur.execute(
                    """
                    UPDATE reviews SET sentiment = %s, sentiment_score = %s, complaint_category = %s,
                        urgency = %s, churn_intent = %s, competitor_mentioned = %s
                    WHERE id = %s
                    """,
                    (
                        t["sentiment"],
                        t["sentiment_score"],
                        t["complaint_category"],
                        t["urgency"],
                        t["churn_intent"],
                        t["competitor_mentioned"],
                        t["id"],
                    ),
                )


def get_category_stats(conn, company_id, days=30):
    """Per-category stats over the last `days` days of data for this company
    (counted back from its newest review, so a paused pipeline still shows data)."""
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                WITH win AS (
                    SELECT * FROM reviews
                    WHERE company_id = %s
                      AND review_date >= (SELECT MAX(review_date) FROM reviews WHERE company_id = %s)
                                         - make_interval(days => %s)
                      AND complaint_category IS NOT NULL
                )
                SELECT complaint_category,
                       COUNT(*)                                   AS review_count,
                       AVG(rating)                                AS avg_rating,
                       AVG(COALESCE(sentiment_score,
                           CASE sentiment WHEN 'negative' THEN -0.7
                                          WHEN 'positive' THEN 0.7 ELSE 0 END)) AS avg_sentiment,
                       AVG(COALESCE(urgency, 0))                  AS avg_urgency,
                       SUM(COALESCE(thumbs_up, 0))                AS thumbs_up,
                       SUM(CASE WHEN churn_intent THEN 1 ELSE 0 END) AS churn_count
                FROM win
                GROUP BY complaint_category
                ORDER BY review_count DESC
                """,
                (company_id, company_id, days),
            )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]


def get_sample_reviews_for_category(conn, company_id, category, limit=8):
    """The most urgent and most agreed-with reviews make the best evidence."""
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT review_text FROM reviews
                WHERE company_id = %s AND complaint_category = %s
                  AND review_text IS NOT NULL AND review_text != ''
                ORDER BY COALESCE(urgency, 0) DESC, COALESCE(thumbs_up, 0) DESC, review_date DESC
                LIMIT %s
                """,
                (company_id, category, limit),
            )
            return [row[0] for row in cur.fetchall()]


def replace_opportunities(conn, company_id, opportunities):
    """Swap in this run's opportunities in one transaction, so the dashboard
    never shows duplicates from earlier runs or a half-written set."""
    with conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM opportunities WHERE company_id = %s", (company_id,))
            for o in opportunities:
                cur.execute(
                    """
                    INSERT INTO opportunities
                        (company_id, complaint_category, review_count, avg_rating, score, title, rationale,
                         frequency_score, sentiment_score, urgency_score, impact_score, churn_count, thumbs_up)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        company_id,
                        o["complaint_category"],
                        o["review_count"],
                        o["avg_rating"],
                        o["score"],
                        o["title"],
                        o["rationale"],
                        o["frequency_score"],
                        o["sentiment_score"],
                        o["urgency_score"],
                        o["impact_score"],
                        o["churn_count"],
                        o["thumbs_up"],
                    ),
                )


def get_latest_opportunities(conn, company_id, limit=8):
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT complaint_category, review_count, avg_rating, score, title, rationale, generated_at
                FROM opportunities
                WHERE company_id = %s
                ORDER BY score DESC
                LIMIT %s
                """,
                (company_id, limit),
            )
            cols = ["complaint_category", "review_count", "avg_rating", "score", "title", "rationale", "generated_at"]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
