#!/usr/bin/env python3
"""Fetch publication years for all PMIDs in edges_consolidated.tsv via NCBI esummary."""
import re
import time
import json
import urllib.request
from pathlib import Path
import pandas as pd

EDGES_PATH = Path("data/processed/edges_consolidated.tsv")
OUT_PATH = Path("data/processed/pmid_years.tsv")

edges = pd.read_csv(EDGES_PATH, sep="\t")
pmids = sorted({
    str(x).split(".")[0].strip()
    for x in edges["evidence_pmid"].dropna()
    if str(x).split(".")[0].strip().isdigit()
})
print(f"Fetching publication years for {len(pmids)} unique PMIDs...")

rows = []
batch_size = 200
for i in range(0, len(pmids), batch_size):
    batch = pmids[i:i + batch_size]
    url = (
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
        f"?db=pubmed&retmode=json&id={','.join(batch)}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "DietIBD-KG/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    result = data.get("result", {})
    for pmid in batch:
        rec = result.get(pmid, {})
        pubdate = str(rec.get("pubdate", ""))
        m = re.search(r"(19|20)\d{2}", pubdate)
        year = int(m.group(0)) if m else None
        rows.append({"pmid": pmid, "pub_year": year, "pubdate_raw": pubdate})
    time.sleep(0.35)  # stay well under NCBI's 3 req/sec limit

df = pd.DataFrame(rows)
df.to_csv(OUT_PATH, sep="\t", index=False)
print(f"Saved {len(df)} PMIDs to {OUT_PATH} (missing years: {df['pub_year'].isna().sum()})")

# Preview year distribution on literature edges
edges["pmid_clean"] = edges["evidence_pmid"].apply(
    lambda x: str(x).split(".")[0].strip() if pd.notna(x) else None
)
merged = edges.merge(df[["pmid", "pub_year"]], left_on="pmid_clean", right_on="pmid", how="left")
lit = merged[merged["sources"] == "LLM"]
print("\n--- Literature edges by publication year (top 12 years) ---")
print(lit["pub_year"].value_counts().sort_index().tail(12).to_string())

# Check candidate temporal & translational split counts (unique triples)
human_designs = {"rct", "cohort", "case_control", "meta_analysis"}
grp = merged.groupby(["subject_id", "predicate", "object_id"]).agg(
    is_curated=("sources", lambda s: any(x != "LLM" for x in s)),
    has_human=("evidence_type", lambda s: any(str(x) in human_designs for x in s)),
    min_year=("pub_year", "min"),
).reset_index()

for cutoff in (2024, 2025):
    tr = grp[grp["is_curated"] | (grp["min_year"] < cutoff)]
    tr_ents = set(tr["subject_id"]) | set(tr["object_id"])
    fut = grp[(~grp["is_curated"]) & (grp["min_year"] >= cutoff) &
              grp["subject_id"].isin(tr_ents) & grp["object_id"].isin(tr_ents)]
    print(f"\n[Temporal cutoff >= {cutoff}] train={len(tr)} | transductive future (val+test)={len(fut)}")

tr_h = grp[~(grp["has_human"] & (~grp["is_curated"]))]
tr_h_ents = set(tr_h["subject_id"]) | set(tr_h["object_id"])
hum = grp[grp["has_human"] & (~grp["is_curated"]) &
          grp["subject_id"].isin(tr_h_ents) & grp["object_id"].isin(tr_h_ents)]
print(f"[Translational -> Human Clinical] train={len(tr_h)} | transductive human (val+test)={len(hum)}")
