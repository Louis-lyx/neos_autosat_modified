#!/usr/bin/env python3
import argparse
import json
import re
from collections import Counter
from pathlib import Path


LEN_RE = re.compile(r"(?:len|size)=([0-9]+)")
LBD_RE = re.compile(r"lbd=([0-9]+)")
KEY_RE = re.compile(r"keyinput([0-9]+)")


def parse_clause_log(path):
    if not path or not Path(path).exists() or Path(path).stat().st_size == 0:
        return {
            "available": False,
            "reason": "no_learned_clause_log",
            "total_learned": 0,
            "recent_learned": 0,
            "avg_clause_len_recent": None,
            "avg_lbd_recent": None,
            "key_related_clause_summary": [],
            "top_conflict_keys": [],
        }

    rows = []
    key_counts = Counter()
    for raw in Path(path).read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line:
            continue
        m_len = LEN_RE.search(line)
        m_lbd = LBD_RE.search(line)
        keys = [f"keyinput{x}" for x in KEY_RE.findall(line)]
        if not (m_len or m_lbd or keys):
            continue
        for key in keys:
            key_counts[key] += 1
        rows.append({
            "len": int(m_len.group(1)) if m_len else None,
            "lbd": int(m_lbd.group(1)) if m_lbd else None,
            "keys": keys,
        })

    recent = rows[-200:]
    lens = [r["len"] for r in recent if r["len"] is not None]
    lbds = [r["lbd"] for r in recent if r["lbd"] is not None]
    return {
        "available": True,
        "source": path,
        "total_learned": len(rows),
        "recent_learned": len(recent),
        "avg_clause_len_recent": round(sum(lens) / len(lens), 4) if lens else None,
        "avg_lbd_recent": round(sum(lbds) / len(lbds), 4) if lbds else None,
        "key_related_clause_summary": [
            {"key": key, "occurrences": count}
            for key, count in key_counts.most_common(50)
        ],
        "top_conflict_keys": [
            {"key": key, "score": count}
            for key, count in key_counts.most_common(20)
        ],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--learned-log", default="")
    ap.add_argument("--out", default="clause_memory.json")
    ap.add_argument("--pretty", action="store_true")
    args = ap.parse_args()

    summary = parse_clause_log(args.learned_log)
    Path(args.out).write_text(
        json.dumps(summary, indent=2 if args.pretty else None, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"[clause_summary] wrote {args.out}")


if __name__ == "__main__":
    main()
