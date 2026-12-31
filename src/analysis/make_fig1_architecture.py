#!/usr/bin/env python3
"""Generate IEEE two-column vector Fig. 1: DietIBD-KG Schema & DSP-KGE Framework."""
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 8.0})

fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.16, 3.05), gridspec_kw={"width_ratios": [1.08, 1.0]})
for ax in (ax1, ax2):
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 10)
    ax.axis("off")

def box(ax, x, y, w, h, text, fc, ec, tc="#1a202c", fs=7.5, bold=True):
    p = FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.18,rounding_size=0.25",
                       facecolor=fc, edgecolor=ec, linewidth=1.2)
    ax.add_patch(p)
    ax.text(x + w/2, y + h/2, text, ha="center", va="center",
            fontsize=fs, fontweight="bold" if bold else "normal", color=tc)

def arrow(ax, x1, y1, x2, y2, rad=0.0, ls="-", color="#2d3748", lw=1.1):
    ax.annotate("", xy=(x2, y2), xytext=(x1, y1),
                arrowprops=dict(arrowstyle="-|>", color=color, lw=lw, linestyle=ls,
                                connectionstyle=f"arc3,rad={rad}", shrinkA=2, shrinkB=2))

# --- Panel (a): DietIBD-KG Typed Schema ---
ax1.set_title("(a) DietIBD-KG Typed Schema (3,950 Entities, 15,628 Edges)", fontsize=8.5, fontweight="bold", pad=4)

box(ax1, 0.3, 4.1, 2.1, 1.7, "Food\n(1,835)", "#fefcbf", "#b7791f")
box(ax1, 3.8, 7.6, 2.4, 1.7, "Microbe\n(1,024)", "#c6f6d5", "#276749")
box(ax1, 3.8, 0.7, 2.4, 1.7, "Bioactive\n(837)", "#bee3f8", "#2b6cb0")
box(ax1, 7.4, 4.1, 2.4, 1.7, "IBD_Outcome\n(254)", "#e9d8fd", "#553c9a")

# Food -> Bioactive
arrow(ax1, 1.5, 4.0, 3.7, 1.8, rad=0.18)
ax1.text(1.4, 2.0, "CONTAINS (7,055)\nHIGH/LOW FODMAP† (86)", fontsize=6.2, ha="center", color="#2d3748")

# Food -> Microbe
arrow(ax1, 1.5, 5.9, 3.7, 8.2, rad=-0.18)
ax1.text(1.5, 7.8, "MODULATES_CLUSTER† (11)\nINC/DEC_ABUNDANCE*", fontsize=6.2, ha="center", color="#2d3748")

# Microbe -> Bioactive
arrow(ax1, 5.0, 7.5, 5.0, 2.5, rad=0.0)
ax1.text(5.15, 5.0, "PRODUCES\n(646)", fontsize=6.3, ha="left", va="center", color="#2d3748")

# Bioactive -> Microbe (modulation)
arrow(ax1, 4.4, 2.5, 4.4, 7.5, rad=0.0, ls="--", color="#4a5568")
ax1.text(4.25, 5.0, "INC/DEC\nABUND.*\n(3,001)", fontsize=6.0, ha="right", va="center", color="#4a5568")

# Microbe -> IBD_Outcome
arrow(ax1, 6.3, 8.2, 8.5, 5.9, rad=-0.18)
ax1.text(8.4, 7.8, "INCREASED_IN (1,179)\nDECREASED_IN (1,197)", fontsize=6.2, ha="center", color="#2d3748")

# Bioactive/Food -> IBD_Outcome
arrow(ax1, 6.3, 1.8, 8.5, 4.0, rad=0.18)
ax1.text(8.3, 2.0, "INC/DEC_MARKER*\n(2,453)", fontsize=6.2, ha="center", color="#2d3748")

ax1.text(0.2, 0.05, "† Curated only; * Food, Bioactive, or Microbe subject. 186 polar conflict pairs.", fontsize=5.8, color="#4a5568")

# --- Panel (b): DSP-KGE Dual-Space Framework ---
ax2.set_title("(b) DSP-KGE Dual-Space Provenance-Calibrated Architecture", fontsize=8.5, fontweight="bold", pad=4)

box(ax2, 0.3, 7.9, 9.4, 1.5, "Attributed Multigraph G: Curated (48.6%) + LLM PubMed (51.4%)\nNoisy-OR Support S(τ) + Conflict Attenuation + Per-Relation Norm → w̃(τ)", "#edf2f7", "#4a5568", fs=6.7)

# Left branch: Structural
box(ax2, 0.3, 4.8, 4.3, 2.0, "Channel 1: Structural KGE\ne_v^(1) = e_v^ID  (Trained w/ w̃(τ))\nHigh Hits@1 on seen nodes", "#ebf8ff", "#2b6cb0", fs=6.6)

# Right branch: Semantic Residual
box(ax2, 5.4, 4.8, 4.3, 2.0, "Channel 2: SapBERT-Res KGE\ne_v^(2) = W·x_v^SapBERT + e_v^res\nInductive (unseen nodes: e_v^res=0)", "#fffaf0", "#dd6b20", fs=6.6)

arrow(ax2, 2.5, 7.8, 2.5, 6.9)
arrow(ax2, 7.5, 7.8, 7.5, 6.9)

# Fusion box
box(ax2, 1.0, 2.1, 8.0, 1.7, "Per-Query Unit-Variance Score Fusion (λ = 0.5)\nf_DSP = λ·z(f_struct) + (1−λ)·z(f_sem)  if seen;\nAutomatic Inductive Fallback (λ = 0) if deg_train = 0", "#f0fff4", "#2f855a", fs=6.6)

arrow(ax2, 2.5, 4.7, 3.8, 3.9)
arrow(ax2, 7.5, 4.7, 6.2, 3.9)

# Downstream outputs
box(ax2, 0.5, 0.2, 9.0, 1.15, "Link Prediction (Random / Translational / Temporal / Inductive)\n& Signed 3-Hop Mechanistic Discovery (Food → Bioactive → Microbe → IBD)", "#faf5ff", "#6b46c1", fs=6.5)
arrow(ax2, 5.0, 2.0, 5.0, 1.45)

fig.tight_layout(w_pad=1.0)
fig.savefig("results/figures/fig1_architecture.pdf")
fig.savefig("results/figures/fig1_architecture.png", dpi=300)
plt.close(fig)
print("Generated results/figures/fig1_architecture.pdf")
