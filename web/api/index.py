"""
Customer Voice API: read-only FastAPI backend for the React dashboard.

On Vercel this file is a Python serverless function; vercel.json routes every
/api/* request here. Locally:

    pip install -r requirements.txt
    DATABASE_URL=... uvicorn api.index:app --reload --port 8000   (run from web/)

Interactive docs: /api/docs
"""
import os
import re
import statistics
from datetime import timedelta

import psycopg2
from psycopg2.extras import RealDictCursor
from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.responses import JSONResponse

app = FastAPI(
    title="Customer Voice API",
    description="KPIs, pain-point scores and reviews for the Customer Voice dashboard.",
    version="2.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)

# Data changes once a day, so let Vercel's CDN cache responses for 5 minutes
# and serve a stale copy for up to an hour while it refreshes.
CACHE_HEADER = "public, s-maxage=300, stale-while-revalidate=3600"

# Category groups used by the KPIs.
TRUST_CATEGORIES = {
    "fintech": {"fraud_security", "payment_failures", "kyc_account_blocks"},
    "ecommerce": {"seller_fraud", "refund_issues"},
}
FINTECH_ONLY = {"payment_failures", "kyc_account_blocks", "fraud_security", "fees_charges"}

# Alerts need a minimum volume so two angry reviews don't page anyone.
MIN_WINDOW_REVIEWS = 20
MIN_CATEGORY_REVIEWS = 5
MIN_VERSION_REVIEWS = 10

_columns_cache = {}
_V2_MARKER = {"reviews": "urgency", "companies": "domain", "opportunities": "impact_score"}


class DatabaseUnavailable(Exception):
    pass


@app.exception_handler(DatabaseUnavailable)
def _db_unavailable(_request, exc):
    return JSONResponse(status_code=503, content={"detail": str(exc)})


def _connect():
    url = os.getenv("DATABASE_URL")
    if not url:
        raise DatabaseUnavailable("DATABASE_URL is not set on the server. Add it in the Vercel project settings.")
    try:
        return psycopg2.connect(url, connect_timeout=10, cursor_factory=RealDictCursor)
    except psycopg2.OperationalError as e:
        raise DatabaseUnavailable(
            "Can't reach the database. If the Supabase project is paused, restore it from the Supabase dashboard."
        ) from e


def _query(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def _columns(conn, table):
    """Columns that exist right now. Lets the API work before and after the
    pipeline's v2 migration has added the new columns."""
    if table not in _columns_cache:
        rows = _query(
            conn,
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = %s",
            (table,),
        )
        cols = {r["column_name"] for r in rows}
        if _V2_MARKER.get(table) in cols:
            _columns_cache[table] = cols  # only cache once the v2 migration has run
        return cols
    return _columns_cache[table]


def _select_list(conn, table, wanted, alias=""):
    have = _columns(conn, table)
    prefix = f"{alias}." if alias else ""
    return ", ".join(f"{prefix}{c}" if c in have else f"NULL AS {c}" for c in wanted)


def _cached(payload):
    return JSONResponse(content=payload, headers={"Cache-Control": CACHE_HEADER})


# ---------------------------------------------------------------- helpers

def _mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def _share(rows, predicate, base=None):
    base = rows if base is None else base
    if not base:
        return None
    return sum(1 for r in base if predicate(r)) / len(base)


def _version_key(v):
    return tuple(int(p) for p in re.findall(r"\d+", v or "")) or (0,)


def _infer_domain(company, rows):
    if company.get("domain"):
        return company["domain"]
    cats = {r["complaint_category"] for r in rows}
    return "fintech" if cats & FINTECH_ONLY else "ecommerce"


def _iso(d):
    return d.isoformat() if d else None


# ---------------------------------------------------------------- endpoints

@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/companies")
def companies():
    conn = _connect()
    try:
        sel = _select_list(conn, "companies", ["id", "name", "play_store_app_id", "domain"], "c")
        rows = _query(
            conn,
            f"""
            SELECT {sel}, COUNT(r.id) AS review_count, MAX(r.review_date) AS latest_review
            FROM companies c LEFT JOIN reviews r ON r.company_id = c.id
            GROUP BY c.id ORDER BY c.id
            """,
        )
    finally:
        conn.close()
    for r in rows:
        r["latest_review"] = _iso(r["latest_review"])
    return _cached(rows)


@app.get("/api/dashboard/{company_id}")
def dashboard(company_id: int, days: int = Query(30, ge=1, le=365)):
    """Everything the dashboard needs for one company in one round trip:
    KPIs with period-over-period change, alerts, trend, categories, app
    versions, opportunities and the competitor comparison."""
    conn = _connect()
    try:
        company_rows = _query(
            conn,
            f"SELECT {_select_list(conn, 'companies', ['id', 'name', 'domain'])} FROM companies WHERE id = %s",
            (company_id,),
        )
        if not company_rows:
            raise HTTPException(404, "Unknown company")
        company = company_rows[0]

        anchor_row = _query(conn, "SELECT MAX(review_date) AS anchor FROM reviews WHERE company_id = %s", (company_id,))
        anchor = anchor_row[0]["anchor"]
        if anchor is None:
            return _cached({"company": company, "empty": True})

        start = anchor - timedelta(days=days)
        prev_start = anchor - timedelta(days=2 * days)
        cols = _select_list(conn, "reviews", [
            "rating", "review_date", "sentiment", "complaint_category", "sentiment_score", "urgency",
            "churn_intent", "thumbs_up", "app_version", "replied_at", "competitor_mentioned",
        ])
        rows = _query(
            conn,
            f"SELECT {cols} FROM reviews WHERE company_id = %s AND review_date > %s ORDER BY review_date",
            (company_id, prev_start),
        )
        opp_cols = _select_list(conn, "opportunities", [
            "complaint_category", "review_count", "avg_rating", "score", "title", "rationale", "generated_at",
            "frequency_score", "sentiment_score", "urgency_score", "impact_score", "churn_count", "thumbs_up",
        ])
        opportunities = _query(
            conn,
            f"SELECT {opp_cols} FROM opportunities WHERE company_id = %s ORDER BY score DESC, generated_at DESC",
            (company_id,),
        )
        domain = _infer_domain(company, rows)
        peers = _peer_rates(conn, domain, days, rows)
    finally:
        conn.close()

    cur = [r for r in rows if r["review_date"] > start]
    prev = [r for r in rows if r["review_date"] <= start]
    kpis, alerts, extras = _kpis(cur, prev, domain, peers, company["name"], days)

    # De-duplicate opportunities left over from older pipeline runs: keep the
    # best one per category.
    seen, opps = set(), []
    for o in opportunities:
        if o["complaint_category"] in seen:
            continue
        seen.add(o["complaint_category"])
        o["generated_at"] = _iso(o["generated_at"])
        for k in ("avg_rating", "score"):
            o[k] = float(o[k]) if o[k] is not None else None
        opps.append(o)

    return _cached({
        "company": {**company, "domain": domain},
        "window": {
            "days": days,
            "start": _iso(start),
            "end": _iso(anchor),
            "reviews": len(cur),
            "previous_reviews": len(prev),
            "v2_tagged": sum(1 for r in cur if r["urgency"] is not None),
        },
        "kpis": kpis,
        "alerts": alerts,
        "trend": _trend(cur, days),
        "categories": extras["categories"],
        "versions": extras["versions"],
        "competitors": peers,
        "opportunities": opps,
    })


@app.get("/api/reviews/{company_id}")
def reviews(
    company_id: int,
    category: str | None = None,
    churn: bool | None = None,
    min_urgency: int | None = Query(None, ge=0, le=3),
    max_rating: int | None = Query(None, ge=1, le=5),
    q: str | None = Query(None, max_length=80),
    sort: str = Query("newest", pattern="^(newest|agreed|urgent|lowest)$"),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    """Paged review explorer. Author names are never returned."""
    order = {
        "newest": "review_date DESC",
        "agreed": "COALESCE(thumbs_up, 0) DESC, review_date DESC",
        "urgent": "COALESCE(urgency, -1) DESC, review_date DESC",
        "lowest": "rating ASC, review_date DESC",
    }[sort]
    conn = _connect()
    try:
        have = _columns(conn, "reviews")
        where, params = ["company_id = %s", "review_text IS NOT NULL", "review_text != ''"], [company_id]
        if category:
            where.append("complaint_category = %s")
            params.append(category)
        if churn is not None and "churn_intent" in have:
            where.append("COALESCE(churn_intent, false) = %s")
            params.append(churn)
        if min_urgency is not None and "urgency" in have:
            where.append("urgency >= %s")
            params.append(min_urgency)
        if max_rating is not None:
            where.append("rating <= %s")
            params.append(max_rating)
        if q:
            where.append("review_text ILIKE %s")
            params.append(f"%{q}%")
        cols = _select_list(conn, "reviews", [
            "id", "rating", "review_text", "review_date", "sentiment", "complaint_category", "urgency",
            "churn_intent", "thumbs_up", "app_version", "reply_text", "competitor_mentioned",
        ])
        clause = " AND ".join(where)
        total = _query(conn, f"SELECT COUNT(*) AS n FROM reviews WHERE {clause}", params)[0]["n"]
        rows = _query(
            conn,
            f"SELECT {cols} FROM reviews WHERE {clause} ORDER BY {order} LIMIT %s OFFSET %s",
            params + [limit, offset],
        )
    finally:
        conn.close()
    for r in rows:
        r["review_date"] = _iso(r["review_date"])
        r["has_reply"] = bool(r.pop("reply_text"))
    return _cached({"total": total, "rows": rows})


# ---------------------------------------------------------------- KPI logic

def _peer_rates(conn, domain, days, own_rows):
    """Complaint share per category for every company in the same domain,
    each over its own most recent `days` days."""
    if "domain" not in _columns(conn, "companies"):
        return []
    rows = _query(
        conn,
        """
        SELECT c.id, c.name, r.complaint_category, COUNT(*) AS n
        FROM companies c
        JOIN reviews r ON r.company_id = c.id
        WHERE c.domain = %s
          AND r.complaint_category IS NOT NULL
          AND r.review_date > (SELECT MAX(review_date) FROM reviews WHERE company_id = c.id) - make_interval(days => %s)
        GROUP BY c.id, c.name, r.complaint_category
        """,
        (domain, days),
    )
    by_company = {}
    for r in rows:
        entry = by_company.setdefault(r["id"], {"id": r["id"], "name": r["name"], "tagged": 0, "counts": {}})
        entry["tagged"] += r["n"]
        entry["counts"][r["complaint_category"]] = r["n"]
    out = []
    for e in by_company.values():
        complaints = sum(n for c, n in e["counts"].items() if c != "other")
        out.append({
            "id": e["id"],
            "name": e["name"],
            "tagged": e["tagged"],
            "complaint_rate": complaints / e["tagged"] if e["tagged"] else None,
            "category_rates": {c: n / e["tagged"] for c, n in e["counts"].items() if c != "other"},
        })
    out.sort(key=lambda e: e["id"])
    return out


def _trend(rows, days):
    """Daily buckets for short windows, weekly for long ones."""
    weekly = days > 45
    buckets = {}
    for r in rows:
        d = r["review_date"].date()
        if weekly:
            d = d - timedelta(days=d.weekday())
        buckets.setdefault(d, []).append(r)
    out = []
    for d in sorted(buckets):
        b = buckets[d]
        tagged = [r for r in b if r["sentiment"]]
        out.append({
            "date": d.isoformat(),
            "reviews": len(b),
            "avg_rating": _mean([r["rating"] for r in b]),
            "negative_share": _share(tagged, lambda r: r["sentiment"] == "negative") if tagged else None,
        })
    return {"bucket": "week" if weekly else "day", "points": out}


def _kpis(cur, prev, domain, peers, company_name, days):
    alerts = []
    period = f"previous {days} days"

    def kpi(id, group, label, value, prev_value, unit, better, note=None, status="ok", hint=None):
        return {
            "id": id, "group": group, "label": label, "value": value, "previous": prev_value,
            "unit": unit, "better": better, "note": note, "status": status, "hint": hint,
        }

    enough_prev = len(prev) >= MIN_WINDOW_REVIEWS
    tagged_cur = [r for r in cur if r["complaint_category"]]
    tagged_prev = [r for r in prev if r["complaint_category"]]
    v2_cur = [r for r in cur if r["urgency"] is not None]
    v2_prev = [r for r in prev if r["urgency"] is not None]

    def p(v):
        return v if enough_prev else None

    # 1. Average rating
    avg = _mean([r["rating"] for r in cur])
    avg_prev = _mean([r["rating"] for r in prev])
    st = "ok"
    if avg is not None and avg_prev is not None and enough_prev and avg - avg_prev <= -0.3:
        st = "bad"
        alerts.append({"level": "critical", "title": f"Average rating fell {avg_prev - avg:.2f} stars",
                       "detail": f"{avg:.2f} stars now vs {avg_prev:.2f} in the {period}."})
    k1 = kpi("avg_rating", "Health", "Average rating", avg, p(avg_prev), "stars", "up", status=st,
             hint="Mean star rating of reviews in the period.")

    # 2. Negative share
    neg = _share(tagged_cur, lambda r: r["sentiment"] == "negative")
    neg_prev = _share(tagged_prev, lambda r: r["sentiment"] == "negative")
    st = "ok"
    if neg is not None and (neg > 0.20 or (neg_prev is not None and enough_prev and neg - neg_prev >= 0.05)):
        st = "bad" if neg > 0.25 else "warn"
        alerts.append({"level": "critical" if st == "bad" else "warning",
                       "title": f"{neg:.0%} of reviews are negative",
                       "detail": "Threshold is 20%, or a rise of 5 points." + (
                           f" Was {neg_prev:.0%} in the {period}." if neg_prev is not None and enough_prev else "")})
    k2 = kpi("negative_share", "Health", "Negative reviews", neg, p(neg_prev), "pct", "down", status=st,
             hint="Share of tagged reviews with negative sentiment.")

    # 3. Net Rating Score
    def nrs(rows):
        if not rows:
            return None
        return 100 * (_share(rows, lambda r: r["rating"] >= 4) - _share(rows, lambda r: r["rating"] <= 2))
    n3, n3p = nrs(cur), nrs(prev)
    k3 = kpi("net_rating_score", "Health", "Net Rating Score", n3, p(n3p), "score", "up",
             status="bad" if n3 is not None and n3 < 0 else "ok",
             hint="% of 4-5 star reviews minus % of 1-2 star reviews, like NPS. Range -100 to 100.")
    if n3 is not None and n3 < 0:
        alerts.append({"level": "critical", "title": "Net Rating Score is negative",
                       "detail": f"More 1-2 star reviews than 4-5 star reviews ({n3:.0f})."})

    # 4. 1-star share
    one = _share(cur, lambda r: r["rating"] == 1)
    one_prev = _share(prev, lambda r: r["rating"] == 1)
    k4 = kpi("one_star_share", "Health", "1-star reviews", one, p(one_prev), "pct", "down",
             status="warn" if one is not None and one > 0.15 else "ok",
             hint="Share of reviews rated 1 star. Alert above 15%.")

    # 5. Complaint rate + per-category breakdown
    comp = _share(tagged_cur, lambda r: r["complaint_category"] != "other")
    comp_prev = _share(tagged_prev, lambda r: r["complaint_category"] != "other")
    k5 = kpi("complaint_rate", "Issues", "Complaint rate", comp, p(comp_prev), "pct", "down",
             hint="Share of tagged reviews that raise a specific complaint (not 'other').")

    categories = []
    cats = {r["complaint_category"] for r in tagged_cur + tagged_prev} - {"other", None}
    for c in cats:
        in_cur = [r for r in tagged_cur if r["complaint_category"] == c]
        in_prev = [r for r in tagged_prev if r["complaint_category"] == c]
        v2 = [r for r in in_cur if r["urgency"] is not None]
        categories.append({
            "category": c,
            "count": len(in_cur),
            "share": len(in_cur) / len(tagged_cur) if tagged_cur else 0,
            "previous_count": len(in_prev),
            "previous_share": (len(in_prev) / len(tagged_prev)) if tagged_prev and enough_prev else None,
            "avg_rating": _mean([r["rating"] for r in in_cur]),
            "avg_urgency": _mean([r["urgency"] for r in v2]),
            "churn_count": sum(1 for r in in_cur if r["churn_intent"]),
            "thumbs_up": sum((r["thumbs_up"] or 0) for r in in_cur),
            "trust": c in TRUST_CATEGORIES.get(domain, set()),
        })
    categories.sort(key=lambda c: c["count"], reverse=True)

    # 6. Top rising issue
    rising = None
    if enough_prev:
        candidates = [c for c in categories if c["count"] >= MIN_CATEGORY_REVIEWS and c["previous_share"] is not None]
        for c in candidates:
            c["change"] = c["share"] - c["previous_share"]
        candidates = [c for c in candidates if c["change"] > 0]
        if candidates:
            rising = max(candidates, key=lambda c: c["change"])
            for c in candidates:
                if c["previous_share"] and c["share"] >= 2 * c["previous_share"]:
                    alerts.append({"level": "warning",
                                   "title": f"{c['category'].replace('_', ' ').capitalize()} complaints doubled",
                                   "detail": f"{c['share']:.0%} of reviews vs {c['previous_share']:.0%} in the {period}."})
    k6 = kpi("top_rising", "Issues", "Top rising issue",
             rising["change"] if rising else None, None, "pts", "down",
             note=rising["category"] if rising else ("Needs more history" if not enough_prev else "Nothing rising"),
             status="warn" if rising else "ok",
             hint="Category whose share of reviews grew the most vs the previous period (min 5 reviews).")

    # 7. Trust incident rate
    trust = TRUST_CATEGORIES.get(domain, set())
    tr = _share(tagged_cur, lambda r: r["complaint_category"] in trust)
    tr_prev = _share(tagged_prev, lambda r: r["complaint_category"] in trust)
    st = "ok"
    if tr is not None and tr > 0.03:
        st = "bad"
        alerts.append({"level": "critical", "title": f"Trust incidents at {tr:.1%} of reviews",
                       "detail": "Fraud, money and account-access complaints. Threshold is 3%."})
    k7 = kpi("trust_rate", "Issues", "Trust incidents", tr, p(tr_prev), "pct", "down", status=st,
             hint="Share of reviews about " + ", ".join(sorted(t.replace("_", " ") for t in trust)) + ".")

    # 8. High urgency rate
    urg = _share(v2_cur, lambda r: r["urgency"] >= 2) if v2_cur else None
    urg_prev = _share(v2_prev, lambda r: r["urgency"] >= 2) if v2_prev else None
    k8 = kpi("urgency_rate", "Issues", "High-urgency reviews", urg, p(urg_prev) if v2_prev else None, "pct", "down",
             note=None if v2_cur else "Waiting for the next pipeline run",
             status="na" if not v2_cur else ("warn" if urg > 0.10 else "ok"),
             hint="Share of reviews where the user is blocked (urgency 2) or lost money/access (urgency 3).")

    # 9. Churn intent
    churn = _share(v2_cur, lambda r: bool(r["churn_intent"])) if v2_cur else None
    churn_prev = _share(v2_prev, lambda r: bool(r["churn_intent"])) if v2_prev else None
    st = "na" if not v2_cur else "ok"
    if churn is not None and churn > 0.05:
        st = "bad"
        alerts.append({"level": "critical", "title": f"{churn:.1%} of reviews show churn intent",
                       "detail": "Users saying they uninstalled, are switching apps, or will stop using it. Threshold is 5%."})
    k9 = kpi("churn_intent", "Issues", "Churn-intent reviews", churn, p(churn_prev) if v2_prev else None, "pct", "down",
             note=None if v2_cur else "Waiting for the next pipeline run", status=st,
             hint="Share of reviews where the user says they're leaving or switching apps.")

    # 10. Rating by app version
    by_version = {}
    for r in cur:
        if r["app_version"]:
            by_version.setdefault(r["app_version"], []).append(r["rating"])
    versions = sorted(
        ({"version": v, "reviews": len(rs), "avg_rating": _mean(rs)} for v, rs in by_version.items()),
        key=lambda v: _version_key(v["version"]),
    )
    solid = [v for v in versions if v["reviews"] >= MIN_VERSION_REVIEWS]
    latest = solid[-1] if solid else None
    previous_v = solid[-2] if len(solid) > 1 else None
    st, note = ("na", "Waiting for the next pipeline run") if not versions else ("ok", None)
    if latest:
        note = f"v{latest['version']}"
        if previous_v and latest["avg_rating"] - previous_v["avg_rating"] <= -0.5:
            st = "bad"
            alerts.append({"level": "critical", "title": f"Version {latest['version']} rates lower",
                           "detail": f"{latest['avg_rating']:.2f} stars vs {previous_v['avg_rating']:.2f} on {previous_v['version']}."})
    k10 = kpi("latest_version", "Releases & response", "Latest version rating",
              latest["avg_rating"] if latest else None, previous_v["avg_rating"] if previous_v else None,
              "stars", "up", note=note, status=st,
              hint="Average rating on the newest app version with at least 5 reviews, vs the version before it.")

    # 11. Agreement-weighted complaint rate
    def weighted(rows):
        rows = [r for r in rows if r["complaint_category"]]
        total = sum((r["thumbs_up"] or 0) + 1 for r in rows)
        if not total:
            return None
        return sum((r["thumbs_up"] or 0) + 1 for r in rows if r["complaint_category"] != "other") / total
    w, wp = weighted(cur), weighted(prev)
    has_thumbs = any(r["thumbs_up"] for r in cur)
    k11 = kpi("weighted_complaints", "Releases & response", "Agreement-weighted complaints", w, p(wp), "pct", "down",
              note=None if has_thumbs else "No thumbs-up data yet",
              hint="Complaint rate where each review counts 1 + its thumbs-up, so complaints many users agree with weigh more.")

    # 12. Reply rate on low ratings + median reply time
    low = [r for r in cur if r["rating"] <= 2]
    low_prev = [r for r in prev if r["rating"] <= 2]
    has_reply_data = any(r["replied_at"] for r in cur + prev)
    rr = _share(low, lambda r: r["replied_at"] is not None) if low and has_reply_data else None
    rr_prev = _share(low_prev, lambda r: r["replied_at"] is not None) if low_prev and has_reply_data else None
    hours = [
        (r["replied_at"] - r["review_date"]).total_seconds() / 3600
        for r in low if r["replied_at"] and r["replied_at"] >= r["review_date"]
    ]
    median_h = statistics.median(hours) if hours else None
    st = "na" if rr is None else "ok"
    if rr is not None and len(low) >= 10 and rr < 0.30:
        st = "warn"
        alerts.append({"level": "warning", "title": f"Only {rr:.0%} of 1-2 star reviews got a reply",
                       "detail": "Threshold is 30%."})
    k12 = kpi("reply_rate", "Releases & response", "Reply rate (1-2 stars)", rr, p(rr_prev), "pct", "up",
              note=(f"Median reply {median_h:.0f} h" if median_h is not None else
                    (None if has_reply_data else "Waiting for the next pipeline run")),
              status=st, hint="Share of 1-2 star reviews the company replied to, and how fast.")

    # 13. Competitive gap
    others = [pr for pr in peers if pr["name"] != company_name and pr["complaint_rate"] is not None]
    gap, note, st = None, None, "na"
    if others and comp is not None:
        peer_avg = sum(pr["complaint_rate"] for pr in others) / len(others)
        gap = comp - peer_avg
        note = "vs " + ", ".join(pr["name"] for pr in others)
        st = "warn" if gap > 0.05 else "ok"
    else:
        note = "No competitor data yet"
    k13 = kpi("competitive_gap", "Competition", "Complaint gap vs peers", gap, None, "pts", "down",
              note=note, status=st,
              hint="Our complaint rate minus the average of competitors in the same category. Positive means we get more complaints.")

    order = {"critical": 0, "warning": 1}
    alerts.sort(key=lambda a: order[a["level"]])
    return (
        [k1, k2, k3, k4, k5, k6, k7, k8, k9, k10, k11, k12, k13],
        alerts,
        {"categories": categories, "versions": versions[-12:]},
    )
