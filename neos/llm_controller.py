#!/usr/bin/env python3
import argparse
import json
import re
from pathlib import Path


XORISH_NAMES = {"c6288", "c7552", "des", "mult", "mul", "aes"}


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


def bench_name_hint(summary):
    bench_file = str(summary.get("bench_file", "")).lower()
    return any(name in bench_file for name in XORISH_NAMES)


def xor_density(summary):
    gate_counts = summary.get("gate_counts", {})
    if not gate_counts:
        return 0.0
    total = sum(gate_counts.values()) or 1
    return (gate_counts.get("xor", 0) + gate_counts.get("xnor", 0)) / total


def repeated_or_bad_llm(llm_memory, appsat_memory):
    if llm_memory.get("repeat_count", 0) >= 2:
        return True
    feedback = appsat_memory.get("llm_feedback_summary", {})
    if feedback.get("rejected_constraints"):
        return True
    return False


def choose_strategy(circuit_summary, appsat_memory, clause_memory, llm_memory, previous_runs):
    flags = appsat_memory.get("state_flags", {})
    feedback = appsat_memory.get("llm_feedback_summary", {})

    is_settling = bool(flags.get("is_settling"))
    is_stalled = bool(flags.get("is_stalled"))
    post_verify = appsat_memory.get("run_log_summary", {}).get("post_verify_history", [])
    post_reject_signal = any(item.get("err", 0.0) > 0.0 for item in post_verify[-3:])

    xd = xor_density(circuit_summary)
    xor_like = xd >= 0.08 or bench_name_hint(circuit_summary)

    baseline_fast = previous_runs.get("baseline_fast", False)
    solver = "xsat" if xor_like and not baseline_fast else "minisat"
    early_stop = "on"
    random_reinforcement = "keep"
    llm_mode = "off"
    reason = "baseline_fast_or_settling"

    if xor_like:
        reason = "xor_dense_candidate_requires_xsat_check"

    if is_settling:
        llm_mode = "off"
        reason = "appsat_settling"
    elif repeated_or_bad_llm(llm_memory, appsat_memory):
        llm_mode = "off"
        reason = "prior_llm_constraints_repeated_or_rejected"
    elif post_reject_signal or is_stalled:
        llm_mode = "dip_candidate"
        random_reinforcement = "increase" if post_reject_signal else "keep"
        reason = "post_verify_or_stall_needs_safe_dip_signal"

    accepted = feedback.get("accepted_constraints", [])
    rejected = feedback.get("rejected_constraints", [])
    has_clause_signal = bool(clause_memory.get("key_related_clause_summary"))
    if accepted and not rejected and has_clause_signal and not is_settling:
        llm_mode = "constraint_candidate"
        reason = "accepted_constraints_and_clause_signal"

    if baseline_fast:
        solver = "minisat"
        llm_mode = "off"
        reason = "small_baseline_fast"

    return {
        "solver": solver,
        "llm_mode": llm_mode,
        "early_stop": early_stop,
        "random_reinforcement": random_reinforcement,
        "reason": reason,
    }


def parse_previous_runs(path):
    data = load_json(path, {})
    if data:
        return data
    if not path or not Path(path).exists():
        return {}
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    times = [float(x) for x in re.findall(r"time:\s*([0-9.]+)", text)]
    iters = [int(x) for x in re.findall(r"iteration=(\d+)", text)]
    return {
        "baseline_fast": bool(times and min(times) < 30 and iters and min(iters) <= 100),
        "min_time": min(times) if times else None,
        "min_iteration": min(iters) if iters else None,
    }


def render(strategy):
    return "\n".join([
        f"solver {strategy['solver']}",
        f"llm_mode {strategy['llm_mode']}",
        f"early_stop {strategy['early_stop']}",
        f"random_reinforcement {strategy['random_reinforcement']}",
        f"reason {strategy['reason']}",
    ]) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--circuit-summary", default="bench_structure_summary.json")
    ap.add_argument("--appsat-memory", default="appsat_memory.json")
    ap.add_argument("--clause-memory", default="clause_memory.json")
    ap.add_argument("--llm-memory", default="llm_memory.json")
    ap.add_argument("--previous-runs", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    strategy = choose_strategy(
        load_json(args.circuit_summary, {}),
        load_json(args.appsat_memory, {}),
        load_json(args.clause_memory, {}),
        load_json(args.llm_memory, {}),
        parse_previous_runs(args.previous_runs),
    )
    text = render(strategy)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text, end="")


if __name__ == "__main__":
    main()
