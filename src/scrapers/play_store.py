"""
Scrapes Play Store reviews for every configured app (TARGET_APPS) and stores them.

Run directly:
    python -m src.scrapers.play_store
"""

from google_play_scraper import reviews, Sort

from src.config import TARGETS, REVIEWS_PER_RUN
from src.db import get_connection, init_db, get_or_create_company, upsert_reviews


def fetch_reviews(app_id, count=REVIEWS_PER_RUN, lang="en", country="in"):
    # The library pages through results itself when count is above 200.
    result, _ = reviews(
        app_id,
        lang=lang,
        country=country,
        sort=Sort.NEWEST,
        count=count,
    )
    return result


def run_for(conn, target):
    if not target["app_id"]:
        print(f"Skipping {target['name']}: no Play Store app id configured.")
        return
    company_id = get_or_create_company(conn, target["name"], target["app_id"], target["domain"])

    raw_reviews = fetch_reviews(target["app_id"])
    formatted = [
        {
            "external_review_id": r["reviewId"],
            "author": r["userName"],
            "rating": r["score"],
            "review_text": r["content"],
            "review_date": r["at"],
            "thumbs_up": r.get("thumbsUpCount") or 0,
            "app_version": r.get("reviewCreatedVersion") or r.get("appVersion"),
            "reply_text": r.get("replyContent"),
            "replied_at": r.get("repliedAt"),
        }
        for r in raw_reviews
    ]

    inserted = upsert_reviews(conn, company_id, "play_store", formatted)
    print(
        f"Fetched {len(formatted)} reviews for {target['name']}, "
        f"{inserted} were new and got inserted."
    )


def run():
    conn = get_connection()
    try:
        init_db(conn)
        for target in TARGETS:
            run_for(conn, target)
    finally:
        conn.close()


if __name__ == "__main__":
    run()
