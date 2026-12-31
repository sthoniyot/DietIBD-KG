#!/usr/bin/env python3
"""
Novel Link & 3-Hop Mechanistic Pathway Discovery using DSP-KGE (RotatE).
Trains on 95% of DietIBD-KG (5% val for early stopping), then scores unobserved
Bioactive -> Microbe abundance-modulation edges that complete novel 3-hop
Food -> CONTAINS -> Bioactive -> [PREDICTED] -> Microbe -> [OBSERVED] -> IBD_Outcome paths.
"""
import json
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
import torch

from dsp_kge import (
    ChannelKGE,
    compute_train_weights,
    load_graph,
    set_seed,
    train_channel,
)

class Args:
    nodes = "data/processed/nodes_consolidated.tsv"
    edges = "data/processed/edges_consolidated.tsv"
    pmid_years = "data/processed/pmid_years.tsv"
    sapbert = "data/processed/sapbert_node_emb.pt"
    model = "rotate"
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

args = Args()
device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
set_seed(args.seed)

nodes_df = pd.read_csv(args.nodes, sep="\t")
edges_df = pd.read_csv(args.edges, sep="\t")
id2label = dict(zip(nodes_df["id"].astype(str), nodes_df["label"].astype(str)))
id2type = dict(zip(nodes_df["id"].astype(str), nodes_df["type"].astype(str)))
id2origin = dict(zip(nodes_df["id"].astype(str), nodes_df["origin"].astype(str)))

graph = load_graph(args.nodes, args.edges, args.pmid_years, args.sapbert, args.animal_alpha)
id2ent = {i: eid for eid, i in zip(nodes_df["id"].astype(str), range(len(nodes_df)))}
ent2id = {eid: i for i, eid in id2ent.items()}
rel2id = {r: i for i, r in graph["id2rel"].items()}
all_triples = sorted(graph["S_score"].keys())
all_set = set(all_triples)

# Coverage-preserving 95/5 split for early stopping without overfitting
rng = np.random.default_rng(args.seed)
perm = [all_triples[i] for i in rng.permutation(len(all_triples))]
deg = defaultdict(int)
for h, _, t in perm:
    deg[h] += 1; deg[t] += 1
train_t, val_t = [], []
n_val_target = int(0.05 * len(perm))
for tri in perm:
    h, _, t = tri
    if deg[h] > 1 and deg[t] > 1 and len(val_t) < n_val_target:
        val_t.append(tri); deg[h] -= 1; deg[t] -= 1
    else:
        train_t.append(tri)

W_train = compute_train_weights(train_t, graph, args.gamma_c)

print(f"Training full-graph DSP-KGE (RotatE) on {len(train_t)} triples (val={len(val_t)})...")
m_struct = ChannelKGE("rotate", graph["num_entities"], graph["num_relations"], args.dim, args.gamma, None).to(device)
m_struct = train_channel(m_struct, train_t, val_t, all_set, graph, W_train, True, args, device, seed_offset=0)

m_sem = ChannelKGE("rotate", graph["num_entities"], graph["num_relations"], args.dim, args.gamma, graph["text_emb"], args.text_dropout).to(device)
m_sem = train_channel(m_sem, train_t, val_t, all_set, graph, W_train, True, args, device, seed_offset=100)

m_struct.eval()
m_sem.eval()

# Identify high-confidence observed disease anchors (Microbe -> DECREASED_IN/INCREASED_IN -> CD/UC/IBD, >=3 evidence records)
main_ibd_labels = {"Crohn's disease", "ulcerative colitis", "inflammatory bowel disease"}
main_ibd_ids = {ent2id[eid] for eid, lbl in id2label.items() if lbl in main_ibd_labels}

disease_anchors = {}  # (m_id, d_id) -> (pred_name, count, S_score)
for (h, r, t), m in graph["meta"].items():
    r_name = graph["id2rel"][r]
    if r_name in ("DECREASED_IN", "INCREASED_IN") and t in main_ibd_ids and m["count"] >= 3:
        # Exclude conflicted anchors
        opp_r = graph["opp_rel_id"][r]
        if (h, opp_r, t) in all_set and graph["meta"][(h, opp_r, t)]["count"] >= m["count"]:
            continue
        if (h, t) not in disease_anchors or m["count"] > disease_anchors[(h, t)][1]:
            disease_anchors[(h, t)] = (r_name, m["count"], graph["S_score"][(h, r, t)])

anchor_microbes = sorted({m_id for (m_id, _) in disease_anchors.keys()})
print(f"High-evidence disease-anchor microbes (>=3 records): {len(anchor_microbes)}")

# Map Bioactives back to well-known curated FooDB foods containing them
bio_to_foods = defaultdict(list)
r_contains = rel2id["CONTAINS"]
for (h, r, t) in all_set:
    if r == r_contains and graph["meta"][(h, r, t)]["is_curated"]:
        bio_to_foods[t].append(id2label[id2ent[h]])

# Candidate bioactives: ontology-grounded (curated ChEBI) bioactives linked to >=5 FooDB foods
cand_bios = sorted([b for b, foods in bio_to_foods.items() if len(foods) >= 5 and id2origin[id2ent[b]] == "curated"])
print(f"Curated Food-linked Bioactive candidates: {len(cand_bios)}")

# Score all UNOBSERVED (Bioactive, INCREASES/DECREASES_ABUNDANCE_OF, Anchor Microbe) pairs
rows = []
with torch.no_grad():
    for pred_name in ("INCREASES_ABUNDANCE_OF", "DECREASES_ABUNDANCE_OF"):
        r_id = rel2id[pred_name]
        opp_id = graph["opp_rel_id"][r_id]
        m_tensor = torch.tensor(anchor_microbes, device=device)
        r_tensor = torch.full_like(m_tensor, r_id)
        opp_tensor = torch.full_like(m_tensor, opp_id)

        for b_id in cand_bios:
            b_tensor = torch.full_like(m_tensor, b_id)
            s1 = m_struct.score(b_tensor, r_tensor, m_tensor)
            s2 = m_sem.score(b_tensor, r_tensor, m_tensor)
            z1 = (s1 - s1.mean()) / (s1.std() + 1e-6)
            z2 = (s2 - s2.mean()) / (s2.std() + 1e-6)
            fused = 0.5 * z1 + 0.5 * z2

            # Opposite direction check (polarity margin)
            o1 = m_struct.score(b_tensor, opp_tensor, m_tensor)
            o2 = m_sem.score(b_tensor, opp_tensor, m_tensor)
            oz1 = (o1 - s1.mean()) / (s1.std() + 1e-6)
            oz2 = (o2 - s2.mean()) / (s2.std() + 1e-6)
            opp_fused = 0.5 * oz1 + 0.5 * oz2

            for idx, m_id in enumerate(anchor_microbes):
                # Skip if observed in either direction
                if (b_id, r_id, m_id) in all_set or (b_id, opp_id, m_id) in all_set:
                    continue
                score = float(fused[idx].item())
                pol_margin = float((fused[idx] - opp_fused[idx]).item())
                if pol_margin <= 0.0:
                    continue
                # Find strongest IBD outcome anchor for this microbe
                best_d = max(
                    [(d_id, info) for (mm, d_id), info in disease_anchors.items() if mm == m_id],
                    key=lambda x: x[1][1],
                )
                d_id, (d_pred, d_cnt, d_s) = best_d
                # Net clinical polarity
                sgn_r2 = 1 if pred_name == "INCREASES_ABUNDANCE_OF" else -1
                sgn_r3 = 1 if d_pred == "INCREASED_IN" else -1
                net = "Protective (-)" if (sgn_r2 * sgn_r3) == -1 else "Exacerbating (+)"
                sample_foods = ", ".join(sorted(set(bio_to_foods[b_id]))[:4])
                rows.append({
                    "bioactive_id": id2ent[b_id],
                    "bioactive": id2label[id2ent[b_id]],
                    "predicted_predicate": pred_name,
                    "microbe_id": id2ent[m_id],
                    "microbe": id2label[id2ent[m_id]],
                    "dsp_zscore": round(score, 4),
                    "polarity_margin": round(pol_margin, 4),
                    "disease_anchor": f"{d_pred} {id2label[id2ent[d_id]]} (n={d_cnt})",
                    "net_effect": net,
                    "n_foodb_foods": len(set(bio_to_foods[b_id])),
                    "example_foods": sample_foods,
                })

df = pd.DataFrame(rows).sort_values("dsp_zscore", ascending=False)
out_tsv = Path("results/case_study_novel_paths.tsv")
out_tsv.parent.mkdir(parents=True, exist_ok=True)
df.head(100).to_csv(out_tsv, sep="\t", index=False)

print(f"\nSaved top 100 novel predictions to {out_tsv}")
print("\n=== TOP 15 NOVEL PROTECTIVE MECHANISTIC HYPOTHESES (UNOBSERVED IN DIETIBD-KG) ===")
prot = df[df["net_effect"] == "Protective (-)"].drop_duplicates(subset=["bioactive", "microbe"]).head(15)
for i, (_, r) in enumerate(prot.iterrows(), 1):
    print(
        f"{i:2d}. [{r['example_foods']}] -> {r['bioactive']} --({r['predicted_predicate']})--> "
        f"{r['microbe']} --({r['disease_anchor']}) | z={r['dsp_zscore']:.2f}, Δpol={r['polarity_margin']:.2f}"
    )

print("\n=== TOP 10 NOVEL EXACERBATING MECHANISTIC HYPOTHESES (UNOBSERVED IN DIETIBD-KG) ===")
exac = df[df["net_effect"] == "Exacerbating (+)"].drop_duplicates(subset=["bioactive", "microbe"]).head(10)
for i, (_, r) in enumerate(exac.iterrows(), 1):
    print(
        f"{i:2d}. [{r['example_foods']}] -> {r['bioactive']} --({r['predicted_predicate']})--> "
        f"{r['microbe']} --({r['disease_anchor']}) | z={r['dsp_zscore']:.2f}, Δpol={r['polarity_margin']:.2f}"
    )
