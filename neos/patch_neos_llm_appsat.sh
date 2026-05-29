#!/usr/bin/env bash
set -euo pipefail

if [ ! -f makefile ] || [ ! -d src/dec ]; then
  echo "请在 neos 项目根目录执行，也就是包含 makefile 和 src/dec 的目录" >&2
  exit 1
fi

mkdir -p backup_before_llm
cp -f src/dec/dec_sat_appsat.cpp backup_before_llm/dec_sat_appsat.cpp.$(date +%Y%m%d_%H%M%S).bak

cat > src/dec/dec_sat_appsat.cpp <<'__NEOS_LLM_EOF__'
#include "dec/dec_sat.h"
#include "main/main_util.h"

#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <set>
#include <sstream>
#include <string>
#include <vector>

namespace dec_ns {

using namespace utl;

namespace {

static const char* kLogPath = "./sat_model_keys_appsat.jsonl";
static const char* kKeyMapPath = "./key_index_map.json";
static const char* kFeedbackPath = "./llm_feedback.json";
static const char* kConstraintPath = "./llm_constraints.txt";
static const char* kBenchSummaryPath = "./bench_structure_summary.json";

static const int kLLMWarmupIters = 50;
static const int kLLMPeriod = 20;
static const int kLLMMaxApplyEach = 1;
static std::set<std::string> gAcceptedLLMConstraints;

struct LLMConstraintProp {
    enum CType { FIXED, EQ, NEQ } type;
    std::string a;
    std::string b;
    int value = 0;
    double confidence = 0.0;
};

bool llm_constraints_enabled() {
    return std::getenv("NEOS_ENABLE_LLM_CONSTRAINTS") != nullptr;
}

std::string shell_quote(const std::string& s) {
    std::string out = "'";
    for (char c : s) {
        if (c == '\'') out += "'\\''";
        else out += c;
    }
    out += "'";
    return out;
}

std::string boolvec_to_bin_local(const boolvec& v) {
    std::string s;
    s.reserve(v.size());
    for (auto b : v) s.push_back(b ? '1' : '0');
    return s;
}

std::string current_model_key_string(dec_sat_appsat& self, int kc) {
    std::string s;
    if (!self.enc_cir) return s;
    s.reserve(self.enc_cir->nKeys());
    for (auto kid : self.enc_cir->keys()) {
        std::string kname = self.enc_cir->wname(kid);
        bool v = self.Fi.get_value(self._get_mitt_lit(kname, kc));
        s.push_back(v ? '1' : '0');
    }
    return s;
}

std::set<std::string> key_name_set(dec_sat_appsat& self) {
    std::set<std::string> ks;
    if (!self.enc_cir) return ks;
    for (auto kid : self.enc_cir->keys()) ks.insert(self.enc_cir->wname(kid));
    return ks;
}

std::string constraint_to_string_local(const LLMConstraintProp& c) {
    std::ostringstream oss;
    if (c.type == LLMConstraintProp::FIXED) {
        oss << "fixed " << c.a << " " << c.value << " " << c.confidence;
    } else if (c.type == LLMConstraintProp::EQ) {
        oss << "eq " << c.a << " " << c.b << " " << c.confidence;
    } else {
        oss << "neq " << c.a << " " << c.b << " " << c.confidence;
    }
    return oss.str();
}

void reset_llm_runtime_files_local() {
    if (!llm_constraints_enabled()) return;
    std::ofstream(kLogPath, std::ios::trunc).close();
    std::ofstream(kConstraintPath, std::ios::trunc).close();
    std::ofstream(kFeedbackPath, std::ios::trunc).close();
    gAcceptedLLMConstraints.clear();
}

void export_key_index_map_local(dec_sat_appsat& self) {
    if (!llm_constraints_enabled()) return;
    std::ofstream fout(kKeyMapPath, std::ios::trunc);
    if (!fout.is_open()) {
        std::cerr << "[llm] cannot open " << kKeyMapPath << "\n";
        return;
    }
    fout << "{\n  \"key_names\": [\n";
    size_t idx = 0;
    for (auto kid : self.enc_cir->keys()) {
        fout << "    \"" << self.enc_cir->wname(kid) << "\"";
        if (++idx != self.enc_cir->nKeys()) fout << ",";
        fout << "\n";
    }
    fout << "  ]\n}\n";
}

void write_appsat_model_log(int iter, uint64_t queries,
                            const std::string& k1,
                            const std::string& k2,
                            const boolvec& dip,
                            const boolvec& oracle) {
    if (!llm_constraints_enabled()) return;
    std::ofstream fout(kLogPath, std::ios::app);
    if (!fout.is_open()) {
        std::cerr << "[llm] cannot open " << kLogPath << "\n";
        return;
    }
    fout << "{";
    fout << "\"iter\":" << iter;
    fout << ",\"queries\":" << queries;
    fout << ",\"k1\":\"" << k1 << "\"";
    fout << ",\"k2\":\"" << k2 << "\"";
    fout << ",\"dip\":\"" << boolvec_to_bin_local(dip) << "\"";
    fout << ",\"oracle\":\"" << boolvec_to_bin_local(oracle) << "\"";
    fout << "}\n";
}

std::vector<LLMConstraintProp> load_llm_constraint_props(const std::string& path) {
    std::vector<LLMConstraintProp> props;
    std::ifstream fin(path);
    if (!fin.is_open()) return props;
    std::string line;
    while (std::getline(fin, line)) {
        if (line.empty()) continue;
        std::istringstream iss(line);
        std::string typ;
        LLMConstraintProp c;
        iss >> typ;
        if (typ == "fixed") {
            c.type = LLMConstraintProp::FIXED;
            iss >> c.a >> c.value >> c.confidence;
        } else if (typ == "eq") {
            c.type = LLMConstraintProp::EQ;
            iss >> c.a >> c.b >> c.confidence;
        } else if (typ == "neq") {
            c.type = LLMConstraintProp::NEQ;
            iss >> c.a >> c.b >> c.confidence;
        } else {
            continue;
        }
        if (iss.fail()) continue;
        props.push_back(c);
    }
    return props;
}

void write_llm_feedback_local(int iteration,
                              const std::vector<std::string>& accepted,
                              const std::vector<std::pair<std::string, std::string>>& rejected) {
    std::ofstream fout(kFeedbackPath, std::ios::app);
    if (!fout.is_open()) return;
    fout << "{";
    fout << "\"iteration\":" << iteration << ",";
    fout << "\"accepted\":[";
    for (size_t i = 0; i < accepted.size(); ++i) {
        fout << "\"" << accepted[i] << "\"";
        if (i + 1 != accepted.size()) fout << ",";
    }
    fout << "],\"rejected\":[";
    for (size_t i = 0; i < rejected.size(); ++i) {
        fout << "{\"constraint\":\"" << rejected[i].first
             << "\",\"reason\":\"" << rejected[i].second << "\"}";
        if (i + 1 != rejected.size()) fout << ",";
    }
    fout << "]}\n";
}

void add_key_eq_constraint_to_solver(dec_sat_appsat& self, sat_solver& S,
                                     const std::string& kname1,
                                     const std::string& kname2) {
    for (int kc = 0; kc <= 1; ++kc) {
        slit a = self._get_mitt_lit(kname1, kc);
        slit b = self._get_mitt_lit(kname2, kc);
        S.add_clause(slitvec{~a, b});
        S.add_clause(slitvec{a, ~b});
    }
}

void add_key_neq_constraint_to_solver(dec_sat_appsat& self, sat_solver& S,
                                      const std::string& kname1,
                                      const std::string& kname2) {
    for (int kc = 0; kc <= 1; ++kc) {
        slit a = self._get_mitt_lit(kname1, kc);
        slit b = self._get_mitt_lit(kname2, kc);
        S.add_clause(slitvec{a, b});
        S.add_clause(slitvec{~a, ~b});
    }
}

void add_key_fixed_constraint_to_solver(dec_sat_appsat& self, sat_solver& S,
                                        const std::string& kname,
                                        int val) {
    for (int kc = 0; kc <= 1; ++kc) {
        slit a = self._get_mitt_lit(kname, kc);
        S.add_clause(slitvec{val ? a : ~a});
    }
}

void apply_llm_constraint_to_solver(dec_sat_appsat& self, sat_solver& S, const LLMConstraintProp& c) {
    if (c.type == LLMConstraintProp::FIXED) {
        add_key_fixed_constraint_to_solver(self, S, c.a, c.value);
    } else if (c.type == LLMConstraintProp::EQ) {
        add_key_eq_constraint_to_solver(self, S, c.a, c.b);
    } else {
        add_key_neq_constraint_to_solver(self, S, c.a, c.b);
    }
}

bool validate_llm_constraint_local(dec_sat_appsat& self, const LLMConstraintProp& c, std::string& reason) {
    if (c.confidence < 0.95) {
        reason = "low_confidence";
        return false;
    }
    auto keys = key_name_set(self);
    if (c.type == LLMConstraintProp::FIXED) {
        if (!(c.value == 0 || c.value == 1)) {
            reason = "bad_fixed_value";
            return false;
        }
        if (!keys.count(c.a)) {
            reason = "unknown_key";
            return false;
        }
    } else {
        if (c.a == c.b) {
            reason = "same_key";
            return false;
        }
        if (!keys.count(c.a) || !keys.count(c.b)) {
            reason = "unknown_key";
            return false;
        }
    }

    try {
        sat_solver probe;
        probe = self.Fi;
        apply_llm_constraint_to_solver(self, probe, c);
        int stat = probe.solve(self.io_tip);
        if (stat == 0) {
            reason = "unsat_after_injection";
            return false;
        }
    } catch (...) {
        reason = "exception_during_sat_validation";
        return false;
    }

    reason = "ok";
    return true;
}

void apply_llm_constraint_local(dec_sat_appsat& self, const LLMConstraintProp& c) {
    apply_llm_constraint_to_solver(self, self.Fi, c);
}

std::string env_or_empty(const char* name) {
    const char* v = std::getenv(name);
    return v ? std::string(v) : std::string();
}

void run_llm_constraint_round_local(dec_sat_appsat& self, int iteration) {
    if (!llm_constraints_enabled()) return;

    std::string bench_path = env_or_empty("NEOS_LLM_BENCH");
    if (bench_path.empty()) {
        std::cerr << "[llm] skip round: set NEOS_LLM_BENCH to locked .bench path\n";
        return;
    }

    std::ostringstream cmd;
    cmd << "python3 propose_constraints_with_bench.py "
        << "--log " << shell_quote(kLogPath) << " "
        << "--keymap " << shell_quote(kKeyMapPath) << " "
        << "--feedback " << shell_quote(kFeedbackPath) << " "
        << "--bench " << shell_quote(bench_path) << " "
        << "--bench_summary_out " << shell_quote(kBenchSummaryPath) << " "
        << "--window 50 "
        << "--out " << shell_quote(kConstraintPath);

    int ret = std::system(cmd.str().c_str());
    if (ret != 0) {
        std::cerr << "[llm] propose_constraints_with_bench.py failed\n";
        return;
    }

    auto props = load_llm_constraint_props(kConstraintPath);
    std::vector<std::string> accepted;
    std::vector<std::pair<std::string, std::string>> rejected;

    int applied = 0;
    for (const auto& c : props) {
        std::string cstr = constraint_to_string_local(c);
        std::string reason;
        if (!validate_llm_constraint_local(self, c, reason)) {
            rejected.push_back({cstr, reason});
            continue;
        }
        if (gAcceptedLLMConstraints.count(cstr)) {
            rejected.push_back({cstr, "already_accepted"});
            continue;
        }
        if (applied >= kLLMMaxApplyEach) {
            rejected.push_back({cstr, "round_budget_exceeded"});
            continue;
        }
        apply_llm_constraint_local(self, c);
        gAcceptedLLMConstraints.insert(cstr);
        accepted.push_back(cstr);
        ++applied;
    }

    write_llm_feedback_local(iteration, accepted, rejected);
    std::cerr << "[llm] iteration " << iteration
              << " accepted=" << accepted.size()
              << " rejected=" << rejected.size() << "\n";
}

} // anonymous namespace

void dec_sat_appsat::solve() {

    mode = APP;
    print_appsat_params();

    _init_handlers();
    _prepare_sat_attack();

    reset_llm_runtime_files_local();
    export_key_index_map_local(*this);

    start_time = utl::_start_wall_timer();

    while (true) {
        iteration++;
        print_stats(iteration);

        iopair_t dp;
        int ret = solve_for_dip(dp);

        if (ret == 0) {
            break;
        }

        std::string k1 = current_model_key_string(*this, 0);
        std::string k2 = current_model_key_string(*this, 1);

        dp.y = query_oracle(dp.x);
        write_appsat_model_log(iteration, queries, k1, k2, dp.x, dp.y);
        create_ioconstraint(dp, iovecckt);

        if (iteration >= kLLMWarmupIters && iteration % kLLMPeriod == 0) {
            run_llm_constraint_round_local(*this, iteration);
        }

        if (iteration_limit != -1 && iteration >= iteration_limit) {
            std::cout << "iteration limit reached\n";
            break;
        }

        if (num_dip_period > 0 && iteration % num_dip_period == 0) {
            if (analyze_inter_key()) {
                break;
            }
        }
    }

    solve_key();
}

void dec_sat_appsat::get_opt_parser(dec_sat_appsat& dc, boost::program_options::options_description& op) {
    dec_sat::get_opt_parser(dc, op);
    dec_sat_appsat::append_opt_parser(dc, op);
}

void dec_sat_appsat::append_opt_parser(dec_sat_appsat& dc, boost::program_options::options_description& op) {
    namespace po = boost::program_options;

    op.add_options()
        ("appsat_reinforce", po::bool_switch(&dc.appsat_reinforce), "reinforce queries")
        ("appsat_numDipQueries", po::value<int>(&dc.num_dip_period), "AppSAT number of DIP queries before error estimation")
        ("appsat_Thr", po::value<double>(&dc.appssat_error_threshold), "AppSAT error threshold for termination");
}

void dec_sat_appsat::print_usage_message() {
    std::cout << "usage: neos -d app <input_file> <output_file> <iteration_limit>\n";
    std::cout << "usage: neos -d app <input_file> <output_file>"
                 " <iteration_limit> <num_rand_q> "
                 "<num_dip_q> <error_threshold> <settlement_steps>\n";
}

int dec_sat_appsat::parse_args(int argc, char** argv) {
    namespace po = boost::program_options;
    po::options_description op;
    dec_sat_appsat::get_opt_parser(*this, op);

    if (mnf::parse_args(argc, argv, op) || print_help) {
        print_usage_message();
        return 1;
    }

    read_sim_enc_key_args(pos_args, !oracle_binary.empty());

    if (pos_args.size() == 1) {
        iteration_limit = stoi(pos_args[0]);
    }
    else if (pos_args.size() == 5) {
        iteration_limit = stoi(pos_args[0]);
        num_rand_queries = stoi(pos_args[1]);
        num_dip_period = stoi(pos_args[2]);
        appssat_error_threshold = stod(pos_args[3]);
        appsat_Settle = stoi(pos_args[4]);
        return 0;
    }
    else {
        print_usage_message();
        return 1;
    }

    return 0;
}

void dec_sat_appsat::print_appsat_params() {
    std::cout << "\nappsat params: ";
    std::cout << "\nnum dip queries before error calc: " << num_dip_period;
    std::cout << "\nnum random queries during error calc:" << num_rand_queries;
    std::cout << "\nerror threshold: " << appssat_error_threshold;
    std::cout << "\nminimum settlement steps: " << appsat_Settle << "\n";
    if (llm_constraints_enabled()) {
        std::cout << "[llm] enabled. warmup=" << kLLMWarmupIters
                  << " period=" << kLLMPeriod
                  << " max_apply_each=" << kLLMMaxApplyEach << "\n";
    }
}

bool dec_sat_appsat::analyze_inter_key() {

    get_inter_key();

    id2boolmap esimMap;
    uint64_t hd = 0;
    uint64_t reinforced = 0;

    int eval_patts = num_rand_queries;
    bool full_scan = false;

    if (enc_cir->nInputs() < 10) {
        eval_patts = pow(2, enc_cir->nInputs());
        full_scan = true;
    }

    for (int n = 0; n < eval_patts; n++) {
        boolvec qx, qy;
        esimMap.clear();

        if (full_scan) {
            int xindex = 0;
            for (auto xid : enc_cir->inputs()) {
                bool v = (n >> (xindex++)) & 1;
                esimMap[xid] = v;
                qx.push_back(v);
            }
        }
        else {
            for (auto xid : enc_cir->inputs()) {
                bool r = (rand() % 2 == 0);
                esimMap[xid] = r;
                qx.push_back(r);
            }
        }

        int i = 0;
        for (auto kid : enc_cir->keys()) {
            esimMap[kid] = interkey[i++];
        }

        enc_cir->simulate_comb(esimMap);
        qy = query_oracle(qx);

        bool patt_fail = false;
        i = 0;
        for (auto oid : enc_cir->outputs()) {
            if (esimMap.at(oid) != qy.at(i++)) {
                hd++;
                patt_fail = true;
            }
        }

        if (patt_fail && appsat_reinforce) {
            iopair_t rp;
            rp.x = qx;
            rp.y = qy;
            create_ioconstraint(rp, iovecckt);
            reinforced++;
        }
    }

    queries += eval_patts;

    double err = ((double)hd / (double)(eval_patts * enc_cir->nOutputs()));
    double elap_time = utl::_stop_wall_timer(start_time);

    std::cout << std::setw(5) << "cur_t: " << std::setw(9) << elap_time << "; ";
    std::cout << std::fixed << std::setprecision(6);
    std::cout << std::setw(5) << "error: " << std::setw(10) << err << "; ";
    std::cout.unsetf(std::ios::floatfield);
    std::cout << "low_hd_count: " << low_hd_count << "; ";
    if (appsat_reinforce) {
        std::cout << "reinforced: " << reinforced << "; ";
    }

    if (err <= appssat_error_threshold) {
        low_hd_count++;
        if (low_hd_count >= appsat_Settle) {
            if (!post_verify_inter_key()) {
                low_hd_count = 0;
                return false;
            }

            queries += iteration;
            std::cout << "\napprox-converged!\n";
            std::cout << "queries=" << queries
                      << "  iteration=" << iteration << "  approx-key=";
            printvec(interkey);
            return true;
        }
    }
    else {
        low_hd_count = 0;
    }

    return false;
}

bool dec_sat_appsat::post_verify_inter_key() {

    int rounds = 3;
    int pats = 50000;
    double max_err = 0.0;
    double sum_err = 0.0;

    for (int r = 0; r < rounds; r++) {
        uint64_t hd = 0;
        id2boolmap esimMap;

        for (int n = 0; n < pats; n++) {
            boolvec qx, qy;
            esimMap.clear();

            for (auto xid : enc_cir->inputs()) {
                bool v = (rand() % 2 == 0);
                esimMap[xid] = v;
                qx.push_back(v);
            }

            int i = 0;
            for (auto kid : enc_cir->keys()) {
                esimMap[kid] = interkey[i++];
            }

            enc_cir->simulate_comb(esimMap);
            qy = query_oracle(qx);

            i = 0;
            for (auto oid : enc_cir->outputs()) {
                if (esimMap.at(oid) != qy.at(i++)) {
                    hd++;
                }
            }
        }

        double err = (double)hd / (double)(pats * enc_cir->nOutputs());
        sum_err += err;
        if (err > max_err) {
            max_err = err;
        }

        std::cout << "[post_verify] round " << r << " err=" << err << "\n";
    }

    double avg_err = sum_err / rounds;
    std::cout << "[post_verify] avg_err=" << avg_err
              << " max_err=" << max_err << "\n";

    if (max_err <= appssat_error_threshold) {
        std::cout << "[post_verify] ACCEPT approx-key\n";
        return true;
    }

    std::cout << "[post_verify] REJECT approx-key, continue attack\n";
    return false;
}

} // namespace dec_ns
__NEOS_LLM_EOF__

cat > bench_structure_summary.py <<'__NEOS_LLM_EOF__'
#!/usr/bin/env python3
import argparse
import json
import re
from collections import defaultdict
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
__NEOS_LLM_EOF__

cat > propose_constraints_with_bench.py <<'__NEOS_LLM_EOF__'
#!/usr/bin/env python3
import argparse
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


def load_keymap(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data.get("key_names", [])
    except Exception:
        return []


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

    for pair in bench_summary.get("repeated_lock_pairs", []):
        sugg = pair.get("suggested_constraint", "")
        lines = sanitize_lines(sugg, valid)
        for line in lines:
            if line not in seen:
                out.append(line)
                seen.add(line)
            if len(out) >= 5:
                return out

    for b in summary.get("bit_stats", []):
        if b["key"] not in valid:
            continue
        if b["p1"] >= 0.98:
            x = f"fixed {b['key']} 1 0.98"
        elif b["p0"] >= 0.98:
            x = f"fixed {b['key']} 0 0.98"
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
        if p["eq_support"] >= 0.95:
            x = f"eq {p['a']} {p['b']} {p['eq_support']:.2f}"
        elif p["neq_support"] >= 0.95:
            x = f"neq {p['a']} {p['b']} {p['neq_support']:.2f}"
        else:
            continue
        if x not in seen:
            out.append(x)
            seen.add(x)
        if len(out) >= 5:
            return out
    return out


def build_prompt(summary, bench_summary, feedback):
    compact_bench = {
        "num_key_inputs": bench_summary.get("num_key_inputs", 0),
        "num_key_lock_sites": bench_summary.get("num_key_lock_sites", 0),
        "offset_pattern": bench_summary.get("offset_pattern"),
        "top_repeated_lock_pairs": bench_summary.get("repeated_lock_pairs", [])[:20],
    }
    return f"""
You are a hardware logic-locking constraint proposer.
Given recent AppSAT key models and encrypted bench structure, propose at most 5 candidate constraints.
Allowed output only:
fixed <keyinputN> <0|1> <confidence>
eq <keyinputA> <keyinputB> <confidence>
neq <keyinputA> <keyinputB> <confidence>
No explanations. One constraint per line.
Prefer constraints supported by both dynamic statistics and structure.
Recent AppSAT summary:
{json.dumps(summary, indent=2)}
Bench structure summary:
{json.dumps(compact_bench, indent=2)}
Previous validator feedback:
{feedback}
""".strip()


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
        client = OpenAI(api_key=api_key, base_url=base_url)
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
            max_tokens=200,
        )
        return resp.choices[0].message.content or ""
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
    ap.add_argument("--window", type=int, default=50)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    rows = load_jsonl(args.log)
    key_names = load_keymap(args.keymap)
    summary = summarize_recent(rows, key_names, args.window)
    bench_summary = build_bench_summary(args.bench, args.bench_summary_out)
    feedback = load_latest_feedback(args.feedback)

    proposals = []
    llm_text = call_llm(build_prompt(summary, bench_summary, feedback))
    if llm_text:
        proposals = sanitize_lines(llm_text, key_names)
    if not proposals:
        proposals = fallback_proposals(summary, bench_summary, key_names)

    Path(args.out).write_text("\n".join(proposals) + ("\n" if proposals else ""), encoding="utf-8")
    print(f"[proposal] wrote {len(proposals)} constraint(s) to {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
__NEOS_LLM_EOF__

chmod +x bench_structure_summary.py propose_constraints_with_bench.py
echo "修改完成。现在执行：make -j$(nproc)"
