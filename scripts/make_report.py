#!/usr/bin/env python3
"""make_report.py - collect the flow's results into reports/SUMMARY.md (run from the project root)."""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import insert_scan as S  # noqa: E402

SHIFT_MHZ = float(os.environ.get("SHIFT_MHZ", "10"))


def rd(p):
    with open(p, errors="replace") as f:
        return f.read()


def need(pattern, path, last=False):
    m = re.findall(pattern, rd(path), re.S)
    if not m:
        sys.exit(f"ERROR: {path}: could not find /{pattern}/")
    return m[-1 if last else 0]


area = lambda p: float(need(r"Chip area for module[^:]*:\s*([\d.]+)", p))
slack = lambda p, k: float(need(rf"worst slack {k}\s+(-?[\d.]+)", p))
b_sta = "reports/baseline/sta_baseline.txt"
base = {"area": area("reports/baseline/stat_sky130.txt"), "setup": slack(b_sta, "max"), "hold": slack(b_sta, "min"),
        "r2r": float(need(r"--- reg2reg ---.*?(-?[\d.]+)\s+slack", b_sta))}
cells = S.cells(rd("netlist/baseline/spi_master_sky130.v"))
flops = sum(bool(S.SEQ_RE.match(c[0])) for c in cells)
atpg = "reports/atpg_quaigh_full.txt"
grade = json.load(open("reports/coverage_grade.json"))
cov, n1 = grade["fault_tool_pct"], grade["patterns"]      # both come from the pattern file itself
log = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", rd(atpg)) if os.path.exists(atpg) else ""
m = re.search(r"Initial\s+TV\s+Count:\s*(\d+)", log) or re.search(r"Generated\s+(\d+)\s+test\s+vectors", log)
n0 = int(m[1]) if m else None
if n0 is None:
    print(f"WARNING: no pattern count before compaction in {atpg}", file=sys.stderr)

rows = []
for n in (1, 4):
    order = json.load(open(f"netlist/scan/chains_{n}.json"))
    lens = [c["length"] for c in order["chains"]]
    f, sh = f"reports/scan/sta_{n}_se0.txt", f"reports/scan/sta_{n}_se1.txt"
    ar = area(f"reports/scan/stat_{n}.txt")
    cyc = lambda p: (p + 1) * max(lens) + p
    ok = lambda p, s: "PASS, 0 mismatches" if s in rd(p) else "FAIL"
    rows.append({"Scan flops": f"{sum(lens)} of {flops} ({100 * sum(lens) / flops:.0f}%)", "Chain lengths": " / ".join(map(str, lens)),
                 "Area (µm²)": f"{ar:,.2f} (+{100 * (ar / base['area'] - 1):.1f}%)",
                 "Worst setup slack (ns)": f"{slack(f, 'max'):+.2f}",
                 "Worst reg-to-reg setup slack (ns)": f"{float(need(r'worst reg2reg setup path ===.*?(-?[0-9.]+)\s+slack', f)):+.2f}",
                 "Worst hold slack, shift mode (ns)": f"{slack(sh, 'min'):+.2f}",
                 **({f"Tester cycles, {n0} patterns": f"{cyc(n0):,}"} if n0 else {}), f"Tester cycles, {n1} patterns": f"{cyc(n1):,}",
                 f"Test time at {SHIFT_MHZ:g} MHz (ms)": f"{cyc(n1) / SHIFT_MHZ / 1000:.2f}",
                 "Flush test 00110011": ok(f"reports/scan/flush_{n}.txt", "FLUSH: PASS"),
                 "Pattern replay": ok(f"reports/replay/scan{n}.txt", "REPLAY: PASS (0 mismatches)")})
bcol = {"Area (µm²)": f"{base['area']:,.2f}", "Worst setup slack (ns)": f"{base['setup']:+.2f}",
        "Worst reg-to-reg setup slack (ns)": f"{base['r2r']:+.2f}", "Worst hold slack, shift mode (ns)": f"{base['hold']:+.2f} (functional)"}
drc = re.findall(r"RESULT: (\w+)", rd("reports/baseline/drc.txt") + rd("reports/scan/drc_1.txt") + rd("reports/scan/drc_4.txt"))
out = ["# SPI Master: scan insertion and stuck-at ATPG", "",
       f"Baseline: {len(cells):,} cells, {flops} flops, one clock (`clk`, rising edge), 10 ns period.", "",
       f"DFT rule check (baseline, 1 chain, 4 chains): {', '.join(drc)}", "",
       "| | Baseline | 1 chain | 4 chains |", "|---|---|---|---|"]
out += [f"| {k} | {bcol.get(k, '-')} | {rows[0][k]} | {rows[1][k]} |" for k in rows[0]]
out += ["", "## Coverage", "", "| | |", "|---|---|", f"| Patterns before / after compaction | {n0 or 'not in log'} / {n1} |",
        f"| Fault-reported coverage | {cov:.2f}% |",
        f"| Pin-level coverage, independent check | {grade['pin_level_pct']:.2f}% ({len(grade['missed'])} of {grade['faults']:,} faults missed) |",
        f"| Pin-level, if the patterns are also run with rst_n=0 | {grade['pin_level_plus_rst0_pct']:.2f}% (estimate, not replayed) |", "",
        "Fault's number is higher because it appears to force the whole wire when it faults one gate input. "
        "Pin-level counting faults only that input.", "",
        "## Notes", "",
        "- Coverage comes from the cut netlist: faults on the scan wiring (SCD, SCE), clk and the rst_n port are not in the list.",
        "- Timing is pre-layout with an ideal clock. scan_en drives every scan flop and still needs a buffer tree.",
        "- Tester cycles = (patterns + 1) x longest chain + patterns.", ""]
with open("reports/SUMMARY.md", "w") as f:
    f.write("\n".join(out))
print("\n".join(out))
bad = [r for r in rows if "FAIL" in (r["Flush test 00110011"], r["Pattern replay"])] or "FAIL" in drc
sys.exit(1 if bad else 0)
