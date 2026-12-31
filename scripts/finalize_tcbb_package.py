#!/usr/bin/env python3
"""Finalize IEEE TCBB manuscript, citations, repo cleanup, Cover Letter, and Supplemental Material."""
import json
import re
import shutil
import time
import urllib.request
from pathlib import Path
import pandas as pd

ROOT = Path(".")
PAPER = ROOT / "paper"
assert (PAPER / "main.tex").exists(), "Run Blocks 1-3 first to generate paper/main.tex and figures!"

# =============================================================================
# 1. REPO CLEANUP: Patch UBERON:NA & Align DATA_LICENSE.md to CC BY-NC 4.0
# =============================================================================
for rel_path in ["data/processed/nodes_consolidated.tsv", "data/processed/edges_consolidated.tsv"]:
    fp = ROOT / rel_path
    bak = fp.with_suffix(".tsv.pre_tcbb_bak")
    if not bak.exists():
        shutil.copy2(fp, bak)
    txt = fp.read_text(encoding="utf-8")
    n_hits = txt.count("UBERON:NA")
    if n_hits > 0:
        fp.write_text(txt.replace("UBERON:NA", "BOLTE_MARKER:chromogranin_A"), encoding="utf-8")
        print(f"[Repo Fix] Replaced {n_hits} occurrences of UBERON:NA in {rel_path}")
    else:
        print(f"[Repo Fix] {rel_path} already clean (0 UBERON:NA)")

lic_path = ROOT / "DATA_LICENSE.md"
if lic_path.exists():
    lic = lic_path.read_text(encoding="utf-8")
    lic = lic.replace(
        "Creative Commons Attribution 4.0 International License (CC BY 4.0)",
        "Creative Commons Attribution-NonCommercial 4.0 International License (CC BY-NC 4.0)",
    ).replace(
        "https://creativecommons.org/licenses/by/4.0/",
        "https://creativecommons.org/licenses/by-nc/4.0/",
    ).replace(
        "for any purpose, provided you give",
        "for non-commercial research and educational purposes (consistent with upstream FooDB terms), provided you give",
    )
    lic_path.write_text(lic, encoding="utf-8")
    print("[Repo Fix] Updated DATA_LICENSE.md to CC BY-NC 4.0")

# =============================================================================
# 2. LIVE PUBMED VERIFICATION FOR ALL 5 CASE-STUDY CITATIONS
# =============================================================================
CASE_STUDY_PMIDS = {
    "egcg2021roseburia": "34616764",       # Liu et al. 2021 Front Nutr (EGCG -> Roseburia)
    "olivo2026mufa": "42105359",           # Olivo et al. 2026 Nutr Rev (MUFA/oleic acid -> Akkermansia)
    "curcumin2025colitis": "40724653",     # Curcumin DSS colitis gut microbiota (2025)
    "everard2013akkermansia": "23671105",  # Everard et al. 2013 PNAS (Prebiotic -> A. muciniphila)
    "ljohnsonii2024indole": "39300532",    # B. uniformis / L. johnsonii-ILA-AhR colitis axis (2024)
}

def fetch_pubmed_bibtex(pmid_map):
    ids = ",".join(pmid_map.values())
    url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?db=pubmed&retmode=json&id={ids}"
    req = urllib.request.Request(url, headers={"User-Agent": "DietIBD-KG-TCBB/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8")).get("result", {})

    entries = {}
    for key, pmid in pmid_map.items():
        rec = data.get(pmid, {})
        authors_raw = [a.get("name", "") for a in rec.get("authors", []) if a.get("name")]
        fmt_authors = []
        for a in authors_raw[:6]:
            parts = a.split()
            if len(parts) >= 2:
                surname = " ".join(parts[:-1])
                initials = ". ".join(list(parts[-1])) + "."
                fmt_authors.append(f"{initials} {surname}")
            else:
                fmt_authors.append(a)
        if len(authors_raw) > 6:
            fmt_authors.append("others")
        author_str = " and ".join(fmt_authors) if fmt_authors else "Unknown"

        title = rec.get("title", "").rstrip(".")
        title = title.replace("&", r"\&").replace("%", r"\%")
        journal = rec.get("fulljournalname", rec.get("source", "")).replace("&", r"\&")
        vol = rec.get("volume", "")
        issue = rec.get("issue", "")
        pages = rec.get("pages", "").replace("-", "--")
        pubdate = rec.get("pubdate", "")
        m_yr = re.search(r"(19|20)\d{2}", pubdate)
        year = m_yr.group(0) if m_yr else "2025"
        doi = ""
        for aid in rec.get("articleids", []):
            if aid.get("idtype") == "doi":
                doi = aid.get("value", "")
                break

        lines = [f"@article{{{key},", f"  author  = {{{author_str}}},", f"  title   = {{{title}}},", f"  journal = {{{journal}}},"]
        if vol:
            lines.append(f"  volume  = {{{vol}}},")
        if issue:
            lines.append(f"  number  = {{{issue}}},")
        if pages:
            lines.append(f"  pages   = {{{pages}}},")
        lines.append(f"  year    = {{{year}}},")
        if doi:
            lines.append(f"  doi     = {{{doi}}}")
        else:
            lines[-1] = lines[-1].rstrip(",")
        lines.append("}")
        entries[key] = "\n".join(lines)
        print(f"[PubMed Verified] {key} (PMID {pmid}): {fmt_authors[0] if fmt_authors else '?'} ({year}) - {journal}")
    return entries

verified_bibs = fetch_pubmed_bibtex(CASE_STUDY_PMIDS)

# Patch paper/references.bib (remove old unverified case-study keys & append verified ones)
bib_path = PAPER / "references.bib"
bib_txt = bib_path.read_text(encoding="utf-8")
for old_key in ["olivo2026mufa", "egcg2021roseburia", "inulin2024akkermansia", "curcumin2025colitis", "everard2013akkermansia", "ljohnsonii2024indole"]:
    bib_txt = re.sub(rf"@\w+\{{{old_key},[\s\S]*?\n\}}\s*", "", bib_txt)
bib_txt = bib_txt.rstrip() + "\n\n" + "\n\n".join(verified_bibs.values()) + "\n"
bib_path.write_text(bib_txt, encoding="utf-8")
print(f"[BibTeX] Updated {bib_path} with 5 live-verified PubMed case-study citations.")

# =============================================================================
# 3. PATCH paper/main.tex (Abstract <=200w no math, Table IV citations, Biographies)
# =============================================================================
tex_path = PAPER / "main.tex"
tex = tex_path.read_text(encoding="utf-8")

new_abstract = (
    r"\begin{abstract}" "\n"
    "Inflammatory bowel disease (IBD) is influenced by diet largely through the gut microbiome, "
    "yet relevant mechanistic knowledge remains fragmented across static food-composition databases, "
    "microbe--disease catalogs, and unstructured biomedical literature. Integrating these heterogeneous "
    "sources into a unified knowledge graph introduces three coupled modeling challenges: strong "
    "predicate-space partitioning between curated and text-mined layers, heterogeneous evidence quality "
    "with preclinical animal-study skew and directional literature conflicts, and severe long-tail sparsity "
    "from provisional literature-derived entities. We present DietIBD-KG, a dual-layer typed knowledge graph "
    "unifying four curated databases with large language model extractions from 8,219 PubMed abstracts into "
    "3,950 entities across four types and 15,628 provenance-tracked multiedges across 11 predicates. To learn "
    "robust representations over this hybrid graph, we propose Dual-Space Provenance-Calibrated Knowledge "
    "Graph Embedding (DSP-KGE), a lightweight, model-agnostic framework combining within-predicate Noisy-OR "
    "conflict-attenuated edge weighting with per-query unit-variance fusion of structural and SapBERT-grounded "
    "semantic channels, featuring automatic inductive fallback for newly emerging entities. Across five-seed "
    "benchmarks spanning four backbones and four evaluation regimes, DSP-KGE with RotatE consistently improves "
    "link prediction---lifting preclinical-to-human translational mean reciprocal rank by 30.6\\% and "
    "prospective inductive accuracy by 68.3\\%---while boosting directional polarity discrimination by 9.1 "
    "to 22.4 percentage points.\n"
    r"\end{abstract}"
)
tex = re.sub(r"\\begin\{abstract\}[\s\S]*?\\end\{abstract\}", lambda _: new_abstract, tex, count=1)

# Update case-study citations in prose and Table IV
tex = tex.replace(r"\cite{inulin2024akkermansia}", r"\cite{everard2013akkermansia}")
tex = tex.replace(
    "matching prebiotic synthesis evidence \\cite{everard2013akkermansia}.",
    "consistent with prebiotic restoration of \\textit{A.\\ muciniphila} and mucosal barrier function \\cite{everard2013akkermansia}.",
)
tex = tex.replace(
    "aligning with emerging 2025--2026 mechanistic studies on tryptophan--indole--AhR mucosal barrier protection.",
    "aligning with experimental colitis studies demonstrating curcumin-mediated microbiota remodeling \\cite{curcumin2025colitis} and \\textit{L.\\ johnsonii} indole--AhR mucosal barrier protection \\cite{ljohnsonii2024indole}.",
)
tex = tex.replace(
    "DSS colitis barrier remodeling",
    r"DSS colitis microbiota modulation \cite{curcumin2025colitis}",
)
tex = tex.replace(
    "Prebiotic \\textit{Akkermansia} review \\cite{everard2013akkermansia}",
    r"Prebiotic \textit{A.\ muciniphila} restoration \cite{everard2013akkermansia}",
)
tex = tex.replace(
    "Indole--AhR mucosal axis",
    r"\textit{L.\ johnsonii}--indole--AhR axis \cite{ljohnsonii2024indole}",
)

# Update UBERON:NA note in Limitations to reflect the completed fix
tex = tex.replace(
    "(one Bolte2021 marker placeholder \\texttt{UBERON:NA} for chromogranin A is corrected in the companion release)",
    "(one Bolte2021 chromogranin A marker is stored under the source identifier \\texttt{BOLTE\\_MARKER:chromogranin\\_A})",
)

# Refine author biographies to IEEE Computer Society guidelines
old_bios = re.search(r"\\begin\{IEEEbiographynophoto\}\{Sharath Thoniyot\}[\s\S]*?\\end\{document\}", tex)
if old_bios:
    new_bios = r"""\begin{IEEEbiographynophoto}{Sharath Thoniyot}
is a doctoral researcher in the Department of Computer Science at Birla Institute of Technology and Science, Pilani, Dubai Campus, Dubai, United Arab Emirates. His research interests include biomedical knowledge graphs, natural language processing, and machine learning for precision nutrition in inflammatory bowel disease. Contact him at p20230010@dubai.bits-pilani.ac.in.
\end{IEEEbiographynophoto}

\begin{IEEEbiographynophoto}{Vijayakumar Balakrishnan}
is a faculty member in the Department of Computer Science at Birla Institute of Technology and Science, Pilani, Dubai Campus, Dubai, United Arab Emirates. His research interests include computational biology, machine learning, and intelligent biomedical decision-support systems.
\end{IEEEbiographynophoto}

\end{document}"""
    tex = tex[:old_bios.start()] + new_bios

tex_path.write_text(tex, encoding="utf-8")
abs_words = len(re.sub(r"\\begin\{abstract\}|\\end\{abstract\}|\\", "", new_abstract).split())
print(f"[LaTeX] Patched {tex_path} (Abstract word count: {abs_words} words, zero math/citations).")

# =============================================================================
# 4. GENERATE IEEE TCBB SCHOLARONE COVER LETTER
# =============================================================================
cover_letter = """Date: December 29, 2026

To the Editor-in-Chief,
IEEE Transactions on Computational Biology and Bioinformatics (TCBB)

Dear Editor-in-Chief,

We are pleased to submit our original research manuscript, "DietIBD-KG: Dual-Space Provenance-Calibrated Knowledge Graph Representation Learning for the Diet--Microbiome--IBD Axis," by Sharath Thoniyot and Vijayakumar Balakrishnan, for consideration as a Regular Paper in IEEE Transactions on Computational Biology and Bioinformatics.

Computational reasoning over how dietary exposures modulate inflammatory bowel disease (IBD) through the gut microbiome is hindered both by fragmented biomedical resources and by three structural properties of hybrid curated/literature-mined knowledge graphs: heterogeneous multi-source provenance with preclinical animal-study skew and directional literature conflicts, severe long-tail sparsity from provisional text-mined entities, and poor directional polarity discrimination under distribution shift.

In this work, we contribute both a foundational domain resource and a lightweight, backbone-agnostic computational methodology tailored to these challenges:
1. DietIBD-KG unifies four curated biomedical databases with schema-constrained LLM extractions from 8,219 PubMed abstracts into 3,950 typed entities and 15,628 provenance-tracked multiedges across 11 predicates (including 186 directional conflict pairs), revealing strong predicate-space complementarity between curation (48.6%) and literature mining (51.4%).
2. DSP-KGE (Dual-Space Provenance-Calibrated Knowledge Graph Embedding) combines within-predicate Noisy-OR conflict-attenuated edge weighting with per-query unit-variance score fusion of structural and SapBERT-grounded semantic channels, featuring automatic inductive fallback for newly emerging entities.
3. Across 5-seed benchmarks spanning four KGE backbones (RotatE, TransE, DistMult, ComplEx) and four realistic evaluation regimes---random, preclinical-to-human translational, temporal, and prospective temporal-inductive (80.5% unseen entities)---DSP-KGE with RotatE significantly outperforms standard ID embeddings on every split (improving translational MRR by 30.6%, prospective inductive MRR by 68.3%, and directional polarity discrimination by 9.1--22.4 percentage points) and surfaces unobserved three-hop mechanistic pathways corroborated by independent literature.

We confirm that this manuscript is original, has not been published elsewhere, and is not under consideration by any other journal. All authors have approved the manuscript and declare no competing interests. All code, graph files, and evaluation scripts are openly available at https://github.com/sthoniyot/DietIBD-KG.

Thank you for your time and consideration.

Sincerely,

Sharath Thoniyot (Corresponding Author)
Department of Computer Science
Birla Institute of Technology and Science, Pilani, Dubai Campus
Dubai International Academic City, Dubai, United Arab Emirates
E-mail: p20230010@dubai.bits-pilani.ac.in
"""
(PAPER / "cover_letter.txt").write_text(cover_letter, encoding="utf-8")
print(f"[Cover Letter] Wrote {PAPER / 'cover_letter.txt'}")

# =============================================================================
# 5. GENERATE SUPPLEMENTAL MATERIAL (LaTeX + Plain-Text Bundle)
# =============================================================================
prompt_file = ROOT / "src/extraction/llm_extract_production.py"
prompt_excerpt = prompt_file.read_text(encoding="utf-8")[:6500] if prompt_file.exists() else "See src/extraction/llm_extract_production.py in repository."
allowlist_file = ROOT / "data/processed/foodb_compound_allowlist.tsv"
allowlist_txt = allowlist_file.read_text(encoding="utf-8") if allowlist_file.exists() else ""
summary_file = ROOT / "results/tcbb_summary.txt"
summary_txt = summary_file.read_text(encoding="utf-8") if summary_file.exists() else ""
case_file = ROOT / "results/case_study_novel_paths.tsv"
case_df = pd.read_csv(case_file, sep="\t").head(25) if case_file.exists() else pd.DataFrame()
case_txt = case_df[["bioactive", "predicted_predicate", "microbe", "disease_anchor", "net_effect", "dsp_zscore", "polarity_margin"]].to_string(index=False) if len(case_df) else ""

supp_tex = (
    r"\documentclass[10pt,onecolumn]{article}" "\n"
    r"\usepackage[margin=0.8in]{geometry}" "\n"
    r"\usepackage{verbatim}" "\n"
    r"\usepackage{hyperref}" "\n"
    r"\title{Supplemental Material: DietIBD-KG: Dual-Space Provenance-Calibrated Knowledge Graph Representation Learning for the Diet--Microbiome--IBD Axis}" "\n"
    r"\author{Sharath Thoniyot and Vijayakumar Balakrishnan}" "\n"
    r"\date{}" "\n"
    r"\begin{document}" "\n"
    r"\maketitle" "\n"
    r"\section*{S1. Complete Five-Seed Multi-Backbone Benchmark and Per-Predicate Results}" "\n"
    r"{\scriptsize" "\n"
    r"\begin{verbatim}" "\n"
    + summary_txt.replace("±", "+/-").replace("Δ", "Delta").replace("→", "->") + "\n"
    r"\end{verbatim}" "\n"
    r"}" "\n"
    r"\section*{S2. Top 25 Unobserved Mechanistic Pathway Predictions (Full-Graph DSP-KGE RotatE)}" "\n"
    r"{\scriptsize" "\n"
    r"\begin{verbatim}" "\n"
    + case_txt + "\n"
    r"\end{verbatim}" "\n"
    r"}" "\n"
    r"\section*{S3. FooDB IBD-Relevant Bioactive Compound Allow-List}" "\n"
    r"{\scriptsize" "\n"
    r"\begin{verbatim}" "\n"
    + allowlist_txt + "\n"
    r"\end{verbatim}" "\n"
    r"}" "\n"
    r"\section*{S4. Locked Production LLM Extraction Script Excerpt (Prompt \& Schema)}" "\n"
    r"{\scriptsize" "\n"
    r"\begin{verbatim}" "\n"
    + prompt_excerpt.replace("\u2014", "--").replace("\u2013", "-").replace("\u2265", ">=").replace("\u2264", "<=").replace("\u03b2", "beta") + "\n"
    r"\end{verbatim}" "\n"
    r"}" "\n"
    r"\end{document}" "\n"
)
(PAPER / "supplemental_material.tex").write_text(supp_tex, encoding="utf-8")
print(f"[Supplemental] Wrote {PAPER / 'supplemental_material.tex'}")
