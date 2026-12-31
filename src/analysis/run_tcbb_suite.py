#!/usr/bin/env python3
"""Run the full 4-backbone x 4-split x 5-seed DSP-KGE benchmark suite for IEEE TCBB."""
import subprocess
import sys
import time
from pathlib import Path

MODELS = ["rotate", "transe", "distmult", "complex"]
SPLITS = ["random", "translational", "temporal", "temporal_inductive"]
SEEDS = [42, 43, 44, 45, 46]
OUT_DIR = Path("results/tcbb_suite")
OUT_DIR.mkdir(parents=True, exist_ok=True)

jobs = [(m, s, seed) for s in SPLITS for m in MODELS for seed in SEEDS]
t0 = time.time()
done = 0

for idx, (model, split, seed) in enumerate(jobs, 1):
    out_json = OUT_DIR / f"{model}_{split}_seed{seed}.json"
    if out_json.exists():
        done += 1
        continue
    cmd = [
        sys.executable, "src/analysis/dsp_kge.py",
        "--model", model,
        "--split", split,
        "--seed", str(seed),
        "--lam", "0.5",
        "--out_json", str(out_json),
    ]
    print(f"\n[{idx}/{len(jobs)}] Running {model} | {split} | seed={seed} (elapsed {(time.time()-t0)/60:.1f}m)")
    subprocess.run(cmd, check=True)
    done += 1

print(f"\nCompleted {done}/{len(jobs)} runs in {(time.time()-t0)/60:.1f} minutes.")
