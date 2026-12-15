#!/usr/bin/env python3
"""Show what an agent did in each run: the commands it ran, in order, with output size.

  python3 bench/transcript.py bench/transcripts/mw-v3/*.jsonl
"""
import json, sys
from pathlib import Path

for f in sys.argv[1:]:
    calls, sizes, result = [], {}, None
    for line in Path(f).read_text().splitlines():
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if ev.get("type") == "assistant":
            for c in ev["message"].get("content", []):
                if c.get("type") == "tool_use":
                    calls.append((c["id"], c["name"], c["input"].get("command") or c["input"].get("file_path", "")))
        elif ev.get("type") == "user":
            for c in ev["message"].get("content", []) if isinstance(ev["message"].get("content"), list) else []:
                if c.get("type") == "tool_result":
                    body = c.get("content")
                    sizes[c["tool_use_id"]] = len(json.dumps(body))
        elif ev.get("type") == "result":
            result = ev
    print(f"== {Path(f).stem}  turns={result and result.get('num_turns')}  "
          f"cost=${(result or {}).get('total_cost_usd') or 0:.3f}")
    for i, (cid, name, arg) in enumerate(calls, 1):
        print(f"  {i:2}. [{sizes.get(cid, 0):>6} chars] {name}: {str(arg)[:150]}")
