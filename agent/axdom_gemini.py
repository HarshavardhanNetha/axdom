#!/usr/bin/env python3
"""A Mac assistant: plain-language requests, done in native apps by Gemini through axdom.

  export GEMINI_API_KEY=...            # never committed, never passed on the command line
  .venv/bin/python agent/axdom_gemini.py "In Notes, make a note called Groceries with milk and eggs"

Gemini calls axdom's commands as functions (snapshot, menu, click, type, select, read, key, ...)
until the task is done. Nothing but text leaves the machine: the model sees the accessibility
DOM, not the screen.

--mode shot swaps the DOM for screenshot + coordinates (the classic computer-use loop) with the
same model and loop, so bench/mw.py can compare the two approaches on equal terms.

Safety: axdom refuses to send keystrokes unless the target app is really frontmost. On top of
that, when run interactively the assistant asks before clicks on destructive or outgoing
controls (Delete, Send, Quit, ...) and before keys like cmd+delete. --yes skips the questions
(benchmark use).
"""
import argparse, datetime, json, os, re, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = "gemini-3.8-flash"

# USD per 1M tokens: (input, output incl. thinking, cached input), from aistudio.google.com/docs/pricing
# (checked 2026-12-15). 3.8/3.6 Flash have an introductory rate that doubles on 2027-01-01.
PRICES = {
    "gemini-3.8-flash": [("2027-01-01", (1.50, 7.50, 0.15)), ("", (0.75, 3.75, 0.075))],
    "gemini-3.6-flash": [("2027-01-01", (1.50, 7.50, 0.15)), ("", (0.75, 3.75, 0.075))],
    "gemini-3.5-flash-lite": [("", (0.30, 2.50, 0.03))],
    "gemini-4-hydrogen": [("", (1.50, 7.50, 0.075))],
    "gemini-4-neon": [("", (3.00, 15.00, 0.15))],
    "gemini-4-carbon": [("", (4.00, 20.00, 0.20))],
}

def price(model):
    today = datetime.date.today().isoformat()
    for since, p in PRICES.get(model, []):
        if today >= since:
            return p
    return None

# ---------------------------------------------------------------- tools

def S(props, required=()):
    return {"type": "object", "properties": props, "required": list(required)}

STR, INT, BOOL = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
def d(schema, text): return dict(schema, description=text)

APP = d(STR, "App name as shown in the menu bar, e.g. Notes, Reminders, Keynote.")
COMMON_TOOLS = {
    "list_apps": ("Lists running apps (the active one is marked).", S({})),
    "open_app": ("Opens or switches to an app.", S({"app": APP}, ["app"])),
}
DOM_TOOLS = {
    "snapshot": ("Prints the app's UI as a compact DOM. Interactive elements carry ref=N. Lists show at most `rows` rows (default 40).",
                 S({"app": APP, "rows": d(INT, "Max rows per list.")}, ["app"])),
    "menu": ("Without `menu`: lists the menu bar's menus. With `menu`: prints that menu with refs you can click (no need to open it first).",
             S({"app": APP, "menu": d(STR, "Menu name, e.g. File, Format.")}, ["app"])),
    "click": ("Clicks element ref (rows get selected, buttons pressed).", S({"ref": INT}, ["ref"])),
    "set": ("Replaces the whole value of element ref (text fields, sliders).", S({"ref": INT, "value": STR}, ["ref", "value"])),
    "type": ("Inserts text. With ref: into element ref (at its end, or at the caret if it is focused). Without ref: into the focused element. "
             "Newlines and tabs in text are kept. keys=true types with real keystrokes so the app reacts as you type: a title style on a new "
             "document's first line, '- ' starting a list, Tab moving between table cells, autocomplete.",
             S({"text": STR, "ref": INT, "keys": BOOL, "at": d(STR, "'end' or 'caret'; overrides where text goes.")}, ["text"])),
    "select": ("Selects `text` inside element ref (then format it, e.g. via a menu), or with at='start'/'end' places the caret there.",
               S({"ref": INT, "text": STR, "nth": d(INT, "Which occurrence of text, default 1."), "at": d(STR, "'start' or 'end'.")}, ["ref"])),
    "read": ("Prints the full text of element ref (snapshots shorten long text).", S({"ref": INT}, ["ref"])),
    "key": ("Presses one or more keys in order, space-separated: 'cmd+n', 'tab tab return', 'cmd+a delete'. Goes to the app of the last snapshot unless app is given.",
            S({"keys": STR, "app": APP}, ["keys"])),
}
SHOT_TOOLS = {
    "screenshot": ("Brings the app to the front and returns a screenshot of the whole screen.", S({"app": APP}, ["app"])),
    # Gemini points on a normalized 0-1000 grid (its documented spatial convention); we scale to pixels.
    "mouse_click": ("Clicks at (x, y) in the last screenshot, on a 0-1000 grid: (0, 0) is the top-left corner, (1000, 1000) the bottom-right.",
                    S({"x": INT, "y": INT}, ["x", "y"])),
    "type": ("Types text into the focused element of the app with real keystrokes. Newlines and tabs are kept.", S({"text": STR, "app": APP}, ["text", "app"])),
    "key": ("Presses one or more keys in order, space-separated: 'cmd+n', 'tab tab return', 'cmd+a delete'.", S({"keys": STR, "app": APP}, ["keys", "app"])),
}

DONE = "When the task is finished, reply with a one-line summary, or exactly the answer if the task asks a question. Do not ask the user follow-up questions; do your best with what you see."
SYSTEM = {
    "dom": f"""You operate native macOS apps for the user through axdom, which shows an app's accessibility tree as a compact DOM.
Start with `snapshot` of the app. Act by ref. Every action returns only what changed in the UI (- gone, + new); refs not mentioned are unchanged and still valid.
Menus are cheap: `menu` with a menu name gives clickable items without opening the menu. Prefer a menu item or a button over a keyboard shortcut when both exist.
{DONE}""",
    "shot": f"""You operate native macOS apps for the user by looking at screenshots and clicking coordinates.
Take a screenshot whenever you need to see the result of an action. {DONE}""",
}

RISKY_LABEL = re.compile(r"\b(delete|remove|erase|send|empty trash|discard|don.t save|quit|sign out|log out|purchase|buy|pay|unsubscribe|format)\b", re.I)
RISKY_KEY = re.compile(r"cmd\+(delete|backspace|q)\b|cmd\+shift\+delete", re.I)

class Desktop:
    """Runs axdom with argument lists (no shell) and remembers what each ref looked like."""

    def __init__(self, mode, axdom, ask, workdir):
        self.mode, self.ask, self.workdir = mode, ask, Path(workdir).resolve()
        self.axdom = str(Path(axdom).resolve())  # runs with cwd=workdir, so a relative path would break
        self.lines = {}  # ref -> last DOM line seen for it, for the risky-action check
        self.shots = 0

    def run(self, *argv, timeout=60):
        p = subprocess.run([self.axdom, *map(str, argv)], capture_output=True, text=True, timeout=timeout, cwd=self.workdir)
        out = (p.stdout + (("\n" + p.stderr) if p.stderr.strip() else "")).strip()
        for line in out.splitlines():
            for m in re.finditer(r"ref=(\d+)", line):
                self.lines[m.group(1)] = line.strip()
        return out or ("ok" if p.returncode == 0 else f"failed (exit {p.returncode})")

    def confirm(self, what):
        if not self.ask:
            return True
        try:
            with open("/dev/tty") as tty:
                print(f"\n  ⚠ about to {what}. Allow? [y/N] ", end="", file=sys.stderr, flush=True)
                return tty.readline().strip().lower() in ("y", "yes")
        except OSError:
            return False

    def call(self, name, a):
        """Returns (text, image_bytes_or_None)."""
        if name == "list_apps":
            return self.run("apps"), None
        if name == "open_app":
            if self.mode == "shot":  # no axdom (no accessibility output) in the screenshot arm
                p = subprocess.run(["/usr/bin/open", "-a", a["app"]], capture_output=True, text=True)
                return (f"{a['app']} is open." if p.returncode == 0 else f"could not open {a['app']}"), None
            return self.run("open", a["app"]), None
        if name == "key":
            if RISKY_KEY.search(a["keys"]) and not self.confirm(f"press {a['keys']}"):
                return "The user declined this action.", None
            app = ["--app", a["app"]] if a.get("app") else []
            if self.mode == "shot":  # no DOM diff in the screenshot arm; v0.1 takes one combo per call
                outs = [self.run("key", k, *app, "--no-snap") for k in a["keys"].split()]
                return "; ".join(o for o in outs if o != "ok") or "ok", None
            return self.run("key", a["keys"], *app), None
        if self.mode == "dom":
            if name == "snapshot":
                return self.run("snapshot", a["app"], *(["--rows", a["rows"]] if a.get("rows") else [])), None
            if name == "menu":
                return self.run("menu", a["app"], *([a["menu"]] if a.get("menu") else [])), None
            if name == "click":
                line = self.lines.get(str(a["ref"]), "")
                if RISKY_LABEL.search(line) and not self.confirm(f"click {line}"):
                    return "The user declined this action.", None
                return self.run("click", a["ref"]), None
            if name == "set":
                return self.run("set", a["ref"], a["value"]), None
            if name == "type":
                extra = (["--ref", a["ref"]] if a.get("ref") is not None else []) + (["--keys"] if a.get("keys") else []) + \
                        (["--at", a["at"]] if a.get("at") else [])
                return self.run("type", a["text"], *extra), None
            if name == "select":
                extra = [a["text"]] if a.get("text") else ["--at", a.get("at") or "end"]
                return self.run("select", a["ref"], *extra, *(["--nth", a["nth"]] if a.get("nth") else [])), None
            if name == "read":
                return self.run("read", a["ref"]), None
        else:
            if name == "screenshot":
                self.shots += 1
                f = self.workdir / f"shot-{self.shots:02d}.png"
                out = self.run("shot", a["app"], f)
                m = re.search(r"(\d+)x(\d+) px", out)
                self.size = (int(m.group(1)), int(m.group(2))) if m else (1280, 832)
                return "screenshot attached", (f.read_bytes() if f.exists() else None)
            if name == "mouse_click":
                w, h = getattr(self, "size", (1280, 832))
                x, y = round(a["x"] / 1000 * w), round(a["y"] / 1000 * h)
                self.run("mouse", x, y)
                return f"clicked at ({a['x']}, {a['y']})", None
            if name == "type":
                return self.run("type", a["text"], "--app", a["app"], "--no-snap"), None
        return f"unknown tool {name}", None

# ---------------------------------------------------------------- loop

def agent(task, mode="dom", model=DEFAULT_MODEL, app=None, max_steps=30, ask=True, axdom=None,
          workdir=".", thinking=None, log=print):
    from google import genai
    from google.genai import types, errors

    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not key:
        raise SystemExit("Set GEMINI_API_KEY in your environment (e.g. in ~/.zshrc); it is never read from arguments or files here.")
    client = genai.Client(api_key=key)
    desk = Desktop(mode, axdom or str(ROOT / "bin/axdom"), ask, workdir)
    # shot mode: screenshot, mouse, type, key and open_app only (like the Claude screenshot arm, no app list)
    tools = dict(COMMON_TOOLS, **DOM_TOOLS) if mode == "dom" else dict(open_app=COMMON_TOOLS["open_app"], **SHOT_TOOLS)
    decls = [types.FunctionDeclaration(name=n, description=desc, parameters_json_schema=schema) for n, (desc, schema) in tools.items()]
    system = SYSTEM[mode] + (f"\nThe target app is {app}; it is already open." if app else "")
    config = types.GenerateContentConfig(
        system_instruction=system, tools=[types.Tool(function_declarations=decls)],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        thinking_config=types.ThinkingConfig(thinking_level=thinking) if thinking else None)

    contents = [types.Content(role="user", parts=[types.Part.from_text(text=task)])]
    usage = dict(prompt=0, cached=0, output=0, thoughts=0)
    steps, answer, error, turns = [], "", False, 0
    t0 = time.time()
    for turns in range(1, max_steps + 1):
        for attempt in range(5):
            try:
                resp = client.models.generate_content(model=model, contents=contents, config=config)
                break
            except errors.APIError as e:
                if getattr(e, "code", None) in (429, 500, 503) and attempt < 4 and "quota" not in str(e).lower():
                    time.sleep(2 ** attempt * 2); continue
                return dict(result=f"API error: {e}"[:500], is_error=True, turns=turns, usage=usage, model=model, mode=mode,
                            steps=steps, wall_s=round(time.time() - t0, 1), cost_usd=cost(model, usage))
        u = resp.usage_metadata
        if u:
            usage["prompt"] += u.prompt_token_count or 0
            usage["cached"] += u.cached_content_token_count or 0
            usage["output"] += u.candidates_token_count or 0
            usage["thoughts"] += u.thoughts_token_count or 0
        cand = resp.candidates[0] if resp.candidates else None
        if not cand or not cand.content or not cand.content.parts:
            answer, error = f"no response (finish_reason={getattr(cand, 'finish_reason', None)})", True
            break
        contents.append(cand.content)  # keeps thought signatures, which Gemini needs on the next turn
        calls = [p.function_call for p in cand.content.parts if p.function_call]
        if not calls:
            answer = "".join(p.text or "" for p in cand.content.parts if not p.thought).strip()
            break
        replies = []
        for fc in calls:
            args = dict(fc.args or {})
            log(f"→ {fc.name} {json.dumps(args, ensure_ascii=False)[:160]}")
            ts = time.time()
            try:
                text, image = desk.call(fc.name, args)
            except subprocess.TimeoutExpired:
                text, image = "axdom timed out (the app may be busy); try again or take a new snapshot.", None
            except (KeyError, ValueError) as e:
                text, image = f"bad arguments: {e}", None
            steps.append(dict(tool=fc.name, args=args, ms=round((time.time() - ts) * 1000), out=text[:2000]))
            log("  " + text.replace("\n", "\n  ")[:1200])
            parts = [types.FunctionResponsePart.from_bytes(data=image, mime_type="image/png")] if image else None
            replies.append(types.Part.from_function_response(name=fc.name, response={"output": text}, parts=parts, id=fc.id))
        contents.append(types.Content(role="user", parts=replies))
    else:
        answer, error = f"stopped after {max_steps} steps", True
    return dict(result=answer, is_error=error, turns=turns, usage=usage, model=model, mode=mode, steps=steps,
                wall_s=round(time.time() - t0, 1), cost_usd=cost(model, usage))

def cost(model, u):
    p = price(model)
    if not p:
        return None
    pin, pout, pcache = p
    return round(((u["prompt"] - u["cached"]) * pin + u["cached"] * pcache + (u["output"] + u["thoughts"]) * pout) / 1e6, 6)

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("task", nargs="?", help="what to do, in plain language (omit for an interactive prompt)")
    ap.add_argument("--mode", choices=["dom", "shot"], default="dom")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--app", help="target app, if already known and open")
    ap.add_argument("--max-steps", type=int, default=30)
    ap.add_argument("--thinking", choices=["minimal", "low", "medium", "high"], help="Gemini thinking level (model default if omitted)")
    ap.add_argument("--axdom", help="axdom binary (default bin/axdom)")
    ap.add_argument("--workdir", default=".", help="where screenshots go in --mode shot")
    ap.add_argument("--yes", action="store_true", help="don't ask before destructive/outgoing actions")
    ap.add_argument("--json", action="store_true", help="print one JSON result line on stdout (steps and usage included)")
    ap.add_argument("--quiet", action="store_true", help="don't print steps")
    a = ap.parse_args()

    log = (lambda *_: None) if a.quiet else (lambda s: print(s, file=sys.stderr, flush=True))
    while True:
        task = a.task or input("\nWhat should I do? (empty to quit) ").strip()
        if not task:
            break
        r = agent(task, a.mode, a.model, a.app, a.max_steps, ask=not a.yes and sys.stdin.isatty(), axdom=a.axdom,
                  workdir=a.workdir, thinking=a.thinking, log=log)
        if a.json:
            print(json.dumps(r, ensure_ascii=False), flush=True)
        else:
            u = r["usage"]
            print(r["result"])
            log(f"[{r['turns']} turns, {r['wall_s']}s, {u['prompt']:,} in / {u['output'] + u['thoughts']:,} out tokens"
                + (f", ${r['cost_usd']:.4f}" if r["cost_usd"] is not None else "") + "]")
        if a.task:
            break

if __name__ == "__main__":
    main()
