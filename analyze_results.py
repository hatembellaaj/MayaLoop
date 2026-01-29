#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Analyze IVR identity results (CSV or JSONL) and export ready-to-paste tables for the paper.

Usage:
  python analyze_results.py --input results.csv --outdir out/
  python analyze_results.py --input results.jsonl --outdir out/ --split-col split --eval-split test --plots

Expected columns (minimal):
  call_id, campaign_id, roster_size,
  duration_capture_ms, duration_asr_ms, duration_llm_ms, duration_fusion_ms, duration_end2end_ms,
  asr_nbest, decision, selected_row_code, gt_row_code, match_correct

Optional columns:
  calibrated_confidence (float in [0,1]),
  split (train/dev/test), ablation_flags (semicolon-separated flags, e.g., "no_phonetic;uncalibrated")

Outputs (in outdir):
  overall.csv
  per_campaign.csv
  latency_breakdown.csv
  ablations.csv           (only if ablation_flags present)
  reliability_bins.csv    (only if calibrated_confidence present)
  (if --plots) reliability_diagram.png, latency_breakdown.png
"""

import argparse
import os
import sys
import math
import json
import gzip
import numpy as np
import pandas as pd

# ---------- Helpers ----------

REQUIRED_COLS = [
    "call_id", "campaign_id", "roster_size",
    "duration_capture_ms", "duration_asr_ms", "duration_llm_ms", "duration_fusion_ms", "duration_end2end_ms",
    "asr_nbest", "decision", "selected_row_code", "gt_row_code", "match_correct"
]

OPTIONAL_COLS = ["calibrated_confidence", "split", "ablation_flags"]

DECISION_SET = {"ACCEPT", "CONFIRM", "REPROMPT"}

def read_table(path: str) -> pd.DataFrame:
    ext = os.path.splitext(path)[1].lower()
    if ext in [".csv"]:
        return pd.read_csv(path)
    if ext in [".jsonl", ".jl"]:
        # robust JSONL reader
        rows = []
        open_fn = gzip.open if path.endswith(".gz") else open
        with open_fn(path, "rt", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rows.append(json.loads(line))
        return pd.DataFrame(rows)
    raise ValueError(f"Unsupported file type: {ext}. Use .csv or .jsonl")

def validate_schema(df: pd.DataFrame):
    missing = [c for c in REQUIRED_COLS if c not in df.columns]
    if missing:
        raise ValueError(f"Missing required columns: {missing}")
    # Basic cleaning
    df["decision"] = df["decision"].astype(str).str.upper().str.strip()
    bad_dec = set(df["decision"].unique()) - DECISION_SET
    if bad_dec:
        print(f"[WARN] Unexpected decisions found (kept as-is): {bad_dec}", file=sys.stderr)
    # Types
    num_cols = [
        "roster_size",
        "duration_capture_ms","duration_asr_ms","duration_llm_ms","duration_fusion_ms","duration_end2end_ms",
        "asr_nbest","match_correct"
    ]
    for c in num_cols:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    if "calibrated_confidence" in df.columns:
        df["calibrated_confidence"] = pd.to_numeric(df["calibrated_confidence"], errors="coerce").clip(0,1)
    return df.dropna(subset=["duration_end2end_ms", "match_correct"])

def pct(series):
    return float(series.mean()) * 100.0

def p50(series):
    return float(np.percentile(series, 50))

def p90(series):
    return float(np.percentile(series, 90))

def bootstrap_ci_mean(x, n_boot=2000, alpha=0.05, rng=None):
    rng = np.random.default_rng(rng)
    x = np.asarray(x, dtype=float)
    if x.size == 0:
        return (math.nan, math.nan)
    stats = []
    for _ in range(n_boot):
        samp = rng.choice(x, size=x.size, replace=True)
        stats.append(np.mean(samp))
    lo = np.percentile(stats, 100*alpha/2)
    hi = np.percentile(stats, 100*(1-alpha/2))
    return (float(lo), float(hi))

def compute_overall(df: pd.DataFrame) -> pd.DataFrame:
    # Identity Top-1 = mean(match_correct)
    top1 = pct(df["match_correct"])
    # FCR = among ACCEPT, incorrect rate
    accept = df[df["decision"] == "ACCEPT"]
    fcr = pct((accept["match_correct"] == 0)) if len(accept) else 0.0
    # Decision shares
    confirm_pct = pct(df["decision"].eq("CONFIRM"))
    reprompt_pct = pct(df["decision"].eq("REPROMPT"))
    # Latency
    p50_e2e = p50(df["duration_end2end_ms"])
    p90_e2e = p90(df["duration_end2end_ms"])
    return pd.DataFrame([{
        "Identity_Top1_pct": round(top1, 2),
        "FalseCommitRate_pct": round(fcr, 2),
        "Confirm_pct": round(confirm_pct, 2),
        "Reprompt_pct": round(reprompt_pct, 2),
        "P50_Latency_ms": round(p50_e2e, 1),
        "P90_Latency_ms": round(p90_e2e, 1),
        "N_calls": int(len(df))
    }])

def compute_per_campaign(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for cid, g in df.groupby("campaign_id"):
        row = {
            "campaign_id": cid,
            "roster_size": int(np.nanmedian(g["roster_size"])) if "roster_size" in g else None,
            "Identity_Top1_pct": round(pct(g["match_correct"]), 2),
            "FalseCommitRate_pct": round(pct((g["decision"]=="ACCEPT") & (g["match_correct"]==0)), 2),
            "Confirm_pct": round(pct(g["decision"]=="CONFIRM"), 2),
            "Reprompt_pct": round(pct(g["decision"]=="REPROMPT"), 2),
            "P50_Latency_ms": round(p50(g["duration_end2end_ms"]), 1),
            "P90_Latency_ms": round(p90(g["duration_end2end_ms"]), 1),
            "N_calls": int(len(g))
        }
        rows.append(row)
    out = pd.DataFrame(rows).sort_values(by="campaign_id")
    return out

def compute_latency_breakdown(df: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame([{
        "mean_capture_ms": round(float(df["duration_capture_ms"].mean()), 1),
        "mean_asr_ms": round(float(df["duration_asr_ms"].mean()), 1),
        "mean_llm_ms": round(float(df["duration_llm_ms"].mean()), 1) if "duration_llm_ms" in df else math.nan,
        "mean_fusion_ms": round(float(df["duration_fusion_ms"].mean()), 1),
        "P50_end2end_ms": round(p50(df["duration_end2end_ms"]), 1),
        "P90_end2end_ms": round(p90(df["duration_end2end_ms"]), 1)
    }])

def compute_reliability_bins(df: pd.DataFrame, n_bins: int = 10) -> pd.DataFrame:
    if "calibrated_confidence" not in df.columns:
        return pd.DataFrame()
    valid = df.dropna(subset=["calibrated_confidence"])
    if valid.empty:
        return pd.DataFrame()
    bins = np.linspace(0.0, 1.0, n_bins+1)
    labels = [f"[{bins[i]:.1f},{bins[i+1]:.1f})" for i in range(n_bins)]
    binned = pd.cut(valid["calibrated_confidence"], bins=bins, labels=labels, include_lowest=True)
    grouped = valid.groupby(binned)
    rows = []
    ece = 0.0
    for label, g in grouped:
        if len(g) == 0:
            continue
        conf_mean = float(g["calibrated_confidence"].mean())
        acc = float(g["match_correct"].mean())
        w = len(g) / len(valid)
        ece += w * abs(acc - conf_mean)
        rows.append({
            "bin": label,
            "bin_count": int(len(g)),
            "mean_confidence": round(conf_mean, 4),
            "empirical_accuracy": round(acc, 4),
            "abs_gap": round(abs(acc - conf_mean), 4)
        })
    out = pd.DataFrame(rows)
    out.attrs["ECE"] = ece
    return out

def compute_ablations(df: pd.DataFrame) -> pd.DataFrame:
    if "ablation_flags" not in df.columns:
        return pd.DataFrame()
    # Full (no flags)
    base = df[(df["ablation_flags"].isna()) | (df["ablation_flags"].astype(str).str.strip()=="")]
    if base.empty:
        # alternatively use the modal setting as base
        mode = df["ablation_flags"].astype(str).mode(dropna=True)
        base = df[df["ablation_flags"].astype(str) == ("" if mode.empty else mode.iloc[0])]
    def metrics(g):
        return {
            "Identity_Top1_pct": pct(g["match_correct"]),
            "P50_Latency_ms": p50(g["duration_end2end_ms"])
        }
    base_m = metrics(base)
    rows = []
    # split by each distinct flag (exploded)
    expl = df.copy()
    expl["flags_list"] = expl["ablation_flags"].fillna("").apply(lambda s: [f.strip() for f in s.split(";") if f.strip()] or ["<none>"])
    expl = expl.explode("flags_list")
    for flag, g in expl.groupby("flags_list"):
        if flag == "<none>":
            continue
        m = metrics(g)
        rows.append({
            "ablation": flag,
            "Delta_Top1_pp": round(m["Identity_Top1_pct"] - base_m["Identity_Top1_pct"], 2),
            "Delta_P50_ms": round(m["P50_Latency_ms"] - base_m["P50_Latency_ms"], 1),
            "N_calls": int(len(g))
        })
    return pd.DataFrame(rows).sort_values(by="ablation")

def ensure_outdir(path: str):
    os.makedirs(path, exist_ok=True)

# ---------- Plots (optional) ----------

def try_make_plots(outdir: str, latency_df: pd.DataFrame, rel_bins: pd.DataFrame):
    try:
        import matplotlib.pyplot as plt
    except Exception as e:
        print(f"[WARN] matplotlib not available, skipping plots: {e}", file=sys.stderr)
        return
    # Latency bar
    if not latency_df.empty:
        fig = plt.figure(figsize=(6,4))
        keys = ["mean_capture_ms","mean_asr_ms","mean_llm_ms","mean_fusion_ms"]
        vals = [latency_df[k].iloc[0] for k in keys if k in latency_df.columns]
        labels = [k.replace("mean_","").replace("_ms","") for k in keys if k in latency_df.columns]
        plt.bar(labels, vals)
        plt.ylabel("Mean latency (ms)")
        plt.title("Latency breakdown")
        plt.tight_layout()
        plt.savefig(os.path.join(outdir, "latency_breakdown.png"), dpi=180)
        plt.close(fig)
    # Reliability diagram
    if not rel_bins.empty:
        fig = plt.figure(figsize=(5,5))
        x = rel_bins["mean_confidence"].values
        y = rel_bins["empirical_accuracy"].values
        plt.plot([0,1],[0,1], linestyle="--")
        plt.scatter(x, y)
        plt.xlabel("Mean confidence")
        plt.ylabel("Empirical accuracy")
        plt.title("Reliability diagram (ECE≈{:.3f})".format(rel_bins.attrs.get("ECE", float("nan"))))
        plt.xlim(0,1); plt.ylim(0,1)
        plt.grid(True, alpha=0.3)
        plt.tight_layout()
        plt.savefig(os.path.join(outdir, "reliability_diagram.png"), dpi=180)
        plt.close(fig)

# ---------- Main ----------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True, help="Path to CSV or JSONL (optionally .gz)")
    ap.add_argument("--outdir", required=True, help="Output directory for CSVs (and plots if --plots)")
    ap.add_argument("--split-col", default=None, help="Name of the split column (e.g., 'split')")
    ap.add_argument("--eval-split", default=None, help="Which split to evaluate (e.g., 'test'). If set, filters to this split.")
    ap.add_argument("--ece-bins", type=int, default=10, help="Bins for reliability diagram (if calibrated_confidence present)")
    ap.add_argument("--plots", action="store_true", help="Export latency and reliability plots (PNG)")
    args = ap.parse_args()

    ensure_outdir(args.outdir)
    df = read_table(args.input)
    df = validate_schema(df)

    # Filter by split if requested
    if args.split_col and args.eval_split and args.split_col in df.columns:
        before = len(df)
        df = df[df[args.split_col].astype(str).str.lower() == args.eval_split.lower()]
        print(f"[INFO] Filtered by {args.split_col}=={args.eval_split}: {before} -> {len(df)} rows")

    # OVERALL
    overall_df = compute_overall(df)
    overall_df.to_csv(os.path.join(args.outdir, "overall.csv"), index=False)
    print("[OK] overall.csv")

    # PER CAMPAIGN
    per_campaign_df = compute_per_campaign(df)
    per_campaign_df.to_csv(os.path.join(args.outdir, "per_campaign.csv"), index=False)
    print("[OK] per_campaign.csv")

    # LATENCY BREAKDOWN
    latency_df = compute_latency_breakdown(df)
    latency_df.to_csv(os.path.join(args.outdir, "latency_breakdown.csv"), index=False)
    print("[OK] latency_breakdown.csv")

    # RELIABILITY / ECE
    rel_bins = compute_reliability_bins(df, n_bins=args.ece_bins)
    if not rel_bins.empty:
        rel_bins.to_csv(os.path.join(args.outdir, "reliability_bins.csv"), index=False)
        print("[OK] reliability_bins.csv (ECE ≈ {:.4f})".format(rel_bins.attrs.get("ECE", float("nan"))))
    else:
        print("[INFO] calibrated_confidence not found or empty; skipping reliability/ECE")

    # ABLATIONS
    ablations_df = compute_ablations(df)
    if not ablations_df.empty:
        ablations_df.to_csv(os.path.join(args.outdir, "ablations.csv"), index=False)
        print("[OK] ablations.csv")
    else:
        print("[INFO] no ablation_flags found; skipping ablations.csv")

    # PLOTS
    if args.plots:
        try_make_plots(args.outdir, latency_df, rel_bins)
        print("[OK] plots exported")

if __name__ == "__main__":
    main()
