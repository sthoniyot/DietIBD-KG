#!/usr/bin/env python3
"""Sensitivity analysis for fusion weight lambda and animal reliability prior alpha_animal."""
import json
from pathlib import Path
import numpy as np
import torch

from dsp_kge import (
    ChannelKGE,
    compute_train_weights,
    estimate_score_stats,
    evaluate_dual,
    load_graph,
    make_splits,
    train_channel,
)

class BaseArgs:
    nodes = "data/processed/nodes_consolidated.tsv"
    edges = "data/processed/edges_consolidated.tsv"
    pmid_years = "data/processed/pmid_years.tsv"
    sapbert = "data/processed/sapbert_node_emb.pt"
    model = "rotate"
    split = "translational"
    temporal_cutoff = 2024
    dim = 256
    gamma = 9.0
    epochs = 200
    batch_size = 256
    lr = 1e-3
    num_neg = 50
    adv_temp = 1.0
    reg_n3 = 1e-3
    gamma_c = 1.0
    animal_alpha = 0.55
    text_dropout = 0.15
    struct_reg = 1e-4
    eval_every = 25
    seed = 42

device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
SEEDS = [42, 43, 44]

# Part A: Fusion weight lambda sweep (train once per seed, evaluate across 5 lambdas!)
lam_grid = [0.0, 0.25, 0.50, 0.75, 1.0]
lam_res = {l: {"mrr": [], "tmrr": [], "pda": []} for l in lam_grid}

for seed in SEEDS:
    args = BaseArgs(); args.seed = seed
    graph = load_graph(args.nodes, args.edges, args.pmid_years, args.sapbert, 0.55)
    tr, va, te = make_splits(graph, "translational", 2024, seed)
    all_set = set(graph["S_score"].keys())
    W = compute_train_weights(tr, graph, 1.0)
    deg = np.zeros(graph["num_entities"], dtype=np.float32)
    for h, _, t in tr:
        deg[h] += 1; deg[t] += 1
    deg_t = torch.tensor(deg, device=device)

    ms = train_channel(ChannelKGE("rotate", graph["num_entities"], graph["num_relations"], 256, 9.0, None).to(device), tr, va, all_set, graph, W, True, args, device, 0)
    mm = train_channel(ChannelKGE("rotate", graph["num_entities"], graph["num_relations"], 256, 9.0, graph["text_emb"], 0.15).to(device), tr, va, all_set, graph, W, True, args, device, 100)
    sts = estimate_score_stats(ms, tr, graph["num_entities"], device, seed)
    stm = estimate_score_stats(mm, tr, graph["num_entities"], device, seed)

    for l in lam_grid:
        ra = evaluate_dual(ms if l > 0 else None, mm if l < 1 else None, te, all_set, graph, deg_t, sts, stm, l, device, False)
        rt = evaluate_dual(ms if l > 0 else None, mm if l < 1 else None, te, all_set, graph, deg_t, sts, stm, l, device, True)
        lam_res[l]["mrr"].append(ra["mrr"])
        lam_res[l]["tmrr"].append(rt["mrr"])
        lam_res[l]["pda"].append(rt["pda"])

print("=== SENSITIVITY A: Fusion Weight lambda (RotatE, Translational, 3-seed Mean +/- SD) ===")
for l in lam_grid:
    r = lam_res[l]
    print(f"  lambda={l:.2f} | All-MRR={np.mean(r['mrr']):.4f}±{np.std(r['mrr'],ddof=1):.4f} | Type-MRR={np.mean(r['tmrr']):.4f}±{np.std(r['tmrr'],ddof=1):.4f} | PDA={np.mean(r['pda']):.4f}±{np.std(r['pda'],ddof=1):.4f}")

# Part B: Animal reliability prior alpha_animal sweep (at lambda=0.50)
alpha_grid = [0.30, 0.55, 0.80, 1.00]
alpha_res = {a: {"mrr": [], "tmrr": [], "pda": []} for a in alpha_grid}

for a in alpha_grid:
    for seed in SEEDS:
        args = BaseArgs(); args.seed = seed; args.animal_alpha = a
        graph = load_graph(args.nodes, args.edges, args.pmid_years, args.sapbert, a)
        tr, va, te = make_splits(graph, "translational", 2024, seed)
        all_set = set(graph["S_score"].keys())
        W = compute_train_weights(tr, graph, 1.0)
        deg = np.zeros(graph["num_entities"], dtype=np.float32)
        for h, _, t in tr:
            deg[h] += 1; deg[t] += 1
        deg_t = torch.tensor(deg, device=device)

        ms = train_channel(ChannelKGE("rotate", graph["num_entities"], graph["num_relations"], 256, 9.0, None).to(device), tr, va, all_set, graph, W, True, args, device, 0)
        mm = train_channel(ChannelKGE("rotate", graph["num_entities"], graph["num_relations"], 256, 9.0, graph["text_emb"], 0.15).to(device), tr, va, all_set, graph, W, True, args, device, 100)
        sts = estimate_score_stats(ms, tr, graph["num_entities"], device, seed)
        stm = estimate_score_stats(mm, tr, graph["num_entities"], device, seed)
        ra = evaluate_dual(ms, mm, te, all_set, graph, deg_t, sts, stm, 0.50, device, False)
        rt = evaluate_dual(ms, mm, te, all_set, graph, deg_t, sts, stm, 0.50, device, True)
        alpha_res[a]["mrr"].append(ra["mrr"])
        alpha_res[a]["tmrr"].append(rt["mrr"])
        alpha_res[a]["pda"].append(rt["pda"])

print("\n=== SENSITIVITY B: Animal Prior alpha_animal (RotatE, Translational, lam=0.50, 3-seed) ===")
for a in alpha_grid:
    r = alpha_res[a]
    print(f"  alpha={a:.2f} | All-MRR={np.mean(r['mrr']):.4f}±{np.std(r['mrr'],ddof=1):.4f} | Type-MRR={np.mean(r['tmrr']):.4f}±{np.std(r['tmrr'],ddof=1):.4f} | PDA={np.mean(r['pda']):.4f}±{np.std(r['pda'],ddof=1):.4f}")

Path("results/sensitivity.json").write_text(json.dumps({"lambda": lam_res, "alpha_animal": alpha_res}, indent=2))
