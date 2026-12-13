import { useEffect, useMemo, useState } from "react";
import { TrendChart, PainMatrix, VersionChart, CompetitorChart } from "./charts.jsx";
import { formatValue, formatDelta, label, longDate, shortDate } from "./format.js";

const PERIODS = [7, 30, 90];
const GROUPS = ["Health", "Issues", "Releases & response", "Competition"];

async function getJSON(url) {
  const res = await fetch(url);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || `Request failed (${res.status})`);
  return body;
}

const store = {
  get(key, fallback) {
    try {
      const v = localStorage.getItem(key);
      return v === null ? fallback : JSON.parse(v);
    } catch {
      return fallback;
    }
  },
  set(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch {
      /* private mode: ignore */
    }
  },
};

export default function App() {
  const [companies, setCompanies] = useState(null);
  const [companyId, setCompanyId] = useState(() => store.get("cv.company", null));
  const [days, setDays] = useState(() => store.get("cv.days", 30));
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    getJSON("/api/companies")
      .then((rows) => {
        setCompanies(rows);
        setCompanyId((id) => (rows.some((c) => c.id === id) ? id : rows[0]?.id ?? null));
      })
      .catch((e) => setError(e.message));
  }, []);

  useEffect(() => {
    if (companyId == null) return;
    store.set("cv.company", companyId);
    store.set("cv.days", days);
    setLoading(true);
    setError(null);
    getJSON(`/api/dashboard/${companyId}?days=${days}`)
      .then(setData)
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, [companyId, days]);

  const company = companies?.find((c) => c.id === companyId);

  return (
    <div className="page">
      <header className="topbar">
        <div className="brand">
          <span className="logo" aria-hidden="true">★</span>
          <div>
            <h1>Customer Voice</h1>
            <p className="sub">What Play Store reviewers are telling product teams</p>
          </div>
        </div>
        <div className="controls">
          <div className="seg" role="tablist" aria-label="App">
            {(companies || []).map((c) => (
              <button
                key={c.id}
                role="tab"
                aria-selected={c.id === companyId}
                className={c.id === companyId ? "on" : ""}
                onClick={() => setCompanyId(c.id)}
              >
                {c.name}
              </button>
            ))}
          </div>
          <label className="period">
            <span>Period</span>
            <select id="period" value={days} onChange={(e) => setDays(Number(e.target.value))}>
              {PERIODS.map((d) => (
                <option key={d} value={d}>Last {d} days</option>
              ))}
            </select>
          </label>
        </div>
      </header>

      {error && <ErrorPanel message={error} />}
      {!error && !data && <p className="loading">Loading…</p>}
      {data && !error && (
        <main className={loading ? "dim" : ""}>
          {data.empty ? (
            <p className="empty">No reviews for {company?.name} yet. The daily pipeline will add them.</p>
          ) : (
            <Dashboard data={data} />
          )}
        </main>
      )}

      <footer className="foot">
        <p>
          Data: newest Google Play reviews (India, English), scraped daily by a GitHub Action and tagged by an LLM
          for sentiment, complaint category, urgency (0–3) and churn intent. Periods count back from each app's most
          recent review. API docs at <a href="/api/docs">/api/docs</a>.
        </p>
      </footer>
    </div>
  );
}

function ErrorPanel({ message }) {
  return (
    <div className="error" role="alert">
      <strong>Can't load data.</strong> {message}
    </div>
  );
}

function Dashboard({ data }) {
  const { company, window: win, kpis, alerts } = data;
  const pendingRetag = win.reviews > 0 && win.v2_tagged < win.reviews * 0.8;
  return (
    <>
      <section className="summary">
        <div>
          <h2>{company.name}</h2>
          <p className="meta">
            {longDate(win.start)} – {longDate(win.end)} · {win.reviews.toLocaleString()} reviews
            {win.previous_reviews > 0 && <> · compared with {win.previous_reviews.toLocaleString()} in the period before</>}
            {company.domain && <> · <span className="chip">{company.domain === "fintech" ? "Payments" : "E-commerce"}</span></>}
          </p>
        </div>
      </section>

      {pendingRetag && (
        <p className="notice">
          {win.v2_tagged} of {win.reviews} reviews in this period have urgency and churn scores. The rest are scored
          on the next pipeline run.
        </p>
      )}

      <Alerts alerts={alerts} />

      {GROUPS.map((group) => {
        const items = kpis.filter((k) => k.group === group);
        return (
          <section key={group} className="kpi-group" aria-label={group}>
            <h3 className="eyebrow">{group}</h3>
            <div className="kpi-grid">
              {items.map((k) => (
                <KpiTile key={k.id} kpi={k} days={win.days} />
              ))}
            </div>
          </section>
        );
      })}

      <div className="row-2">
        <Panel title="Rating and negativity over time" note={data.trend.bucket === "week" ? "Weekly" : "Daily"}>
          <TrendChart trend={data.trend} />
        </Panel>
        <Panel title="Pain-point matrix" note="Up and right is worse">
          <PainMatrix categories={data.categories} />
        </Panel>
      </div>

      <Panel title="Complaint categories" note={`This period vs the ${win.days} days before`}>
        <CategoryTable categories={data.categories} />
      </Panel>

      <Panel title="Ranked opportunities" note="Frequency × Sentiment × Urgency × Impact">
        <Opportunities items={data.opportunities} />
      </Panel>

      <div className="row-2">
        <Panel title="Rating by app version" note="Highlighted: newest version with 10+ reviews">
          <VersionChart versions={data.versions} />
        </Panel>
        <Panel title="Complaints vs competitors" note="Same category, same period">
          <CompetitorChart competitors={data.competitors} companyName={company.name} />
        </Panel>
      </div>

      <Panel title="Reviews" note="Author names are never shown">
        <ReviewExplorer companyId={company.id} categories={data.categories} />
      </Panel>
    </>
  );
}

function Panel({ title, note, children }) {
  return (
    <section className="panel">
      <div className="panel-head">
        <h3>{title}</h3>
        {note && <span className="panel-note">{note}</span>}
      </div>
      {children}
    </section>
  );
}

function Alerts({ alerts }) {
  if (!alerts.length) {
    return <div className="alerts ok">No thresholds breached in this period.</div>;
  }
  return (
    <ul className="alerts" aria-label="Alerts">
      {alerts.map((a, i) => (
        <li key={i} className={`alert ${a.level}`}>
          <span className="alert-level">{a.level === "critical" ? "Critical" : "Warning"}</span>
          <span>
            <strong>{a.title}.</strong> {a.detail}
          </span>
        </li>
      ))}
    </ul>
  );
}

function KpiTile({ kpi, days }) {
  const delta = formatDelta(kpi);
  const compare =
    kpi.id === "latest_version" ? "vs previous version" : kpi.id === "competitive_gap" ? null : `vs previous ${days} days`;
  const rising = kpi.id === "top_rising" && kpi.value != null;
  const main = rising ? label(kpi.note) : formatValue(kpi.value, kpi.unit);

  let foot = null;
  if (rising) foot = <span className="delta bad">▲ {formatValue(kpi.value, "pts").replace("+", "")} share</span>;
  else if (delta)
    foot = (
      <span className={`delta ${delta.tone}`}>
        {delta.text} <span className="cmp">{compare}</span>
      </span>
    );
  else if (!kpi.note) foot = <span className="cmp">No earlier data to compare</span>;

  return (
    <div className={`kpi status-${kpi.status}`} title={kpi.hint || ""}>
      <div className="kpi-label">{kpi.label}</div>
      <div className={`kpi-value${rising ? " kpi-value-text" : ""}`}>
        {main}
        {kpi.unit === "stars" && kpi.value != null && <span className="star">★</span>}
      </div>
      <div className="kpi-foot">
        {foot}
        {kpi.note && !rising && <span className="kpi-note">{kpi.note}</span>}
      </div>
      {kpi.hint && <p className="kpi-hint">{kpi.hint}</p>}
    </div>
  );
}

function CategoryTable({ categories }) {
  if (!categories.length) return <p className="empty">No complaints tagged in this period.</p>;
  const max = Math.max(...categories.map((c) => Math.max(c.share, c.previous_share || 0)), 0.01);
  return (
    <div className="table-wrap">
      <table className="cats">
        <thead>
          <tr>
            <th>Category</th>
            <th className="num">Reviews</th>
            <th>Share of reviews</th>
            <th className="num">Change</th>
            <th className="num">Avg rating</th>
            <th className="num">Urgency</th>
            <th className="num">Churn intent</th>
            <th className="num">Thumbs-up</th>
          </tr>
        </thead>
        <tbody>
          {categories.map((c) => {
            const change = c.previous_share != null ? c.share - c.previous_share : null;
            return (
              <tr key={c.category}>
                <td>
                  {label(c.category)} {c.trust && <span className="chip trust">trust</span>}
                </td>
                <td className="num">{c.count}</td>
                <td>
                  <div className="sharebar" aria-hidden="true">
                    <span className="fill" style={{ width: `${(c.share / max) * 100}%` }} />
                    {c.previous_share != null && (
                      <span className="prev" style={{ left: `${(c.previous_share / max) * 100}%` }} />
                    )}
                  </div>
                  <span className="share-txt">{(c.share * 100).toFixed(1)}%</span>
                </td>
                <td className={`num ${change > 0.005 ? "bad-txt" : change < -0.005 ? "good-txt" : ""}`}>
                  {change == null ? "—" : `${change > 0 ? "+" : change < 0 ? "−" : ""}${Math.abs(change * 100).toFixed(1)} pts`}
                </td>
                <td className="num">{c.avg_rating?.toFixed(2) ?? "—"}</td>
                <td className="num">{c.avg_urgency != null ? c.avg_urgency.toFixed(1) : "—"}</td>
                <td className="num">{c.churn_count || "—"}</td>
                <td className="num">{c.thumbs_up || "—"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="table-note">Tick mark on each bar = share in the previous period.</p>
    </div>
  );
}

function FactorBar({ name, value }) {
  return (
    <div className="factor">
      <span className="factor-name">{name}</span>
      <span className="factor-track">
        <span className="factor-fill" style={{ width: `${(value ?? 0) * 100}%` }} />
      </span>
      <span className="factor-val">{value != null ? value.toFixed(2) : "—"}</span>
    </div>
  );
}

function Opportunities({ items }) {
  if (!items.length) return <p className="empty">No opportunities yet. They're generated by the daily pipeline.</p>;
  return (
    <ol className="opps">
      {items.map((o) => (
        <li key={o.complaint_category} className="opp">
          <div className="opp-score" aria-label={`Score ${o.score}`}>
            <span>{o.score?.toFixed(0)}</span>
            <small>/100</small>
          </div>
          <div className="opp-body">
            <div className="opp-meta">
              <span className="chip">{label(o.complaint_category)}</span>
              <span>
                {o.review_count} reviews · {o.avg_rating?.toFixed(1)}★
                {o.churn_count ? ` · ${o.churn_count} churn-intent` : ""}
                {o.thumbs_up ? ` · ${o.thumbs_up} thumbs-up` : ""}
              </span>
            </div>
            <h4>{o.title}</h4>
            <p>{o.rationale}</p>
          </div>
          {o.impact_score != null ? (
            <div className="factors">
              <FactorBar name="Frequency" value={o.frequency_score} />
              <FactorBar name="Sentiment" value={o.sentiment_score} />
              <FactorBar name="Urgency" value={o.urgency_score} />
              <FactorBar name="Impact" value={o.impact_score} />
            </div>
          ) : (
            <div className="factors legacy">Scored by the old 2-factor formula. Rescored on the next pipeline run.</div>
          )}
        </li>
      ))}
    </ol>
  );
}

const URGENCY = ["None", "Annoyance", "Blocked", "Money / account"];

function ReviewExplorer({ companyId, categories }) {
  const [filters, setFilters] = useState({ category: "", sort: "newest", churn: false, q: "" });
  const [page, setPage] = useState(0);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const limit = 10;

  useEffect(() => {
    setPage(0);
  }, [companyId, filters]);

  const query = useMemo(() => {
    const p = new URLSearchParams({ sort: filters.sort, limit: String(limit), offset: String(page * limit) });
    if (filters.category) p.set("category", filters.category);
    if (filters.churn) p.set("churn", "true");
    if (filters.q.trim()) p.set("q", filters.q.trim());
    return p.toString();
  }, [filters, page]);

  useEffect(() => {
    const t = setTimeout(() => {
      getJSON(`/api/reviews/${companyId}?${query}`)
        .then((r) => {
          setResult(r);
          setError(null);
        })
        .catch((e) => setError(e.message));
    }, 250);
    return () => clearTimeout(t);
  }, [companyId, query]);

  const set = (k) => (e) => setFilters((f) => ({ ...f, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value }));
  const pages = result ? Math.max(1, Math.ceil(result.total / limit)) : 1;

  return (
    <div className="explorer">
      <div className="filters">
        <label>
          <span>Category</span>
          <select id="rv-category" value={filters.category} onChange={set("category")}>
            <option value="">All</option>
            <option value="other">Other / praise</option>
            {categories.map((c) => (
              <option key={c.category} value={c.category}>{label(c.category)}</option>
            ))}
          </select>
        </label>
        <label>
          <span>Sort</span>
          <select id="rv-sort" value={filters.sort} onChange={set("sort")}>
            <option value="newest">Newest</option>
            <option value="urgent">Most urgent</option>
            <option value="agreed">Most thumbs-up</option>
            <option value="lowest">Lowest rating</option>
          </select>
        </label>
        <label className="grow">
          <span>Search text</span>
          <input id="rv-q" type="search" placeholder="e.g. refund, OTP, delivery" value={filters.q} onChange={set("q")} />
        </label>
        <label className="check">
          <input id="rv-churn" type="checkbox" checked={filters.churn} onChange={set("churn")} />
          <span>Churn intent only</span>
        </label>
      </div>

      {error && <ErrorPanel message={error} />}
      {result && (
        <>
          <p className="count">{result.total.toLocaleString()} matching reviews</p>
          <ul className="reviews">
            {result.rows.map((r) => (
              <li key={r.id} className="review">
                <div className="review-head">
                  <span className={`stars r${r.rating}`} aria-label={`${r.rating} stars`}>
                    {"★".repeat(r.rating)}
                    <span className="off">{"★".repeat(5 - r.rating)}</span>
                  </span>
                  <span className="muted">{shortDate(r.review_date)}</span>
                  {r.app_version && <span className="muted">v{r.app_version}</span>}
                  {r.complaint_category && r.complaint_category !== "other" && (
                    <span className="chip">{label(r.complaint_category)}</span>
                  )}
                  {r.urgency >= 2 && <span className={`chip urg${r.urgency}`}>{URGENCY[r.urgency]}</span>}
                  {r.churn_intent && <span className="chip churn">Churn intent</span>}
                  {r.competitor_mentioned && <span className="chip">Mentions {r.competitor_mentioned}</span>}
                  {r.thumbs_up > 0 && <span className="muted">👍 {r.thumbs_up}</span>}
                  {r.has_reply && <span className="muted">Replied</span>}
                </div>
                <p>{r.review_text}</p>
              </li>
            ))}
          </ul>
          {result.total > limit && (
            <div className="pager">
              <button type="button" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>
                Previous
              </button>
              <span>
                Page {page + 1} of {pages}
              </span>
              <button type="button" disabled={page + 1 >= pages} onClick={() => setPage((p) => p + 1)}>
                Next
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
