#!/usr/bin/env python3
"""
make_replay.py - turn Fault's test vectors into scan-replay memory files for tb_replay.sv.

  make_replay.py patterns.tv.json chains_4.json --cut spi_master.cut.v --out logs/replay4

Fault's file is written against the CUT netlist, where flop _2833_ appears as
input _2833_ (its Q) and output \\_2833_.d (its D). This script moves those bits to
the right position in the right scan chain, using the chain-order file from insert_scan.py.

Files written (one line per pattern, $readmemb format, bit 0 on the right)
  pi.mem      {spi_miso_i, pstrb, pwdata, pwrite, penable, psel, paddr}         52 bits
  po.mem      {spi_irq_o, spi_cs_o, spi_mosi_o, spi_sclk_o, pslverr, pready, prdata}  38 bits
  load.mem    bit [c*NCH+k] = scan_in[k] at shift cycle c
  unload.mem  bit [c*NCH+k] = scan_out[k] before shift edge c  (x = do not compare)

Golden output format (Fault 0.10.0, worked out from this design's data): one hex number
without leading zeros. Bit 0 is bit 0 of the first output port, then the ports follow in
file order. The script checks the length and two constant outputs (apb_pready=1,
apb_pslverr=0) for every pattern.
"""
import argparse
import json
import os
import re
import sys

PI = [("apb_paddr", 12), ("apb_psel", 1), ("apb_penable", 1), ("apb_pwrite", 1),
      ("apb_pwdata", 32), ("apb_pstrb", 4), ("spi_miso_i", 1)]
PO = [("apb_prdata", 32), ("apb_pready", 1), ("apb_pslverr", 1), ("spi_sclk_o", 1),
      ("spi_mosi_o", 1), ("spi_cs_o", 1), ("spi_irq_o", 1)]


def die(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(2)


def decode_golden(text, outs, total):
    value = int(text, 16)
    if value >> total:
        die(f"golden output is longer than {total} bits")
    res = {}
    for name, width in outs:
        res[name] = value & ((1 << width) - 1)
        value >>= width
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("vectors")
    ap.add_argument("order")
    ap.add_argument("--cut", required=True, help="cut netlist, to check the flop list")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    with open(a.vectors) as f:
        tv = json.load(f)
    with open(a.order) as f:
        order = json.load(f)
    with open(a.cut) as f:
        cut = f.read()

    width = lambda p: abs(p["from"] - p["to"]) + 1
    ins = [(p["name"], width(p)) for p in tv["inputs"]]
    outs = [(p["name"], width(p)) for p in tv["outputs"]]
    chains = [[c["instance"] for c in ch["cells"]] for ch in order["chains"]]
    flops = {i for ch in chains for i in ch}
    if set(re.findall(r"^\s*output \\(\S+)\.d ;", cut, re.M)) != flops:
        die("cut netlist and chain-order file have different flops")
    if dict(ins) != {**dict(PI), **{i: 1 for i in flops}}:
        die("vector inputs do not match the design inputs plus the flops")
    if dict(outs) != {**dict(PO), **{f"\\{i}.d": 1 for i in flops}}:
        die("vector outputs do not match the design outputs plus the flops")

    nch, lmax = len(chains), max(map(len, chains))
    total = sum(w for _, w in outs)
    pack = lambda spec, d: "".join(format(d[n], f"0{w}b") for n, w in reversed(spec))
    lines = {"pi": [], "po": [], "load": [], "unload": []}
    for n, pat in enumerate(tv["coverageList"]):
        s = {name: v for (name, _), (_, v) in zip(ins, pat["vector"])}
        g = decode_golden(pat["goldenOutput"], outs, total)
        if g["apb_pready"] != 1 or g["apb_pslverr"] != 0:
            die(f"pattern {n}: constant outputs are wrong, so the golden format is not as expected")
        load, unload = ["0"] * (nch * lmax), ["x"] * (nch * lmax)
        for k, ch in enumerate(chains):
            for pos, inst in enumerate(ch):
                load[(lmax - 1 - pos) * nch + k] = str(s[inst])          # deepest flop goes in first
                unload[(len(ch) - 1 - pos) * nch + k] = str(g[f"\\{inst}.d"])  # and comes out first
        lines["pi"].append(pack(PI, s))
        lines["po"].append(pack(PO, g))
        lines["load"].append("".join(reversed(load)))
        lines["unload"].append("".join(reversed(unload)))
    os.makedirs(a.out, exist_ok=True)
    for k, v in lines.items():
        with open(os.path.join(a.out, k + ".mem"), "w") as f:
            f.write("\n".join(v) + "\n")
    np = len(lines["pi"])
    with open(os.path.join(a.out, "count.txt"), "w") as f:
        f.write(f"{np}\n")
    print(f"patterns: {np}   chains: {nch}   shift length: {lmax}   "
          f"compares: {np * (total)}   tester cycles: {(np + 1) * lmax + np}")


if __name__ == "__main__":
    main()
