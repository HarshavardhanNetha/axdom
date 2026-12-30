# axdom

**Every Mac app, readable like a web page.** axdom turns a native macOS app's accessibility tree
into a small HTML-like page that an AI agent can read, and lets the agent click and type by
reference instead of guessing pixels from screenshots. Think Rosetta, but for agents.

```html
<window label="Notes – 14 notes">
  <table label="My Notes as List">
    <row ref=6 selected>Groceries · milk, eggs · 16:54</row>
    <row ref=7>Trip ideas · No additional text · 03/11/26</row>
  </table>
  <textarea ref=24 value="Groceries⏎ milk, eggs" focused/>
  <toolbar>
    <button ref=27 label="New Note"/>
    <button ref=29 label="Checklist"/>
  </toolbar>
</window>
```

`axdom click 27` creates a note. `axdom type 'bread' --ref 24` types into it. After each action axdom
prints only what changed.

## Why

Browser agents got good partly because a web page hands the model its whole structure: every button
and field, by name. Mac apps don't have a DOM, so computer-use agents mostly look at screenshots and
click coordinates. But every Mac app already exposes an accessibility tree, the one VoiceOver reads to
people who can't see the screen. It just isn't shaped for an agent. axdom reshapes it:

- **Compact:** decorative nodes dropped, containers collapsed, long lists capped. A Notes window is ~700 tokens.
- **Stable refs:** an element keeps its `ref` across snapshots, so the agent can reuse it.
- **Diffs, not dumps:** after an action, only the lines that changed come back.
- **Menus on demand:** `axdom menu Notes Format` prints one menu; its items can be clicked without opening it.
- **Verified input:** text is inserted through accessibility and checked; keystrokes are only sent when the
  target app is really in front, so nothing lands in the wrong app.
- **Private:** only text leaves the machine, never images of your screen.

## Results

Tested on [macOSWorld](https://github.com/showlab/macosworld) (NeurIPS 2025) tasks with the same model
(Claude Sonnet) and the same harness for every approach, 3 runs per task, graded by macOSWorld's own checks.

**The real exam: 10 tasks axdom had never seen.**

![axdom vs screenshots on 10 unseen macOSWorld tasks](docs/post/held-charts.png)

Screenshots pass 1 more of the 30 runs (27 vs 26). axdom gets there in ~35% fewer steps (6.6 vs 10.2
per task), at ~25% lower cost ($1.03 vs $1.37) and slightly faster (14 s vs 16 s median); median input
tokens are about the same (30.7k vs 28.4k). One task, a 2×2 table in Notes, can't be passed by anyone:
its grader is broken in macOSWorld itself ([reported upstream](https://github.com/showlab/macosworld/issues/3)).
Without it: 26/27 vs 27/27.

These numbers are from the current build. The first held-out run (23 vs 25, ~40% cheaper) used a build
with a keystroke bug that cost axdom one task; the fix also made the screenshot baseline cheaper,
because it types through the same code. Both runs are on the [results page](docs/results.html).

![Per task: 10 unseen macOSWorld tasks](docs/post/held-table.png)

**Round 1: 10 earlier tasks, including an existing accessibility tool** ([agent-desktop](https://github.com/vercel-labs/agent-desktop)).
axdom v0.1 used ~6x fewer tokens than agent-desktop and passed more tasks. axdom v0.2 was built after
seeing these tasks, so its 29/30 here is optimistic.

![Round 1](docs/post/r1-charts.png)

Full results, per-task tables and method notes: [`docs/results.html`](docs/results.html)
(raw runs in [`bench/results/`](bench/results/)).

**Honest caveats**

- Small samples: 10 tasks × 3 runs per round, one model, one Mac (macOS 27).
- The screenshot baseline is a minimal shot-and-click loop at 1280px, not a polished product.
- Screenshots still win where there's nothing to read (games, video, canvas apps). The likely end
  state is both: read the page when it's there, look at the screen when it isn't.
- axdom had a typing bug (a modifier from Cmd+N leaked into typed text), fixed on 17 December 2026;
  the held-out numbers above are from the fixed build.
- The harness had three bugs, found and fixed before publishing: Calculator started with the answer
  on screen; the screenshot baseline received accessibility output; and axdom's focus check blocked
  the screenshot agent in some dialogs. All affected runs were redone. Details in `docs/results.html`.

## Install

Needs macOS and the Xcode command-line tools (`swiftc`). Grant **Accessibility** permission to the
terminal that runs axdom (System Settings → Privacy & Security → Accessibility).

```bash
git clone https://github.com/HarshavardhanNetha/axdom && cd axdom
swiftc -O Sources/axdom.swift -o bin/axdom
bin/axdom snapshot Notes
```

## Commands

```bash
axdom apps                                # running apps
axdom open <App>                          # launch and snapshot
axdom snapshot <App> [--rows N] [--raw]   # the DOM; interactive elements carry ref=N
axdom menu <App> [MenuName]               # menus on demand, refs clickable without opening
axdom click <ref> [--mouse]               # press / select; mouse fallback
axdom type 'text' [--ref N] [--at end|caret] [--keys]
                                          # accessibility insert by default; --keys types real
                                          # keystrokes so the app formats as you type
axdom select <ref> 'text' | --at start|end   # select text or place the caret
axdom read <ref>                          # full text of an element
axdom find <App> --role slider --name volume   # only matching elements + refs (no full snapshot)
axdom key 'cmd+n' | 'tab tab return'      # one or more key presses
axdom set <ref> 'value' | 50% | 0.5       # set a text value, or a slider/stepper by number or % of range
```

Actions print only what changed (`--full` for the whole DOM, `--no-snap` for nothing). When a sheet, dialog,
popover or Open/Save panel is open, output starts with an `open now: …` line, so the agent deals with it first.

**Electron apps** (Slack, VS Code, Notion, Claude, ...) are web pages inside a Mac app. Chromium builds
their accessibility tree only once an assistive tool starts asking, so right after launch an app can show
nothing but its window buttons (Upscayl: 10 nodes, then 28 with the full page a second later). On first
contact axdom waits for that tree to settle, and also sets `AXManualAccessibility` (as Electron documents)
for older Electron versions that don't build it on their own. It's done once per app launch, only for the
app you snapshot. `--no-web` skips it; `--web` applies it to any app, such as a Chromium browser.
Measured (30 Dec 2026), elements before → after the first-contact wait, and snapshot size:

| App | Elements | Snapshot |
|---|---|---|
| Figma (open with files) | 16 → 292 | 45 refs, ~4.5k characters |
| MongoDB Compass (open) | 13 → 381 | 66 refs, ~6.5k characters |
| Cursor (just launched, start screen) | 13 → 175 | 18 refs, ~2.5k characters |
| Granola (just launched) | 13 → 36 | 6 refs, ~1k characters |
| Claude (open) | 306 | ~7k characters |

Every app showed only its window chrome (13–16 elements) at first contact and its full interface about
0.4 s later, so the wait matters. Snapshots stayed at 1–7k characters (roughly 300–2,000 tokens). Not yet
measured: an editor with a large project open, Slack, Chromium browsers via `--web`; the macOSWorld results
above contain no Electron tasks.

## A Mac assistant on any model (Gemini POC)

`agent/axdom_gemini.py` is a small assistant: ask in plain language, and Gemini does it in the app by
calling axdom's commands as functions. It asks before destructive or outgoing clicks (Delete, Send, Quit).
First run: a Calculator task on Gemini Flash for about 1 cent ([`bench/results/mw-gemini-smoke.jsonl`](bench/results/mw-gemini-smoke.jsonl));
the full Gemini benchmark hasn't been run yet.

```bash
python3 -m venv .venv && .venv/bin/pip install -r agent/requirements.txt
export GEMINI_API_KEY=...        # your key; never committed, never passed as an argument
.venv/bin/python agent/axdom_gemini.py "In Reminders, add 'call the bank' to my Reminders list"
```

## Reproduce the benchmark

The harness drives real apps on your Mac. It hides the terminal while it runs, so stay off the
keyboard and mouse, and expect it to create and then remove test notes, reminders and documents.

```bash
git clone https://github.com/showlab/macosworld ~/scm/github.com/showlab/macosworld
swiftc -O Sources/v0.1/axdom.swift -o bin/v0.1/axdom   # frozen v0.1, for the `dom` approach
python3 bench/mw.py --set heldout --arms screenshot,dom2 --reps 3 --out bench/results/my-run.jsonl
python3 bench/report.py && open docs/results.html
```

Approaches (`--arms`): `screenshot` (screenshot-only baseline), `dom` (axdom v0.1), `dom2` (axdom v0.2),
`agent-desktop`, `peekaboo`, `gemini-dom`, `gemini-shot`. Each agent run is `claude -p` (or the Gemini
loop) with only that approach's commands allowed. Full transcripts are saved locally to
`bench/transcripts/` (gitignored: they can contain screenshots of your screen).

## License and credits

axdom is [MIT](LICENSE). The benchmark uses tasks from **macOSWorld** by Pei Yang, Hai Ci and
Mike Zheng Shou (Show Lab, National University of Singapore), licensed **CC BY-NC 4.0** (non-commercial).
The task files are not included here; `bench/mw.py` reads them from a local clone. What we changed
(setup, cleanup, two adapted graders) is documented in [`bench/THIRD_PARTY.md`](bench/THIRD_PARTY.md).
