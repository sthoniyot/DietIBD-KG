#!/usr/bin/env python3
"""
PPA-KGE v2: Provenance- and Polarity-Aware Knowledge Graph Embedding Training
- Within-predicate normalized Noisy-OR + conflict attenuation
- Mixed Schema-Typed + Uniform Negative Sampling (typed_ratio)
- Bounded Margin-Hinge Polarity-Contrastive Loss
"""

import argparse
import json
import math
import random
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Set, Tuple

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
import torch.nn.functional as F

SCHEMA: Dict[str, Tuple[Set[str], Set[str]]] = {
    "CONTAINS": ({"Food"}, {"Bioactive"}),
    "HAS_HIGH_FODMAP_CONTENT_OF": ({"Food"}, {"Bioactive"}),
    "IS_LOW_FODMAP_FOOD": ({"Food"}, {"Bioactive"}),
    "PRODUCES": ({"Microbe"}, {"Bioactive"}),
    "INCREASES_ABUNDANCE_OF": ({"Food", "Bioactive", "Microbe"}, {"Microbe"}),
    "DECREASES_ABUNDANCE_OF": ({"Food", "Bioactive", "Microbe"}, {"Microbe"}),
    "MODULATES_CLUSTER": ({"Food"}, {"Microbe"}),
    "INCREASED_IN": ({"Microbe"}, {"IBD_Outcome"}),
    "DECREASED_IN": ({"Microbe"}, {"IBD_Outcome"}),
    "INCREASES_MARKER": ({"Food", "Bioactive", "Microbe"}, {"IBD_Outcome"}),
    "DECREASES_MARKER": ({"Food", "Bioactive", "Microbe"}, {"IBD_Outcome"}),
}

OPPOSITE_PRED: Dict[str, str] = {
    "INCREASES_ABUNDANCE_OF": "DECREASES_ABUNDANCE_OF",
    "DECREASES_ABUNDANCE_OF": "INCREASES_ABUNDANCE_OF",
    "INCREASED_IN": "DECREASED_IN",
    "DECREASED_IN": "INCREASED_IN",
    "INCREASES_MARKER": "DECREASES_MARKER",
    "DECREASES_MARKER": "INCREASES_MARKER",
}

DEFAULT_ALPHA: Dict[str, float] = {
    "curated": 0.95,
    "meta_analysis": 0.90,
    "rct": 0.90,
    "cohort": 0.80,
    "case_control": 0.78,
    "mechanistic": 0.65,
    "animal": 0.55,
    "review": 0.45,
}

HUMAN_CLINICAL = {"rct", "cohort", "case_control", "meta_analysis"}


def set_seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)


def load_graph(nodes_path: str, edges_path: str, pmid_years_path: str, animal_alpha: float) -> dict:
    nodes_df = pd.read_csv(nodes_path, sep="\t")
    edges_df = pd.read_csv(edges_path, sep="\t")

    pmid_to_year: Dict[str, int] = {}
    if pmid_years_path and Path(pmid_years_path).exists():
        py_df = pd.read_csv(pmid_years_path, sep="\t")
        for _, r in py_df.dropna(subset=["pub_year"]).iterrows():
            pmid_to_year[str(r["pmid"]).split(".")[0].strip()] = int(r["pub_year"])

    alpha_map = dict(DEFAULT_ALPHA)
    alpha_map["animal"] = animal_alpha

    ent2id = {str(eid): i for i, eid in enumerate(nodes_df["id"])}
    id2ent = {i: eid for eid, i in ent2id.items()}
    id2type = {ent2id[str(r["id"])]: str(r["type"]) for _, r in nodes_df.iterrows()}

    rels = sorted(edges_df["predicate"].astype(str).unique())
    rel2id = {r: i for i, r in enumerate(rels)}
    id2rel = {i: r for r, i in rel2id.items()}

    dom_ids, ran_ids = {}, {}
    ent_to_dom_pos, ent_to_ran_pos = {}, {}
    for r_name, r_id in rel2id.items():
        d_types, r_types = SCHEMA[r_name]
        dom_arr = np.array([i for i, t in id2type.items() if t in d_types], dtype=np.int64)
        ran_arr = np.array([i for i, t in id2type.items() if t in r_types], dtype=np.int64)
        dom_ids[r_id] = dom_arr
        ran_ids[r_id] = ran_arr
        ent_to_dom_pos[r_id] = {int(e): pos for pos, e in enumerate(dom_arr)}
        ent_to_ran_pos[r_id] = {int(e): pos for pos, e in enumerate(ran_arr)}

    opp_rel_id = {rel2id[r]: rel2id[o] for r, o in OPPOSITE_PRED.items() if r in rel2id and o in rel2id}

    triple_records = defaultdict(list)
    for _, row in edges_df.iterrows():
        h = ent2id[str(row["subject_id"])]
        r = rel2id[str(row["predicate"])]
        t = ent2id[str(row["object_id"])]
        src = str(row["sources"]).strip()
        design = "curated" if src != "LLM" else str(row["evidence_type"]).strip().lower()
        s_raw = float(row["evidence_strength"]) if pd.notna(row["evidence_strength"]) else 0.75
        p_e = float(np.clip(alpha_map.get(design, 0.55) * s_raw, 0.01, 0.999))
        pmid_raw = row["evidence_pmid"]
        year = pmid_to_year.get(str(pmid_raw).split(".")[0].strip()) if pd.notna(pmid_raw) else None
        triple_records[(h, r, t)].append((p_e, design, year))

    S_score, meta = {}, {}
    for triple, recs in triple_records.items():
        prod_comp = 1.0
        designs, years = set(), []
        for p_e, d, y in recs:
            prod_comp *= (1.0 - p_e)
            designs.add(d)
            if y is not None:
                years.append(y)
        S_score[triple] = 1.0 - prod_comp
        meta[triple] = {
            "count": len(recs),
            "is_curated": "curated" in designs,
            "has_human": len(designs & HUMAN_CLINICAL) > 0,
            "min_year": min(years) if years else None,
        }

    return {
        "num_entities": len(ent2id),
        "num_relations": len(rel2id),
        "ent2id": ent2id,
        "id2ent": id2ent,
        "rel2id": rel2id,
        "id2rel": id2rel,
        "dom_ids": dom_ids,
        "ran_ids": ran_ids,
        "ent_to_dom_pos": ent_to_dom_pos,
        "ent_to_ran_pos": ent_to_ran_pos,
        "opp_rel_id": opp_rel_id,
        "S_score": S_score,
        "meta": meta,
    }


def make_splits(graph: dict, split_mode: str, temporal_cutoff: int, seed: int):
    rng = np.random.default_rng(seed)
    triples = sorted(graph["S_score"].keys())

    if split_mode == "random":
        # Coverage-preserving 80/10/10 split (matches PyKEEN TriplesFactory.split)
        perm = [triples[i] for i in rng.permutation(len(triples))]
        n_val_target = int(0.1 * len(perm))
        n_test_target = int(0.1 * len(perm))
        deg = defaultdict(int)
        for h, _, t in perm:
            deg[h] += 1
            deg[t] += 1
        train, val, test = [], [], []
        for tri in perm:
            h, _, t = tri
            if deg[h] > 1 and deg[t] > 1:
                if len(test) < n_test_target:
                    test.append(tri)
                    deg[h] -= 1
                    deg[t] -= 1
                    continue
                elif len(val) < n_val_target:
                    val.append(tri)
                    deg[h] -= 1
                    deg[t] -= 1
                    continue
            train.append(tri)
        return train, val, test
    elif split_mode == "translational":
        train = [t for t in triples if not (graph["meta"][t]["has_human"] and not graph["meta"][t]["is_curated"])]
        tr_ents = {h for h, _, _ in train} | {t for _, _, t in train}
        cand = [
            t for t in triples
            if graph["meta"][t]["has_human"] and not graph["meta"][t]["is_curated"]
            and t[0] in tr_ents and t[2] in tr_ents
        ]
        idx = rng.permutation(len(cand))
        n_va = max(1, int(0.2 * len(cand)))
        return train, [cand[i] for i in idx[:n_va]], [cand[i] for i in idx[n_va:]]
    elif split_mode == "temporal":
        train = [
            t for t in triples
            if graph["meta"][t]["is_curated"]
            or (graph["meta"][t]["min_year"] is not None and graph["meta"][t]["min_year"] < temporal_cutoff)
        ]
        tr_ents = {h for h, _, _ in train} | {t for _, _, t in train}
        cand = [
            t for t in triples
            if not graph["meta"][t]["is_curated"]
            and graph["meta"][t]["min_year"] is not None
            and graph["meta"][t]["min_year"] >= temporal_cutoff
            and t[0] in tr_ents and t[2] in tr_ents
        ]
        idx = rng.permutation(len(cand))
        n_va = max(1, int(0.2 * len(cand)))
        return train, [cand[i] for i in idx[:n_va]], [cand[i] for i in idx[n_va:]]
    raise ValueError(split_mode)


def compute_train_weights(train_triples, graph: dict, gamma_c: float, per_rel_norm: bool = True):
    """Leak-free conflict attenuation + optional within-predicate mean normalization."""
    train_set = set(train_triples)
    S = graph["S_score"]
    opp_map = graph["opp_rel_id"]
    raw_w = {}
    rel_vals = defaultdict(list)
    for (h, r, t) in train_triples:
        s_val = S[(h, r, t)]
        opp_r = opp_map.get(r)
        s_opp = S[(h, opp_r, t)] if (opp_r is not None and (h, opp_r, t) in train_set) else 0.0
        w = (s_val ** 2) / (s_val + gamma_c * s_opp)
        raw_w[(h, r, t)] = w
        rel_vals[r].append(w)

    if not per_rel_norm:
        return raw_w

    rel_mean = {r: float(np.mean(vs)) for r, vs in rel_vals.items()}
    return {k: raw_w[k] / max(rel_mean[k[1]], 1e-6) for k in raw_w}


class KGEModel(nn.Module):
    def __init__(self, model_name: str, num_entities: int, num_relations: int, dim: int = 256, gamma: float = 9.0, rotate_norm: str = "l2"):
        super().__init__()
        self.model_name = model_name.lower()
        self.dim = dim
        self.gamma = gamma
        self.rotate_norm = rotate_norm
        is_complex = self.model_name in ("rotate", "complex")
        ent_dim = 2 * dim if is_complex else dim
        rel_dim = dim if self.model_name == "rotate" else ent_dim

        self.ent_emb = nn.Embedding(num_entities, ent_dim)
        self.rel_emb = nn.Embedding(num_relations, rel_dim)

        if self.model_name == "rotate" and rotate_norm == "l2":
            nn.init.xavier_uniform_(self.ent_emb.weight)
            nn.init.uniform_(self.rel_emb.weight, -math.pi, math.pi)
        elif self.model_name in ("rotate", "transe"):
            bound = (gamma + 2.0) / dim
            nn.init.uniform_(self.ent_emb.weight, -bound, bound)
            nn.init.uniform_(self.rel_emb.weight, -math.pi if self.model_name == "rotate" else -bound, math.pi if self.model_name == "rotate" else bound)
        else:
            nn.init.uniform_(self.ent_emb.weight, -0.05, 0.05)
            nn.init.uniform_(self.rel_emb.weight, -0.05, 0.05)

    def score(self, h: torch.Tensor, r: torch.Tensor, t: torch.Tensor) -> torch.Tensor:
        he, re, te = self.ent_emb(h), self.rel_emb(r), self.ent_emb(t)
        if self.model_name == "transe":
            return self.gamma - torch.norm(he + re - te, p=2, dim=-1)
        if self.model_name == "distmult":
            return torch.sum(he * re * te, dim=-1)
        if self.model_name == "rotate":
            h_re, h_im = torch.chunk(he, 2, dim=-1)
            t_re, t_im = torch.chunk(te, 2, dim=-1)
            r_re, r_im = torch.cos(re), torch.sin(re)
            d_re = (h_re * r_re - h_im * r_im) - t_re
            d_im = (h_re * r_im + h_im * r_re) - t_im
            if self.rotate_norm == "l2":
                dist = torch.sqrt((d_re * d_re + d_im * d_im).sum(dim=-1) + 1e-9)
            else:
                dist = torch.sqrt(d_re * d_re + d_im * d_im + 1e-9).sum(dim=-1)
            return self.gamma - dist
        if self.model_name == "complex":
            h_re, h_im = torch.chunk(he, 2, dim=-1)
            r_re, r_im = torch.chunk(re, 2, dim=-1)
            t_re, t_im = torch.chunk(te, 2, dim=-1)
            return torch.sum(
                h_re * r_re * t_re + h_re * r_im * t_im + h_im * r_re * t_im - h_im * r_im * t_re,
                dim=-1,
            )
        raise ValueError(self.model_name)

    def n3_reg(self, h, r, t):
        he, re, te = self.ent_emb(h), self.rel_emb(r), self.ent_emb(t)
        return (he.abs().pow(3).mean() + re.abs().pow(3).mean() + te.abs().pow(3).mean()) / 3.0


def sample_negatives(bh, br, num_entities, dom_ids, ran_ids, num_neg, typed_ratio, rng):
    """Mixed schema-typed + uniform global negative sampling."""
    B = len(bh)
    k_h = num_neg // 2
    k_t = num_neg - k_h

    k_h_typed = int(round(k_h * typed_ratio))
    k_t_typed = int(round(k_t * typed_ratio))

    nh = rng.integers(0, num_entities, size=(B, k_h))
    nt = rng.integers(0, num_entities, size=(B, k_t))

    if k_h_typed > 0 or k_t_typed > 0:
        for i, r in enumerate(br):
            if k_h_typed > 0:
                nh[i, :k_h_typed] = rng.choice(dom_ids[int(r)], size=k_h_typed, replace=True)
            if k_t_typed > 0:
                nt[i, :k_t_typed] = rng.choice(ran_ids[int(r)], size=k_t_typed, replace=True)
    return nh, nt


@torch.no_grad()
def evaluate(model, eval_triples, all_triples_set, graph, device, type_filtered: bool = False):
    model.eval()
    N = graph["num_entities"]
    all_ents = torch.arange(N, device=device)
    dom_t = {r: torch.tensor(arr, device=device) for r, arr in graph["dom_ids"].items()}
    ran_t = {r: torch.tensor(arr, device=device) for r, arr in graph["ran_ids"].items()}

    true_tails, true_heads = defaultdict(set), defaultdict(set)
    for h, r, t in all_triples_set:
        true_tails[(h, r)].add(t)
        true_heads[(r, t)].add(h)

    ranks, per_rel_ranks = [], defaultdict(list)
    pda_ok, pda_tot = 0, 0
    opp_map = graph["opp_rel_id"]

    for h, r, t in eval_triples:
        cand_t = ran_t[r] if type_filtered else all_ents
        scores_t = model.score(torch.full_like(cand_t, h), torch.full_like(cand_t, r), cand_t)
        t_pos = graph["ent_to_ran_pos"][r][t] if type_filtered else t
        t_score = scores_t[t_pos].item()
        mask_t = [
            (graph["ent_to_ran_pos"][r][e] if type_filtered else e)
            for e in true_tails[(h, r)] if e != t and (not type_filtered or e in graph["ent_to_ran_pos"][r])
        ]
        if mask_t:
            scores_t[mask_t] = -1e9
        r_tail = int((scores_t > t_score).sum().item()) + 0.5 * (int((scores_t == t_score).sum().item()) + 1)

        cand_h = dom_t[r] if type_filtered else all_ents
        scores_h = model.score(cand_h, torch.full_like(cand_h, r), torch.full_like(cand_h, t))
        h_pos = graph["ent_to_dom_pos"][r][h] if type_filtered else h
        h_score = scores_h[h_pos].item()
        mask_h = [
            (graph["ent_to_dom_pos"][r][e] if type_filtered else e)
            for e in true_heads[(r, t)] if e != h and (not type_filtered or e in graph["ent_to_dom_pos"][r])
        ]
        if mask_h:
            scores_h[mask_h] = -1e9
        r_head = int((scores_h > h_score).sum().item()) + 0.5 * (int((scores_h == h_score).sum().item()) + 1)

        ranks.extend([r_tail, r_head])
        per_rel_ranks[graph["id2rel"][r]].extend([r_tail, r_head])

        if r in opp_map and (h, opp_map[r], t) not in all_triples_set:
            s_pos = model.score(torch.tensor([h], device=device), torch.tensor([r], device=device), torch.tensor([t], device=device)).item()
            s_opp = model.score(torch.tensor([h], device=device), torch.tensor([opp_map[r]], device=device), torch.tensor([t], device=device)).item()
            pda_tot += 1
            if s_pos > s_opp:
                pda_ok += 1

    arr = np.array(ranks, dtype=np.float64)
    return {
        "mrr": float(np.mean(1.0 / arr)),
        "hits1": float(np.mean(arr <= 1.0)),
        "hits3": float(np.mean(arr <= 3.0)),
        "hits10": float(np.mean(arr <= 10.0)),
        "mr": float(np.mean(arr)),
        "pda": (pda_ok / pda_tot) if pda_tot > 0 else float("nan"),
        "pda_n": pda_tot,
        "per_rel_mrr": {k: float(np.mean(1.0 / np.array(v))) for k, v in sorted(per_rel_ranks.items())},
    }


def train_and_eval(args):
    set_seed(args.seed)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    graph = load_graph(args.nodes, args.edges, args.pmid_years, args.animal_alpha)
    train_t, val_t, test_t = make_splits(graph, args.split, args.temporal_cutoff, args.seed)
    all_set = set(graph["S_score"].keys())
    W_train = compute_train_weights(train_t, graph, args.gamma_c, per_rel_norm=True)

    model = KGEModel(args.model, graph["num_entities"], graph["num_relations"], args.dim, args.gamma, args.rotate_norm).to(device)
    optimizer = torch.optim.Adam(model.parameters(), lr=args.lr)

    tr_arr = np.array(train_t, dtype=np.int64)
    tr_w = np.array([W_train[t] if args.use_prov_weight else 1.0 for t in train_t], dtype=np.float32)

    opp_map = graph["opp_rel_id"]
    opp_r_arr = np.zeros(len(train_t), dtype=np.int64)
    delta_w_arr = np.zeros(len(train_t), dtype=np.float32)
    train_set = set(train_t)
    for i, (h, r, t) in enumerate(train_t):
        if r in opp_map:
            opp_r = opp_map[r]
            opp_r_arr[i] = opp_r
            w_pos = W_train[(h, r, t)] if args.use_prov_weight else 1.0
            w_opp = W_train[(h, opp_r, t)] if (args.use_prov_weight and (h, opp_r, t) in train_set) else (1.0 if (h, opp_r, t) in train_set else 0.0)
            delta_w_arr[i] = max(0.0, w_pos - w_opp)

    typed_ratio = args.typed_ratio if args.use_typed_ns else 0.0
    use_self_adv = args.model.lower() in ("rotate", "transe")
    rng = np.random.default_rng(args.seed)
    best_val, best_state = -1.0, None

    for epoch in range(1, args.epochs + 1):
        model.train()
        perm = rng.permutation(len(tr_arr))
        for start in range(0, len(tr_arr), args.batch_size):
            idx = perm[start:start + args.batch_size]
            bh, br, bt = tr_arr[idx, 0], tr_arr[idx, 1], tr_arr[idx, 2]
            bw = torch.tensor(tr_w[idx], device=device)

            nh, nt = sample_negatives(bh, br, graph["num_entities"], graph["dom_ids"], graph["ran_ids"], args.num_neg, typed_ratio, rng)
            h_t = torch.tensor(bh, device=device)
            r_t = torch.tensor(br, device=device)
            t_t = torch.tensor(bt, device=device)
            nh_t = torch.tensor(nh, device=device)
            nt_t = torch.tensor(nt, device=device)

            pos_s = model.score(h_t, r_t, t_t)
            neg_s = torch.cat([
                model.score(nh_t, r_t.unsqueeze(1), t_t.unsqueeze(1)),
                model.score(h_t.unsqueeze(1), r_t.unsqueeze(1), nt_t),
            ], dim=1)

            if args.use_polarity_ns and args.pol_mode == "inpool":
                dw = torch.tensor(delta_w_arr[idx], device=device)
                mask = dw > 0
                if mask.any():
                    opp_s = model.score(h_t[mask], torch.tensor(opp_r_arr[idx], device=device)[mask], t_t[mask])
                    neg_s = neg_s.clone()
                    neg_s[mask, -1] = opp_s

            if use_self_adv:
                p_loss = -F.logsigmoid(pos_s)
                adv_w = F.softmax(neg_s.detach() * args.adv_temp, dim=1)
                n_loss = -(adv_w * F.logsigmoid(-neg_s)).sum(dim=1)
                loss = (bw * (p_loss + n_loss) * 0.5).mean()
            else:
                p_loss = F.binary_cross_entropy_with_logits(pos_s, torch.ones_like(pos_s), reduction="none")
                n_loss = F.binary_cross_entropy_with_logits(neg_s, torch.zeros_like(neg_s), reduction="none").mean(dim=1)
                loss = (bw * (p_loss + n_loss) * 0.5).mean() + args.reg_n3 * model.n3_reg(h_t, r_t, t_t)

            # Polarity-flipped negative signal
            if args.use_polarity_ns and args.pol_mode == "relonly":
                # (A) Phase-opposition regularizer on relation angles (RotatE only, zero entity distortion)
                if args.model.lower() == "rotate":
                    pair_losses = []
                    seen = set()
                    for r1, r2 in opp_map.items():
                        key = (min(r1, r2), max(r1, r2))
                        if key in seen:
                            continue
                        seen.add(key)
                        th1 = model.rel_emb.weight[r1]
                        th2 = model.rel_emb.weight[r2]
                        pair_losses.append((1.0 + torch.cos(th1 - th2)).mean())
                    if pair_losses:
                        loss = loss + args.lambda_contra * torch.stack(pair_losses).mean()
                # (B) Entity-detached pairwise polarity separation (works for all 4 backbones)
                dw = torch.tensor(delta_w_arr[idx], device=device)
                mask = dw > 0
                if mask.any():
                    hm, rm, tm = h_t[mask], r_t[mask], t_t[mask]
                    orm = torch.tensor(opp_r_arr[idx], device=device)[mask]
                    # Temporarily detach entity gradients so only relation embeddings move
                    he_d = model.ent_emb(hm).detach()
                    te_d = model.ent_emb(tm).detach()
                    def score_rel_only(r_idx):
                        re = model.rel_emb(r_idx)
                        if model.model_name == "transe":
                            return model.gamma - torch.norm(he_d + re - te_d, p=2, dim=-1)
                        if model.model_name == "distmult":
                            return torch.sum(he_d * re * te_d, dim=-1)
                        if model.model_name == "rotate":
                            h_re, h_im = torch.chunk(he_d, 2, dim=-1)
                            t_re, t_im = torch.chunk(te_d, 2, dim=-1)
                            r_re, r_im = torch.cos(re), torch.sin(re)
                            d_re = (h_re * r_re - h_im * r_im) - t_re
                            d_im = (h_re * r_im + h_im * r_re) - t_im
                            return model.gamma - torch.sqrt((d_re * d_re + d_im * d_im).sum(dim=-1) + 1e-9)
                        h_re, h_im = torch.chunk(he_d, 2, dim=-1)
                        r_re, r_im = torch.chunk(re, 2, dim=-1)
                        t_re, t_im = torch.chunk(te_d, 2, dim=-1)
                        return torch.sum(h_re*r_re*t_re + h_re*r_im*t_im + h_im*r_re*t_im - h_im*r_im*t_re, dim=-1)
                    sp = score_rel_only(rm)
                    so = score_rel_only(orm)
                    rel_pol_loss = (dw[mask] * F.relu(args.margin_pol - (sp - so))).mean()
                    loss = loss + args.lambda_contra * rel_pol_loss
            elif args.use_polarity_ns and args.pol_mode != "inpool":
                dw = torch.tensor(delta_w_arr[idx], device=device)
                mask = dw > 0
                if mask.any():
                    opp_s = model.score(h_t[mask], torch.tensor(opp_r_arr[idx], device=device)[mask], t_t[mask])
                    if args.pol_mode == "pool":
                        pol_loss = (dw[mask] * F.softplus(-(pos_s[mask] - opp_s))).mean()
                    else:
                        pol_loss = (dw[mask] * F.relu(args.margin_pol - (pos_s[mask] - opp_s))).mean()
                    loss = loss + args.lambda_contra * pol_loss

            optimizer.zero_grad()
            loss.backward()
            optimizer.step()

        if epoch % args.eval_every == 0 or epoch == args.epochs:
            vm = evaluate(model, val_t, all_set, graph, device, type_filtered=True)
            if vm["mrr"] > best_val:
                best_val = vm["mrr"]
                best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}

    if best_state is not None:
        model.load_state_dict(best_state)

    res_all = evaluate(model, test_t, all_set, graph, device, type_filtered=False)
    res_tf = evaluate(model, test_t, all_set, graph, device, type_filtered=True)

    tag = (
        f"{args.model}({args.rotate_norm})|{args.split}|prov={int(args.use_prov_weight)}|"
        f"typed={typed_ratio:.1f}|pol={int(args.use_polarity_ns)}|seed={args.seed}"
    )
    print(
        f"[{tag}] "
        f"All-MRR={res_all['mrr']:.4f} (H@1={res_all['hits1']:.4f}, H@10={res_all['hits10']:.4f}) | "
        f"Type-MRR={res_tf['mrr']:.4f} (H@1={res_tf['hits1']:.4f}, H@10={res_tf['hits10']:.4f}) | "
        f"PDA={res_tf['pda']:.4f} (n={res_tf['pda_n']})"
    )

    if args.out_json:
        Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
        with open(args.out_json, "w") as f:
            json.dump({
                "config": vars(args),
                "split_sizes": {"train": len(train_t), "val": len(val_t), "test": len(test_t)},
                "all_filtered": res_all,
                "type_filtered": res_tf,
            }, f, indent=2)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--nodes", default="data/processed/nodes_consolidated.tsv")
    p.add_argument("--edges", default="data/processed/edges_consolidated.tsv")
    p.add_argument("--pmid_years", default="data/processed/pmid_years.tsv")
    p.add_argument("--model", default="rotate", choices=["rotate", "transe", "distmult", "complex"])
    p.add_argument("--rotate_norm", default="l2", choices=["l1", "l2"])
    p.add_argument("--split", default="random", choices=["random", "translational", "temporal"])
    p.add_argument("--temporal_cutoff", type=int, default=2024)
    p.add_argument("--dim", type=int, default=256)
    p.add_argument("--gamma", type=float, default=9.0)
    p.add_argument("--epochs", type=int, default=200)
    p.add_argument("--batch_size", type=int, default=256)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--num_neg", type=int, default=50)
    p.add_argument("--adv_temp", type=float, default=1.0)
    p.add_argument("--reg_n3", type=float, default=1e-3)
    p.add_argument("--gamma_c", type=float, default=1.0)
    p.add_argument("--animal_alpha", type=float, default=0.55)
    p.add_argument("--typed_ratio", type=float, default=0.5)
    p.add_argument("--margin_pol", type=float, default=2.0)
    p.add_argument("--lambda_contra", type=float, default=0.2)
    p.add_argument("--use_prov_weight", action="store_true")
    p.add_argument("--use_typed_ns", action="store_true")
    p.add_argument("--use_polarity_ns", action="store_true")
    p.add_argument("--pol_mode", default="pool", choices=["relonly", "inpool", "pool", "hinge"])
    p.add_argument("--eval_every", type=int, default=25)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--out_json", default="")
    train_and_eval(p.parse_args())
