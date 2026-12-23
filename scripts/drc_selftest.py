#!/usr/bin/env python3
"""
drc_selftest.py - plant one DFT violation of each type in a copy of the RTL,
synthesize it exactly like the baseline, and show dft_drc.py catches it.

  clean         expect all rules PASS
  latch         R1 must FAIL
  derived_clk   R2 must FAIL   (flop clocked by a divider flop's output)
  gated_clk     R2 must FAIL   (clock AND-ed with a register, no test_enable)
  gated_bypass  R2 must PASS   (same gate, but test_enable ORed in: the fix)
  async_rst     R3 must FAIL   (async reset driven by internal logic)
  comb_loop     R4 must FAIL   (two inverters in a ring, added to the netlist JSON)

Usage (from the project root):
  python3 scripts/drc_selftest.py --rtl spi_master.sv --lib "$SKY130_LIB"
Options: --yosys CMD  --workdir DIR  --only NAME[,NAME...]
Exit code 0 only if every mutant behaves as expected.
"""
import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dft_drc  # noqa: E402

PORT_TAIL = "    output logic        spi_irq_o\n);"

MUTANTS = {
    "clean": dict(body=None, expect={"R1": "PASS", "R2": "PASS", "R3": "N/A", "R4": "PASS"}),
    "latch": dict(
        body="logic dbg_lat;\nalways_latch if (apb_psel) dbg_lat = apb_penable;\nassign dbg_o = dbg_lat;",
        expect={"R1": "FAIL"}),
    "derived_clk": dict(
        body=("logic div2;\nalways_ff @(posedge clk) div2 <= ~div2;\n"
              "logic dq;\nalways_ff @(posedge div2) dq <= apb_psel;\nassign dbg_o = dq;"),
        expect={"R2": "FAIL"}),
    "gated_clk": dict(
        body=("wire gclk = clk & reg_enable;\nlogic gq;\n"
              "always_ff @(posedge gclk) gq <= apb_psel;\nassign dbg_o = gq;"),
        expect={"R2": "FAIL"}),
    "gated_bypass": dict(
        body=("wire gclk = clk & (reg_enable | test_enable);\nlogic gq;\n"
              "always_ff @(posedge gclk) gq <= apb_psel;\nassign dbg_o = gq;"),
        test_en=True, expect={"R2": "PASS"}),
    "async_rst": dict(
        body=("wire arst_n = rst_n & ~reg_cpol;\nlogic aq;\n"
              "always_ff @(posedge clk or negedge arst_n)\n"
              "  if (!arst_n) aq <= 1'b0; else aq <= apb_psel;\nassign dbg_o = aq;"),
        expect={"R3": "FAIL"}),
    "comb_loop": dict(body=None, json_loop=True, expect={"R4": "FAIL"}),
}


def make_rtl(src, spec):
    if spec.get("body") is None:
        return src
    assert PORT_TAIL in src, "port list tail not found; adjust PORT_TAIL for your file"
    add = ",\n    output logic        dbg_o"
    if spec.get("test_en"):
        add += ",\n    input  logic        test_enable"
    s = src.replace(PORT_TAIL, "    output logic        spi_irq_o" + add + "\n);")
    i = s.rindex("endmodule")
    return s[:i] + spec["body"] + "\n" + s[i:]


def synth(yosys, rtl, lib, out_json):
    script = "; ".join([
        f"read_verilog -sv {rtl}",
        "hierarchy -check -top spi_master",
        "synth -top spi_master -noabc",
        f"dfflibmap -liberty {lib} -dont_use *lpflow*",
        f"abc -liberty {lib} -dont_use *lpflow* -dont_use *_0 -D 10000",
        "opt_clean -purge",
        "hilomap -singleton -hicell sky130_fd_sc_hd__conb_1 HI -locell sky130_fd_sc_hd__conb_1 LO",
        f"write_json {out_json}",
    ])
    r = subprocess.run([yosys, "-q", "-p", script], capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(out_json):
        print(r.stdout[-1500:], r.stderr[-1500:])
        raise RuntimeError("yosys failed for " + rtl)


def add_loop(json_path):
    with open(json_path) as f:
        j = json.load(f)
    top = next(iter(j["modules"]))
    cells = j["modules"][top]["cells"]
    cells["drc_loop_inv1"] = {"type": "sky130_fd_sc_hd__inv_1", "connections": {"A": [900001], "Y": [900002]}}
    cells["drc_loop_inv2"] = {"type": "sky130_fd_sc_hd__inv_1", "connections": {"A": [900002], "Y": [900001]}}
    with open(json_path, "w") as f:
        json.dump(j, f)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rtl", default="spi_master.sv")
    ap.add_argument("--lib", default=os.environ.get("SKY130_LIB"))
    ap.add_argument("--yosys", default="yosys")
    ap.add_argument("--workdir", default="tests/drc")
    ap.add_argument("--only")
    a = ap.parse_args()
    if not a.lib:
        sys.exit("ERROR: pass --lib or set SKY130_LIB")
    os.makedirs(a.workdir, exist_ok=True)
    src = open(a.rtl).read()
    names = a.only.split(",") if a.only else list(MUTANTS)
    ok_all = True
    rows = []
    for name in names:
        spec = MUTANTS[name]
        rtl = os.path.join(a.workdir, f"mut_{name}.sv")
        js = os.path.join(a.workdir, f"mut_{name}.json")
        with open(rtl, "w") as f:
            f.write(make_rtl(src, spec))
        synth(a.yosys, rtl, a.lib, js)
        if spec.get("json_loop"):
            add_loop(js)
        rep = dft_drc.run_drc(js, a.lib)
        got = {k: v["status"] for k, v in rep["rules"].items()}
        good = all(got[k] == v for k, v in spec["expect"].items())
        if name == "clean":
            good = good and not rep["failed"]
        # a mutant must not trip rules it was not meant to trip
        extra = [k for k, v in got.items() if v == "FAIL" and k not in spec["expect"]]
        good = good and not extra
        ok_all &= good
        rows.append((name, spec["expect"], got, good, extra))
        print(f"[{'OK ' if good else 'BAD'}] {name:<13} expected {spec['expect']}  got {got}"
              + (f"  unexpected FAIL: {extra}" if extra else ""))
        if not good:
            dft_drc.print_report(rep)
    print("SELFTEST:", "ALL MUTANTS BEHAVED AS EXPECTED" if ok_all else "MISMATCH")
    sys.exit(0 if ok_all else 1)


if __name__ == "__main__":
    main()
