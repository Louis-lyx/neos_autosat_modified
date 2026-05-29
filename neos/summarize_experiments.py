#!/usr/bin/env python3
import argparse
import csv
import json
import re
from pathlib import Path


QUERY_RE = re.compile(r"queries=(\d+)\s+iteration=(\d+)\s+approx-key=([01]+)")
TIME_RE = re.compile(r"time:\s*([0-9.]+)")
SAMPLED_RE = re.compile(r"sampled-key-err\((\d+)\):\s*([0-9.eE+-]+)")
ERROR_RE = re.compile(r"error:\s*([0-9.eE+-]+)")
REINFORCED_RE = re.compile(r"reinforced:\s*(\d+)")
POST_RE = re.compile(r"\[post_verify\]\s+round\s+\d+\s+err=([0-9.eE+-]+)")
LLM_ACCEPT_RE = re.compile(r"\[llm\]\s+iteration\s+(\d+)\s+accepted=(\d+)\s+rejected=(\d+)")
LLM_SKIP_RE = re.compile(r"\[llm\]\s+skip iteration\s+(\d+):\s+(.+)")


def parse_log(path):
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    q = QUERY_RE.search(text)
    sampled = SAMPLED_RE.search(text)
    llm_rounds = [
        {"iteration": int(i), "accepted": int(a), "rejected": int(r)}
        for i, a, r in LLM_ACCEPT_RE.findall(text)
    ]
    llm_skips = [
        {"iteration": int(i), "reason": reason.strip()}
        for i, reason in LLM_SKIP_RE.findall(text)
    ]
    errors = [float(x) for x in ERROR_RE.findall(text)]
    post = [float(x) for x in POST_RE.findall(text)]
    reinforced = [int(x) for x in REINFORCED_RE.findall(text)]
    return {
        "log": str(path),
        "approx_converged": "approx-converged!" in text,
        "queries": int(q.group(1)) if q else None,
        "iteration": int(q.group(2)) if q else None,
        "approx_key": q.group(3) if q else "",
        "time": float(TIME_RE.findall(text)[-1]) if TIME_RE.findall(text) else None,
        "sampled_key_err_n": int(sampled.group(1)) if sampled else None,
        "sampled_key_err": float(sampled.group(2)) if sampled else None,
        "max_error_check": max(errors) if errors else None,
        "last_error_check": errors[-1] if errors else None,
        "post_verify_rounds": len(post),
        "post_verify_max_err": max(post) if post else None,
        "total_reinforced": sum(reinforced),
        "llm_rounds": len(llm_rounds),
        "llm_accepted": sum(x["accepted"] for x in llm_rounds),
        "llm_rejected": sum(x["rejected"] for x in llm_rounds),
        "llm_skips": len(llm_skips),
    }


def add_baseline_deltas(rows):
    baselines = {}
    for row in rows:
        stem = Path(row["log"]).stem
        key = stem
        key = re.sub(r"_?(baseline|llm_skip|conservative_prompt|framework_only|fallback|rule_fallback|real_llm.*)$", "", key)
        if "baseline" in stem and row.get("time") is not None:
            baselines[key] = row
    for row in rows:
        stem = Path(row["log"]).stem
        key = re.sub(r"_?(baseline|llm_skip|conservative_prompt|framework_only|fallback|rule_fallback|real_llm.*)$", "", stem)
        base = baselines.get(key)
        if not base:
            row["time_delta_vs_baseline"] = None
            row["query_delta_vs_baseline"] = None
            continue
        row["time_delta_vs_baseline"] = (
            round(row["time"] - base["time"], 6)
            if row.get("time") is not None and base.get("time") is not None else None
        )
        row["query_delta_vs_baseline"] = (
            row["queries"] - base["queries"]
            if row.get("queries") is not None and base.get("queries") is not None else None
        )
    return rows


def write_csv(rows, path):
    scalar_keys = [k for k in rows[0].keys() if not isinstance(rows[0][k], (list, dict))]
    with Path(path).open("w", newline="", encoding="utf-8") as fout:
        writer = csv.DictWriter(fout, fieldnames=scalar_keys)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k) for k in scalar_keys})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("logs", nargs="+")
    ap.add_argument("--json-out", default="experiment_summary.json")
    ap.add_argument("--csv-out", default="experiment_summary.csv")
    ap.add_argument("--pretty", action="store_true")
    args = ap.parse_args()

    rows = add_baseline_deltas([parse_log(p) for p in args.logs])
    Path(args.json_out).write_text(
        json.dumps(rows, indent=2 if args.pretty else None, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    write_csv(rows, args.csv_out)
    print(f"[experiments] wrote {args.json_out} and {args.csv_out}")


if __name__ == "__main__":
    main()
