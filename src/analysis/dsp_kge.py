#!/usr/bin/env python3
"""
DSP-KGE v2: Dual-Space Provenance-Calibrated Knowledge Graph Embedding for DietIBD-KG.
Channel 1: Provenance-calibrated structural KGE (high Hits@1 precision on seen nodes).
Channel 2: Provenance-calibrated SapBERT-residual KGE (high recall, PDA, and inductive).
Fusion: Per-query z-normalized equal-weight fusion (lambda=0.5) on seen pairs,
        automatic fallback to Channel 2 (lambda=0) when either endpoint is unseen.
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

OPPOSITE_PRED = {
    "INCREASES_ABUNDANCE_OF": "DECREASES_ABUNDANCE_OF",
    "DECREASES_ABUNDANCE_OF": "INCREASES_ABUNDANCE_OF",
    "INCREASED_IN": "DECREASED_IN",
    "DECREASED_IN": "INCREASED_IN",
    "INCREASES_MARKER": "DECREASES_MARKER",
    "DECREASES_MARKER": "INCREASES_MARKER",
}

DEFAULT_ALPHA = {
    "curated": 0.95, "meta_analysis": 0.90, "rct": 0.90,
    "cohort": 0.80, "case_control": 0.78, "mechanistic": 0.65,
    "animal": 0.55, "review": 0.45,
}
HUMAN_CLINICAL = {"rct", "cohort", "case_control", "meta_analysis"}


def set_seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)


def load_graph(nodes_path, edges_path, pmid_years_path, sapbert_path, animal_alpha):
    nodes_df = pd.read_csv(nodes_path, sep="\t")
    edges_df = pd.read_csv(edges_path, sep="\t")

    pmid_to_year = {}
    if pmid_years_path and Path(pmid_years_path).exists():
        for _, r in pd.read_csv(pmid_years_path, sep="\t").dropna(subset=["pub_year"]).iterrows():
            pmid_to_year[str(r["pmid"]).split(".")[0].strip()] = int(r["pub_year"])

    alpha_map = dict(DEFAULT_ALPHA)
    alpha_map["animal"] = animal_alpha

    ent2id = {str(eid): i for i, eid in enumerate(nodes_df["id"])}
    id2type = {ent2id[str(r["id"])]: str(r["type"]) for _, r in nodes_df.iterrows()}
    rels = sorted(edges_df["predicate"].astype(str).unique())
    rel2id = {r: i for i, r in enumerate(rels)}
    id2rel = {i: r for r, i in rel2id.items()}

    dom_ids, ran_ids, ent_to_dom_pos, ent_to_ran_pos = {}, {}, {}, {}
    for r_name, r_id in rel2id.items():
        d_types, r_types = SCHEMA[r_name]
        dom_arr = np.array([i for i, t in id2type.items() if t in d_types], dtype=np.int64)
        ran_arr = np.array([i for i, t in id2type.items() if t in r_types], dtype=np.int64)
        dom_ids[r_id], ran_ids[r_id] = dom_arr, ran_arr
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
        prod_comp, designs, years = 1.0, set(), []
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

    blob = torch.load(sapbert_path, map_location="cpu", weights_only=True)
    id_to_row = {eid: idx for idx, eid in enumerate(blob["ids"])}
    order = [id_to_row[eid] for eid in nodes_df["id"].astype(str)]
    text_emb = blob["embeddings"][order].float()

    return {
        "num_entities": len(ent2id), "num_relations": len(rel2id),
        "id2rel": id2rel, "dom_ids": dom_ids, "ran_ids": ran_ids,
        "ent_to_dom_pos": ent_to_dom_pos, "ent_to_ran_pos": ent_to_ran_pos,
        "opp_rel_id": opp_rel_id, "S_score": S_score, "meta": meta,
        "text_emb": text_emb,
    }


def make_splits(graph, split_mode, temporal_cutoff, seed):
    rng = np.random.default_rng(seed)
    triples = sorted(graph["S_score"].keys())

    if split_mode == "random":
        perm = [triples[i] for i in rng.permutation(len(triples))]
        n_va, n_te = int(0.1 * len(perm)), int(0.1 * len(perm))
        deg = defaultdict(int)
        for h, _, t in perm:
            deg[h] += 1; deg[t] += 1
        train, val, test = [], [], []
        for tri in perm:
            h, _, t = tri
            if deg[h] > 1 and deg[t] > 1:
                if len(test) < n_te:
                    test.append(tri); deg[h] -= 1; deg[t] -= 1; continue
                elif len(val) < n_va:
                    val.append(tri); deg[h] -= 1; deg[t] -= 1; continue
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

    elif split_mode in ("temporal", "temporal_inductive"):
        train = [
            t for t in triples
            if graph["meta"][t]["is_curated"]
            or (graph["meta"][t]["min_year"] is not None and graph["meta"][t]["min_year"] < temporal_cutoff)
        ]
        tr_ents = {h for h, _, _ in train} | {t for _, _, t in train}
        if split_mode == "temporal":
            cand = [
                t for t in triples
                if not graph["meta"][t]["is_curated"]
                and graph["meta"][t]["min_year"] is not None
                and graph["meta"][t]["min_year"] >= temporal_cutoff
                and t[0] in tr_ents and t[2] in tr_ents
            ]
        else:
            cand = [
                t for t in triples
                if not graph["meta"][t]["is_curated"]
                and graph["meta"][t]["min_year"] is not None
                and graph["meta"][t]["min_year"] >= temporal_cutoff
            ]
        idx = rng.permutation(len(cand))
        n_va = max(1, int(0.2 * len(cand)))
        return train, [cand[i] for i in idx[:n_va]], [cand[i] for i in idx[n_va:]]
    raise ValueError(split_mode)


def compute_train_weights(train_triples, graph, gamma_c):
    train_set = set(train_triples)
    S, opp_map = graph["S_score"], graph["opp_rel_id"]
    raw_w, rel_vals = {}, defaultdict(list)
    for (h, r, t) in train_triples:
        s_val = S[(h, r, t)]
        opp_r = opp_map.get(r)
        s_opp = S[(h, opp_r, t)] if (opp_r is not None and (h, opp_r, t) in train_set) else 0.0
        w = (s_val ** 2) / (s_val + gamma_c * s_opp)
        raw_w[(h, r, t)] = w
        rel_vals[r].append(w)
    rel_mean = {r: float(np.mean(vs)) for r, vs in rel_vals.items()}
    return {k: raw_w[k] / max(rel_mean[k[1]], 1e-6) for k in raw_w}


class ChannelKGE(nn.Module):
    """Structural ID channel (text_emb=None) or SapBERT-Residual channel (text_emb!=None)."""
    def __init__(self, model_name, num_entities, num_relations, dim=256, gamma=9.0, text_emb=None, text_dropout=0.15):
        super().__init__()
        self.model_name = model_name.lower()
        self.dim = dim
        self.gamma = gamma
        self.use_text = text_emb is not None

        is_complex = self.model_name in ("rotate", "complex")
        ent_dim = 2 * dim if is_complex else dim
        rel_dim = dim if self.model_name == "rotate" else ent_dim

        self.ent_emb = nn.Embedding(num_entities, ent_dim)
        self.rel_emb = nn.Embedding(num_relations, rel_dim)

        if self.use_text:
            self.register_buffer("text_emb", text_emb.float())
            self.text_proj = nn.Sequential(
                nn.Dropout(text_dropout),
                nn.Linear(text_emb.shape[1], ent_dim),
            )
            nn.init.zeros_(self.ent_emb.weight)  # unseen nodes remain 100% SapBERT-grounded
        else:
            if self.model_name == "rotate":
                nn.init.xavier_uniform_(self.ent_emb.weight)
            elif self.model_name == "transe":
                b = (gamma + 2.0) / dim
                nn.init.uniform_(self.ent_emb.weight, -b, b)
            else:
                nn.init.uniform_(self.ent_emb.weight, -0.05, 0.05)

        if self.model_name == "rotate":
            nn.init.uniform_(self.rel_emb.weight, -math.pi, math.pi)
        elif self.model_name == "transe":
            b = (gamma + 2.0) / dim
            nn.init.uniform_(self.rel_emb.weight, -b, b)
        else:
            nn.init.uniform_(self.rel_emb.weight, -0.05, 0.05)

    def get_ent(self, idx: torch.Tensor) -> torch.Tensor:
        if self.use_text:
            return self.text_proj(self.text_emb[idx]) + self.ent_emb(idx)
        return self.ent_emb(idx)

    def score(self, h: torch.Tensor, r: torch.Tensor, t: torch.Tensor) -> torch.Tensor:
        he, re, te = self.get_ent(h), self.rel_emb(r), self.get_ent(t)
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
            return self.gamma - torch.sqrt((d_re * d_re + d_im * d_im).sum(dim=-1) + 1e-9)
        if self.model_name == "complex":
            h_re, h_im = torch.chunk(he, 2, dim=-1)
            r_re, r_im = torch.chunk(re, 2, dim=-1)
            t_re, t_im = torch.chunk(te, 2, dim=-1)
            return torch.sum(
                h_re * r_re * t_re + h_re * r_im * t_im + h_im * r_re * t_im - h_im * r_im * t_re,
                dim=-1,
            )
        raise ValueError(self.model_name)

    def struct_l2(self, h, t):
        return 0.5 * (self.ent_emb(h).pow(2).mean() + self.ent_emb(t).pow(2).mean())

    def n3_reg(self, h, r, t):
        he, re, te = self.get_ent(h), self.rel_emb(r), self.get_ent(t)
        return (he.abs().pow(3).mean() + re.abs().pow(3).mean() + te.abs().pow(3).mean()) / 3.0


@torch.no_grad()
def evaluate_single(model, eval_triples, all_triples_set, graph, device, type_filtered=False):
    model.eval()
    return evaluate_dual(model, None, eval_triples, all_triples_set, graph, None, None, None, 1.0, device, type_filtered)


@torch.no_grad()
def estimate_score_stats(model, train_t, num_entities, device, seed=42):
    model.eval()
    rng = np.random.default_rng(seed)
    idx = rng.choice(len(train_t), size=min(2048, len(train_t)), replace=False)
    arr = np.array([train_t[i] for i in idx], dtype=np.int64)
    h = torch.tensor(arr[:, 0], device=device)
    r = torch.tensor(arr[:, 1], device=device)
    t = torch.tensor(arr[:, 2], device=device)
    nt = torch.tensor(rng.integers(0, num_entities, size=(len(arr), 10)), device=device)
    s = torch.cat([model.score(h, r, t), model.score(h.unsqueeze(1), r.unsqueeze(1), nt).reshape(-1)])
    return float(s.mean().item()), float(s.std().item() + 1e-6)


@torch.no_grad()
def evaluate_dual(m_struct, m_sem, eval_triples, all_triples_set, graph, deg_t, stats_s, stats_m, lam, device, type_filtered=False):
    """Per-query unit-variance score fusion (strictly scale-invariant across predicates & splits)."""
    if m_struct is not None:
        m_struct.eval()
    if m_sem is not None:
        m_sem.eval()

    all_ents = torch.arange(graph["num_entities"], device=device)
    dom_t = {r: torch.tensor(arr, device=device) for r, arr in graph["dom_ids"].items()}
    ran_t = {r: torch.tensor(arr, device=device) for r, arr in graph["ran_ids"].items()}

    true_tails, true_heads = defaultdict(set), defaultdict(set)
    for h, r, t in all_triples_set:
        true_tails[(h, r)].add(t)
        true_heads[(r, t)].add(h)

    def fuse_query(h_vec, r_vec, t_vec):
        if m_sem is None:
            return m_struct.score(h_vec, r_vec, t_vec)
        if m_struct is None:
            return m_sem.score(h_vec, r_vec, t_vec)
        s1 = m_struct.score(h_vec, r_vec, t_vec)
        s2 = m_sem.score(h_vec, r_vec, t_vec)
        seen = (deg_t[h_vec] > 0) & (deg_t[t_vec] > 0)
        z2 = (s2 - s2.mean()) / (s2.std() + 1e-6)
        if seen.sum() < 2 or lam <= 0.0:
            return z2
        z1 = (s1 - s1[seen].mean()) / (s1[seen].std() + 1e-6)
        fused = lam * z1 + (1.0 - lam) * z2
        # Match variance of fused seen candidates to unit-variance unseen candidates
        f_seen = fused[seen]
        z2_seen = z2[seen]
        fused_matched = (fused - f_seen.mean()) / (f_seen.std() + 1e-6) * (z2_seen.std() + 1e-6) + z2_seen.mean()
        return torch.where(seen, fused_matched, z2)

    ranks, per_rel_ranks = [], defaultdict(list)
    pda_ok, pda_tot = 0, 0
    opp_map = graph["opp_rel_id"]

    for h, r, t in eval_triples:
        # Tail ranking
        cand_t = ran_t[r] if type_filtered else all_ents
        scores_t = fuse_query(torch.full_like(cand_t, h), torch.full_like(cand_t, r), cand_t)
        t_pos = graph["ent_to_ran_pos"][r][t] if type_filtered else t
        t_score = scores_t[t_pos].item()
        mask_t = [
            (graph["ent_to_ran_pos"][r][e] if type_filtered else e)
            for e in true_tails[(h, r)] if e != t and (not type_filtered or e in graph["ent_to_ran_pos"][r])
        ]
        if mask_t:
            scores_t[mask_t] = -1e9
        r_tail = int((scores_t > t_score).sum().item()) + 0.5 * (int((scores_t == t_score).sum().item()) + 1)

        # Head ranking
        cand_h = dom_t[r] if type_filtered else all_ents
        scores_h = fuse_query(cand_h, torch.full_like(cand_h, r), torch.full_like(cand_h, t))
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

        # PDA on unambiguous polar test triples
        if r in opp_map and (h, opp_map[r], t) not in all_triples_set:
            ht = torch.tensor([h], device=device)
            rt = torch.tensor([r], device=device)
            ort = torch.tensor([opp_map[r]], device=device)
            tt = torch.tensor([t], device=device)
            if m_sem is None:
                sp, so = m_struct.score(ht, rt, tt).item(), m_struct.score(ht, ort, tt).item()
            elif m_struct is None:
                sp, so = m_sem.score(ht, rt, tt).item(), m_sem.score(ht, ort, tt).item()
            else:
                both_seen = (deg_t[h].item() > 0) and (deg_t[t].item() > 0)
                w_s = lam if both_seen else 0.0
                sp1 = (m_struct.score(ht, rt, tt).item() - stats_s[0]) / stats_s[1]
                so1 = (m_struct.score(ht, ort, tt).item() - stats_s[0]) / stats_s[1]
                sp2 = (m_sem.score(ht, rt, tt).item() - stats_m[0]) / stats_m[1]
                so2 = (m_sem.score(ht, ort, tt).item() - stats_m[0]) / stats_m[1]
                sp = w_s * sp1 + (1.0 - w_s) * sp2
                so = w_s * so1 + (1.0 - w_s) * so2
            pda_tot += 1
            if sp > so:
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


def train_channel(model, train_t, val_t, all_set, graph, W_train, use_prov, args, device, seed_offset=0):
    set_seed(args.seed + seed_offset)
    opt = torch.optim.Adam(model.parameters(), lr=args.lr)
    tr_arr = np.array(train_t, dtype=np.int64)
    tr_w = np.array([W_train[t] if use_prov else 1.0 for t in train_t], dtype=np.float32)

    use_self_adv = args.model.lower() in ("rotate", "transe")
    rng = np.random.default_rng(args.seed + seed_offset)
    k_h = args.num_neg // 2
    k_t = args.num_neg - k_h
    best_val, best_state = -1.0, None

    for epoch in range(1, args.epochs + 1):
        model.train()
        perm = rng.permutation(len(tr_arr))
        for start in range(0, len(tr_arr), args.batch_size):
            idx = perm[start:start + args.batch_size]
            bh, br, bt = tr_arr[idx, 0], tr_arr[idx, 1], tr_arr[idx, 2]
            bw = torch.tensor(tr_w[idx], device=device)
            nh = rng.integers(0, graph["num_entities"], size=(len(idx), k_h))
            nt = rng.integers(0, graph["num_entities"], size=(len(idx), k_t))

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

            if use_self_adv:
                p_loss = -F.logsigmoid(pos_s)
                adv_w = F.softmax(neg_s.detach() * args.adv_temp, dim=1)
                n_loss = -(adv_w * F.logsigmoid(-neg_s)).sum(dim=1)
                loss = (bw * (p_loss + n_loss) * 0.5).mean()
            else:
                p_loss = F.binary_cross_entropy_with_logits(pos_s, torch.ones_like(pos_s), reduction="none")
                n_loss = F.binary_cross_entropy_with_logits(neg_s, torch.zeros_like(neg_s), reduction="none").mean(dim=1)
                loss = (bw * (p_loss + n_loss) * 0.5).mean() + args.reg_n3 * model.n3_reg(h_t, r_t, t_t)

            if model.use_text and args.struct_reg > 0:
                loss = loss + args.struct_reg * model.struct_l2(h_t, t_t)

            opt.zero_grad()
            loss.backward()
            opt.step()

        if epoch % args.eval_every == 0 or epoch == args.epochs:
            vm = evaluate_single(model, val_t, all_set, graph, device, type_filtered=True)
            if vm["mrr"] > best_val:
                best_val = vm["mrr"]
                best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}

    if best_state is not None:
        model.load_state_dict(best_state)
    return model


def run(args):
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    graph = load_graph(args.nodes, args.edges, args.pmid_years, args.sapbert, args.animal_alpha)
    train_t, val_t, test_t = make_splits(graph, args.split, args.temporal_cutoff, args.seed)
    all_set = set(graph["S_score"].keys())
    W_train = compute_train_weights(train_t, graph, args.gamma_c)

    deg_arr = np.zeros(graph["num_entities"], dtype=np.float32)
    for h, _, t in train_t:
        deg_arr[h] += 1.0
        deg_arr[t] += 1.0
    deg_t = torch.tensor(deg_arr, device=device)

    # 1. Baseline ID-only (no prov)
    m_base = ChannelKGE(args.model, graph["num_entities"], graph["num_relations"], args.dim, args.gamma, None).to(device)
    m_base = train_channel(m_base, train_t, val_t, all_set, graph, W_train, False, args, device, seed_offset=0)

    # 2. Structural (+Prov)
    m_struct = ChannelKGE(args.model, graph["num_entities"], graph["num_relations"], args.dim, args.gamma, None).to(device)
    m_struct = train_channel(m_struct, train_t, val_t, all_set, graph, W_train, True, args, device, seed_offset=0)

    # 3. SapBERT-Residual (+Prov)
    m_sem = ChannelKGE(args.model, graph["num_entities"], graph["num_relations"], args.dim, args.gamma, graph["text_emb"], args.text_dropout).to(device)
    m_sem = train_channel(m_sem, train_t, val_t, all_set, graph, W_train, True, args, device, seed_offset=100)

    # 4. SapBERT-Residual (no prov) for clean ablation
    m_sem_np = ChannelKGE(args.model, graph["num_entities"], graph["num_relations"], args.dim, args.gamma, graph["text_emb"], args.text_dropout).to(device)
    m_sem_np = train_channel(m_sem_np, train_t, val_t, all_set, graph, W_train, False, args, device, seed_offset=100)

    stats_b = estimate_score_stats(m_base, train_t, graph["num_entities"], device, args.seed)
    stats_s = estimate_score_stats(m_struct, train_t, graph["num_entities"], device, args.seed)
    stats_m = estimate_score_stats(m_sem, train_t, graph["num_entities"], device, args.seed)
    stats_mnp = estimate_score_stats(m_sem_np, train_t, graph["num_entities"], device, args.seed)

    variants = [
        ("1. ID-Baseline (no prov) ", m_base,   None,     stats_b, None,      1.0),
        ("2. Struct (+Prov)        ", m_struct, None,     stats_s, None,      1.0),
        ("3. SapBERT-Res (+Prov)   ", None,     m_sem,    None,    stats_m,   0.0),
        ("4. Dual-Space (no prov)  ", m_base,   m_sem_np, stats_b, stats_mnp, args.lam),
        (f"5. DSP-KGE (lam={args.lam:.1f})   ", m_struct, m_sem,    stats_s, stats_m,   args.lam),
    ]

    print(f"\n==================== {args.model.upper()} | {args.split} | seed={args.seed} (n_test={len(test_t)}) ====================")
    results = {}
    for name, ms, mm, sts, stm, lam in variants:
        r_all = evaluate_dual(ms, mm, test_t, all_set, graph, deg_t, sts, stm, lam, device, type_filtered=False)
        r_tf = evaluate_dual(ms, mm, test_t, all_set, graph, deg_t, sts, stm, lam, device, type_filtered=True)
        print(
            f"{name:26s} | All-MRR={r_all['mrr']:.4f} (H@1={r_all['hits1']:.4f}, H@10={r_all['hits10']:.4f}) | "
            f"Type-MRR={r_tf['mrr']:.4f} (H@1={r_tf['hits1']:.4f}, H@10={r_tf['hits10']:.4f}) | PDA={r_tf['pda']:.4f}"
        )
        results[name.strip()] = {"all": r_all, "type": r_tf}

    if args.out_json:
        Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
        with open(args.out_json, "w") as f:
            json.dump({"config": vars(args), "results": results}, f, indent=2)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--nodes", default="data/processed/nodes_consolidated.tsv")
    p.add_argument("--edges", default="data/processed/edges_consolidated.tsv")
    p.add_argument("--pmid_years", default="data/processed/pmid_years.tsv")
    p.add_argument("--sapbert", default="data/processed/sapbert_node_emb.pt")
    p.add_argument("--model", default="rotate", choices=["rotate", "transe", "distmult", "complex"])
    p.add_argument("--split", default="random", choices=["random", "translational", "temporal", "temporal_inductive"])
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
    p.add_argument("--text_dropout", type=float, default=0.15)
    p.add_argument("--struct_reg", type=float, default=1e-4)
    p.add_argument("--lam", type=float, default=0.5)
    p.add_argument("--eval_every", type=int, default=25)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--out_json", default="")
    run(p.parse_args())
