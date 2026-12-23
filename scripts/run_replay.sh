#!/usr/bin/env bash
# run_replay.sh - step 6: replay the compacted ATPG patterns on the 1- and 4-chain netlists,
# then on a copy with one planted stuck-at fault, which must FAIL. Lives in scripts/.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
: "${SKY130_V:?set SKY130_V first}"
for t in iverilog vvp python3; do command -v "$t" >/dev/null || { echo "missing tool: $t"; exit 2; }; done
TV=${TV:-netlist/scan/spi_master.quaigh_full.tv.json}; CUT=netlist/scan/spi_master.cut.v
for f in "$TV" "$CUT" netlist/scan/chains_{1,4}.json netlist/scan/spi_master_scan{1,4}.v \
         scripts/make_replay.py scripts/tb_replay.sv "$SKY130_V/primitives.v" "$SKY130_V/sky130_fd_sc_hd.v"; do
  [ -f "$f" ] || { echo "missing file: $f"; exit 2; }
done
mkdir -p logs reports/replay

sim() {   # sim <netlist> <chains> <tag>
  local log=logs/iverilog_replay_$3.log
  iverilog -g2012 -DFUNCTIONAL '-DUNIT_DELAY=#1' -Ptb_replay.NCH=$2 -Ptb_replay.NPAT="$(cat logs/replay$2/count.txt)" \
    -s tb_replay -o "logs/replay_$3.vvp" "$SKY130_V/primitives.v" "$SKY130_V/sky130_fd_sc_hd.v" \
    "$1" scripts/tb_replay.sv > "$log" 2>&1 || { echo "compile failed:"; grep -vi warning "$log" | head -20; exit 1; }
  vvp "logs/replay_$3.vvp" +DIR=logs/replay$2 | tee "reports/replay/$3.txt"
}

for n in 1 4; do
  echo "================ $n chain(s) ================"
  python3 scripts/make_replay.py "$TV" netlist/scan/chains_$n.json --cut "$CUT" --out logs/replay$n
  sim netlist/scan/spi_master_scan$n.v $n scan$n
  grep -q "REPLAY: PASS" reports/replay/scan$n.txt || { echo "STOPPED: replay failed on $n chain(s)"; exit 1; }
done

echo "================ planted fault: _1931_ input B stuck at 0 (must fail) ================"
python3 - netlist/scan/spi_master_scan4.v logs/planted.v <<'PY'
import re, sys
s = open(sys.argv[1]).read()
t, n = re.subn(r"( _1931_ \(\n    \.A\([^\n]*\),\n    \.B\()[^\n]*?(\),\n)", r"\g<1>1'b0\2", s)
assert n == 1, "could not plant the fault"
open(sys.argv[2], "w").write(t)
PY
sim logs/planted.v 4 planted
grep -q "REPLAY: FAIL ([0-9]* mismatches)" reports/replay/planted.txt || { echo "STOPPED: planted fault was not caught"; exit 1; }
echo "ALL REPLAY CHECKS PASSED"
