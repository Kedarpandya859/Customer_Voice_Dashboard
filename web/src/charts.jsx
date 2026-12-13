// D3 charts. React owns the container; D3 draws the SVG inside it and redraws
// on resize, data change or a light/dark theme switch.
import { useEffect, useRef } from "react";
import * as d3 from "d3";
import { label, shortDate } from "./format.js";

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

function useD3(draw, deps) {
  const ref = useRef(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const render = () => {
      el.querySelectorAll("svg, .tip").forEach((n) => n.remove());
      const width = el.clientWidth;
      if (width > 0) draw(el, width);
    };
    render();
    const ro = new ResizeObserver(render);
    ro.observe(el);
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    mq.addEventListener("change", render);
    return () => {
      ro.disconnect();
      mq.removeEventListener("change", render);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return ref;
}

function tooltip(el) {
  const tip = d3.select(el).append("div").attr("class", "tip").style("opacity", 0);
  return {
    show(html, x, y) {
      tip.html(html).style("opacity", 1);
      const w = tip.node().offsetWidth;
      const left = Math.max(4, Math.min(x + 12, el.clientWidth - w - 4));
      tip.style("left", `${left}px`).style("top", `${Math.max(0, y - 10)}px`);
    },
    hide() {
      tip.style("opacity", 0);
    },
  };
}

/* ------------------------------------------------------------ Trend */

export function TrendChart({ trend }) {
  const points = trend?.points || [];
  const ref = useD3(
    (el, width) => {
      const height = 240;
      const m = { top: 16, right: 46, bottom: 28, left: 38 };
      const w = width - m.left - m.right;
      const h = height - m.top - m.bottom;
      const svg = d3.select(el).append("svg").attr("width", width).attr("height", height);
      const g = svg.append("g").attr("transform", `translate(${m.left},${m.top})`);

      const x = d3.scaleBand().domain(points.map((p) => p.date)).range([0, w]).padding(0.25);
      const yRating = d3.scaleLinear().domain([1, 5]).range([h, 0]);
      const yCount = d3.scaleLinear().domain([0, d3.max(points, (p) => p.reviews) || 1]).nice().range([h, h * 0.45]);
      const yNeg = d3.scaleLinear().domain([0, Math.max(0.4, d3.max(points, (p) => p.negative_share || 0))]).nice().range([h, 0]);

      g.append("g").attr("class", "grid").call(d3.axisLeft(yRating).ticks(4).tickSize(-w).tickFormat(""));
      const barW = Math.min(x.bandwidth(), 36);
      g.selectAll(".bar").data(points).join("rect").attr("class", "bar-volume")
        .attr("x", (p) => x(p.date) + (x.bandwidth() - barW) / 2).attr("width", barW)
        .attr("y", (p) => yCount(p.reviews)).attr("height", (p) => h - yCount(p.reviews));

      const cx = (p) => x(p.date) + x.bandwidth() / 2;
      const ratingLine = d3.line().defined((p) => p.avg_rating != null).x(cx).y((p) => yRating(p.avg_rating));
      const negLine = d3.line().defined((p) => p.negative_share != null).x(cx).y((p) => yNeg(p.negative_share));
      g.append("path").datum(points).attr("class", "line-neg").attr("d", negLine);
      g.append("path").datum(points).attr("class", "line-rating").attr("d", ratingLine);
      g.selectAll(".dot").data(points.filter((p) => p.avg_rating != null)).join("circle").attr("class", "dot-rating")
        .attr("cx", cx).attr("cy", (p) => yRating(p.avg_rating)).attr("r", points.length > 40 ? 0 : 3);

      const every = Math.ceil(points.length / Math.max(2, Math.floor(w / 70)));
      g.append("g").attr("class", "axis").attr("transform", `translate(0,${h})`)
        .call(d3.axisBottom(x).tickSizeOuter(0).tickValues(points.map((p) => p.date).filter((_, i) => i % every === 0)).tickFormat(shortDate));
      g.append("g").attr("class", "axis").call(d3.axisLeft(yRating).ticks(4).tickFormat((d) => `${d}★`));
      g.append("g").attr("class", "axis axis-neg").attr("transform", `translate(${w},0)`)
        .call(d3.axisRight(yNeg).ticks(4).tickFormat(d3.format(".0%")));

      const tip = tooltip(el);
      g.selectAll(".hit").data(points).join("rect").attr("class", "hit")
        .attr("x", (p) => x(p.date) - (x.step() * x.paddingInner()) / 2).attr("width", x.step())
        .attr("y", 0).attr("height", h)
        .on("mousemove", (ev, p) => {
          const [mx, my] = d3.pointer(ev, el);
          tip.show(
            `<b>${trend.bucket === "week" ? "Week of " : ""}${shortDate(p.date)}</b><br>` +
              `${p.avg_rating?.toFixed(2) ?? "—"}★ average<br>` +
              `${p.negative_share != null ? d3.format(".0%")(p.negative_share) : "—"} negative<br>${p.reviews} reviews`,
            mx, my
          );
        })
        .on("mouseleave", tip.hide);
    },
    [trend]
  );
  if (!points.length) return <p className="empty">No reviews in this period.</p>;
  return (
    <>
      <div className="legend">
        <span><i className="sw sw-rating" />Average rating</span>
        <span><i className="sw sw-neg" />Negative share (right axis)</span>
        <span><i className="sw sw-volume" />Review volume</span>
      </div>
      <div className="chart" ref={ref} role="img" aria-label="Average rating and negative share over time" />
    </>
  );
}

/* ------------------------------------------------------------ Pain-point matrix */

export function PainMatrix({ categories }) {
  const data = (categories || []).filter((c) => c.count > 0);
  const ref = useD3(
    (el, width) => {
      const height = 300;
      const m = { top: 18, right: 20, bottom: 40, left: 46 };
      const w = width - m.left - m.right;
      const h = height - m.top - m.bottom;
      const svg = d3.select(el).append("svg").attr("width", width).attr("height", height);
      const g = svg.append("g").attr("transform", `translate(${m.left},${m.top})`);

      const x = d3.scaleLinear().domain([0, (d3.max(data, (c) => c.share) || 0.1) * 1.15]).nice().range([0, w]);
      // Severity: lower ratings plot higher.
      const y = d3.scaleLinear().domain([5, 1]).range([h, 0]);
      const r = d3.scaleSqrt().domain([0, d3.max(data, (c) => c.thumbs_up + c.count) || 1]).range([6, 26]);
      const urgencyColor = d3.scaleLinear()
        .domain([0, 1, 2, 3])
        .range([css("--u0"), css("--u1"), css("--u2"), css("--u3")])
        .clamp(true);

      g.append("g").attr("class", "grid").call(d3.axisLeft(y).ticks(4).tickSize(-w).tickFormat(""));
      g.append("g").attr("class", "axis").attr("transform", `translate(0,${h})`)
        .call(d3.axisBottom(x).ticks(5).tickFormat(d3.format(".0%")));
      g.append("g").attr("class", "axis").call(d3.axisLeft(y).ticks(4).tickFormat((d) => `${d}★`));
      g.append("text").attr("class", "axis-title").attr("x", w).attr("y", h + 34).attr("text-anchor", "end")
        .text("Share of reviews →");
      g.append("text").attr("class", "axis-title").attr("x", 4).attr("y", -6).text("↑ Lower rating");

      const tip = tooltip(el);
      const nodes = g.selectAll(".bubble").data([...data].sort((a, b) => b.count - a.count)).join("g")
        .attr("transform", (c) => `translate(${x(c.share)},${y(c.avg_rating ?? 3)})`);
      nodes.append("circle").attr("class", "bubble")
        .attr("r", (c) => r(c.thumbs_up + c.count))
        .attr("fill", (c) => (c.avg_urgency == null ? css("--u-none") : urgencyColor(c.avg_urgency)))
        .on("mousemove", (ev, c) => {
          const [mx, my] = d3.pointer(ev, el);
          tip.show(
            `<b>${label(c.category)}</b><br>${c.count} reviews · ${d3.format(".1%")(c.share)}<br>` +
              `${c.avg_rating?.toFixed(2)}★ average<br>` +
              `Urgency ${c.avg_urgency != null ? c.avg_urgency.toFixed(1) + " / 3" : "not scored yet"}<br>` +
              `${c.thumbs_up} thumbs-up · ${c.churn_count} churn-intent`,
            mx, my
          );
        })
        .on("mouseleave", tip.hide);
      nodes.append("text").attr("class", "bubble-label").attr("dy", (c) => -r(c.thumbs_up + c.count) - 4)
        .attr("text-anchor", "middle").text((c) => label(c.category));

      // Hide labels that would overlap a bigger category's label (tooltips still show them).
      const placed = [];
      nodes.select("text").each(function () {
        const b = this.getBoundingClientRect();
        if (placed.some((p) => b.left < p.right && b.right > p.left && b.top < p.bottom && b.bottom > p.top)) {
          this.style.display = "none";
        } else {
          placed.push(b);
        }
      });
    },
    [categories]
  );
  if (!data.length) return <p className="empty">No complaints tagged in this period.</p>;
  return (
    <>
      <div className="legend">
        <span>Color = urgency</span>
        <span><i className="sw dot" style={{ background: "var(--u0)" }} />none</span>
        <span><i className="sw dot" style={{ background: "var(--u1)" }} />annoyance</span>
        <span><i className="sw dot" style={{ background: "var(--u2)" }} />blocked</span>
        <span><i className="sw dot" style={{ background: "var(--u3)" }} />money / account</span>
        {data.some((c) => c.avg_urgency == null) && (
          <span><i className="sw dot" style={{ background: "var(--u-none)" }} />not scored yet</span>
        )}
        <span>Size = reviews + thumbs-up</span>
      </div>
      <div className="chart" ref={ref} role="img" aria-label="Pain-point matrix: frequency against rating, colored by urgency" />
    </>
  );
}

/* ------------------------------------------------------------ Versions */

export function VersionChart({ versions }) {
  const data = versions || [];
  const ref = useD3(
    (el, width) => {
      const height = 220;
      const m = { top: 14, right: 12, bottom: 44, left: 36 };
      const w = width - m.left - m.right;
      const h = height - m.top - m.bottom;
      const svg = d3.select(el).append("svg").attr("width", width).attr("height", height);
      const g = svg.append("g").attr("transform", `translate(${m.left},${m.top})`);
      const x = d3.scaleBand().domain(data.map((v) => v.version)).range([0, w]).padding(0.3);
      const y = d3.scaleLinear().domain([1, 5]).range([h, 0]);
      g.append("g").attr("class", "grid").call(d3.axisLeft(y).ticks(4).tickSize(-w).tickFormat(""));
      const latest = [...data].reverse().find((v) => v.reviews >= 10)?.version;
      g.selectAll(".vbar").data(data).join("rect")
        .attr("class", (v) => `vbar${v.version === latest ? " latest" : ""}${v.reviews < 10 ? " thin" : ""}`)
        .attr("x", (v) => x(v.version)).attr("width", x.bandwidth())
        .attr("y", (v) => y(v.avg_rating)).attr("height", (v) => h - y(v.avg_rating));
      g.selectAll(".vlabel").data(data).join("text").attr("class", "vlabel")
        .attr("x", (v) => x(v.version) + x.bandwidth() / 2).attr("y", (v) => y(v.avg_rating) - 4)
        .attr("text-anchor", "middle").text((v) => v.avg_rating.toFixed(1));
      const ax = g.append("g").attr("class", "axis").attr("transform", `translate(0,${h})`).call(d3.axisBottom(x).tickSizeOuter(0));
      if (x.bandwidth() < 46) ax.selectAll("text").attr("transform", "rotate(-30)").attr("text-anchor", "end");
      g.append("g").attr("class", "axis").call(d3.axisLeft(y).ticks(4).tickFormat((d) => `${d}★`));
      const tip = tooltip(el);
      g.selectAll(".vbar").on("mousemove", (ev, v) => {
        const [mx, my] = d3.pointer(ev, el);
        tip.show(`<b>v${v.version}</b><br>${v.avg_rating.toFixed(2)}★ · ${v.reviews} reviews${v.reviews < 10 ? "<br>Too few reviews to judge" : ""}`, mx, my);
      }).on("mouseleave", tip.hide);
    },
    [versions]
  );
  if (!data.length) return <p className="empty">No app-version data yet. It arrives with the next pipeline run.</p>;
  return <div className="chart" ref={ref} role="img" aria-label="Average rating by app version" />;
}

/* ------------------------------------------------------------ Competitors */

export function CompetitorChart({ competitors, companyName }) {
  const peers = competitors || [];
  const ref = useD3(
    (el, width) => {
      const cats = Array.from(new Set(peers.flatMap((p) => Object.keys(p.category_rates))));
      const own = peers.find((p) => p.name === companyName);
      cats.sort((a, b) => (own?.category_rates[b] || 0) - (own?.category_rates[a] || 0));
      const names = peers.map((p) => p.name);
      const rowH = 14 * names.length + 12;
      const m = { top: 8, right: 44, bottom: 24, left: Math.min(150, width * 0.36) };
      const height = m.top + m.bottom + rowH * cats.length;
      const w = width - m.left - m.right;
      const svg = d3.select(el).append("svg").attr("width", width).attr("height", height);
      const g = svg.append("g").attr("transform", `translate(${m.left},${m.top})`);
      const max = d3.max(peers, (p) => d3.max(Object.values(p.category_rates))) || 0.05;
      const x = d3.scaleLinear().domain([0, max * 1.1]).nice().range([0, w]);
      const y0 = d3.scaleBand().domain(cats).range([0, rowH * cats.length]).paddingInner(0.15);
      const y1 = d3.scaleBand().domain(names).range([0, y0.bandwidth()]).padding(0.1);

      g.append("g").attr("class", "grid").attr("transform", `translate(0,${rowH * cats.length})`)
        .call(d3.axisBottom(x).ticks(4).tickSize(-rowH * cats.length).tickFormat(""));
      const row = g.selectAll(".crow").data(cats).join("g").attr("transform", (c) => `translate(0,${y0(c)})`);
      row.selectAll("rect").data((c) => peers.map((p) => ({ name: p.name, v: p.category_rates[c] || 0 }))).join("rect")
        .attr("class", (d) => (d.name === companyName ? "cbar own" : "cbar"))
        .attr("y", (d) => y1(d.name)).attr("height", y1.bandwidth()).attr("x", 0).attr("width", (d) => x(d.v));
      row.selectAll("text.cval").data((c) => peers.map((p) => ({ name: p.name, v: p.category_rates[c] || 0 }))).join("text")
        .attr("class", "cval").attr("x", (d) => x(d.v) + 4).attr("y", (d) => y1(d.name) + y1.bandwidth() / 2).attr("dy", "0.35em")
        .text((d) => d3.format(".1%")(d.v));
      g.append("g").attr("class", "axis cat-axis").call(d3.axisLeft(y0).tickSize(0).tickPadding(8).tickFormat(label))
        .select(".domain").remove();
      g.append("g").attr("class", "axis").attr("transform", `translate(0,${rowH * cats.length})`)
        .call(d3.axisBottom(x).ticks(4).tickFormat(d3.format(".0%")));
    },
    [competitors, companyName]
  );
  if (peers.length < 2) return <p className="empty">Competitor data arrives with the next pipeline run.</p>;
  return (
    <>
      <div className="legend">
        {peers.map((p) => (
          <span key={p.id}><i className={`sw ${p.name === companyName ? "sw-own" : "sw-peer"}`} />{p.name}</span>
        ))}
        <span>Share of each app's reviews</span>
      </div>
      <div className="chart" ref={ref} role="img" aria-label="Complaint share by category compared with competitors" />
    </>
  );
}
