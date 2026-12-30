#!/usr/bin/env python3
"""Build docs/results.html from the benchmark result files.

  python3 bench/report.py && open docs/results.html
"""
import json, statistics as st
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
R = ROOT / "bench" / "results"

def load(*names):
    rows = []
    for n in names:
        p = R / n
        if p.exists():
            rows += [json.loads(l) for l in p.read_text().splitlines() if l.strip()]
    return [r for r in rows if "success" in r]

ARM_LABEL = {"dom3": "axdom v0.3", "dom2": "axdom v0.2", "screenshot": "Screenshot", "agent-desktop": "agent-desktop",
             "dom": "axdom v0.1", "peekaboo": "Peekaboo"}
ARM_ORDER = ["dom2", "screenshot", "agent-desktop", "dom", "peekaboo", "dom3"]  # fixed colour slots 1..5

TASK_LABEL = {
    "a1b99040": "Notes: titled note “Meeting Minutes”", "e4b774ef": "Notes: five titled notes",
    "2d8282ba": "Notes: checklist of 5 IPs", "05eb3ac3": "Notes: 2×2 IATA/ICAO table",
    "2f72dba5": "Reminders: mark “call him” done", "e8bc0bd1": "Reminders: create a reminder",
    "48cf0af3": "Contacts: add a contact", "695e2a4c": "Pages: two empty tables",
    "e9b2a963": "Keynote: add 3 slides, go to 2", "daa28096": "Music: volume to 50%",
    "12c3de99": "Notes: note with formatted title", "d4826b7e": "Notes: bulleted grocery list",
    "6a40e62d": "Notes: 2×2 table", "4a89fe83": "Reminders: create list",
    "a204124e": "Reminders: create and complete", "2e02d058": "Pages: 8×6 table",
    "3b6fddf4": "Keynote: 4:3 slide", "1329d65e": "Maps: open settings",
    "259bcb80": "Calculator: 160 × 9 *", "79520236": "Music: crossfade panel *",
    "create": "Create note", "edit": "Append to note", "read": "Read a note", "delete": "Delete note",
    "find": "Find 1 note among 60", "folder": "New folder", "pin": "Pin via menu",
}

def summarize(rows, arms):
    out = {}
    for a in arms:
        rs = [r for r in rows if r["arm"] == a]
        if not rs:
            continue
        out[a] = dict(n=len(rs), ok=sum(r["success"] for r in rs),
                      score=round(st.mean(r.get("score", 100 if r["success"] else 0) for r in rs)),
                      tok=round(st.median(r["input_tokens"] for r in rs) / 1000, 1),
                      tok_mean=round(st.mean(r["input_tokens"] for r in rs) / 1000, 1),
                      time=round(st.median(r["wall_s"] for r in rs)),
                      turns=round(st.mean(r["turns"] or 0 for r in rs), 1),
                      cost=round(sum(r["cost_usd"] or 0 for r in rs), 2))
    return out

def per_task(rows, arms):
    tasks = []
    for r in rows:
        t = r["task"].split("/")[-1]
        if t not in tasks:
            tasks.append(t)
    table = []
    for t in tasks:
        cells = {}
        for a in arms:
            rs = [r for r in rows if r["task"].split("/")[-1] == t and r["arm"] == a]
            if rs:
                cells[a] = dict(ok=sum(r["success"] for r in rs), n=len(rs),
                                tok=round(st.median(r["input_tokens"] for r in rs) / 1000),
                                time=round(st.median(r["wall_s"] for r in rs)))
        table.append(dict(task=TASK_LABEL.get(t, t), cells=cells))
    return table

# Round 1 (corrected 2026-12-15): drop every original screenshot run (its type/key leaked accessibility
# output) and every original Calculator run (it started with the answer on screen); use the reruns instead.
CALC = "259bcb80"
mw_orig = load("mw-v1.jsonl", "mw-v2.jsonl")
mw = [r for r in mw_orig if r["arm"] != "screenshot" and CALC not in r["task"]] + load("mw-fix.jsonl")
mw_arms = ["dom2", "screenshot", "agent-desktop", "dom"]
mw3 = [r for r in mw if r["arm"] in mw_arms]
peek = [r for r in mw if r["arm"] == "peekaboo"]
held = load("mw-heldout-v3.jsonl")        # current: axdom build 588bf48 (typing fix), both arms
held_first = load("mw-heldout.jsonl")     # first held-out run, before the typing fix (history)
held_arms = [a for a in ["dom2", "screenshot"] if any(r["arm"] == a for r in held)]
notes = load("v3-final.jsonl", "v4-existing-tools.jsonl")
notes_arms = ["screenshot", "agent-desktop", "dom", "peekaboo"]

data = dict(
    labels=ARM_LABEL, order=ARM_ORDER,
    mw=dict(summary=summarize(mw3, mw_arms), tasks=per_task(mw3, mw_arms), arms=mw_arms),
    held=dict(summary=summarize(held, held_arms), tasks=per_task(held, held_arms), arms=held_arms) if held else None,
    held_first=summarize(held_first, held_arms) if held_first else None,
    peek=summarize(peek, ["peekaboo", "dom", "screenshot", "agent-desktop"]).get("peekaboo"),
    notes=dict(summary=summarize(notes, notes_arms), tasks=per_task(notes, notes_arms), arms=notes_arms),
)

HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>axdom Benchmark Results</title>
<style>
:root {
  color-scheme: light;
  --surface-0: #f4f3ef; --surface-1: #fcfcfb; --border: #e3e1da;
  --text-primary: #0b0b0b; --text-secondary: #52514e; --text-muted: #7b7a74;
  --grid: #ebe9e3; --accent: #2a78d6;
  --series-1: #2a78d6; --series-2: #eb6834; --series-3: #1baf7a; --series-4: #eda100; --series-5: #e87ba4; --series-6: #008300;
  --good-bg: #e3f3ea; --good-fg: #0d6b3b; --bad-bg: #fbe7e5; --bad-fg: #a3261f; --mid-bg: #fdf1d6; --mid-fg: #7a5200;
}
@media (prefers-color-scheme: dark) {
  :root:where(:not([data-theme="light"])) {
    color-scheme: dark;
    --surface-0: #121211; --surface-1: #1a1a19; --border: #2e2d2a;
    --text-primary: #f0efec; --text-secondary: #c3c2b7; --text-muted: #8f8e86;
    --grid: #2a2927; --accent: #3987e5;
    --series-1: #3987e5; --series-2: #d95926; --series-3: #199e70; --series-4: #c98500; --series-5: #d55181; --series-6: #008300;
    --good-bg: #13301f; --good-fg: #7fd6a3; --bad-bg: #3a1714; --bad-fg: #f19a92; --mid-bg: #342a10; --mid-fg: #e9c46a;
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --surface-0: #121211; --surface-1: #1a1a19; --border: #2e2d2a;
  --text-primary: #f0efec; --text-secondary: #c3c2b7; --text-muted: #8f8e86;
  --grid: #2a2927; --accent: #3987e5;
  --series-1: #3987e5; --series-2: #d95926; --series-3: #199e70; --series-4: #c98500; --series-5: #d55181; --series-6: #008300;
  --good-bg: #13301f; --good-fg: #7fd6a3; --bad-bg: #3a1714; --bad-fg: #f19a92; --mid-bg: #342a10; --mid-fg: #e9c46a;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--surface-0); color: var(--text-primary);
  font: 15px/1.55 -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", system-ui, sans-serif; }
main { max-width: 1040px; margin: 0 auto; padding: 40px 16px 80px; }
header h1 { font-size: 30px; line-height: 1.2; margin: 0 0 6px; letter-spacing: -0.01em; }
header p { margin: 0; color: var(--text-secondary); max-width: 720px; }
.meta { margin-top: 10px; font-size: 13px; color: var(--text-muted); }
h2 { font-size: 20px; margin: 44px 0 6px; }
h3 { font-size: 15px; margin: 0 0 2px; }
.lede { color: var(--text-secondary); margin: 0 0 16px; max-width: 760px; }
.card { background: var(--surface-1); border: 1px solid var(--border); border-radius: 12px; padding: 18px 20px; }
.tiles { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-top: 24px; }
.tile .k { font-size: 13px; color: var(--text-secondary); }
.tile .v { font-size: 30px; font-weight: 650; font-variant-numeric: tabular-nums; margin-top: 2px; }
.tile .s { font-size: 13px; color: var(--text-muted); }
.charts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.chart .sub { font-size: 13px; color: var(--text-muted); margin-bottom: 10px; }
.bars { display: grid; gap: 8px; }
.bar { display: grid; grid-template-columns: 112px 1fr 64px; align-items: center; gap: 10px; font-size: 13px; }
.bar .name { color: var(--text-secondary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.bar .track { position: relative; height: 18px; border-left: 1px solid var(--grid); }
.bar .fill { position: absolute; left: 0; top: 2px; bottom: 2px; border-radius: 0 4px 4px 0; min-width: 2px; }
.bar .val { font-variant-numeric: tabular-nums; color: var(--text-primary); }
.bar:hover .fill { filter: brightness(1.08); }
.swatch { display: inline-block; width: 10px; height: 10px; border-radius: 3px; margin-right: 6px; vertical-align: -1px; }
.legend { display: flex; flex-wrap: wrap; gap: 6px 16px; font-size: 13px; color: var(--text-secondary); margin: 0 0 12px; }
.tablewrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); white-space: nowrap; }
th { color: var(--text-secondary); font-weight: 600; }
td.task { white-space: normal; min-width: 180px; }
.pill { display: inline-block; padding: 1px 7px; border-radius: 999px; font-weight: 600; margin-right: 6px; }
.p-good { background: var(--good-bg); color: var(--good-fg); }
.p-mid { background: var(--mid-bg); color: var(--mid-fg); }
.p-bad { background: var(--bad-bg); color: var(--bad-fg); }
.dim { color: var(--text-muted); }
ul.notes { margin: 8px 0 0; padding-left: 20px; color: var(--text-secondary); }
ul.notes li { margin: 4px 0; }
.timeline { display: grid; gap: 10px; }
.step { display: grid; grid-template-columns: 92px 1fr; gap: 14px; }
.step .when { font-weight: 650; color: var(--accent); font-size: 13px; padding-top: 2px; }
.step p { margin: 0; color: var(--text-secondary); }
#tip { position: fixed; pointer-events: none; background: var(--surface-1); border: 1px solid var(--border);
  border-radius: 8px; padding: 8px 10px; font-size: 12px; box-shadow: 0 6px 20px rgba(0,0,0,.12); display: none; z-index: 10; }
.toggle { float: right; font: inherit; font-size: 13px; background: var(--surface-1); color: var(--text-secondary);
  border: 1px solid var(--border); border-radius: 8px; padding: 4px 10px; cursor: pointer; }
body.shot main { max-width: 1040px; padding: 28px 28px 24px; }
body.shot main > *:not(#shot-head):not(.keep) { display: none !important; }
body.shot .toggle, body.shot #tiles { display: none !important; }
#shot-head h1 { font-size: 24px; margin: 0 0 4px; }
#shot-head p { margin: 0 0 16px; color: var(--text-secondary); font-size: 14px; }
#shot-head .src { margin-top: 14px; font-size: 12px; color: var(--text-muted); }
@media (max-width: 760px) {
  .tiles { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .charts { grid-template-columns: minmax(0, 1fr); }
  .bar { grid-template-columns: 92px 1fr 56px; }
}
</style>
</head>
<body>
<main>
<header>
  <button class="toggle" id="theme">Theme</button>
  <h1>axdom benchmark results</h1>
  <p>axdom turns a native Mac app's accessibility tree into a compact, DOM-like text view that an AI agent can read and act on by reference, instead of looking at screenshots. These are the results of testing it against screenshot-based control and two existing accessibility tools.</p>
  <div class="meta">Model: Claude Sonnet via <code>claude -p</code>, same harness for every approach. Generated by <code>bench/report.py</code> from <code>bench/results/</code>.</div>
</header>

<div class="tiles" id="tiles"></div>

<section id="held-section">
<h2>Held-out test: 10 new macOSWorld tasks</h2>
<p class="lede">Ten tasks from macOSWorld (NeurIPS 2025) that no version of axdom had seen, picked before any run and graded by the benchmark's own AppleScript checks. axdom v0.2 against a screenshot-only agent, alternating task by task, 3 runs each. Current build (17 December 2026), after the typing fix described below. The 2×2 table task can't be passed by anyone: its grader is broken in macOSWorld itself (<a href="https://github.com/showlab/macosworld/issues/3">reported upstream</a>).</p>
<div class="capture" id="cap-held-charts"><div class="legend" id="legend-held"></div>
<div class="charts">
  <div class="card chart"><h3>Tasks completed</h3><div class="sub">out of 30 runs</div><div class="bars" id="h-success"></div></div>
  <div class="card chart"><h3>Median input tokens per task</h3><div class="sub">thousands, lower is better</div><div class="bars" id="h-tokens"></div></div>
  <div class="card chart"><h3>Median time per task</h3><div class="sub">seconds, lower is better</div><div class="bars" id="h-time"></div></div>
  <div class="card chart"><h3>Total cost of 30 runs</h3><div class="sub">USD at API prices, lower is better</div><div class="bars" id="h-cost"></div></div>
</div></div>
<h3 style="margin:20px 0 8px">Per task</h3>
<div class="capture" id="cap-held-table"><div class="card tablewrap"><table id="t-held"></table></div></div>
</section>

<h2>Round 1: first 10 macOSWorld tasks (corrected)</h2>
<p class="lede">The first macOSWorld round, with four approaches. axdom v0.2 was built after seeing these results, so its score here is optimistic; the held-out test above is the fair one. Corrected on 15 December 2026: see the note below.</p>
<div class="capture" id="cap-r1-charts"><div class="legend" id="legend-mw"></div>
<div class="charts">
  <div class="card chart"><h3>Tasks completed</h3><div class="sub">out of 30 runs</div><div class="bars" id="c-success"></div></div>
  <div class="card chart"><h3>Median input tokens per task</h3><div class="sub">thousands, lower is better</div><div class="bars" id="c-tokens"></div></div>
  <div class="card chart"><h3>Median time per task</h3><div class="sub">seconds, lower is better</div><div class="bars" id="c-time"></div></div>
  <div class="card chart"><h3>Total cost of 30 runs</h3><div class="sub">USD at API prices, lower is better</div><div class="bars" id="c-cost"></div></div>
</div></div>
<h3 style="margin:20px 0 8px">Per task</h3>
<p class="lede">Each cell: runs passed out of 3, median input tokens, median time. Tasks marked * use an adapted grader, because the original one can't pass on this macOS version.</p>
<div class="capture" id="cap-r1-table"><div class="card tablewrap"><table id="t-mw"></table></div></div>

<h2>Typing fix, 17 December 2026</h2>
<div class="card"><p style="margin:0 0 8px;color:var(--text-secondary)">The first held-out run found a bug in axdom's keystroke typing: after a key combo such as Cmd+N, the Command flag stayed on the next synthetic key events, so the first line of text went out as shortcuts instead of letters. That cost axdom the "Meeting Minutes" task (0/3). Typed characters now carry no modifiers. The screenshot baseline types through the same code, so both approaches were rerun on the fixed build.</p>
<div class="tablewrap"><table id="t-held-history"></table></div></div>

<h2>Correction, 15 December 2026</h2>
<div class="card"><p style="margin:0 0 8px;color:var(--text-secondary)">An earlier version of this page misreported round 1 because of bugs in the benchmark harness (not in axdom). All were fixed and the affected runs were redone.</p>
<ul class="notes">
  <li><b>Calculator started solved.</b> Calculator reopens showing its last result, and the harness checked "is the task already done?" before opening it. axdom runs found 160 × 9 = 1,440 already on screen and passed in 2 turns. The check now runs with Calculator open and cleared, and every approach's Calculator runs were redone.</li>
  <li><b>The screenshot baseline was not screenshot-only.</b> Its typing and key commands returned accessibility diffs and typed through accessibility. It now runs through a wrapper that allows only screenshots, clicks, real keystrokes and key presses, with no accessibility output. All its runs were redone.</li>
  <li><b>The screenshot baseline was then over-restricted.</b> axdom's safety check, which refuses input when the target app isn't in front, also blocked the screenshot agent whenever a helper window held focus (Pages' document picker, popovers). A real computer-use agent clicks whatever is on screen, so the screenshot baseline now skips that check, and the affected runs were redone. axdom's own approach keeps it.</li>
  <li>Effect on round 1: the clean screenshot baseline passed 26/30 (first reported 24/30) and used far more tokens (median 45.4k, first reported 25.3k). axdom's token advantage is larger than first reported; on success, screenshots and axdom v0.1 are close.</li>
</ul></div>

<h2>Earlier rounds: Notes tasks</h2>
<p class="lede">Seven Apple Notes tasks written during development, 3 runs each. axdom v0.1 was tuned on these, so they show what the design can do, not a fair comparison. These runs predate the screenshot-baseline fix.</p>
<div class="card tablewrap"><table id="t-notes"></table></div>

<h2>How we got here</h2>
<div class="card timeline">
  <div class="step"><div class="when">Spike</div><p>Swift CLI that snapshots an app's accessibility tree as HTML-like text with <code>ref=N</code> handles, and clicks or types by ref. A Notes snapshot is about 2.5 KB (~700 tokens) and takes about 100 ms.</p></div>
  <div class="step"><div class="when">v1 → v2</div><p>DOM agents were cheaper but failed 4 of 12 runs: typed text went to the wrong app. Fixed by inserting text through the accessibility API and checking it landed.</p></div>
  <div class="step"><div class="when">v3</div><p>Only what changed is sent after each action, refs stay stable, menus load on demand.</p></div>
  <div class="step"><div class="when">v4</div><p>Added Peekaboo and Vercel's agent-desktop for comparison. axdom used about 6× fewer tokens than both.</p></div>
  <div class="step"><div class="when">macOSWorld</div><p>Round 1 on benchmark tasks exposed two weak spots (formatted titles, tables). v0.2 added keystroke typing, text selection, full-text reads and multi-key presses. The held-out round tests v0.2 on tasks it has never seen.</p></div>
</div>

<h2>Caveats</h2>
<div class="card"><ul class="notes">
  <li>Small samples: 10 tasks × 3 runs per round, one model (Claude Sonnet), one Mac (macOS 27).</li>
  <li>The screenshot baseline is a minimal shot-and-click loop at 1280px, not a polished product.</li>
  <li>Round 1 runs were made over several days, not all interleaved. The held-out round alternates approaches task by task.</li>
  <li>macOSWorld numbers here use a host-safe subset with our own setup and cleanup, so they are not comparable to the official leaderboard. Two round-1 graders were adapted for current macOS (see <code>bench/THIRD_PARTY.md</code>).</li>
  <li>agent-desktop and Peekaboo default to background-only, verified input, which costs turns; axdom brings the app to the front when it needs to.</li>
</ul></div>
</main>
<div id="tip"></div>
<script>
const DATA = __DATA__;
const L = DATA.labels, ORDER = DATA.order;
const color = a => `var(--series-${ORDER.indexOf(a) + 1})`;
const $ = id => document.getElementById(id);
const tip = $("tip");
function showTip(e, html) { tip.innerHTML = html; tip.style.display = "block";
  const x = Math.min(e.clientX + 14, innerWidth - tip.offsetWidth - 8); tip.style.left = x + "px"; tip.style.top = (e.clientY + 14) + "px"; }
function hideTip() { tip.style.display = "none"; }

function legend(el, arms) {
  el.innerHTML = arms.map(a => `<span><span class="swatch" style="background:${color(a)}"></span>${L[a]}</span>`).join("");
}
function bars(el, block, arms, val, fmt, max) {
  const vals = arms.map(a => val(block.summary[a]));
  const m = max || Math.max(...vals) * 1.08;
  el.innerHTML = arms.map((a, i) => `<div class="bar" data-a="${a}">
      <div class="name">${L[a]}</div>
      <div class="track"><div class="fill" style="width:${(vals[i] / m * 100).toFixed(1)}%;background:${color(a)}"></div></div>
      <div class="val">${fmt(vals[i])}</div></div>`).join("");
  el.querySelectorAll(".bar").forEach(b => {
    const s = block.summary[b.dataset.a];
    b.addEventListener("mousemove", e => showTip(e, `<b>${L[b.dataset.a]}</b><br>${s.ok}/${s.n} passed · mean score ${s.score}<br>median ${s.tok}k tokens (mean ${s.tok_mean}k)<br>median ${s.time}s · ${s.turns} turns · $${s.cost.toFixed(2)}`));
    b.addEventListener("mouseleave", hideTip);
  });
}
function chartSet(prefix, block) {
  const arms = block.arms, n = Math.max(...arms.map(a => block.summary[a].n));
  bars($(prefix + "-success"), block, arms, s => s.ok, v => `${v}/${n}`, n);
  bars($(prefix + "-tokens"), block, arms, s => s.tok, v => `${v}k`);
  bars($(prefix + "-time"), block, arms, s => s.time, v => `${v}s`);
  bars($(prefix + "-cost"), block, arms, s => s.cost, v => `$${v.toFixed(2)}`);
}
function pill(ok, n) {
  const cls = ok === n ? "p-good" : ok === 0 ? "p-bad" : "p-mid";
  return `<span class="pill ${cls}">${ok}/${n}</span>`;
}
function table(el, block, arms) {
  let h = `<thead><tr><th>Task</th>${arms.map(a => `<th><span class="swatch" style="background:${color(a)}"></span>${L[a]}</th>`).join("")}</tr></thead><tbody>`;
  for (const row of block.tasks) {
    h += `<tr><td class="task">${row.task}</td>` + arms.map(a => {
      const c = row.cells[a];
      return c ? `<td>${pill(c.ok, c.n)}<span class="dim">${c.tok}k · ${c.time}s</span></td>` : `<td class="dim">–</td>`;
    }).join("") + `</tr>`;
  }
  h += `<tr><th>All tasks</th>` + arms.map(a => {
    const s = block.summary[a];
    return s ? `<th>${pill(s.ok, s.n)}<span class="dim">${s.tok}k · ${s.time}s · $${s.cost.toFixed(2)}</span></th>` : `<th>–</th>`;
  }).join("") + `</tr></tbody>`;
  el.innerHTML = h;
}

const M = DATA.mw.summary, H = DATA.held && DATA.held.summary;
const tiles = H && H.dom2 && H.screenshot ? [
  ["Held-out: axdom v0.2", `${H.dom2.ok}/${H.dom2.n}`, `screenshots ${H.screenshot.ok}/${H.screenshot.n}`],
  ["Held-out median tokens", `${H.dom2.tok}k`, `screenshots ${H.screenshot.tok}k`],
  ["Held-out median time", `${H.dom2.time}s`, `screenshots ${H.screenshot.time}s`],
  ["vs agent-desktop (round 1)", `${(M["agent-desktop"].tok / M.dom.tok).toFixed(1)}× fewer`, "median tokens, axdom v0.1"],
] : [
  ["axdom v0.2 success (round 1)", `${M.dom2.ok}/${M.dom2.n}`, `screenshots ${M.screenshot.ok}/${M.screenshot.n}`],
  ["axdom v0.1 median tokens", `${M.dom.tok}k`, `screenshots ${M.screenshot.tok}k`],
  ["axdom v0.1 median time", `${M.dom.time}s`, `screenshots ${M.screenshot.time}s`],
  ["vs agent-desktop", `${(M["agent-desktop"].tok / M.dom.tok).toFixed(1)}× fewer`, "median tokens, axdom v0.1"],
];
$("tiles").innerHTML = tiles.map(([k, v, s]) => `<div class="card tile"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${s}</div></div>`).join("");

if (DATA.held && DATA.held_first) {
  const F = DATA.held_first, Hs = DATA.held.summary;
  const row = (name, s) => `<td>${name}</td>` + ["dom2", "screenshot"].map(a => s[a] ? `<td><span class="swatch" style="background:${color(a)}"></span>${s[a].ok}/${s[a].n} · ${s[a].tok}k · ${s[a].time}s · ${s[a].turns} steps · $${s[a].cost.toFixed(2)}</td>` : "<td>–</td>").join("");
  $("t-held-history").innerHTML = `<thead><tr><th>Held-out run</th><th>${L.dom2}</th><th>${L.screenshot}</th></tr></thead><tbody>
    <tr>${row("First run (before the fix)", F)}</tr><tr>${row("Current (fixed build)", Hs)}</tr></tbody>`;
}
if (DATA.held) {
  legend($("legend-held"), DATA.held.arms); chartSet("h", DATA.held); table($("t-held"), DATA.held, DATA.held.arms);
} else { $("held-section").style.display = "none"; }
legend($("legend-mw"), DATA.mw.arms); chartSet("c", DATA.mw);
table($("t-mw"), DATA.mw, DATA.mw.arms);
table($("t-notes"), DATA.notes, DATA.notes.arms);

const only = new URLSearchParams(location.search).get("only");
if (only) {
  const CAP = {
    "held-charts": ["axdom vs screenshots on 10 unseen macOSWorld tasks", "Same model (Claude Sonnet), same harness, 3 runs per task, graded by the benchmark's own checks."],
    "held-table": ["Per task: 10 unseen macOSWorld tasks", "Runs passed out of 3 · median input tokens · median time."],
    "r1-charts": ["Round 1: axdom vs screenshots vs agent-desktop", "10 macOSWorld tasks × 3 runs. axdom v0.2 was built after seeing these tasks."],
    "r1-table": ["Round 1 per task", "Runs passed out of 3 · median input tokens · median time. * adapted grader."],
  }[only] || [only, ""];
  const el = document.getElementById("cap-" + only);
  const main = document.querySelector("main");
  const head = document.createElement("div"); head.id = "shot-head";
  head.innerHTML = `<h1>${CAP[0]}</h1><p>${CAP[1]}</p>`;
  main.prepend(head);
  if (el) { el.classList.add("keep"); main.appendChild(el); }
  const src = document.createElement("div"); src.className = "keep"; src.id = "shot-src";
  src.innerHTML = `<p style="margin:14px 0 0;font-size:12px;color:var(--text-muted)">github.com/HarshavardhanNetha/axdom · macOSWorld tasks: showlab/macosworld (CC BY-NC 4.0)</p>`;
  main.appendChild(src);
  document.body.classList.add("shot");
}
const root = document.documentElement;
try { const t = localStorage.getItem("axdom-theme"); if (t) root.dataset.theme = t; } catch (e) {}
const qt = new URLSearchParams(location.search).get("theme");
if (qt === "dark" || qt === "light") root.dataset.theme = qt;
$("theme").addEventListener("click", () => {
  const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  root.dataset.theme = dark ? "light" : "dark";
  try { localStorage.setItem("axdom-theme", root.dataset.theme); } catch (e) {}
});
</script>
</body>
</html>
"""

out = ROOT / "docs" / "results.html"
out.parent.mkdir(exist_ok=True)
out.write_text(HTML.replace("__DATA__", json.dumps(data)))
print(f"wrote {out}")
