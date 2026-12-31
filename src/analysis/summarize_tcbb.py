#!/usr/bin/env python3
"""Aggregate 5-seed JSON results into IEEE TCBB Mean +/- SD tables with paired p-values."""
import json
from collections import defaultdict
from pathlib import Path
import numpy as np
from scipy import stats

OUT_DIR = Path("results/tcbb_suite")
MODELS = ["rotate", "transe", "distmult", "complex"]
SPLITS = ["random", "translational", "temporal", "temporal_inductive"]
SEEDS = [42, 43, 44, 45, 46]
VARIANTS = [
    "1. ID-Baseline (no prov)",
    "2. Struct (+Prov)",
    "3. SapBERT-Res (+Prov)",
    "4. Dual-Space (no prov)",
    "5. DSP-KGE (lam=0.5)",
]

def fmt(vals):
    return f"{np.mean(vals):.4f} ± {np.std(vals, ddof=1):.4f}"

def p_str(a, b):
    # Paired t-test across the 5 matched seeds
    t_stat, p_val = stats.ttest_rel(b, a)
    if np.isnan(p_val):
        return "n/a"
    stars = "***" if p_val < 0.001 else ("**" if p_val < 0.01 else ("*" if p_val < 0.05 else "ns"))
    return f"p={p_val:.4f} ({stars})"

summary_lines = []

for split in SPLITS:
    summary_lines.append(f"\n{'='*95}\nSPLIT: {split.upper()} (5-seed Mean ± SD)\n{'='*95}")
    summary_lines.append(
        f"{'Backbone':<9} | {'Variant':<25} | {'All-MRR':<17} | {'All-H@1':<17} | {'All-H@10':<17} | {'Type-MRR':<17} | {'PDA':<17}"
    )
    summary_lines.append("-" * 130)
    for model in MODELS:
        loaded = []
        for s in SEEDS:
            fp = OUT_DIR / f"{model}_{split}_seed{s}.json"
            if fp.exists():
                loaded.append(json.loads(fp.read_text())["results"])
        if len(loaded) < 2:
            continue

        base_mrr = [d[VARIANTS[0]]["all"]["mrr"] for d in loaded]
        base_pda = [d[VARIANTS[0]]["type"]["pda"] for d in loaded]

        for v in VARIANTS:
            amrr = [d[v]["all"]["mrr"] for d in loaded]
            ah1  = [d[v]["all"]["hits1"] for d in loaded]
            ah10 = [d[v]["all"]["hits10"] for d in loaded]
            tmrr = [d[v]["type"]["mrr"] for d in loaded]
            pda  = [d[v]["type"]["pda"] for d in loaded]
            extra = ""
            if v == VARIANTS[-1]:
                extra = f"  [vs Base: MRR {p_str(base_mrr, amrr)}, PDA {p_str(base_pda, pda)}]"
            summary_lines.append(
                f"{model:<9} | {v:<25} | {fmt(amrr):<17} | {fmt(ah1):<17} | {fmt(ah10):<17} | {fmt(tmrr):<17} | {fmt(pda):<17}{extra}"
            )
        summary_lines.append("-" * 130)

# Per-predicate Type-Filtered MRR breakdown for RotatE (ID-Baseline vs DSP-KGE) on Random & Translational
summary_lines.append(f"\n{'='*95}\nPER-PREDICATE TYPE-FILTERED MRR (RotatE, 5-seed Mean ± SD)\n{'='*95}")
for split in ["random", "translational", "temporal_inductive"]:
    loaded = [json.loads((OUT_DIR / f"rotate_{split}_seed{s}.json").read_text())["results"] for s in SEEDS if (OUT_DIR / f"rotate_{split}_seed{s}.json").exists()]
    if len(loaded) < 2:
        continue
    summary_lines.append(f"\n--- {split.upper()} ---")
    rels = sorted(loaded[0][VARIANTS[0]]["type"]["per_rel_mrr"].keys())
    for r in rels:
        b = [d[VARIANTS[0]]["type"]["per_rel_mrr"][r] for d in loaded if r in d[VARIANTS[0]]["type"]["per_rel_mrr"]]
        f_ = [d[VARIANTS[-1]]["type"]["per_rel_mrr"][r] for d in loaded if r in d[VARIANTS[-1]]["type"]["per_rel_mrr"]]
        if len(b) >= 2 and len(f_) >= 2:
            delta = np.mean(f_) - np.mean(b)
            summary_lines.append(f"  {r:<28s} | Base: {fmt(b)} | DSP-KGE: {fmt(f_)} | Δ={delta:+.4f}")

text = "\n".join(summary_lines)
Path("results/tcbb_summary.txt").write_text(text)
print(text)
