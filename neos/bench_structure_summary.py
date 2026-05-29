#!/usr/bin/env python3
import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

INPUT_RE = re.compile(r"^INPUT\(([^)]+)\)$")
OUTPUT_RE = re.compile(r"^OUTPUT\(([^)]+)\)$")
ASSIGN_RE = re.compile(r"^([^=\s]+)\s*=\s*([a-zA-Z0-9_]+)\((.*)\)$")
KEY_RE = re.compile(r"^keyinput(\d+)$")


def parse_bench(path: str):
    inputs, outputs, assigns = [], [], {}
    for raw in Path(path).read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = INPUT_RE.match(line)
        if m:
            inputs.append(m.group(1).strip())
            continue
        m = OUTPUT_RE.match(line)
        if m:
            outputs.append(m.group(1).strip())
            continue
        m = ASSIGN_RE.match(line)
        if m:
            lhs = m.group(1).strip()
            gate = m.group(2).strip().lower()
            args = [x.strip() for x in m.group(3).split(",") if x.strip()]
            assigns[lhs] = {"gate": gate, "args": args}
    return {"inputs": inputs, "outputs": outputs, "assigns": assigns}


def extract_key_lock_sites(netlist):
    sites = []
    for lhs, expr in netlist["assigns"].items():
        args = expr["args"]
        key_args = [a for a in args if KEY_RE.match(a)]
        if len(key_args) != 1:
            continue
        key = key_args[0]
        non_key_args = [a for a in args if a != key]
        sites.append({"node": lhs, "gate": expr["gate"], "key": key, "signals": non_key_args})
    return sites


def detect_structural_pairs(lock_sites):
    groups = defaultdict(list)
    for s in lock_sites:
        groups[(s["gate"], tuple(s["signals"]))].append(s)

    pairs = []
    for (gate, sig_key), items in groups.items():
        if len(items) < 2:
            continue
        items = sorted(items, key=lambda x: int(KEY_RE.match(x["key"]).group(1)))
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                a, b = items[i], items[j]
                pairs.append({
                    "kind": "same_gate_same_signal_tuple",
                    "gate": gate,
                    "signals": list(sig_key),
                    "keys": [a["key"], b["key"]],
                    "nodes": [a["node"], b["node"]],
                    "suggested_constraint": f"eq {a['key']} {b['key']} 1.00",
                })
    pairs.sort(key=lambda x: (int(KEY_RE.match(x["keys"][0]).group(1)), int(KEY_RE.match(x["keys"][1]).group(1))))
    return pairs


def detect_offset_pattern(pairs):
    offset_count = defaultdict(int)
    examples = defaultdict(list)
    for p in pairs:
        a = int(KEY_RE.match(p["keys"][0]).group(1))
        b = int(KEY_RE.match(p["keys"][1]).group(1))
        off = b - a
        offset_count[off] += 1
        if len(examples[off]) < 5:
            examples[off].append([p["keys"][0], p["keys"][1]])
    if not offset_count:
        return None
    best_off, best_cnt = max(offset_count.items(), key=lambda kv: kv[1])
    return {"best_offset": best_off, "pair_count": best_cnt, "examples": examples[best_off]}


def build_summary(path: str):
    netlist = parse_bench(path)
    lock_sites = extract_key_lock_sites(netlist)
    pairs = detect_structural_pairs(lock_sites)
    gate_counts = Counter(expr["gate"] for expr in netlist["assigns"].values())
    key_inputs = sorted([x for x in netlist["inputs"] if KEY_RE.match(x)], key=lambda k: int(KEY_RE.match(k).group(1)))
    primary_inputs = [x for x in netlist["inputs"] if not KEY_RE.match(x)]
    return {
        "bench_file": path,
        "num_inputs": len(netlist["inputs"]),
        "num_primary_inputs": len(primary_inputs),
        "num_key_inputs": len(key_inputs),
        "num_outputs": len(netlist["outputs"]),
        "num_assigns": len(netlist["assigns"]),
        "num_key_lock_sites": len(lock_sites),
        "gate_counts": dict(sorted(gate_counts.items())),
        "xor_xnor_density": (
            (gate_counts.get("xor", 0) + gate_counts.get("xnor", 0)) / len(netlist["assigns"])
            if netlist["assigns"] else 0.0
        ),
        "key_inputs": key_inputs,
        "repeated_lock_pairs": pairs[:100],
        "offset_pattern": detect_offset_pattern(pairs),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bench")
    ap.add_argument("--out", default="")
    ap.add_argument("--pretty", action="store_true")
    args = ap.parse_args()
    summary = build_summary(args.bench)
    text = json.dumps(summary, indent=2 if args.pretty else None, ensure_ascii=False)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)


if __name__ == "__main__":
    main()
