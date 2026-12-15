#!/usr/bin/env python3
"""Held-out benchmark: a host-safe subset of macOSWorld (showlab/macosworld, CC BY-NC 4.0).

Task text and grading commands come unchanged from the macOSWorld task JSONs. We only add
per-task setup (open the app, clean state) and cleanup (remove what the task created),
because macOSWorld's prepared AWS disk image isn't available locally.
axdom is frozen at tag v0.1-frozen for this run.

  python3 bench/mw.py [--reps 1] [--arms screenshot,peekaboo,agent-desktop,dom] [--tasks id,id]
"""
import argparse, json, glob, os, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import run  # reuse arms + claude -p harness

MW = Path.home() / "scm/github.com/showlab/macosworld/tasks"
TRANSCRIPTS = Path("/tmp/axdom-bench-transcripts")  # set per results file in main()
RESULTS = run.RESULTS

def osa(s): return run.osa(s)
def sh(cmd, timeout=90):
    return subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=timeout).stdout.strip()

AXDOM = str(run.BIN / "axdom")

# Apps whose result is graded through AppleScript data. Only these get the "unstick" treatment;
# UI-state graders (open settings windows etc.) must see the app exactly as the agent left it,
# and non-scriptable apps (Calculator) never answer Apple events anyway.
SCRIPTABLE = {"Notes", "Reminders", "Pages", "Keynote"}

def responsive(app) -> bool:
    try:
        r = subprocess.run(["osascript", "-e", f'tell application "{app}" to count windows'],
                           capture_output=True, text=True, timeout=15)
        return r.returncode == 0
    except subprocess.TimeoutExpired:
        return False

def unstick(app):
    """Close stray popovers; if the app still ignores Apple events, quit it via its own menu
    (accessibility still works when Apple events hang), SIGTERM as a last resort, and relaunch."""
    if app not in SCRIPTABLE or not subprocess.run(["pgrep", "-x", app], capture_output=True).stdout:
        return
    for _ in range(2):
        subprocess.run([AXDOM, "key", "escape", "--app", app, "--no-snap"], capture_output=True)
    if responsive(app):
        return
    print(f"# {app} not answering Apple events; quitting via menu", file=sys.stderr)
    subprocess.run([AXDOM, "snapshot", app], capture_output=True)
    menu = subprocess.run([AXDOM, "menu", app, app], capture_output=True, text=True).stdout
    ref = next((l.split("ref=")[1].split()[0] for l in menu.splitlines() if f'label="Quit {app}"' in l), None)
    if ref:
        subprocess.run([AXDOM, "click", ref, "--no-snap"], capture_output=True)
    for _ in range(15):
        if not subprocess.run(["pgrep", "-x", app], capture_output=True).stdout:
            break
        time.sleep(1)
    else:
        subprocess.run(["pkill", "-TERM", "-x", app]); time.sleep(3)
    subprocess.run(["open", "-a", app]); time.sleep(4)

def running(name) -> bool:
    return bool(subprocess.run(["pgrep", "-x", name], capture_output=True).stdout)

def wait_gone(name, secs) -> bool:
    for _ in range(int(secs * 2)):
        if not running(name):
            return True
        time.sleep(0.5)
    return False

def ax_press(app, label):
    """Press a button by label via accessibility (targeted at the app, no keystrokes)."""
    dom = subprocess.run([AXDOM, "snapshot", app], capture_output=True, text=True).stdout
    ref = next((l.split("ref=")[1].split()[0].rstrip("/>") for l in dom.splitlines()
                if "<button" in l and f'label="{label}"' in l), None)
    if ref:
        subprocess.run([AXDOM, "click", ref, "--no-snap"], capture_output=True)
    return ref is not None

def quit_app(name):
    """Quit and make sure it's gone: AppleScript quit -> app's own Quit menu item (AX) -> SIGTERM.
    Waiting matters too: reopening a still-quitting app leaves a stale (pid -1) entry."""
    if not running(name):
        return
    try:
        osa(f'tell application "{name}" to quit')
    except subprocess.TimeoutExpired:
        pass
    if wait_gone(name, 10):
        time.sleep(0.5); return
    subprocess.run([AXDOM, "snapshot", name], capture_output=True)
    menu = subprocess.run([AXDOM, "menu", name, name], capture_output=True, text=True).stdout
    ref = next((l.split("ref=")[1].split()[0] for l in menu.splitlines() if f'label="Quit {name}"' in l), None)
    if ref:
        subprocess.run([AXDOM, "click", ref, "--no-snap"], capture_output=True)
    if wait_gone(name, 10):
        time.sleep(0.5); return
    print(f"# {name} would not quit; sending SIGTERM", file=sys.stderr)
    subprocess.run(["pkill", "-TERM", "-x", name]); wait_gone(name, 10); time.sleep(0.5)

def purge_notes(*markers):
    """Delete notes containing a marker, then delete them again from Recently Deleted (permanent),
    because macOSWorld graders read `every note`, which includes Recently Deleted."""
    for m in markers:
        osa(f'''tell application "Notes"
  repeat 2 times
    try
      delete (every note whose body contains "{m}")
    end try
  end repeat
end tell''')

TERMINALS = ("iTerm2", "Terminal")  # apps that may host the harness / Claude Code session

def hide_terminals():
    """A hidden app never receives keyboard focus when the front app closes, so a stray key combo
    from an agent (cmd+W, cmd+Q, typing) lands on Finder instead of the terminal running this session."""
    for t in TERMINALS:
        osa(f'''tell application "System Events"
  if exists process "{t}" then set visible of process "{t}" to false
end tell''')

def wait_ready(app, secs=15) -> bool:
    """Wait until the app's interface is visible through accessibility (a launch caught midway, or an
    app started in the background by an AppleScript call, can show no windows and no menu bar)."""
    for _ in range(int(secs)):
        r = subprocess.run([AXDOM, "snapshot", app], capture_output=True, text=True)
        last = (r.stderr.strip().splitlines() or [""])[-1]
        try:
            if int(last.split(" refs")[0].split()[-1]) > 0:
                return True
        except (ValueError, IndexError):
            pass
        time.sleep(1)
    return False

def frame_front(app):
    hide_terminals()
    subprocess.run(["open", "-a", app])  # normal launch with its interface, not a background AppleScript launch
    if not wait_ready(app):
        print(f"# {app} interface not visible after 15s", file=sys.stderr)
    osa(f'tell application "{app}" to activate'); time.sleep(1.5)
    osa(f'''tell application "Finder" to set b to bounds of window of desktop
tell application "System Events" to tell process "{app}"
  try
    set position of window 1 to {{0, 38}}
    set size of window 1 to {{item 3 of b, (item 4 of b) - 38}}
  end try
end tell''')
    time.sleep(0.5)

# Pages/Keynote save new documents straight into iCloud Drive and reopen them on next launch.
# Snapshot those folders when the harness starts; after each run, move only files created
# since then to the Trash (recoverable), never anything that was already there.
ICLOUD = {"Pages": "com~apple~Pages", "Keynote": "com~apple~Keynote"}
def icloud_dir(app): return Path.home() / "Library/Mobile Documents" / ICLOUD[app] / "Documents"
PREEXISTING = {a: {p.name for p in icloud_dir(a).glob("*")} if icloud_dir(a).exists() else set() for a in ICLOUD}

def trash_new_docs(app):
    d = icloud_dir(app)
    new = [p for p in d.glob("*") if p.name not in PREEXISTING[app] and not p.name.startswith(".")] if d.exists() else []
    if new:
        items = ", ".join(f'POSIX file "{p}"' for p in new)
        osa(f'tell application "Finder" to delete {{{items}}}')
        print(f"# moved {len(new)} benchmark document(s) from iCloud {app} folder to Trash", file=sys.stderr)

def close_docs(app):
    try:
        osa(f'tell application "{app}" to close every document saving no')
    except subprocess.TimeoutExpired:
        unstick(app)
    quit_app(app)
    trash_new_docs(app)

# id prefix -> (app to open at start, cleanup)
TASKS = {
    "12c3de99": ("Notes", lambda: purge_notes("My Journey")),
    "d4826b7e": ("Notes", lambda: purge_notes("Grocery")),
    "6a40e62d": ("Notes", lambda: purge_notes(">Alice<", "<div>Alice")),
    "259bcb80": ("Calculator", lambda: quit_app("Calculator")),  # adapted grader below
    "4a89fe83": ("Reminders", lambda: osa('tell application "Reminders" to delete (every list whose name is "Shopping")')),
    "a204124e": ("Reminders", lambda: osa('tell application "Reminders" to delete (every reminder whose name is "Easter egg")')),
    # Quitting closes the settings window too. Never use System Events `keystroke` here: it goes to
    # whatever app is frontmost (often the terminal running this harness), and cmd+W closed it.
    "79520236": ("Music", lambda: (running("Music") and ax_press("Music", "Cancel"), quit_app("Music"))),
    "2e02d058": ("Pages", lambda: close_docs("Pages")),
    "3b6fddf4": ("Keynote", lambda: close_docs("Keynote")),
    "1329d65e": ("Maps", lambda: quit_app("Maps")),
}

V1_SET = list(TASKS)  # the 10 tasks of the first macOSWorld round (axdom v0.2 was built after seeing them)

def purge_named(*names):
    """Permanently delete notes with exactly these titles (twice: the second pass empties Recently Deleted)."""
    for n in names:
        osa(f'''tell application "Notes"
  repeat 2 times
    try
      delete (every note whose name is "{n}")
    end try
  end repeat
end tell''')

def delete_reminders(*names):
    for n in names:
        osa(f'tell application "Reminders" to delete (every reminder whose name is "{n}")')

MUSIC_VOLUME = {}  # Harsha's Music volume, read once and restored after the volume task

def music_volume_setup():
    if "orig" not in MUSIC_VOLUME:
        MUSIC_VOLUME["orig"] = int(osa('tell application "Music" to get sound volume') or 100)
    osa('tell application "Music" to set sound volume to 100')  # known start, away from the 45-55 target

def music_volume_cleanup():
    if running("Music") and "orig" in MUSIC_VOLUME:
        osa(f'tell application "Music" to set sound volume to {MUSIC_VOLUME["orig"]}')
    quit_app("Music")

# Held-out set: 10 macOSWorld tasks no version of axdom has seen, chosen before any run (2026-12-09).
# Original task text and original graders only. "Road Trip Checklists" (6e04a326) was dropped because
# its grader checks a different title than its task asks for.
HELDOUT = {
    "a1b99040": ("Notes", lambda: purge_notes("Agenda: Project Update")),                   # titled note
    "e4b774ef": ("Notes", lambda: purge_named("Lorem", "Ipsum", "Dolor", "Sit", "Amet")),     # five titled notes
    "2d8282ba": ("Notes", lambda: purge_notes("192.168.123.234")),                          # checklist
    "05eb3ac3": ("Notes", lambda: purge_notes("WSSS")),                                     # 2x2 table
    "2f72dba5": ("Reminders", lambda: delete_reminders("Call him")),                        # complete a reminder
    "e8bc0bd1": ("Reminders", lambda: delete_reminders("Bring home the cards")),            # create a reminder
    "48cf0af3": ("Contacts", lambda: osa('''tell application "Contacts"
  delete (every person whose name is "Ong KC" or name is "KC Ong")
  save
end tell''')),                                                                              # add a contact
    "695e2a4c": ("Pages", lambda: close_docs("Pages")),                                     # two tables
    "e9b2a963": ("Keynote", lambda: close_docs("Keynote")),                                 # 3 slides, go to 2
    "daa28096": ("Music", music_volume_cleanup),                                            # volume to 50%
}
TASKS.update(HELDOUT)

# Per-task setup after the app is open (macOSWorld starts from a clean disk image; we can't).
SETUP = {
    "259bcb80": lambda: ax_press("Calculator", "All Clear") or ax_press("Calculator", "Clear"),
    # the task assumes an existing reminder "call him"; the grader looks for "Call him"
    "2f72dba5": lambda: osa('tell application "Reminders" to make new reminder with properties {name:"Call him"}'),
    # the task assumes an open presentation with one slide
    "e9b2a963": lambda: (osa('tell application "Keynote" to make new document'), time.sleep(2)),
    "daa28096": music_volume_setup,
}

# Adapted graders for tasks whose original macOSWorld grader can't pass on this macOS version.
# Same success condition, re-expressed for the current UI. Results carry adapted=True.
ADAPTED = {
    # original: `defaults read com.apple.calculator LastResultValue` == 1440; that preferences domain
    # no longer exists. Adapted: the Calculator display ("Edit field") shows 1,440 (read-only AX read).
    "259bcb80": [(f"{run.BIN}/axdom snapshot Calculator --raw 2>/dev/null | grep -qE 'desc=\"Edit field\" value=\"1,?440\"' && echo True || echo False", 100)],
    # original: checkbox "Crossfade Songs" inside `scroll area 1 of group 1` of the front window; the
    # Playback panel no longer has that scroll area. Adapted: Music frontmost, Playback panel open,
    # and its Crossfade Songs checkbox present.
    "79520236": [("""osascript -e 'tell application "System Events" to get name of first process whose frontmost is true' | grep -q '^Music$' && osascript -e 'tell application "System Events" to tell process "Music" to get {title of window 1, name of every checkbox of group 1 of window 1}' 2>/dev/null | grep -q '^Playback, .*Crossfade Songs' && echo True || echo False""", 100)],
}

def load(prefix):
    f = next(iter(glob.glob(str(MW / f"*/{prefix}*.json"))))
    t = json.load(open(f))
    return t["task"]["en"].strip(), ADAPTED.get(prefix, t["grading_command"]), f.split("/")[-2]

def grade(cmds):
    best = 0
    for cmd, score in cmds:
        try:
            if sh(cmd).strip().lower().endswith("true"):
                best = max(best, score)
        except subprocess.TimeoutExpired:
            pass
    return best

def generic(arm):
    """Arms were written for Notes; make their tool docs app-agnostic."""
    a = dict(arm)
    a["system"] = arm["system"].replace("Notes", "<App>") + \
        "\n<App> is the target app's name as shown in the menu bar (e.g. Notes, Reminders, Keynote, Calculator); the app is already open."
    return a

# Gemini arms: the same agent loop (agent/axdom_gemini.py) with only the perception layer swapped,
# so the two arms differ the way the Claude `dom2` and `screenshot` arms do. Helper binaries match
# those arms: v0.2 for the DOM, the screenshot-only wrapper (bench/shotbin) for screenshots.
# gemini-shot uses the same screenshot-only wrapper as the Claude screenshot arm (no accessibility output).
GEMINI_ARMS = {"gemini-dom": ("dom", run.BIN / "axdom"), "gemini-shot": ("shot", run.ROOT / "bench" / "shotbin" / "axdom")}
VENV_PY = run.ROOT / ".venv/bin/python"

def run_gemini(prefix, arm_name, rep, model, run_dir, app, prompt):
    mode, axdom = GEMINI_ARMS[arm_name]
    cmd = [str(VENV_PY), str(run.ROOT / "agent/axdom_gemini.py"), prompt, "--mode", mode, "--model", model,
           "--app", app, "--axdom", str(axdom), "--workdir", str(run_dir), "--max-steps", "30", "--yes", "--json", "--quiet"]
    t0 = time.time()
    try:
        raw = subprocess.run(cmd, cwd=run_dir, capture_output=True, text=True, timeout=240, stdin=subprocess.DEVNULL).stdout
    except subprocess.TimeoutExpired as e:
        raw = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
    wall = time.time() - t0
    TRANSCRIPTS.mkdir(parents=True, exist_ok=True)
    (TRANSCRIPTS / f"{prefix}-{arm_name}-r{rep}.jsonl").write_text(raw)
    try:
        j = json.loads(raw.strip().splitlines()[-1])
    except Exception:
        j = {"result": "timeout" if wall >= 239 else raw[-300:], "is_error": True}
    u = j.get("usage", {})
    return wall, dict(turns=j.get("turns"), cost_usd=j.get("cost_usd"), input_tokens=u.get("prompt", 0),
                      output_tokens=u.get("output", 0) + u.get("thoughts", 0), answer=(j.get("result") or "")[:200],
                      error=j.get("is_error"))

def run_task(prefix, arm_name, rep, model, run_dir, gemini_model=None):
    app, cleanup = TASKS[prefix]
    prompt, cmds, cat = load(prefix)
    unstick(app)
    cleanup()
    frame_front(app)
    if prefix in SETUP:
        SETUP[prefix]()
    # check with the app open: Calculator restores its last display on launch, so a check made
    # before opening it missed a result left over from the previous run (fixed 2026-12-15)
    if grade(cmds) >= 100:
        return dict(task=prefix, arm=arm_name, rep=rep, invalid="grader already passes before the run")
    if arm_name in GEMINI_ARMS:
        run_dir.mkdir(parents=True, exist_ok=True)
        wall, r = run_gemini(prefix, arm_name, rep, gemini_model, run_dir, app, prompt)
        time.sleep(3)
        unstick(app)
        score = grade(cmds)
        rec = dict(task=f"{cat}/{prefix}", arm=arm_name, rep=rep, model=gemini_model, success=score >= 100, score=score,
                   adapted=prefix in ADAPTED, wall_s=round(wall, 1), **r)
        cleanup()
        return rec
    arm = generic(run.ARMS[arm_name])
    run_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PATH=f"{arm.get('bin', run.BIN)}:{run.ROOT / 'bench/tools/node_modules/.bin'}:{os.environ['PATH']}")
    cmd = ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose", "--model", model,
           "--system-prompt", arm["system"], "--tools", arm["tools"], "--allowedTools", *arm["allowed"],
           "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands",
           "--no-session-persistence", "--max-turns", "30"]
    t0 = time.time()
    try:
        raw = subprocess.run(cmd, cwd=run_dir, env=env, capture_output=True, text=True, timeout=240,
                             stdin=subprocess.DEVNULL).stdout
    except subprocess.TimeoutExpired as e:
        raw = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
    wall = time.time() - t0
    # full transcript (local only: it contains whatever the agent saw, incl. screenshots)
    TRANSCRIPTS.mkdir(parents=True, exist_ok=True)
    (TRANSCRIPTS / f"{prefix}-{arm_name}-r{rep}.jsonl").write_text(raw)
    j = None
    for l in reversed(raw.splitlines()):
        try:
            ev = json.loads(l)
        except Exception:
            continue
        if ev.get("type") == "result":
            j = ev; break
    if j is None:
        j = {"result": "timeout" if wall >= 239 else raw[-300:], "is_error": True}
    time.sleep(3)  # macOSWorld waits up to 30s; Notes/defaults need a moment to persist
    unstick(app)
    score = grade(cmds)
    u = j.get("usage", {})
    rec = dict(task=f"{cat}/{prefix}", arm=arm_name, rep=rep, model=model, success=score >= 100, score=score,
               adapted=prefix in ADAPTED,
               wall_s=round(wall, 1), turns=j.get("num_turns"), cost_usd=j.get("total_cost_usd"),
               input_tokens=u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0),
               output_tokens=u.get("output_tokens", 0), answer=(j.get("result") or "")[:200], error=j.get("is_error"))
    cleanup()
    return rec

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--gemini-model", default="gemini-3.8-flash", help="model for the gemini-* arms")
    ap.add_argument("--arms", default="screenshot,peekaboo,agent-desktop,dom")
    ap.add_argument("--set", choices=["v1", "heldout"], default="v1", help="task set (ignored if --tasks is given)")
    ap.add_argument("--tasks", default=None)
    ap.add_argument("--out", default=str(RESULTS / f"mw-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"))
    a = ap.parse_args()
    if a.tasks is None:
        a.tasks = ",".join(t for t in (V1_SET if a.set == "v1" else HELDOUT) if not t.startswith("_"))
    if set(a.arms.split(",")) & set(GEMINI_ARMS) and not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
        sys.exit("gemini-* arms need GEMINI_API_KEY in the environment")
    scratch = Path(os.environ.get("AXB_SCRATCH", "/tmp/axdom-bench"))
    out = Path(a.out)
    global TRANSCRIPTS
    TRANSCRIPTS = RESULTS.parent / "transcripts" / out.stem
    done = set()
    if out.exists():  # resume: skip runs already recorded
        for l in out.read_text().splitlines():
            r = json.loads(l); done.add((r["task"].split("/")[-1], r["arm"], r["rep"]))
    for rep in range(1, a.reps + 1):
        for t in a.tasks.split(","):
            for arm in a.arms.split(","):
                if (t, arm, rep) in done:
                    continue
                try:
                    rec = run_task(t, arm, rep, a.model, scratch / f"mw-{t}-{arm}-{rep}", a.gemini_model)
                except Exception as e:  # one stuck app must not end the whole run
                    rec = dict(task=t, arm=arm, rep=rep, harness_error=repr(e)[:300])
                    print(json.dumps(rec), flush=True)
                    unstick(TASKS[t][0])
                    continue
                print(json.dumps(rec), flush=True)
                if "hit your" in rec.get("answer", "") and "limit" in rec.get("answer", ""):  # cut off by usage limit: don't record
                    sys.exit(f"aborting: usage limit hit ({rec['answer']})")
                ans = rec.get("answer", "")
                if ans.startswith("API error") and any(s in ans for s in ("RESOURCE_EXHAUSTED", "API_KEY", "PERMISSION_DENIED", "401", "403")):
                    # Gemini quota/key problem: not the agent's failure
                    sys.exit(f"aborting: Gemini API problem, nothing recorded ({ans})")
                with out.open("a") as f:
                    f.write(json.dumps(rec) + "\n")
    print(f"results: {out}", file=sys.stderr)

if __name__ == "__main__":
    main()
