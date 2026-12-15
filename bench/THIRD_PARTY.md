# Third-party benchmark material

## macOSWorld

`bench/mw.py` runs tasks from **macOSWorld: A Multilingual Interactive Benchmark for GUI Agents**
(Pei Yang, Hai Ci, Mike Zheng Shou; Show Lab, National University of Singapore; NeurIPS 2025).

- Paper: https://arxiv.org/abs/2506.04135
- Code and tasks: https://github.com/showlab/macosworld
- License: **Creative Commons Attribution-NonCommercial 4.0 International (CC BY-NC 4.0)**

This repository does not copy the task files. `bench/mw.py` reads them from a local clone of
macOSWorld at run time and identifies tasks by their IDs. The task instructions and grading
commands therefore stay under macOSWorld's license: **non-commercial use only**, with attribution.

### What we changed

- **Setup and cleanup.** macOSWorld starts each task from a prepared AWS macOS image. We run a
  subset on a regular Mac instead, so `bench/mw.py` adds its own per-task setup (open the app,
  reset its state) and cleanup (remove what the task created).
- **Adapted graders.** Two original grading commands cannot pass on current macOS (macOS 27):
  - `259bcb80` (Calculator, 160 × 9): the original reads `com.apple.calculator LastResultValue`,
    a preferences domain that no longer exists. The adapted grader reads the Calculator display.
  - `79520236` (Music, crossfade panel): the original looks for the checkbox inside a scroll area
    the panel no longer has. The adapted grader checks that the Playback panel with its
    Crossfade Songs checkbox is open.

  Results from these two tasks are marked `"adapted": true`. The original commands are quoted in
  comments next to the adapted ones in `bench/mw.py`.
- **Excluded tasks.** Tasks that need macOSWorld's prepared files, change system settings, or
  whose grader contradicts the task text were not used.

Numbers produced this way are **not** comparable to the official macOSWorld leaderboard.

## Other tools compared against

- agent-desktop (Vercel Labs), Apache-2.0, installed locally under `bench/tools/` (not committed).
- Peekaboo, MIT, installed via Homebrew (not committed).
