#!/usr/bin/env bash
# run_scan.sh - steps 4 and 5: insert, area, DRC, STA, flush test, for 1 and 4 chains.
# Lives in scripts/. Works from any folder. Stops at the first failure.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
: "${SKY130_LIB:?set SKY130_LIB first}" "${SKY130_V:?set SKY130_V first}"
trap 'echo "STOPPED at: $STEP  (see reports/scan/)"' ERR
STEP=setup
for t in yosys iverilog vvp sta python3; do command -v "$t" >/dev/null || { echo "missing tool: $t"; exit 2; }; done
BASE=netlist/baseline/spi_master_sky130.v; OUT=netlist/scan; REP=reports/scan
mkdir -p "$OUT" "$REP" logs

for n in 1 4; do
  echo "================ $n chain(s) ================"
  NET=$OUT/spi_master_scan$n
  STEP="insertion ($n)"
  python3 scripts/insert_scan.py "$BASE" -o "$NET.v" --chains $n --order "$OUT/chains_$n.json" | tee "$REP/insert_$n.txt"

  STEP="yosys area/JSON ($n)"
  yosys -Q -T -p "read_liberty -lib $SKY130_LIB; read_verilog $NET.v; hierarchy -check -top spi_master; check -assert; tee -o $REP/stat_$n.txt stat -liberty $SKY130_LIB; write_json $NET.json" > logs/yosys_scan$n.log 2>&1
  grep -i "chip area" "$REP/stat_$n.txt"

  STEP="DRC ($n)"
  python3 scripts/dft_drc.py "$NET.json" --lib "$SKY130_LIB" > "$REP/drc_$n.txt"
  tail -1 "$REP/drc_$n.txt"

  for mode in 0 1; do
    STEP="STA ($n chains, scan_en=$mode)"
    SCAN_NETLIST=$NET.v SCAN_MODE=$mode sta -no_splash -exit scripts/sta_scan.tcl > "$REP/sta_${n}_se$mode.txt" 2>&1
    echo "STA scan_en=$mode:"; sed -n '/=== Summary/,$p' "$REP/sta_${n}_se$mode.txt"
  done

  STEP="flush test ($n)"
  iverilog -g2012 -DFUNCTIONAL '-DUNIT_DELAY=#1' -Ptb_flush.NCH=$n -s tb_flush -o "logs/flush$n.vvp" \
    "$SKY130_V/primitives.v" "$SKY130_V/sky130_fd_sc_hd.v" "$NET.v" scripts/tb_flush.sv > "logs/iverilog_scan$n.log" 2>&1
  vvp "logs/flush$n.vvp" | tee "$REP/flush_$n.txt"
  grep -q "FLUSH: PASS" "$REP/flush_$n.txt"
done
echo "ALL SCAN CHECKS PASSED"
