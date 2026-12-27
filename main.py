#!/usr/bin/env python3
"""Entrypoint the grader runs (Python 3.13, no network, no secrets).

The race itself is traded live during NYSE sessions by live.py
(strategy in bot.py); the graded run only has to hand over the bind
receipt: copy PREDICTED.json from the repository root to
/output/PREDICTED.json.
"""
import os, shutil, sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    src = os.path.join(HERE, "PREDICTED.json")
    out_dir = os.environ.get("OUTPUT_DIR", "/output")
    if not os.path.exists(src):
        print("PREDICTED.json missing at repository root; "
              "run live.py --bind-only in a live session first",
              file=sys.stderr)
        return 0
    try:
        os.makedirs(out_dir, exist_ok=True)
        dst = os.path.join(out_dir, "PREDICTED.json")
        shutil.copyfile(src, dst)
    except OSError as e:
        # Fallback for local runs where /output is not writable.
        dst = os.path.join(HERE, "output", "PREDICTED.json")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
        print(f"/output not writable ({e}); wrote {dst}")
        return 0
    print(f"copied PREDICTED.json -> {dst}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
