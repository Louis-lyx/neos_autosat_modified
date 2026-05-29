#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

try:
    from openai import OpenAI
except Exception:
    OpenAI = None

FIXED_RE = re.compile(r"^fixed\s+(keyinput\d+)\s+([01])\s+([0-9.]+)\s*$")
PAIR_RE = re.compile(r"^(eq|neq)\s+(keyinput\d+)\s+(keyinput\d+)\s+([0-9.]+)\s*$")


def load_jsonl(path):
    rows = []
    if not path:
        return rows
    if not Path(path).exists():
        return rows
    for raw in Path(path).read_text(encoding="utf-8", errors="ignore").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            rows.append(json.loads(raw))
        except json.JSONDecodeError:
            pass
    return rows


def load_json(path, default):
    p = Path(path)
    if not path or not p.exists() or p.stat().st_size == 0:
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return default


def load_keymap(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data.get("key_names", [])
    except Exception:
        return []


def load_feedback_rows(path):
    return load_jsonl(path)


def load_latest_feedback(path):
    p = Path(path)
    if not p.exists():
        return "{}"
    last = ""
    for raw in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        if raw.strip():
            last = raw.strip()
    if not last:
        return "{}"
    try:
        return json.dumps(json.loads(last), indent=2, ensure_ascii=False)
    except Exception:
        return last


def build_appsat_memory(log, keymap, feedback, out_path, run_log="", window=50):
    cmd = [
        sys.executable,
        "build_trace_summary.py",
        "--trace", log,
        "--keymap", keymap,
        "--feedback", feedback or "",
        "--window", str(window),
        "--out", out_path,
    ]
    if run_log:
        cmd.extend(["--run-log", run_log])
    try:
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return load_json(out_path, {})
    except Exception as exc:
        print(f"[warn] appsat memory build failed: {exc}", file=sys.stderr)
        return load_json(out_path, {})


def summarize_recent(rows, key_names, window):
    rows = rows[-window:]
    n = len(rows)
    if n == 0 or not key_names:
        return {"window_size": n, "bit_stats": [], "pair_stats_top": []}

    width = min(len(key_names), len(rows[0].get("k1", "")), len(rows[0].get("k2", "")))
    bit_stats = []
    for i in range(width):
        vals = []
        for r in rows:
            for field in ("k1", "k2"):
                s = r.get(field, "")
                if i < len(s) and s[i] in "01":
                    vals.append(int(s[i]))
        if not vals:
            continue
        p1 = sum(vals) / len(vals)
        bit_stats.append({"key": key_names[i], "p1": p1, "p0": 1.0 - p1, "samples": len(vals)})

    pair_stats = []
    max_width = min(width, 80)
    for i in range(max_width):
        for j in range(i + 1, max_width):
            eq = neq = total = 0
            for r in rows:
                for field in ("k1", "k2"):
                    s = r.get(field, "")
                    if j < len(s) and s[i] in "01" and s[j] in "01":
                        total += 1
                        if s[i] == s[j]:
                            eq += 1
                        else:
                            neq += 1
            if total == 0:
                continue
            eq_s = eq / total
            neq_s = neq / total
            if max(eq_s, neq_s) >= 0.90:
                pair_stats.append({"a": key_names[i], "b": key_names[j], "eq_support": eq_s, "neq_support": neq_s, "samples": total})
    pair_stats.sort(key=lambda x: max(x["eq_support"], x["neq_support"]), reverse=True)
    return {"window_size": n, "bit_stats": bit_stats, "pair_stats_top": pair_stats[:50]}


def sanitize_lines(text, valid_keys):
    out, seen = [], set()
    valid = set(valid_keys)
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        mf = FIXED_RE.match(line)
        mp = PAIR_RE.match(line)
        if mf:
            key, bit, conf = mf.groups()
            if key not in valid:
                continue
            conf = float(conf)
            if not (0 <= conf <= 1):
                continue
            norm = f"fixed {key} {bit} {conf:.2f}"
        elif mp:
            kind, a, b, conf = mp.groups()
            if a == b or a not in valid or b not in valid:
                continue
            conf = float(conf)
            if not (0 <= conf <= 1):
                continue
            norm = f"{kind} {a} {b} {conf:.2f}"
        else:
            continue
        if norm not in seen:
            out.append(norm)
            seen.add(norm)
        if len(out) >= 5:
            break
    return out


def build_bench_summary(bench, out_path):
    if not bench or not Path(bench).exists():
        return {}
    cmd = [sys.executable, "bench_structure_summary.py", bench, "--out", out_path]
    try:
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return json.loads(Path(out_path).read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[warn] bench summary failed: {exc}", file=sys.stderr)
        return {}


def fallback_proposals(summary, bench_summary, valid_keys):
    out, seen = [], set()
    valid = set(valid_keys)

    for b in summary.get("bit_stats", []):
        if b["key"] not in valid:
            continue
        if b.get("samples", 0) < 40:
            continue
        if b["p1"] >= 0.995:
            x = f"fixed {b['key']} 1 0.99"
        elif b["p0"] >= 0.995:
            x = f"fixed {b['key']} 0 0.99"
        else:
            continue
        if x not in seen:
            out.append(x)
            seen.add(x)
        if len(out) >= 5:
            return out

    for p in summary.get("pair_stats_top", []):
        if p["a"] not in valid or p["b"] not in valid:
            continue
        if p.get("samples", 0) < 40:
            continue
        if p["eq_support"] >= 0.99:
            x = f"eq {p['a']} {p['b']} {p['eq_support']:.2f}"
        elif p["neq_support"] >= 0.99:
            x = f"neq {p['a']} {p['b']} {p['neq_support']:.2f}"
        else:
            continue
        if x not in seen:
            out.append(x)
            seen.add(x)
        if len(out) >= 5:
            return out
    return out


def should_emit_constraints(appsat_memory, feedback_rows):
    flags = appsat_memory.get("state_flags", {})
    if flags.get("is_settling"):
        return False, "appsat_settling"
    if flags.get("last_low_hd_count", 0) > 0:
        return False, "low_hd_count_positive"
    recent = feedback_rows[-3:]
    recent_rejected = sum(len(row.get("rejected", [])) for row in recent)
    recent_accepted = sum(len(row.get("accepted", [])) for row in recent)
    if recent_rejected > 0 and recent_accepted == 0:
        return False, "recent_constraints_rejected"
    return True, "ok"


def build_prompt(summary, bench_summary, feedback, appsat_memory):
    key_names = summary.get("key_names", [])
    trace_summary = summary

    return f"""
You are assisting an AppSAT approximate deobfuscation experiment for logic-locked circuits.

Task:
Given recent AppSAT traces and a locked BENCH structural summary, propose only high-confidence candidate constraints over key inputs.

Background:
AppSAT repeatedly finds discriminating inputs, queries the oracle, and adds constraints. The SAT solver remains the source of correctness. Your role is not to solve the circuit and not to guess the final key. Your role is only to suggest conservative candidate constraints that may help reduce the key search space. Every proposed constraint will be locally checked before use.

Allowed output formats:
fixed <key_name> <0_or_1> <confidence>
eq <key_name_a> <key_name_b> <confidence>
neq <key_name_a> <key_name_b> <confidence>

Examples:
fixed keyinput7 1 0.97
eq keyinput3 keyinput19 0.98
neq keyinput5 keyinput12 0.96

Hard rules:
1. Output only machine-readable constraint lines.
2. Do not output explanations, markdown, code fences, comments, numbering, or extra text.
3. Use only key names that appear in key_names.
4. Confidence must be a decimal number between 0.95 and 1.00.
5. Output at most 5 constraints.
6. Output nothing if the evidence is weak.
7. Never propose constraints only because two key names have similar indices.
8. Never propose constraints only because two gates look syntactically similar.
9. Prefer no output over a risky output.
10. Do not repeat constraints that were already accepted in feedback.
11. Avoid constraints that were previously rejected unless new evidence is clearly stronger.
12. A constraint should be proposed only when supported by at least three different evidence types.
13. If appsat_memory says is_settling is true, output nothing.
14. If recent feedback shows repeated rejected constraints, output nothing.

Evidence types:
A. Stability evidence: a key bit has the same value in most recent candidate keys k1 and k2 over many iterations.
B. Agreement evidence: two key bits repeatedly have the same value in both k1 and k2 across many recent iterations.
C. Disagreement evidence: two key bits repeatedly have opposite values in both k1 and k2 across many recent iterations.
D. Structural evidence: two key bits control structurally related lock sites in the BENCH summary.
E. Feedback evidence: similar constraints have not been rejected before, or related constraints were accepted before.

Risk policy:
fixed constraints are highest risk.
eq and neq constraints are also risky.
Only propose fixed when the value is highly stable across both k1 and k2 and across many recent iterations.
Only propose eq or neq when both dynamic trace evidence and structural evidence support it.
When AppSAT is already converging smoothly, output nothing.
If low_hd_count is increasing and recent error is zero, output nothing.

Input:
key_names:
{key_names}

recent_trace_summary:
{trace_summary}

appsat_memory:
{appsat_memory}

bench_structure_summary:
{bench_summary}

previous_feedback:
{feedback}

Return only constraint lines.
""".strip()


def append_llm_memory(path, prompt, raw_text, proposals, appsat_memory, skip_reason):
    prompt_hash = hashlib.sha256(prompt.encode("utf-8", errors="ignore")).hexdigest()
    raw_hash = hashlib.sha256(raw_text.encode("utf-8", errors="ignore")).hexdigest() if raw_text else ""
    prior = load_jsonl(path)
    repeat_count = sum(1 for row in prior[-20:] if raw_hash and row.get("raw_response_hash") == raw_hash)
    row = {
        "iteration": appsat_memory.get("last_iteration"),
        "input_state_hash": prompt_hash,
        "raw_response_hash": raw_hash,
        "raw_response": raw_text,
        "parsed_action": proposals,
        "candidate_count": len(proposals),
        "skip_reason": skip_reason,
        "repeat_hash_count_recent": repeat_count,
    }
    with Path(path).open("a", encoding="utf-8") as fout:
        fout.write(json.dumps(row, ensure_ascii=False) + "\n")


def call_llm(prompt):
    if os.getenv("NEOS_USE_LLM", "0") != "1":
        return ""
    if OpenAI is None:
        return ""
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return ""
    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip()
    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()
    try:
        client = OpenAI(api_key=api_key, base_url=base_url, timeout=float(os.getenv("NEOS_LLM_TIMEOUT", "8")), max_retries=0)
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
            max_tokens=200,
        )
        text = resp.choices[0].message.content or ""
        Path("llm_raw_response.txt").write_text(text, encoding="utf-8")
        return text
    except Exception as exc:
        print(f"[warn] llm call failed: {exc}", file=sys.stderr)
        return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", required=True)
    ap.add_argument("--keymap", required=True)
    ap.add_argument("--feedback", default="")
    ap.add_argument("--bench", required=True)
    ap.add_argument("--bench_summary_out", default="bench_structure_summary.json")
    ap.add_argument("--appsat_memory_out", default="appsat_memory.json")
    ap.add_argument("--llm_memory", default="llm_memory.jsonl")
    ap.add_argument("--run_log", default="")
    ap.add_argument("--window", type=int, default=50)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    rows = load_jsonl(args.log)
    key_names = load_keymap(args.keymap)
    summary = summarize_recent(rows, key_names, args.window)
    summary["key_names"] = key_names
    bench_summary = build_bench_summary(args.bench, args.bench_summary_out)
    appsat_memory = build_appsat_memory(
        args.log,
        args.keymap,
        args.feedback,
        args.appsat_memory_out,
        args.run_log,
        args.window,
    )
    feedback = load_latest_feedback(args.feedback)
    feedback_rows = load_feedback_rows(args.feedback)

    proposals = []
    may_emit, skip_reason = should_emit_constraints(appsat_memory, feedback_rows)
    prompt = build_prompt(summary, bench_summary, feedback, appsat_memory)
    llm_text = ""
    if may_emit:
        llm_text = call_llm(prompt)
        if llm_text:
            proposals = sanitize_lines(llm_text, key_names)
        if not proposals and os.getenv("NEOS_ALLOW_FALLBACK", "0") == "1":
            proposals = fallback_proposals(summary, bench_summary, key_names)
    else:
        print(f"[proposal] conservative skip: {skip_reason}", file=sys.stderr)
    append_llm_memory(args.llm_memory, prompt, llm_text, proposals, appsat_memory, skip_reason)

    Path(args.out).write_text("\n".join(proposals) + ("\n" if proposals else ""), encoding="utf-8")
    print(f"[proposal] wrote {len(proposals)} constraint(s) to {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
