#include "dec/dec_sat.h"
#include "main/main_util.h"

namespace dec_ns {

using namespace utl;

void dec_sat_appsat::solve() {

mode = APP;
print_appsat_params();

_init_handlers();
_prepare_sat_attack();

start_time = utl::_start_wall_timer();

while (true) {
iteration++;
print_stats(iteration);

iopair_t dp;
int ret = solve_for_dip(dp);

if (ret == 0) {
break;
}

dp.y = query_oracle(dp.x);
create_ioconstraint(dp, iovecckt);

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
