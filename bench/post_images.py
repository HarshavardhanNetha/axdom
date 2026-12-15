#!/usr/bin/env python3
"""Render post images (tables and charts) from docs/results.html with headless Chromium.

  .venv/bin/python bench/post_images.py [--chromium PATH] [--out docs/post]

Uses the page's capture mode (?only=<block>), renders at 2x, and trims the empty margin.
Needs Pillow (in the project venv).
"""
import argparse, glob, os, subprocess, tempfile, time
from pathlib import Path
from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parent.parent
BLOCKS = ["held-charts", "held-table", "r1-charts", "r1-table"]

def find_chromium():
    hits = sorted(glob.glob(str(Path.home() / "Library/Caches/ms-playwright/chromium-*/chrome-mac/Chromium.app/Contents/MacOS/Chromium")))
    return hits[-1] if hits else None

def trim(path, pad=36):
    im = Image.open(path).convert("RGB")
    bg = Image.new("RGB", im.size, im.getpixel((2, 2)))
    box = ImageChops.difference(im, bg).getbbox()
    if box:
        l, t, r, b = box
        im = im.crop((max(l - pad, 0), max(t - pad, 0), min(r + pad, im.width), min(b + pad, im.height)))
    im.save(path, optimize=True)
    return im.size

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chromium", default=find_chromium())
    ap.add_argument("--out", default=str(ROOT / "docs" / "post"))
    ap.add_argument("--theme", default="light", choices=["light", "dark"])
    a = ap.parse_args()
    if not a.chromium:
        raise SystemExit("no Chromium found; pass --chromium")
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    page = (ROOT / "docs" / "results.html").as_uri()
    with tempfile.TemporaryDirectory() as prof:
        for b in BLOCKS:
            f = out / f"{b}{'-dark' if a.theme == 'dark' else ''}.png"
            args = [a.chromium, "--headless=new", "--use-mock-keychain", "--password-store=basic", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--disable-extensions",
                    "--hide-scrollbars", f"--user-data-dir={prof}", "--force-device-scale-factor=2",
                    "--window-size=1100,1500", "--virtual-time-budget=2000", f"--screenshot={f}"]
            if f.exists():
                f.unlink()
            # headless Chromium on macOS writes the screenshot but may not exit: wait for the file, then stop it
            proc = subprocess.Popen(args + [f"{page}?only={b}&theme={a.theme}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(60):
                if f.exists() and f.stat().st_size > 0:
                    time.sleep(1); break
                time.sleep(0.5)
            proc.kill(); proc.wait()
            print(f, trim(f) if f.exists() else "FAILED")

if __name__ == "__main__":
    main()
