"""
Tags each review with sentiment, complaint category, urgency and churn intent
using an LLM. Runs on Gemini's free tier by default (see LLM_PROVIDER in .env).

Run directly:
    python -m src.pipeline.tag_reviews
"""
import json
import time

from src.config import TARGETS, taxonomy_for
from src.db import get_connection, get_company_id, get_untagged_reviews, update_review_tags
from src.llm_client import call_llm

BATCH_SIZE = 15
SLEEP_BETWEEN_BATCHES = 4  # keeps well within free-tier requests-per-minute limits


def build_prompt(batch, taxonomy, app_name="the app"):
    numbered = "\n".join(f"{i + 1}. (id={r[0]}, rating={r[2]}) {r[1][:500]}" for i, r in enumerate(batch))
    categories = ", ".join(taxonomy)
    return f"""You are tagging Play Store reviews of {app_name} for its product team. Reviews may mix Hindi and English.

For each review return:
- sentiment: "positive", "negative" or "neutral"
- sentiment_score: a number from -1 (furious) to 1 (delighted); 0 is neutral
- complaint_category: the single best fit from: {categories}
  Use "other" for praise, vague comments, or anything that fits no category.
- urgency: an integer 0-3
    0 = no problem, praise, or a feature request
    1 = annoyance (slow, ads, confusing screen)
    2 = blocked from finishing a task (can't pay, can't order, OTP not arriving)
    3 = money lost, account blocked or locked, fraud, or a safety issue
- churn_intent: true only if the user says they have left or are leaving
  (uninstalled, deleting the app or account, switching to another app, never using it again).
  A threat such as "will uninstall if not fixed" also counts. Otherwise false.
- competitor: the name of a competing app (not {app_name}) that the user mentions, or null

Reviews:
{numbered}

Respond ONLY with a JSON array, no other text, in this exact format:
[{{"id": <review id>, "sentiment": "...", "sentiment_score": 0.0, "complaint_category": "...",
  "urgency": 0, "churn_intent": false, "competitor": null}}, ...]
"""


def _default_tag(rid):
    return {
        "id": rid,
        "sentiment": "neutral",
        "sentiment_score": 0.0,
        "complaint_category": "other",
        "urgency": 0,
        "churn_intent": False,
        "competitor_mentioned": None,
    }


def _clean_tags(tags, batch, taxonomy, app_name=""):
    """Keep only well-formed values for ids in this batch. Reviews the LLM
    skipped get a neutral default so the loop can't spin on them forever."""
    by_id = {r[0] for r in batch}
    good = {}
    for t in tags if isinstance(tags, list) else []:
        try:
            rid = int(t["id"])
        except (KeyError, TypeError, ValueError):
            continue
        if rid not in by_id:
            continue
        tag = _default_tag(rid)

        if t.get("sentiment") in ("positive", "negative", "neutral"):
            tag["sentiment"] = t["sentiment"]
        try:
            tag["sentiment_score"] = max(-1.0, min(1.0, float(t.get("sentiment_score"))))
        except (TypeError, ValueError):
            tag["sentiment_score"] = {"positive": 0.6, "negative": -0.6}.get(tag["sentiment"], 0.0)

        if t.get("complaint_category") in taxonomy:
            tag["complaint_category"] = t["complaint_category"]
        try:
            tag["urgency"] = max(0, min(3, int(t.get("urgency"))))
        except (TypeError, ValueError):
            pass
        churn = t.get("churn_intent")
        tag["churn_intent"] = churn is True or (isinstance(churn, str) and churn.lower() == "true")
        competitor = t.get("competitor")
        if isinstance(competitor, str):
            c = competitor.strip()
            own = app_name.lower()
            if c and c.lower() not in ("null", "none") and not (own and (own in c.lower() or c.lower() in own)):
                tag["competitor_mentioned"] = c[:60]
        good[rid] = tag
    for rid in by_id:
        good.setdefault(rid, _default_tag(rid))
    return list(good.values())


def tag_batch(batch, taxonomy, app_name="the app"):
    prompt = build_prompt(batch, taxonomy, app_name)
    text = call_llm(prompt, tier="fast", max_tokens=3000).strip()
    if text.startswith("```"):
        text = text.strip("`")
        if "\n" in text:
            text = text.split("\n", 1)[1]
        text = text.replace("json", "", 1).strip()
    return _clean_tags(json.loads(text), batch, taxonomy, app_name)


def run_for(conn, target):
    company_id = get_company_id(conn, target["name"])
    if company_id is None:
        print(f"No company found named {target['name']}. Run the scraper first.")
        return

    taxonomy = taxonomy_for(target)
    total_tagged = 0
    while True:
        batch = get_untagged_reviews(conn, company_id, limit=BATCH_SIZE)
        if not batch:
            break
        try:
            tagged = tag_batch(batch, taxonomy, target["name"])
            update_review_tags(conn, tagged)
            total_tagged += len(tagged)
            print(f"[{target['name']}] Tagged {len(tagged)} reviews (running total: {total_tagged})")
        except Exception as e:
            print(f"[{target['name']}] Stopping: batch failed to tag ({e}). Re-run to retry remaining reviews.")
            break
        time.sleep(SLEEP_BETWEEN_BATCHES)

    print(f"[{target['name']}] Done. Tagged {total_tagged} reviews total.")


def run():
    conn = get_connection()
    try:
        for target in TARGETS:
            run_for(conn, target)
    finally:
        conn.close()


if __name__ == "__main__":
    run()
