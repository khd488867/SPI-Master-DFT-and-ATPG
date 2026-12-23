#!/usr/bin/env python3
"""
grade_faults.py - independent stuck-at fault grading of Fault's compacted patterns.

  grade_faults.py baseline_netlist.v patterns.tv.json [--json out.json]

Simulates the combinational logic of the baseline netlist (flop Q = input, flop D = output,
rst_n held at 1, as Fault does), all patterns in parallel, one stuck-at fault at a time:
  pin-level  a fault on a gate input affects only that input   (usual sign-off counting)
  net-level  a fault on a gate input forces the whole wire      (reproduces Fault's number)
It also counts what the same stimuli would add if they were replayed with rst_n = 0.
Fault list: every gate pin plus every data input/output and flop Q/D, stuck at 0 and at 1.
Not included: clk, rst_n port, and the scan wiring (SCD/SCE).
"""
import argparse
import heapq
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import insert_scan as S  # noqa: E402

OUT = ("X", "Y", "HI", "LO")


def cell(b, g, M):
    """(output pin, value) of a sky130 gate; g(pin) returns the input word."""
    inv = lambda x: ~x & M
    if b == "conb":
        raise ValueError
    if b in ("clkinv", "inv"):
        return "Y", inv(g("A"))
    if b in ("buf", "clkbuf"):
        return "X", g("A")
    if b in ("mux2", "mux2i"):
        s = g("S")
        v = (g("A0") & inv(s)) | (g("A1") & s)
        return ("X", v) if b == "mux2" else ("Y", inv(v))
    if b == "mux4":
        a, c = g("S0"), g("S1")
        return "X", ((g("A0") & inv(a) | g("A1") & a) & inv(c)) | ((g("A2") & inv(a) | g("A3") & a) & c)
    if b == "xor2":
        return "X", g("A") ^ g("B")
    if b == "xnor2":
        return "Y", inv(g("A") ^ g("B"))
    m = re.match(r"(and|or|nand|nor)(\d)(b*)$", b)
    if m:
        kind, n, nb = m[1], int(m[2]), len(m[3])
        pins = "ABCD"[:n]
        neg = "" if not nb else pins[:nb] if "and" in kind else pins[n - nb:]
        r = None
        for p in pins:
            v = inv(g(p + "_N")) if p in neg else g(p)
            r = v if r is None else (r & v if "and" in kind else r | v)
        return ("X", r) if kind in ("and", "or") else ("Y", inv(r))
    m = re.match(r"([ao])(\d+)(b)?[ao](i?)$", b)
    if not m:
        sys.exit(f"ERROR: no model for cell {b}")
    r = None
    for q, d in enumerate(m[2]):
        L = "ABCDE"[q]
        x = inv(g(L + "1_N")) if (m[3] and L == "B") else g(L + "1")
        for z in range(2, int(d) + 1):
            x = x & g(f"{L}{z}") if m[1] == "a" else x | g(f"{L}{z}")
        r = x if r is None else (r | x if m[1] == "a" else r & x)
    return ("Y", inv(r)) if m[4] else ("X", r)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("netlist")
    ap.add_argument("vectors")
    ap.add_argument("--json")
    a = ap.parse_args()
    text = open(a.netlist).read()
    tv = json.load(open(a.vectors))
    pats = tv["coverageList"]
    M = (1 << len(pats)) - 1
    base = lambda t: re.sub(r"_\d+$", "", t[len(S.PFX):])
    allc = S.cells(text)
    ff = {i: p for t, i, p in allc if S.SEQ_RE.match(t)}
    comb = [(base(t), i, p) for t, i, p in allc if not S.SEQ_RE.match(t)]
    alias = dict(re.findall(r"^  assign (\S+) = (\S+);", text, re.M))
    vec = set(re.findall(r"^  (?:input|output) \[\d+:0\] (\w+);", text, re.M))

    # evaluation order
    drv = {p[o]: k for k, (_b, _i, p) in enumerate(comb) for o in OUT if o in p}
    order, seen = [], set()
    for root in range(len(comb)):
        st = [(root, False)]
        while st:
            k, done = st.pop()
            if done:
                order.append(k)
            elif k not in seen:
                seen.add(k)
                st.append((k, True))
                st += [(drv[n], False) for p, n in comb[k][2].items()
                       if p not in OUT and n in drv and drv[n] not in seen]
    pos = {k: z for z, k in enumerate(order)}
    fan = {}
    for k, (_b, _i, p) in enumerate(comb):
        for pin, n in p.items():
            if pin not in OUT:
                fan.setdefault(n, []).append(k)

    def names(port):
        n, w = port["name"], abs(port["from"] - port["to"]) + 1
        if n.startswith("\\"):
            return [ff[n[1:-2]]["D"]]
        if n in ff:
            return [ff[n]["Q"]]
        return [f"{n}[{k}]" for k in range(w)] if n in vec else [n]

    pis = [names(p) for p in tv["inputs"]]
    pos_nets = [alias.get(n, n) for p in tv["outputs"] for n in names(p)]
    obs = set(pos_nets)

    def good(rst):
        net = {"clk": 0, "rst_n": M if rst else 0}
        for q, ns in enumerate(pis):
            for b, n in enumerate(ns):
                net[n] = sum(((c["vector"][q][1] >> b) & 1) << t for t, c in enumerate(pats))
        for k in order:
            b, _i, p = comb[k]
            if b == "conb":
                net[p.get("HI", p.get("LO"))] = M if "HI" in p else 0
            else:
                o, v = cell(b, lambda x: net[p[x]], M)
                net[p[o]] = v
        return net

    G1, G0 = good(1), good(0)
    for t, c in enumerate(pats):          # the model must agree with Fault's expected outputs
        mine = sum(((G1[n] >> t) & 1) << b for b, n in enumerate(pos_nets))
        if mine != int(c["goldenOutput"], 16):
            sys.exit(f"ERROR: model disagrees with Fault's expected outputs on pattern {t}")

    def spread(net, v, G):
        """does forcing `net` to v change any observed output?"""
        if v == G[net]:
            return False
        if net in obs:
            return True
        ch, heap, done = {net: v}, [(pos[z], z) for z in fan.get(net, [])], set()
        heapq.heapify(heap)
        while heap:
            _, z = heapq.heappop(heap)
            if z in done:
                continue
            done.add(z)
            b, _i, p = comb[z]
            o, w = cell(b, lambda x: ch.get(p[x], G[p[x]]), M)
            if w != G[p[o]]:
                if p[o] in obs:
                    return True
                ch[p[o]] = w
                for y in fan.get(p[o], []):
                    heapq.heappush(heap, (pos[y], y))
        return False

    def pin_fault(k, pin, F, G):
        b, _i, p = comb[k]
        if pin in OUT:
            return spread(p[pin], F, G)
        o, v = cell(b, lambda x: F if x == pin else G[p[x]], M)
        return spread(p[o], v, G)

    total = pinl = netl = extra = 0
    missed = []
    for k, (b, i, p) in enumerate(comb):
        for pin in p:
            for s in (0, 1):
                F = M if s else 0
                total += 1
                d = pin_fault(k, pin, F, G1)
                pinl += d
                netl += spread(p[pin], F, G1)
                if not d:
                    r0 = pin_fault(k, pin, F, G0)
                    extra += r0
                    missed.append(f"{i}.{pin} ({b}) stuck-at-{s}" + ("  [caught with rst_n=0]" if r0 else ""))
    for n, lab in [(n, "input " + n) for ns in pis for n in ns] + [(n, "output " + n) for n in pos_nets]:
        for s in (0, 1):
            F = M if s else 0
            total += 1
            d = (G1[n] != F) if lab.startswith("output") else spread(n, F, G1)
            pinl += d
            netl += d
            if not d:
                r0 = (G0[n] != F) if lab.startswith("output") else spread(n, F, G0)
                extra += r0
                missed.append(f"{lab} stuck-at-{s}" + ("  [caught with rst_n=0]" if r0 else ""))
    claimed = sum(len(set().union(*(c["coverage"][f"sa{s}"] for c in pats))) for s in (0, 1))
    r = {"patterns": len(pats), "faults": total, "fault_tool_pct": 100 * claimed / total,
         "net_level_pct": 100 * netl / total, "pin_level_pct": 100 * pinl / total,
         "pin_level_plus_rst0_pct": 100 * (pinl + extra) / total, "missed": missed}
    print(f"patterns {len(pats)}   stuck-at faults {total}")
    print(f"Fault, from its own detection lists : {r['fault_tool_pct']:.2f}%")
    print(f"this script, net-level              : {r['net_level_pct']:.2f}%")
    print(f"this script, pin-level              : {r['pin_level_pct']:.2f}%   ({len(missed)} missed)")
    print(f"pin-level, if also run with rst_n=0 : {r['pin_level_plus_rst0_pct']:.2f}%")
    if a.json:
        with open(a.json, "w") as f:
            json.dump(r, f, indent=1)


if __name__ == "__main__":
    main()
