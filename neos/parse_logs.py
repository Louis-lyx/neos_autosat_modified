import re
import csv
from pathlib import Path

logs = sorted(Path(".").glob("run_ant*_postverify.log"))

rows = []

for log in logs:
    text = log.read_text(errors="ignore")
    name = log.name

    m_width = re.search(r"run_ant(\d+)_postverify\.log", name)
    width = int(m_width.group(1)) if m_width else None

    reinforced_vals = [int(x) for x in re.findall(r"reinforced:\s*(\d+)", text)]
    errors = [float(x) for x in re.findall(r"error:\s*([0-9.eE+-]+)", text)]

    post_round_errs = [float(x) for x in re.findall(r"\[post_verify\] round \d+ err=([0-9.eE+-]+)", text)]

    m_avg = re.search(r"\[post_verify\] avg_err=([0-9.eE+-]+)", text)
    m_max = re.search(r"max_err=([0-9.eE+-]+)", text)

    m_iter = re.search(r"iteration=(\d+)", text)
    m_queries = re.search(r"queries=(\d+)", text)

    approx_converged = "approx-converged!" in text
    exact_equivalent = "correct key" in text and "not exact-equivalent key" not in text
    not_exact = "not exact-equivalent key" in text

    sampled = re.search(r"sampled-key-err\(5000\):\s*([0-9.eE+-]+)", text)

    rows.append({
        "log": name,
        "width": width,
        "num_error_checks": len(errors),
        "max_random_error": max(errors) if errors else None,
        "last_random_error": errors[-1] if errors else None,
        "total_reinforced": sum(reinforced_vals),
        "max_reinforced_single_check": max(reinforced_vals) if reinforced_vals else 0,
        "post_verify_rounds": len(post_round_errs),
        "post_verify_avg_err": float(m_avg.group(1)) if m_avg else None,
        "post_verify_max_err": float(m_max.group(1)) if m_max else None,
        "approx_converged": approx_converged,
        "not_exact_equivalent": not_exact,
        "exact_equivalent": exact_equivalent,
        "sampled_key_err_5000": float(sampled.group(1)) if sampled else None,
        "queries": int(m_queries.group(1)) if m_queries else None,
        "iteration": int(m_iter.group(1)) if m_iter else None,
    })

out = "appsat_summary.csv"
with open(out, "w", newline="") as f:
    writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)

print(f"wrote {out}")
for r in rows:
    print(r)
