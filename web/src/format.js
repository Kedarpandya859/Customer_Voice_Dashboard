// Formatting helpers shared by tiles, tables and charts.

export const label = (category) =>
  (category || "").replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());

export function formatValue(value, unit) {
  if (value === null || value === undefined) return "—";
  switch (unit) {
    case "stars":
      return value.toFixed(2);
    case "pct":
      return `${(value * 100).toFixed(value < 0.1 ? 1 : 0)}%`;
    case "pts":
      return `${value >= 0 ? "+" : "−"}${Math.abs(value * 100).toFixed(1)} pts`;
    case "score":
      return `${value >= 0 ? "+" : "−"}${Math.abs(value).toFixed(0)}`;
    default:
      return String(value);
  }
}

// Change vs the comparison value, as text plus whether it's good news.
export function formatDelta(kpi) {
  const { value, previous, unit, better } = kpi;
  if (value === null || value === undefined || previous === null || previous === undefined) return null;
  const diff = value - previous;
  if (Math.abs(diff) < 1e-9) return { text: "no change", tone: "flat" };
  const good = better === "up" ? diff > 0 : diff < 0;
  const arrow = diff > 0 ? "▲" : "▼";
  let text;
  if (unit === "pct") text = `${arrow} ${Math.abs(diff * 100).toFixed(1)} pts`;
  else if (unit === "stars") text = `${arrow} ${Math.abs(diff).toFixed(2)}`;
  else text = `${arrow} ${Math.abs(diff).toFixed(1)}`;
  return { text, tone: good ? "good" : "bad" };
}

export const shortDate = (iso) =>
  iso ? new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short" }) : "";

export const longDate = (iso) =>
  iso ? new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }) : "";
