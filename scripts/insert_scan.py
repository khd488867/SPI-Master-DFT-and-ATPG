#!/usr/bin/env python3
"""
insert_scan.py - mux-D scan insertion on a flat Yosys Verilog netlist (sky130_fd_sc_hd).

  * swaps every dfxtp_N for sdfxtp_N (instance names, CLK, D and Q nets are kept)
  * stitches Q -> SCD into N balanced chains, in netlist order
  * adds ports  scan_en, scan_in[N-1:0], scan_out[N-1:0]
  * writes the chain order as JSON (position 0 is the flop next to scan_in)
  * re-reads its own output and checks it (see verify())

Usage
  insert_scan.py in.v -o out.v --chains 4 --order chains.json
  insert_scan.py in.v -o out.v --order chains.json --check-only   # only verify
Exit code: 0 = inserted and verified, 1 = check failed, 2 = usage / input error.

Assumes one clock and one edge, so no lockup latches. It stops if that is not true.
"""
import argparse
import json
import re
import sys

PFX = "sky130_fd_sc_hd__"
CELL_RE = re.compile(r"^  (" + PFX + r"\w+) (\S+) \(\n(.*?)^  \);\n", re.M | re.S)
PIN_RE = re.compile(r"^    \.(\w+)\((.*)\),?$", re.M)
SEQ_RE = re.compile(PFX + r"(s?e?df\w+|dl[xr]\w+|s?dlclkp\w*)$")
PLAIN_RE = re.compile(PFX + r"dfxtp_(\d+)$")
SCAN_RE = re.compile(PFX + r"sdfxtp_(\d+)$")


class ScanError(Exception):
    pass


def norm(net):
    return " ".join(net.split())


def cells(text):
    """[(type, instance, {pin: net})] in netlist order."""
    return [(m[1], m[2], {p: norm(n) for p, n in PIN_RE.findall(m[3])})
            for m in CELL_RE.finditer(text)]


def split_even(items, n):
    q, r = divmod(len(items), n)
    out, i = [], 0
    for k in range(n):
        size = q + (k < r)
        out.append(items[i:i + size])
        i += size
    return out


def insert(text, nchains):
    if re.search(r"\bscan_(en|in|out)\b", text):
        raise ScanError("netlist already has scan_en/scan_in/scan_out")
    seq = [c for c in cells(text) if SEQ_RE.match(c[0])]
    bad = sorted({c[0] for c in seq if not PLAIN_RE.match(c[0])})
    if bad:
        raise ScanError(f"no scan mapping for sequential cells: {', '.join(bad)}")
    if not 1 <= nchains <= len(seq):
        raise ScanError(f"--chains must be 1..{len(seq)}")
    clocks = {c[2]["CLK"] for c in seq}
    if len(clocks) != 1:
        raise ScanError(f"more than one clock net {sorted(clocks)}: lockup latches needed")

    chains = split_even(seq, nchains)
    scd, last_q = {}, []
    for k, chain in enumerate(chains):
        prev = f"scan_in[{k}]"
        for _t, inst, pins in chain:
            scd[inst] = prev
            prev = pins["Q"]
        last_q.append(prev)

    def close(net):                      # an escaped name must end in whitespace
        return net + " " if net.startswith("\\") and " " not in net else net

    def swap(m):
        if m[2] not in scd:
            return m[0]
        size = PLAIN_RE.match(m[1])[1]
        body = m[3].rstrip("\n")
        return (f"  {PFX}sdfxtp_{size} {m[2]} (\n{body},\n"
                f"    .SCD({close(scd[m[2]])}),\n    .SCE(scan_en)\n  );\n")

    out = CELL_RE.sub(swap, text)
    r = f"[{nchains - 1}:0]"
    decl = (f"  input scan_en;\n  wire scan_en;\n  input {r} scan_in;\n  wire {r} scan_in;\n"
            f"  output {r} scan_out;\n  wire {r} scan_out;\n")
    out, n = re.subn(r"^(module \w+\([^;]*?)\);\n",
                     lambda m: m[1] + ", scan_en, scan_in, scan_out);\n" + decl, out, count=1, flags=re.M)
    if n != 1:
        raise ScanError("could not find the module header")
    assigns = "".join(f"  assign scan_out[{k}] = {close(q)};\n" for k, q in enumerate(last_q))
    out = re.sub(r"^endmodule\n", lambda m: assigns + m[0], out, count=1, flags=re.M)

    order = {"scan_en": "scan_en", "clock": clocks.pop(), "flops": len(seq),
             "chains": [{"index": k, "scan_in": f"scan_in[{k}]", "scan_out": f"scan_out[{k}]",
                         "length": len(ch),
                         "cells": [{"pos": i, "instance": c[1], "q": c[2]["Q"]} for i, c in enumerate(ch)]}
                        for k, ch in enumerate(chains)]}
    return out, order


def verify(before, after, order):
    """Independent check: works only from the two netlists as text. Returns a list of errors."""
    err = []
    old = {i: (t, p) for t, i, p in cells(before)}
    new = {i: (t, p) for t, i, p in cells(after)}
    if old.keys() != new.keys():
        err.append(f"instances differ: {sorted(old.keys() ^ new.keys())[:5]}")

    # 1. functional connections are untouched
    for i in old.keys() & new.keys():
        (t0, p0), (t1, p1) = old[i], new[i]
        want = t0.replace("__dfxtp_", "__sdfxtp_")
        func = {k: v for k, v in p1.items() if k not in ("SCD", "SCE")} if SCAN_RE.match(t1) else p1
        if t1 != want or func != p0:
            err.append(f"{i}: cell type or functional pins changed")

    # 2. every flop is a scan flop, on one clock, enabled by scan_en
    flops = {i: p for i, (t, p) in new.items() if SEQ_RE.match(t)}
    for i, p in flops.items():
        if not SCAN_RE.match(new[i][0]):
            err.append(f"{i}: not a scan flop")
        if p.get("SCE") != "scan_en":
            err.append(f"{i}: SCE is {p.get('SCE')}, not scan_en")
    if len({p["CLK"] for p in flops.values()}) != 1:
        err.append("scan flops use more than one clock net")

    # 3. walk each chain from scan_in to scan_out
    load = {}
    for i, p in flops.items():
        load.setdefault(p.get("SCD"), []).append(i)
    outs = {int(k): norm(q) for k, q in re.findall(r"^  assign scan_out\[(\d+)\] = (.*?);$", after, re.M)}
    seen, walked = set(), []
    for k in range(len(order["chains"])):
        net, path = f"scan_in[{k}]", []
        while net in load:
            if len(load[net]) != 1:
                err.append(f"chain {k}: net {net} drives {len(load[net])} SCD pins")
                break
            i = load[net][0]
            if i in seen:
                err.append(f"chain {k}: {i} is visited twice")
                break
            seen.add(i)
            path.append(i)
            net = flops[i]["Q"]
        if outs.get(k) != net:
            err.append(f"chain {k}: ends on {net} but scan_out[{k}] is {outs.get(k)}")
        if path != [c["instance"] for c in order["chains"][k]["cells"]]:
            err.append(f"chain {k}: netlist order differs from the order file")
        walked.append(path)
    missing = flops.keys() - seen
    if missing:
        err.append(f"{len(missing)} flop(s) not in any chain: {sorted(missing)[:5]}")
    lens = [len(p) for p in walked]
    if lens and max(lens) - min(lens) > 1:
        err.append(f"chains are not balanced: {lens}")
    return err


def main():
    ap = argparse.ArgumentParser(description="Scan insertion for a flat sky130_fd_sc_hd Yosys netlist")
    ap.add_argument("netlist")
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--chains", type=int, default=1)
    ap.add_argument("--order", required=True, help="chain order JSON")
    ap.add_argument("--check-only", action="store_true", help="verify existing --out and --order")
    a = ap.parse_args()
    try:
        with open(a.netlist) as f:
            before = f.read()
        if not a.check_only:
            text, order = insert(before, a.chains)
            with open(a.out, "w") as f:
                f.write(text)
            with open(a.order, "w") as f:
                json.dump(order, f, indent=1)
        with open(a.out) as f:
            after = f.read()
        with open(a.order) as f:
            order = json.load(f)
    except (OSError, ScanError, KeyError, ValueError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(2)
    err = verify(before, after, order)
    lens = [c["length"] for c in order["chains"]]
    print(f"scan flops: {order['flops']}   chains: {len(lens)}   lengths: {lens}")
    for e in err[:20]:
        print(f"  - {e}")
    print("CHECK: " + (f"FAIL ({len(err)})" if err else "PASS"))
    sys.exit(1 if err else 0)


if __name__ == "__main__":
    main()
