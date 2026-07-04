"""The dashboard page: one self-contained HTML file, no external assets."""

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ATG — live run</title>
<style>
  :root {
    --bg: #ffffff; --fg: #1a1d21; --muted: #6b7280; --line: #e5e7eb;
    --ok: #2563eb; --fail: #dc2626; --drop: #d97706; --latency: #7c3aed;
    --card: #f8fafc;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #111418; --fg: #e6e8ea; --muted: #9aa1a9; --line: #2a2f36;
      --ok: #60a5fa; --fail: #f87171; --drop: #fbbf24; --latency: #c4b5fd;
      --card: #1a1f26;
    }
  }
  * { box-sizing: border-box; }
  body { margin: 0; padding: 24px; background: var(--bg); color: var(--fg);
         font: 14px/1.45 -apple-system, "Segoe UI", Roboto, sans-serif; }
  h1 { font-size: 18px; margin: 0; font-weight: 600; }
  .sub { color: var(--muted); margin-top: 2px; }
  .badge { display: inline-block; padding: 1px 8px; border-radius: 10px;
           font-size: 12px; border: 1px solid var(--line); margin-left: 8px; }
  .badge.running { color: var(--ok); border-color: var(--ok); }
  .badge.finished { color: var(--muted); }
  .tiles { display: flex; gap: 12px; flex-wrap: wrap; margin: 18px 0; }
  .tile { background: var(--card); border: 1px solid var(--line); border-radius: 8px;
          padding: 10px 16px; min-width: 130px; }
  .tile .v { font-size: 22px; font-weight: 600; font-variant-numeric: tabular-nums; }
  .tile .k { color: var(--muted); font-size: 12px; }
  .scenario { background: var(--card); border: 1px solid var(--line);
              border-radius: 8px; padding: 14px 16px; margin-bottom: 14px; }
  .scenario h2 { font-size: 14px; margin: 0 0 8px; font-weight: 600; }
  .charts { display: flex; gap: 18px; flex-wrap: wrap; }
  .chart { flex: 1 1 340px; min-width: 300px; }
  .chart .t { color: var(--muted); font-size: 12px; margin-bottom: 4px; }
  svg { width: 100%; height: 110px; display: block; }
  .axis { stroke: var(--line); stroke-width: 1; }
  .lbl { fill: var(--muted); font-size: 10px; font-variant-numeric: tabular-nums; }
  table { border-collapse: collapse; margin-top: 10px; font-variant-numeric: tabular-nums; }
  td, th { padding: 2px 14px 2px 0; text-align: right; color: var(--fg); }
  th { color: var(--muted); font-weight: 500; font-size: 12px; }
  td:first-child, th:first-child { text-align: left; }
  .fail-text { color: var(--fail); } .drop-text { color: var(--drop); }
</style>
</head>
<body>
<h1>ATG <span id="run"></span><span id="state" class="badge"></span></h1>
<div class="sub">elapsed <span id="elapsed">0</span>s</div>
<div class="tiles" id="tiles"></div>
<div id="scenarios"></div>
<script>
"use strict";
const fmt = (n) => n == null ? "–" : n.toLocaleString();

function polyline(points, w, h, maxY, color, fill) {
  if (!points.length || maxY <= 0) return "";
  const step = points.length > 1 ? w / (points.length - 1) : 0;
  const xy = points.map((v, i) =>
    `${(i * step).toFixed(1)},${(h - (Math.min(v ?? 0, maxY) / maxY) * (h - 12)).toFixed(1)}`);
  let s = `<polyline fill="none" stroke="${color}" stroke-width="1.5" points="${xy.join(" ")}"/>`;
  if (fill) {
    s += `<polygon fill="${color}" opacity="0.12" points="0,${h} ${xy.join(" ")} ${w},${h}"/>`;
  }
  return s;
}

function chart(series, keys, colors, unit) {
  const w = 360, h = 110;
  const vals = series.flatMap(b => keys.map(k => b[k] ?? 0));
  const maxY = Math.max(1e-9, ...vals);
  let body = `<line class="axis" x1="0" y1="${h}" x2="${w}" y2="${h}"/>`;
  keys.forEach((k, i) => {
    body += polyline(series.map(b => b[k]), w, h, maxY, colors[i], i === 0);
  });
  body += `<text class="lbl" x="4" y="10">${maxY >= 10 ? Math.round(maxY) : maxY.toFixed(1)} ${unit}</text>`;
  return `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">${body}</svg>`;
}

function render(s) {
  document.getElementById("run").textContent = "— " + s.run;
  const st = document.getElementById("state");
  st.textContent = s.state; st.className = "badge " + s.state;
  document.getElementById("elapsed").textContent = s.elapsed;

  let total = 0, ok = 0, fail = 0, drop = 0, tps = 0;
  for (const sc of Object.values(s.scenarios)) {
    for (const [k, v] of Object.entries(sc.outcomes)) {
      total += v;
      if (k === "success") ok += v;
      else if (k === "dropped") drop += v;
      else fail += v;
    }
    tps += sc.achieved_tps || 0;
  }
  document.getElementById("tiles").innerHTML = [
    ["transactions", fmt(total)],
    ["success", fmt(ok)],
    ["failed", `<span class="${fail ? "fail-text" : ""}">${fmt(fail)}</span>`],
    ["dropped", `<span class="${drop ? "drop-text" : ""}">${fmt(drop)}</span>`],
    ["achieved tps (10s)", tps.toFixed(1)],
  ].map(([k, v]) => `<div class="tile"><div class="v">${v}</div><div class="k">${k}</div></div>`).join("");

  const container = document.getElementById("scenarios");
  container.innerHTML = Object.entries(s.scenarios).map(([name, sc]) => {
    const rate = sc.series.map(b => ({ ok: b.ok + b.fail, fail: b.fail, drop: b.drop }));
    const lat = sc.series.map(b => ({ p95: b.p95 }));
    const l = sc.latency_ms, t = sc.ttft_ms;
    return `<div class="scenario"><h2>${name}</h2>
      <div class="charts">
        <div class="chart"><div class="t">transactions/s — <span style="color:var(--ok)">total</span>,
          <span style="color:var(--fail)">failed</span>, <span style="color:var(--drop)">dropped</span></div>
          ${chart(rate, ["ok", "fail", "drop"], ["var(--ok)", "var(--fail)", "var(--drop)"], "tx/s")}</div>
        <div class="chart"><div class="t"><span style="color:var(--latency)">p95 latency per second</span></div>
          ${chart(lat, ["p95"], ["var(--latency)"], "ms")}</div>
      </div>
      <table><tr><th>p50 ms</th><th>p95 ms</th><th>p99 ms</th><th>ttft p50</th><th>ttft p95</th><th>drops</th></tr>
      <tr><td>${fmt(l.p50)}</td><td>${fmt(l.p95)}</td><td>${fmt(l.p99)}</td>
      <td>${fmt(t && t.p50)}</td><td>${fmt(t && t.p95)}</td>
      <td>${fmt(Object.values(sc.drops).reduce((a, b) => a + b, 0))}</td></tr></table>
    </div>`;
  }).join("");
}

const source = new EventSource("/events");
source.onmessage = (e) => render(JSON.parse(e.data));
source.onerror = () => {  /* run ended; leave the last snapshot on screen */
  fetch("/api/snapshot").then(r => r.json()).then(render).catch(() => {});
};
</script>
</body>
</html>
"""
