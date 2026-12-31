#!/usr/bin/env python3
"""Generate publication-quality IEEE TCBB vector figures from verified TSV & JSON outputs."""
import json
from pathlib import Path
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

plt.rcParams.update({
    "font.family": "DejaVu Sans",
    "font.size": 8.5,
    "axes.titlesize": 9.5,
    "axes.labelsize": 8.5,
    "xtick.labelsize": 7.5,
    "ytick.labelsize": 7.5,
    "legend.fontsize": 7.5,
    "axes.spines.top": False,
    "axes.spines.right": False,
})

FIG_DIR = Path("results/figures")
FIG_DIR.mkdir(parents=True, exist_ok=True)

# --- FIG 1: Stacked Curated vs. Literature Complementarity by Predicate (Double-column width 7.16in) ---
edges = pd.read_csv("data/processed/edges_consolidated.tsv", sep="\t")
edges["layer"] = np.where(edges["sources"] == "LLM", "Literature (LLM)", "Curated DBs")
ct = edges.groupby(["predicate", "layer"]).size().unstack(fill_value=0)
ct["total"] = ct.sum(axis=1)
ct = ct.sort_values("total", ascending=True)

fig, ax = plt.subplots(figsize=(7.16, 3.3))
y = np.arange(len(ct))
ax.barh(y, ct["Curated DBs"], color="#2b6cb0", label="Curated databases (7,598; 48.6%)")
ax.barh(y, ct["Literature (LLM)"], left=ct["Curated DBs"], color="#dd6b20", label="LLM literature extraction (8,030; 51.4%)")
for i, (_, row) in enumerate(ct.iterrows()):
    ax.text(row["total"] + 80, i, f"{int(row['total']):,}", va="center", fontsize=7.5)
ax.set_yticks(y)
ax.set_yticklabels(ct.index)
ax.set_xlabel("Number of directed provenance-tracked edges")
ax.set_xlim(0, ct["total"].max() * 1.13)
ax.set_title("Predicate-Space Complementarity of Curated and Literature-Derived Layers in DietIBD-KG")
ax.legend(loc="lower right", frameon=True)
ax.grid(axis="x", linestyle="--", alpha=0.35)
fig.tight_layout()
fig.savefig(FIG_DIR / "fig2_layer_complementarity.pdf")
fig.savefig(FIG_DIR / "fig2_layer_complementarity.png", dpi=300)
plt.close(fig)

# --- FIG 2: DSP-KGE vs. Baselines across all 4 Evaluation Splits (RotatE, 5-seed Mean +/- SD) ---
SUITE_DIR = Path("results/tcbb_suite")
splits = ["random", "translational", "temporal", "temporal_inductive"]
split_labels = ["Random\n(n=1,423)", "Translational\n(Animal→Human)", "Temporal\n(2024+ Trans.)", "Temporal-Inductive\n(All 2024+)"]
variants = [
    ("1. ID-Baseline (no prov)", "ID-Baseline", "#718096"),
    ("2. Struct (+Prov)", "Struct (+Prov)", "#4299e1"),
    ("3. SapBERT-Res (+Prov)", "SapBERT-Res (+Prov)", "#ed8936"),
    ("5. DSP-KGE (lam=0.5)", "DSP-KGE (Ours)", "#2f855a"),
]

fig, axes = plt.subplots(1, 2, figsize=(7.16, 3.0))
x = np.arange(len(splits))
w = 0.19

for ax, (metric_key, sub_key, ylabel, title) in zip(
    axes,
    [
        ("mrr", "all", "All-Entity Filtered MRR", "(a) Link Prediction Accuracy (MRR)"),
        ("pda", "type", "Polarity Discrimination Accuracy", "(b) Directional Polarity Accuracy (PDA)"),
    ],
):
    for j, (vkey, vlabel, color) in enumerate(variants):
        means, sds = [], []
        for sp in splits:
            vals = [
                json.loads((SUITE_DIR / f"rotate_{sp}_seed{s}.json").read_text())["results"][vkey][sub_key][metric_key]
                for s in [42, 43, 44, 45, 46]
            ]
            means.append(np.mean(vals))
            sds.append(np.std(vals, ddof=1))
        offset = (j - 1.5) * w
        ax.bar(x + offset, means, width=w, yerr=sds, capsize=2, color=color, label=vlabel, error_kw={"lw": 0.8})
    ax.set_xticks(x)
    ax.set_xticklabels(split_labels)
    ax.set_ylabel(ylabel)
    ax.set_title(title)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    if metric_key == "pda":
        ax.axhline(0.5, color="#a0aec0", linestyle=":", lw=1.0)
        ax.set_ylim(0.45, 0.86)
    else:
        ax.set_ylim(0, 0.56)

handles, labels = axes[0].get_legend_handles_labels()
fig.legend(handles, labels, loc="upper center", ncol=4, frameon=False, bbox_to_anchor=(0.5, 1.02))
fig.tight_layout(rect=[0, 0, 1, 0.93])
fig.savefig(FIG_DIR / "fig3_dsp_evaluation.pdf")
fig.savefig(FIG_DIR / "fig3_dsp_evaluation.png", dpi=300)
plt.close(fig)

# --- FIG 3: Per-Predicate Translational Gains + Lambda Sensitivity (2-panel IEEE figure) ---
sens = json.loads(Path("results/sensitivity.json").read_text())
fig, axes = plt.subplots(1, 2, figsize=(7.16, 2.9))

# Panel A: Per-predicate delta MRR on Translational split
tr_runs = [json.loads((SUITE_DIR / f"rotate_translational_seed{s}.json").read_text())["results"] for s in [42, 43, 44, 45, 46]]
rels = sorted(tr_runs[0]["1. ID-Baseline (no prov)"]["type"]["per_rel_mrr"].keys())
deltas = []
for r in rels:
    b = np.mean([d["1. ID-Baseline (no prov)"]["type"]["per_rel_mrr"][r] for d in tr_runs])
    f = np.mean([d["5. DSP-KGE (lam=0.5)"]["type"]["per_rel_mrr"][r] for d in tr_runs])
    deltas.append((r, f - b))
deltas.sort(key=lambda t: t[1])
ax = axes[0]
y = np.arange(len(deltas))
ax.barh(y, [d[1] for d in deltas], color="#2f855a")
ax.set_yticks(y)
ax.set_yticklabels([d[0] for d in deltas], fontsize=7)
ax.set_xlabel("Δ Type-Filtered MRR (DSP-KGE − Baseline)")
ax.set_title("(a) Translational Gain by Predicate (Human Clinical)")
ax.grid(axis="x", linestyle="--", alpha=0.35)

# Panel B: Sensitivity to lambda
ax = axes[1]
lams = sorted([float(k) for k in sens["lambda"].keys()])
mrr_m = [np.mean(sens["lambda"][str(l)]["mrr"]) for l in lams]
mrr_s = [np.std(sens["lambda"][str(l)]["mrr"], ddof=1) for l in lams]
pda_m = [np.mean(sens["lambda"][str(l)]["pda"]) for l in lams]
pda_s = [np.std(sens["lambda"][str(l)]["pda"], ddof=1) for l in lams]
ax.errorbar(lams, mrr_m, yerr=mrr_s, marker="o", capsize=3, color="#2b6cb0", label="All-MRR")
ax.errorbar(lams, pda_m, yerr=pda_s, marker="s", capsize=3, color="#dd6b20", label="PDA")
ax.axvline(0.5, color="#718096", linestyle="--", lw=0.9, label="Default λ = 0.5")
ax.set_xlabel("Structural fusion weight λ (0 = SapBERT-Res, 1 = Struct)")
ax.set_ylabel("Score (3-seed Mean ± SD)")
ax.set_title("(b) Sensitivity to Dual-Space Fusion Weight λ")
ax.legend(loc="center right", frameon=True)
ax.grid(True, linestyle="--", alpha=0.35)

fig.tight_layout()
fig.savefig(FIG_DIR / "fig4_predicates_sensitivity.pdf")
fig.savefig(FIG_DIR / "fig4_predicates_sensitivity.png", dpi=300)
plt.close(fig)
print("Generated 3 IEEE vector figures in results/figures/")
