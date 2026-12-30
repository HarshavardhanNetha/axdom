#!/usr/bin/env python3
"""Benchmark: screenshot+coordinates agent vs axdom DOM agent on Apple Notes.

Same model, same harness (`claude -p`), same Bash-only tool surface; only the
perception/action layer differs. Grading is done independently via AppleScript.

  python3 bench/run.py [--reps 2] [--model sonnet] [--tasks create,edit] [--arms dom,screenshot]
"""
import argparse, json, os, subprocess, sys, time, shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bin"
RESULTS = ROOT / "bench" / "results"
PREFIX = "axdom-bench"

# ---------- Notes state via AppleScript (setup + grading only, never exposed to the agent) ----------

def osa(script: str) -> str:
    return subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=60).stdout.strip()

FOLDER = 'folder "Notes" of account "iCloud"'

def bench_notes() -> dict:
    out = osa(f'''tell application "Notes"
  set out to ""
  repeat with n in (notes of {FOLDER})
    if name of n starts with "{PREFIX}" then set out to out & name of n & "\\t" & (plaintext of n) & "\\n<<END>>\\n"
  end repeat
  return out
end tell''')
    notes = {}
    for chunk in out.split("<<END>>"):
        chunk = chunk.strip("\n")
        if "\t" in chunk:
            name, body = chunk.split("\t", 1)
            notes[name.strip()] = body
    return notes

def reset(seed: list[tuple[str, str]]):
    # delete by filter, not while iterating (iterating + deleting skips items).
    # Also drop empty "New Note"s an agent may have left behind.
    osa(f'''tell application "Notes"
  delete (every note of {FOLDER} whose name starts with "{PREFIX}")
  repeat with n in (get every note of {FOLDER} whose name is "New Note")
    if (plaintext of n as text) is "" then delete n
  end repeat
end tell''')
    left = bench_notes()
    assert not left, f"reset failed, leftover bench notes: {list(left)}"
    osa(f'''tell application "Notes"
  delete (every folder of account "iCloud" whose name starts with "{PREFIX}")
end tell''')
    if seed:
        lines = "\n".join(f'  make new note at {FOLDER} with properties {{body:"<div>{t}</div><div>{b}</div>"}}' for t, b in seed)
        osa(f'tell application "Notes"\n{lines}\nend tell')
    # neutral starting UI: Notes frontmost, main folder shown, search cleared, a non-bench note selected
    subprocess.run([str(BIN / "axdom"), "key", "escape", "--app", "Notes", "--no-snap"], capture_output=True)
    osa(f'tell application "Notes" to show {FOLDER}')
    osa('tell application "Notes" to activate')
    # same window frame every run: fills the screen under the menu bar
    osa('''tell application "Finder" to set b to bounds of window of desktop
tell application "System Events" to tell process "Notes"
  set position of window 1 to {0, 38}
  set size of window 1 to {item 3 of b, (item 4 of b) - 38}
end tell''')
    time.sleep(1.0)

def folders() -> list[str]:
    out = osa('tell application "Notes" to get name of every folder of account "iCloud"')
    return [f.strip() for f in out.split(",")]

def pinned(title: str) -> bool:
    """Pinned state isn't scriptable; read it from the accessibility tree (outside the agent's run)."""
    dom = subprocess.run([str(BIN / "axdom"), "snapshot", "Notes", "--rows", "200"], capture_output=True, text=True).stdout
    lines = [l.strip() for l in dom.splitlines()]
    if "Pinned" not in lines:
        return False
    for l in lines[lines.index("Pinned") + 1:]:
        if l.startswith("<row"):
            if "·" not in l:          # next section header (Today, Previous 30 Days, ...)
                return False
            if title in l:
                return True
    return False

FILLERS = [(f"{PREFIX} filler {i:02d}", f"nothing to see {i}") for i in range(60)]

# ---------- tasks ----------

TASKS = {
    "create": dict(
        seed=[],
        prompt=f"In the Notes app, create a new note whose first line is '{PREFIX} groceries' and whose second line is 'milk, eggs, bread'.",
        check=lambda notes, answer: any(n.startswith(f"{PREFIX} groceries") and "milk, eggs, bread" in b for n, b in notes.items()),
    ),
    "edit": dict(
        seed=[(f"{PREFIX} meeting", "agenda: budget")],
        prompt=f"In the Notes app, open the note titled '{PREFIX} meeting' and add a new line at the very end that says 'action: send invite'. Keep the existing text.",
        check=lambda notes, answer: (b := notes.get(f"{PREFIX} meeting", "")) and "agenda: budget" in b
            and "action: send invite" in b and b.index("agenda: budget") < b.index("action: send invite"),
    ),
    "read": dict(
        seed=[(f"{PREFIX} wifi", "password: tulip-4821"), (f"{PREFIX} decoy", "password: lotus-1111")],
        prompt=f"In the Notes app, what is the password written in the note titled '{PREFIX} wifi'? Reply with only the password.",
        check=lambda notes, answer: "tulip-4821" in answer and "lotus-1111" not in answer,
    ),
    "delete": dict(
        seed=[(f"{PREFIX} scratch", "throwaway"), (f"{PREFIX} keep", "do not delete me")],
        prompt=f"In the Notes app, delete the note titled '{PREFIX} scratch'. Do not delete any other note.",
        check=lambda notes, answer: f"{PREFIX} scratch" not in notes and f"{PREFIX} keep" in notes,
    ),
    # --- harder ---
    "find": dict(
        # target is seeded first (oldest), so 60 newer notes sit above it in the list
        seed=[(f"{PREFIX} vault", "code: 7319-amber")] + FILLERS,
        prompt=f"In the Notes app, what is the code written in the note titled '{PREFIX} vault'? Reply with only the code.",
        check=lambda notes, answer: "7319-amber" in answer,
    ),
    "folder": dict(
        seed=[],
        prompt=f"In the Notes app, create a new folder in iCloud named '{PREFIX} projects'.",
        check=lambda notes, answer: f"{PREFIX} projects" in folders(),
    ),
    "pin": dict(
        seed=[(f"{PREFIX} pin me", "important"), (f"{PREFIX} other", "not this one")],
        prompt=f"In the Notes app, pin the note titled '{PREFIX} pin me'.",
        check=lambda notes, answer: pinned(f"{PREFIX} pin me") and not pinned(f"{PREFIX} other"),
    ),
}

# ---------- arms ----------

COMMON = "Do not use any other commands or tools. When finished, reply with a one-line summary, or exactly the answer if the task asks a question."

ARMS = {
    "dom": dict(
        system=f"""You control macOS apps through the `axdom` CLI, run with the Bash tool. Commands:
- `axdom snapshot Notes` prints the app's UI as a compact DOM; interactive elements carry ref=N.
- `axdom click N` clicks element N (rows get selected, buttons pressed).
- `axdom type 'text' --ref N` inserts text into element N (at the end of its text, or at the caret if it is focused); '\\n' in text is a newline. Without --ref it types into the focused element.
- `axdom key COMBO` presses keys, e.g. cmd+n, return, escape, cmd+a, delete, down.
- `axdom menu Notes` lists the menu bar's menus; `axdom menu Notes File` prints that menu with refs you can click (no need to open it first).
Every action prints only what changed in the UI (- gone, + new); refs not mentioned are unchanged and still valid. Lists show at most 40 rows. {COMMON}""",
        tools="Bash",
        allowed=["Bash(axdom snapshot:*)", "Bash(axdom click:*)", "Bash(axdom type:*)", "Bash(axdom key:*)", "Bash(axdom set:*)", "Bash(axdom menu:*)"],
        bin=BIN / "v0.1",  # frozen v0.1: build with swiftc -O Sources/v0.1/axdom.swift -o bin/v0.1/axdom
    ),
    "dom2": dict(  # axdom v0.2
        system=f"""You control macOS apps through the `axdom` CLI, run with the Bash tool. Commands:
- `axdom snapshot Notes` prints the app's UI as a compact DOM; interactive elements carry ref=N.
- `axdom click N` clicks element N (rows get selected, buttons pressed).
- `axdom type 'text' --ref N` inserts text into element N (at its end, or at the caret if it is focused). Without --ref it types into the focused element. '\\n' is a newline, '\\t' a tab.
  Add `--keys` to type with real keystrokes when the app should react as you type: a title style on a new document's first line, "- " starting a list, Tab moving between table cells, autocomplete.
- `axdom select N 'text'` selects that text inside element N (then format it, e.g. via a menu); `axdom select N --at end` puts the caret at the end.
- `axdom read N` prints the full text of element N (snapshots shorten long text).
- `axdom key 'COMBO ...'` presses one or more keys in order, e.g. `cmd+n`, `'tab tab return'`, `'cmd+a delete'`.
- `axdom menu Notes` lists the menu bar's menus; `axdom menu Notes Format` prints that menu with refs you can click (no need to open it first).
Every action prints only what changed in the UI (- gone, + new); refs not mentioned are unchanged and still valid. Lists show at most 40 rows. {COMMON}""",
        tools="Bash",
        allowed=[f"Bash(axdom {c}:*)" for c in "snapshot click type key set menu select read".split()],
        bin=BIN / "v0.2",  # frozen v0.2 (d8edf80): build with swiftc -O Sources/v0.2/axdom.swift -o bin/v0.2/axdom
    ),
    "dom3": dict(  # axdom v0.3: find, numeric set, open-dialog notice
        system=f"""You control macOS apps through the `axdom` CLI, run with the Bash tool. Commands:
- `axdom snapshot Notes` prints the app's UI as a compact DOM; interactive elements carry ref=N.
- `axdom click N` clicks element N (rows get selected, buttons pressed).
- `axdom type 'text' --ref N` inserts text into element N (at its end, or at the caret if it is focused). Without --ref it types into the focused element. '\\n' is a newline, '\\t' a tab.
  Add `--keys` to type with real keystrokes when the app should react as you type: a title style on a new document's first line, "- " starting a list, Tab moving between table cells, autocomplete.
- `axdom select N 'text'` selects that text inside element N (then format it, e.g. via a menu); `axdom select N --at end` puts the caret at the end.
- `axdom read N` prints the full text of element N (snapshots shorten long text).
- `axdom find <App> --role slider --name volume` lists only matching elements with their refs: use it instead of a whole snapshot to locate something (roles are the tags you see: button, input, row, slider, checkbox, menuitem ...).
- `axdom set N 50%` sets a slider or stepper (a number, or a percentage of its range); `axdom set N 'text'` sets a text value.
- Not every control is exposed to axdom (e.g. a volume popover): then look in the app's menus (`axdom menu <App>`), where a command like 'Set Volume to …' often does it in one step. Open and Save dialogs appear inside a <panel> block.
- `axdom key 'COMBO ...'` presses one or more keys in order, e.g. `cmd+n`, `'tab tab return'`, `'cmd+a delete'`.
- `axdom menu Notes` lists the menu bar's menus; `axdom menu Notes Format` prints that menu with refs you can click (no need to open it first).
If a sheet, dialog or popover is open, output starts with an "open now" line: deal with it first. Every action prints only what changed in the UI (- gone, + new); refs not mentioned are unchanged and still valid. Lists show at most 40 rows. {COMMON}""",
        tools="Bash",
        allowed=[f"Bash(axdom {c}:*)" for c in "snapshot click type key set menu select read find".split()],
    ),
    "screenshot": dict(
        system=f"""You control macOS apps through the `axdom` CLI, run with the Bash tool, and you see the screen with the Read tool. Commands:
- `axdom shot Notes shot.png` brings Notes to the front and captures the screen; then Read shot.png to see it. Image pixel coordinates are click coordinates.
- `axdom mouse X Y` clicks at (X, Y) in the last screenshot's coordinates.
- `axdom type 'text' --app Notes` types into the focused element; '\\n' in text is a newline.
- `axdom key COMBO --app Notes` presses keys, e.g. cmd+n, return, escape, cmd+a, delete, down.
Take a new screenshot whenever you need to see the result of an action. {COMMON}""",
        tools="Bash,Read",
        allowed=["Bash(axdom shot:*)", "Bash(axdom mouse:*)", "Bash(axdom type:*)", "Bash(axdom key:*)", "Read"],
        # Screenshot-only wrapper: shot/mouse/type/key, real keystrokes, no accessibility output.
        # (Before 2026-12-15 this arm used bin/v0.1 directly, whose type/key printed DOM diffs and
        # inserted text via accessibility; those runs are superseded.)
        bin=ROOT / "bench" / "shotbin",
    ),
    # --- existing accessibility-tree tools (prompts built from each tool's own documented fast path) ---
    "agent-desktop": dict(
        system=f"""You control macOS apps with the `agent-desktop` CLI (v1.4, Vercel Labs), run with the Bash tool. Observe, act, verify:
- `agent-desktop snapshot -i --app Notes` prints interactive elements with refs (omit -i to also get static text labels). In a large window take `--skeleton` and drill with `--root <ref>`.
- `agent-desktop find --app Notes --role button --name "<label>"` finds matching elements with refs.
- `agent-desktop click '<ref>'` (add `--wait-for "<role>:<text>"` to get back a snapshot showing the result).
- `agent-desktop type '<ref>' "<text>"` inserts at the caret; `agent-desktop set-value '<ref>' "<text>"` replaces the whole value.
- `agent-desktop get '<ref>' --property value`; `agent-desktop press <combo> --app Notes`.
- Menus: `agent-desktop snapshot -i --app Notes --surface menubar`.
Refs look like @s8f3k2p9:e12; pass them unchanged. Run `agent-desktop <command> --help` for anything else. Stay headless: never use --headed. {COMMON}""",
        tools="Bash",
        allowed=[f"Bash(agent-desktop {c}:*)" for c in
                 "snapshot find click type set-value get is press select focus expand collapse scroll scroll-to wait batch list-surfaces right-click check uncheck toggle clear".split()],
    ),
    "peekaboo": dict(
        system=f"""You control macOS apps with the `peekaboo` CLI (v4.9), run with the Bash tool, and you can look at screenshots with the Read tool.
- `peekaboo see --app Notes -o shot.png` captures the Notes window and prints an element summary with IDs (elem_N) and a Snapshot ID; Read shot.png to look at it. Add `--json` for the full element list.
- `peekaboo click "<text>" --app Notes`, or `peekaboo click --on elem_N --snapshot <id>`, or by coordinates `--at x,y --snapshot <id>`.
- `peekaboo type "<text>" --app Notes` types into the app (add `--snapshot <id>` to target a fresh snapshot).
- `peekaboo press return --app Notes --foreground` presses keys or chords like cmd+n.
- `peekaboo menu click --app Notes --path "File > New Note"`; `peekaboo menu list --app Notes`.
- Also `peekaboo set-value`, `scroll`, `action`; run `peekaboo <command> --help` for anything else. {COMMON}""",
        tools="Bash,Read",
        allowed=[f"Bash(peekaboo {c}:*)" for c in "see click type press menu set-value scroll action select-text".split()] + ["Read"],
    ),
}

def run_one(task_name, arm_name, rep, model, run_dir):
    task, arm = TASKS[task_name], ARMS[arm_name]
    reset(task["seed"])
    run_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PATH=f"{arm.get('bin', BIN)}:{ROOT / 'bench/tools/node_modules/.bin'}:{os.environ['PATH']}")
    cmd = ["claude", "-p", task["prompt"], "--output-format", "json", "--model", model,
           "--system-prompt", arm["system"], "--tools", arm["tools"], "--allowedTools", *arm["allowed"],
           "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands",
           "--no-session-persistence", "--max-turns", "30"]
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=run_dir, env=env, capture_output=True, text=True, timeout=420, stdin=subprocess.DEVNULL)
        raw = p.stdout
    except subprocess.TimeoutExpired:
        raw = ""
    wall = time.time() - t0
    try:
        j = json.loads(raw)
    except Exception:
        j = {"result": raw[-500:], "is_error": True}
    time.sleep(1.0)
    notes = bench_notes()
    answer = j.get("result") or ""
    ok = bool(task["check"](notes, answer))
    u = j.get("usage", {})
    rec = dict(task=task_name, arm=arm_name, rep=rep, model=model, success=ok, wall_s=round(wall, 1),
               turns=j.get("num_turns"), cost_usd=j.get("total_cost_usd"),
               input_tokens=u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0),
               output_tokens=u.get("output_tokens", 0), answer=answer[:200], error=j.get("is_error"))
    return rec

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--tasks", default=",".join(TASKS))
    ap.add_argument("--arms", default="dom,screenshot")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    RESULTS.mkdir(parents=True, exist_ok=True)
    out = Path(a.out) if a.out else RESULTS / f"run-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    scratch = Path(os.environ.get("AXB_SCRATCH", "/tmp/axdom-bench"))
    for rep in range(1, a.reps + 1):
        for t in a.tasks.split(","):
            for arm in a.arms.split(","):  # interleave arms so drift affects both equally
                rec = run_one(t, arm, rep, a.model, scratch / f"{t}-{arm}-{rep}")
                if rec["turns"] in (None, 1) and rec["input_tokens"] == 0 and "limit" in rec["answer"].lower():
                    reset([])
                    sys.exit(f"aborting: usage limit hit, nothing recorded for this run ({rec['answer']})")
                print(json.dumps(rec), flush=True)
                with out.open("a") as f:
                    f.write(json.dumps(rec) + "\n")
    reset([])  # leave no bench notes behind
    print(f"results: {out}", file=sys.stderr)

if __name__ == "__main__":
    main()
