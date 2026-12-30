#!/usr/bin/env python3
"""Summarize bench results: python3 bench/summarize.py bench/results/run-*.jsonl"""
import json, sys
from collections import defaultdict
from statistics import mean

rows = [json.loads(l) for f in sys.argv[1:] for l in open(f) if l.strip()]
by = defaultdict(list)
for r in rows:
    by[(r["task"], r["arm"])].append(r)
    by[("ALL", r["arm"])].append(r)

def fmt(rs):
    ok = sum(r["success"] for r in rs)
    m = lambda k: mean((r.get(k) or 0) for r in rs)
    return (f"{ok}/{len(rs)}", f"{m('wall_s'):.0f}s", f"{m('turns'):.1f}",
            f"{m('input_tokens')/1000:.1f}k", f"{m('output_tokens')/1000:.1f}k", f"${m('cost_usd'):.3f}")

hdr = ("task", "arm", "success", "time", "turns", "input tok", "output tok", "cost")
print("| " + " | ".join(hdr) + " |\n|" + "---|" * len(hdr))
tasks = sorted({t for t, _ in by if t != "ALL"}) + ["ALL"]
for t in tasks:
    for arm in ("screenshot", "peekaboo", "agent-desktop", "dom", "dom2", "dom3"):
        if (t, arm) in by:
            print("| " + " | ".join((t, arm) + fmt(by[(t, arm)])) + " |")
