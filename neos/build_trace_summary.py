#!/usr/bin/env python3
import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path


ERROR_RE = re.compile(r"error:\s*([0-9.eE+-]+)")
LOW_HD_RE = re.compile(r"low_hd_count:\s*(\d+)")
POST_RE = re.compile(r"\[post_verify\]\s+round\s+(\d+)\s+err=([0-9.eE+-]+)")
SKIP_RE = re.compile(r"\[llm\]\s+skip iteration\s+(\d+):\s+(.+)")


def load_json(path, default):
    if not path:
        return default
    p = Path(path)
    if not p.exists() or p.stat().st_size == 0:
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return default


def load_jsonl(path):
    rows = []
    if not path:
        return rows
    p = Path(path)
    if not path or not p.exists():
        return rows
    for raw in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            rows.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    return rows


def parse_run_log(path):
    if not path or not Path(path).exists():
        return {
            "recent_error_values": [],
            "low_hd_count_history": [],
            "post_verify_history": [],
            "llm_skip_events": [],
        }
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    errors = [float(x) for x in ERROR_RE.findall(text)]
    lows = [int(x) for x in LOW_HD_RE.findall(text)]
    post = [{"round": int(r), "err": float(e)} for r, e in POST_RE.findall(text)]
    skips = [{"iteration": int(i), "reason": reason.strip()} for i, reason in SKIP_RE.findall(text)]
    return {
        "recent_error_values": errors[-20:],
        "low_hd_count_history": lows[-20:],
        "post_verify_history": post[-10:],
        "llm_skip_events": skips[-20:],
    }


def load_feedback(path):
    rows = load_jsonl(path)
    accepted, rejected = [], []
    for row in rows:
        accepted.extend(row.get("accepted", []))
        for item in row.get("rejected", []):
            rejected.append(item)
    return {
        "accepted_constraints": accepted[-50:],
        "rejected_constraints": rejected[-50:],
        "num_feedback_rounds": len(rows),
    }


def hamming(a, b):
    n = min(len(a), len(b))
    if n == 0:
        return None
    return sum(1 for i in range(n) if a[i] != b[i]) / n


def summarize_bits(rows, key_names, window):
    recent = rows[-window:]
    if not recent:
        return {
            "num_recent_rows": 0,
            "k1_k2_hamming_avg": None,
            "key_bit_stability": [],
            "key_flip_rate": [],
            "pair_equality_top": [],
            "pair_opposite_top": [],
        }

    width = min(len(r.get("k1", "")) for r in recent)
    width = min(width, min(len(r.get("k2", "")) for r in recent))
    if key_names:
        width = min(width, len(key_names))
    names = key_names or [f"keyinput{i}" for i in range(width)]

    bit_stability = []
    for i in range(width):
        vals = []
        for row in recent:
            for field in ("k1", "k2"):
                val = row.get(field, "")
                if i < len(val) and val[i] in "01":
                    vals.append(int(val[i]))
        if not vals:
            continue
        p1 = sum(vals) / len(vals)
        stability = max(p1, 1.0 - p1)
        bit_stability.append({
            "key": names[i],
            "p1": round(p1, 4),
            "p0": round(1.0 - p1, 4),
            "stability": round(stability, 4),
            "samples": len(vals),
        })

    flip_counts = Counter()
    flip_samples = Counter()
    for prev, cur in zip(recent, recent[1:]):
        for field in ("k1", "k2"):
            a, b = prev.get(field, ""), cur.get(field, "")
            for i in range(min(width, len(a), len(b))):
                flip_samples[i] += 1
                if a[i] != b[i]:
                    flip_counts[i] += 1
    flip_rates = []
    for i in range(width):
        samples = flip_samples[i]
        if samples:
            flip_rates.append({
                "key": names[i],
                "flip_rate": round(flip_counts[i] / samples, 4),
                "samples": samples,
            })
    flip_rates.sort(key=lambda x: x["flip_rate"], reverse=True)

    pair_rows = []
    pair_width = min(width, 80)
    for i in range(pair_width):
        for j in range(i + 1, pair_width):
            same = total = 0
            for row in recent:
                for field in ("k1", "k2"):
                    s = row.get(field, "")
                    if j < len(s) and s[i] in "01" and s[j] in "01":
                        total += 1
                        same += int(s[i] == s[j])
            if total:
                eq = same / total
                pair_rows.append({
                    "a": names[i],
                    "b": names[j],
                    "eq_rate": round(eq, 4),
                    "neq_rate": round(1.0 - eq, 4),
                    "samples": total,
                })

    pair_eq = sorted(pair_rows, key=lambda x: x["eq_rate"], reverse=True)[:20]
    pair_neq = sorted(pair_rows, key=lambda x: x["neq_rate"], reverse=True)[:20]
    hd_vals = [hamming(r.get("k1", ""), r.get("k2", "")) for r in recent]
    hd_vals = [x for x in hd_vals if x is not None]
    return {
        "num_recent_rows": len(recent),
        "k1_k2_hamming_avg": round(sum(hd_vals) / len(hd_vals), 4) if hd_vals else None,
        "key_bit_stability": sorted(bit_stability, key=lambda x: x["stability"], reverse=True)[:50],
        "key_flip_rate": flip_rates[:50],
        "pair_equality_top": pair_eq,
        "pair_opposite_top": pair_neq,
    }


def repeated_dip_ratio(rows, window):
    recent = [r.get("dip", "") for r in rows[-window:] if r.get("dip")]
    if not recent:
        return 0.0
    return round(1.0 - len(set(recent)) / len(recent), 4)


def infer_state(trace_rows, log_summary, threshold):
    lows = log_summary.get("low_hd_count_history", [])
    errors = log_summary.get("recent_error_values", [])
    repeated = repeated_dip_ratio(trace_rows, 20)
    recent_low = lows[-1] if lows else 0
    zeroish_tail = errors[-3:] and all(x <= threshold for x in errors[-3:])
    no_new_queries = False
    if len(trace_rows) >= 5:
        recent_queries = [r.get("queries") for r in trace_rows[-5:]]
        no_new_queries = len(set(recent_queries)) == 1
    return {
        "is_settling": bool(recent_low > 0 or zeroish_tail),
        "is_stalled": bool((repeated >= 0.5 and not zeroish_tail) or no_new_queries),
        "recent_repeated_dip_ratio": repeated,
        "last_low_hd_count": recent_low,
        "last_error": errors[-1] if errors else None,
    }


def build_summary(args):
    rows = load_jsonl(args.trace)
    keymap = load_json(args.keymap, {})
    key_names = keymap.get("key_names", [])
    log_summary = parse_run_log(args.run_log)
    bit_summary = summarize_bits(rows, key_names, args.window)
    state = infer_state(rows, log_summary, args.error_threshold)
    recent_rows = rows[-min(args.window, 20):]
    return {
        "source_files": {
            "trace": args.trace,
            "run_log": args.run_log,
            "keymap": args.keymap,
            "feedback": args.feedback,
        },
        "num_trace_rows": len(rows),
        "last_iteration": rows[-1].get("iter") if rows else None,
        "last_queries": rows[-1].get("queries") if rows else None,
        "recent_dips": [
            {
                "iter": r.get("iter"),
                "dip": r.get("dip"),
                "oracle": r.get("oracle"),
            }
            for r in recent_rows
        ],
        "recent_oracle_outputs": [r.get("oracle") for r in recent_rows if r.get("oracle")],
        "trace_dynamics": bit_summary,
        "run_log_summary": log_summary,
        "llm_feedback_summary": load_feedback(args.feedback),
        "state_flags": state,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trace", default="sat_model_keys_appsat.jsonl")
    ap.add_argument("--run-log", default="")
    ap.add_argument("--keymap", default="key_index_map.json")
    ap.add_argument("--feedback", default="llm_feedback.json")
    ap.add_argument("--window", type=int, default=50)
    ap.add_argument("--error-threshold", type=float, default=0.001)
    ap.add_argument("--out", default="appsat_memory.json")
    ap.add_argument("--pretty", action="store_true")
    args = ap.parse_args()

    summary = build_summary(args)
    text = json.dumps(summary, indent=2 if args.pretty else None, ensure_ascii=False)
    Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(f"[trace_summary] wrote {args.out}")


if __name__ == "__main__":
    main()
