"""
Ranks complaint categories by a Frequency x Sentiment x Urgency x Impact score
and writes a product-opportunity brief for the top ones with an LLM.
Runs on Gemini's free tier by default (see LLM_PROVIDER in .env).

Run directly:
    python -m src.pipeline.generate_opportunities
"""
import math
import time

from src.config import TARGETS, CATEGORY_WEIGHTS
from src.db import (
    get_connection,
    get_company_id,
    get_category_stats,
    get_sample_reviews_for_category,
    replace_opportunities,
)
from src.llm_client import call_llm

TOP_N_CATEGORIES = 5
WINDOW_DAYS = 30          # score the last 30 days of data
MIN_REVIEWS = 3           # ignore categories with fewer reviews than this
SHRINK_K = 5              # Bayesian shrinkage strength (in "virtual reviews")
SLEEP_BETWEEN_CALLS = 4   # keeps well within free-tier requests-per-minute limits


def _shrink(value, n, prior, k=SHRINK_K):
    """Pull a small group's average toward the overall average, so two angry
    reviews can't outrank fourteen moderately unhappy ones."""
    return (n * value + k * prior) / (n + k)


def score_categories(stats, domain):
    """Adds frequency/sentiment/urgency/impact (each 0-1) and a 0-100 score to
    each category dict. Returns the scored list, best first."""
    stats = [s for s in stats if s["complaint_category"] not in (None, "other")]
    stats = [s for s in stats if s["review_count"] >= MIN_REVIEWS]
    if not stats:
        return []

    total = sum(s["review_count"] for s in stats)
    max_count = max(s["review_count"] for s in stats)
    prior_sent = sum(float(s["avg_sentiment"]) * s["review_count"] for s in stats) / total
    prior_urg = sum(float(s["avg_urgency"]) * s["review_count"] for s in stats) / total
    max_thumbs = max(int(s["thumbs_up"] or 0) for s in stats)
    weights = CATEGORY_WEIGHTS.get(domain, {})

    for s in stats:
        n = s["review_count"]
        # Frequency: log scale so the biggest category doesn't flatten the rest.
        frequency = math.log1p(n) / math.log1p(max_count)
        # Sentiment: how negative, -1..1 mapped to 0..1.
        sentiment = (1 - _shrink(float(s["avg_sentiment"]), n, prior_sent)) / 2
        # Urgency: LLM-rated 0-3, mapped to 0..1.
        urgency = _shrink(float(s["avg_urgency"]), n, prior_urg) / 3
        # Impact: how many users agree (thumbs-up) blended with business weight.
        agreement = math.log1p(int(s["thumbs_up"] or 0)) / math.log1p(max_thumbs) if max_thumbs else 0
        impact = 0.5 * agreement + 0.5 * weights.get(s["complaint_category"], 0.5)

        # Multiply so a category must matter on every axis; floor each factor so
        # one zero can't erase it; the 4th root keeps the result on a 0-100 scale.
        floored = [0.1 + 0.9 * f for f in (frequency, sentiment, urgency, impact)]
        product = math.prod(floored)
        s.update(
            frequency_score=round(frequency, 3),
            sentiment_score=round(sentiment, 3),
            urgency_score=round(urgency, 3),
            impact_score=round(impact, 3),
            score=round(100 * product ** 0.25, 1),
        )
    stats.sort(key=lambda s: s["score"], reverse=True)
    return stats


def generate_hypothesis(company_name, category, samples):
    joined_samples = "\n".join(f"- {s[:300]}" for s in samples)
    prompt = f"""You're a product strategist. Below are real user complaints about \
"{category}" for {company_name}, pulled from public app reviews.

Complaints:
{joined_samples}

Write a short product opportunity brief in this exact format, nothing else:
TITLE: <one line, a specific product/feature idea that addresses this gap>
RATIONALE: <2-3 sentences: what's the underlying pain point, and why is this a \
standalone-solvable opportunity rather than something only {company_name} itself could fix>
"""
    text = call_llm(prompt, tier="strong", max_tokens=400).strip()

    title, rationale = "", ""
    for line in text.splitlines():
        if line.startswith("TITLE:"):
            title = line.replace("TITLE:", "").strip()
        elif line.startswith("RATIONALE:"):
            rationale = line.replace("RATIONALE:", "").strip()
    return title or text[:80], rationale or text


def run_for(conn, target):
    company_name = target["name"]
    company_id = get_company_id(conn, company_name)
    if company_id is None:
        print(f"No company found named {company_name}. Run the scraper and tagger first.")
        return

    scored = score_categories(get_category_stats(conn, company_id, WINDOW_DAYS), target["domain"])
    if not scored:
        print(f"[{company_name}] Not enough tagged complaints yet. Run `python -m src.pipeline.tag_reviews` first.")
        return

    opportunities = []
    for stat in scored[:TOP_N_CATEGORIES]:
        category = stat["complaint_category"]
        samples = get_sample_reviews_for_category(conn, company_id, category)
        if not samples:
            continue
        try:
            title, rationale = generate_hypothesis(company_name, category, samples)
        except Exception as e:
            print(f"[{company_name}] Brief for {category} failed ({e}); saving the score without one.")
            label = category.replace("_", " ")
            title = f"Investigate {label}"
            rationale = (
                f"{stat['review_count']} recent reviews complain about {label}, averaging "
                f"{float(stat['avg_rating']):.1f} stars. The brief could not be generated on this run."
            )
        opportunities.append({
            "complaint_category": category,
            "review_count": stat["review_count"],
            "avg_rating": float(stat["avg_rating"] or 0),
            "score": stat["score"],
            "title": title,
            "rationale": rationale,
            "frequency_score": stat["frequency_score"],
            "sentiment_score": stat["sentiment_score"],
            "urgency_score": stat["urgency_score"],
            "impact_score": stat["impact_score"],
            "churn_count": int(stat["churn_count"] or 0),
            "thumbs_up": int(stat["thumbs_up"] or 0),
        })
        print(f"[{company_name}] [{stat['score']}] {category} -> {title}")
        time.sleep(SLEEP_BETWEEN_CALLS)

    replace_opportunities(conn, company_id, opportunities)
    print(f"[{company_name}] Done: {len(opportunities)} opportunities.")


def run():
    conn = get_connection()
    try:
        for target in TARGETS:
            run_for(conn, target)
    finally:
        conn.close()


if __name__ == "__main__":
    run()
