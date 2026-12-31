#!/usr/bin/env python3
"""Precompute frozen SapBERT embeddings for all DietIBD-KG entities."""
import pandas as pd
import torch
import torch.nn.functional as F
from transformers import AutoTokenizer, AutoModel

MODEL_NAME = "cambridgeltl/SapBERT-from-PubMedBERT-fulltext"
NODES_PATH = "data/processed/nodes_consolidated.tsv"
OUT_PATH = "data/processed/sapbert_node_emb.pt"

device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
nodes = pd.read_csv(NODES_PATH, sep="\t")
texts = [f"{row['label']} ({row['type']})" for _, row in nodes.iterrows()]

print(f"Encoding {len(texts)} entities with {MODEL_NAME} on {device}...")
tok = AutoTokenizer.from_pretrained(MODEL_NAME)
enc = AutoModel.from_pretrained(MODEL_NAME).to(device).eval()

embs = []
bs = 256
with torch.no_grad():
    for i in range(0, len(texts), bs):
        batch = tok(texts[i:i+bs], padding=True, truncation=True, max_length=64, return_tensors="pt").to(device)
        cls_emb = enc(**batch).last_hidden_state[:, 0, :]  # SapBERT uses [CLS]
        embs.append(F.normalize(cls_emb, p=2, dim=-1).cpu())

X = torch.cat(embs, dim=0)
torch.save({"ids": nodes["id"].astype(str).tolist(), "embeddings": X}, OUT_PATH)
print(f"Saved {tuple(X.shape)} tensor to {OUT_PATH}")
