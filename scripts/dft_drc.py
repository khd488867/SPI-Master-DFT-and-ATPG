#!/usr/bin/env python3
"""
dft_drc.py - DFT design-rule checker for a Yosys JSON netlist mapped to
sky130_fd_sc_hd.

Rules
  R1  No latches.                       (latch cells are not scannable by a plain mux-D chain)
  R2  Every clock pin is controllable.  Traces back through buffers/inverters to a
                                        primary input. Any other logic in the clock path
                                        (gate, divider, ICG) must have a test-enable
                                        primary input in its fan-in cone (bypass).
  R3  Every async set/reset pin is controllable. Same trace as R2. A pin tied
                                        inactive (HI on *_B) is allowed.
  R4  No combinational loops.           (sequential cells break loops)

Informational: flop count, clock domains/edges, whether lockup latches are needed.

Usage
  dft_drc.py netlist.json [--lib sky130.lib] [--top spi_master]
                          [--test-regex REGEX] [--json report.json]
Exit code: 0 = no FAIL, 1 = at least one FAIL, 2 = usage / input error.

Pin directions come from (in order): the JSON "port_directions", the liberty
file given with --lib (recommended), then a name heuristic (X/Y/Q/... = output).
"""
import argparse
import json
import re
import sys
from collections import defaultdict

PFX = "sky130_fd_sc_hd__"
DEFAULT_TEST_RE = r"(test_?en|test_?mode|scan_?en|dft_?en|^tm$|^se$)"
OUT_NAMES = {"X", "Y", "Q", "Q_N", "HI", "LO", "SUM", "COUT", "GCLK", "Z"}
CLOCK_PINS = {"CLK": "pos", "CLK_N": "neg", "GATE": "lat+", "GATE_N": "lat-", "C": "pos"}
ASYNC_PINS = ("RESET_B", "SET_B")


# --------------------------------------------------------------------------
# cell classification
# --------------------------------------------------------------------------
def base(t):
    b = t[len(PFX):] if t.startswith(PFX) else t
    return re.sub(r"_\d+$", "", b)


def is_latch(t):
    if t.startswith("$"):
        return "dlatch" in t.lower()
    return bool(re.match(r"dl(x|r)[a-z]+$", base(t)))


def is_icg(t):
    return bool(re.match(r"s?dlclkp$", base(t)))


def is_ff(t):
    if t.startswith("$"):
        return bool(re.match(r"\$_?[a-z]*dff", t, re.I))
    return bool(re.match(r"s?e?df[a-z]+$", base(t)))


def is_passthru(t):
    b = base(t)
    return bool(re.match(r"(buf|clkbuf|bufbuf|clkdlybuf\w+|dlygate\w+|dlymetal\w+|inv|clkinv|clkinvlp)$", b))


def is_tie(t):
    return base(t).startswith("conb")


# --------------------------------------------------------------------------
# liberty pin directions (streaming, no full parse)
# --------------------------------------------------------------------------
def load_liberty_dirs(path):
    dirs, cell, pin = {}, None, None
    cre = re.compile(r'^\s*cell\s*\(\s*"?([^")\s]+)"?\s*\)')
    pre = re.compile(r'^\s*pin\s*\(\s*"?([^")\s]+)"?\s*\)')
    dre = re.compile(r'^\s*direction\s*:\s*"?(\w+)"?')
    with open(path, errors="replace") as f:
        for line in f:
            m = cre.match(line)
            if m:
                cell, pin = m.group(1), None
                dirs[cell] = {}
                continue
            m = pre.match(line)
            if m:
                pin = m.group(1)
                continue
            m = dre.match(line)
            if m and cell and pin:
                dirs[cell][pin] = m.group(1)
    return dirs


# --------------------------------------------------------------------------
# netlist model
# --------------------------------------------------------------------------
class Netlist:
    def __init__(self, mod, lib=None):
        self.mod = mod
        self.cells = mod.get("cells", {})
        self.lib = lib or {}
        self.pi = {}       # bit -> input port name
        self.names = {}    # bit -> readable name
        for pname, p in mod.get("ports", {}).items():
            w = len(p["bits"])
            for i, b in enumerate(p["bits"]):
                if isinstance(b, int):
                    label = pname if w == 1 else f"{pname}[{i}]"
                    self.names.setdefault(b, label)
                    if p["direction"] == "input":
                        self.pi[b] = label
        for nname, v in mod.get("netnames", {}).items():
            if nname.startswith("$"):
                continue
            w = len(v["bits"])
            for i, b in enumerate(v["bits"]):
                if isinstance(b, int):
                    self.names.setdefault(b, nname if w == 1 else f"{nname}[{i}]")
        self.drv = {}      # bit -> (cell, pin)
        for cn, c in self.cells.items():
            for pin, bits in c["connections"].items():
                if self.isout(cn, pin):
                    for b in bits:
                        if isinstance(b, int):
                            self.drv[b] = (cn, pin)

    def isout(self, cn, pin):
        c = self.cells[cn]
        pd = c.get("port_directions")
        if pd and pin in pd:
            return pd[pin] == "output"
        ld = self.lib.get(c["type"])
        if ld and pin in ld:
            return ld[pin] == "output"
        return pin in OUT_NAMES

    def bitname(self, b):
        return self.names.get(b, f"n{b}") if isinstance(b, int) else str(b)

    # --- trace a control net back through buffers/inverters -------------
    def trace(self, bit):
        seen = set()
        while True:
            if not isinstance(bit, int):
                return ("CONST", str(bit), None)
            if bit in self.pi:
                return ("PI", self.pi[bit], None)
            d = self.drv.get(bit)
            if d is None:
                return ("UNDRIVEN", None, None)
            cn, pin = d
            t = self.cells[cn]["type"]
            if is_tie(t):
                return ("TIE", pin, cn)
            conn = self.cells[cn]["connections"]
            if is_passthru(t) and "A" in conn and bit not in seen:
                seen.add(bit)
                bit = conn["A"][0]
                continue
            return ("LOGIC", cn, bit)

    # --- fan-in cone, stopping at flops/latches and primary inputs -------
    def cone(self, bit):
        pis, seqs, comb, seen, st = set(), set(), set(), set(), [bit]
        while st:
            b = st.pop()
            if b in seen:
                continue
            seen.add(b)
            if not isinstance(b, int):
                continue
            if b in self.pi:
                pis.add(self.pi[b])
                continue
            d = self.drv.get(b)
            if d is None:
                continue
            cn, _ = d
            t = self.cells[cn]["type"]
            if is_ff(t) or is_latch(t):
                seqs.add(cn)
                continue
            comb.add(cn)
            for p, bs in self.cells[cn]["connections"].items():
                if not self.isout(cn, p):
                    st.extend(bs)
        return pis, seqs, comb


# --------------------------------------------------------------------------
# rules
# --------------------------------------------------------------------------
def analyze_control(nl, bit, test_re, what, allow_tie_hi=False):
    """Return (ok, root_label, message)."""
    kind, x, y = nl.trace(bit)
    if kind == "PI":
        return True, x, ""
    if kind == "TIE":
        if allow_tie_hi and x == "HI":
            return True, "tied-inactive", ""
        return False, f"tie:{y}", f"{what} is tied to a constant ({x})"
    if kind == "CONST":
        if allow_tie_hi and x == "1":
            return True, "tied-inactive", ""
        return False, "const", f"{what} is tied to constant {x}"
    if kind == "UNDRIVEN":
        return False, "undriven", f"{what} is unconnected / undriven"
    lcn, lbit = x, y
    pis, seqs, comb = nl.cone(lbit)
    tests = sorted(p for p in pis if re.search(test_re, p, re.I))
    ltype = base(nl.cells[lcn]["type"])
    if tests:
        others = sorted(pis - set(tests))
        root = (others[0] if others else "?") + "~gated"
        return True, root, ""
    why = ("derived from %d sequential cell(s)" % len(seqs)) if seqs else "gated by combinational logic"
    return (False, f"logic:{lcn}",
            f"{what} is driven by {ltype} '{lcn}' ({why}); cone PIs={sorted(pis)}; "
            f"no test-enable PI (regex /{test_re}/) in its fan-in")


def find_loops(nl):
    adj, selfl = defaultdict(list), set()
    for cn, c in nl.cells.items():
        t = c["type"]
        if is_ff(t) or is_latch(t) or is_icg(t):
            continue
        outs = [b for p, bs in c["connections"].items() if nl.isout(cn, p) for b in bs if isinstance(b, int)]
        ins = [b for p, bs in c["connections"].items() if not nl.isout(cn, p) for b in bs if isinstance(b, int)]
        for i in ins:
            for o in outs:
                adj[i].append(o)
                if i == o:
                    selfl.add(i)
    index, low, onst, st, sccs, idx = {}, {}, set(), [], [], 0
    for root in list(adj):
        if root in index:
            continue
        work = [(root, 0)]
        while work:
            v, pi = work.pop()
            if pi == 0:
                index[v] = low[v] = idx
                idx += 1
                st.append(v)
                onst.add(v)
            nbrs = adj.get(v, [])
            descended = False
            for k in range(pi, len(nbrs)):
                w = nbrs[k]
                if w not in index:
                    work.append((v, k + 1))
                    work.append((w, 0))
                    descended = True
                    break
                elif w in onst:
                    low[v] = min(low[v], index[w])
            if descended:
                continue
            if low[v] == index[v]:
                comp = []
                while True:
                    w = st.pop()
                    onst.discard(w)
                    comp.append(w)
                    if w == v:
                        break
                if len(comp) > 1 or v in selfl:
                    sccs.append(comp)
            if work:
                u = work[-1][0]
                low[u] = min(low[u], low[v])
    return sccs


def run_drc(json_path, lib_path=None, top=None, test_re=DEFAULT_TEST_RE):
    with open(json_path) as f:
        j = json.load(f)
    mods = j["modules"]
    if top is None:
        tops = [n for n, m in mods.items()
                if str(m.get("attributes", {}).get("top", "0")).strip("0 ") != ""]
        top = tops[0] if tops else next(iter(mods))
    lib = load_liberty_dirs(lib_path) if lib_path else {}
    nl = Netlist(mods[top], lib)

    rules = {
        "R1": {"name": "no latches", "violations": [], "checked": 0},
        "R2": {"name": "clocks controllable from a primary input", "violations": [], "checked": 0},
        "R3": {"name": "async set/reset controllable", "violations": [], "checked": 0},
        "R4": {"name": "no combinational loops", "violations": [], "checked": 0},
    }
    info = {"top": top, "cells": len(nl.cells), "flops": 0, "latches": 0, "icgs": 0,
            "unmapped_cells": 0, "domains": defaultdict(int)}

    for cn, c in sorted(nl.cells.items()):
        t = c["type"]
        if not t.startswith(PFX):
            info["unmapped_cells"] += 1
        ff, lat, icg = is_ff(t), is_latch(t), is_icg(t)
        if not (ff or lat or icg):
            continue
        info["flops"] += ff
        info["latches"] += lat
        info["icgs"] += icg
        if lat:
            rules["R1"]["violations"].append(f"{cn} ({base(t)}) is a latch")
        rules["R1"]["checked"] += 1
        for pin, bits in c["connections"].items():
            if pin in CLOCK_PINS:
                rules["R2"]["checked"] += 1
                ok, root, msg = analyze_control(nl, bits[0], test_re, f"clock pin {pin} of {cn}")
                if not ok:
                    rules["R2"]["violations"].append(msg)
                if ff:
                    info["domains"][(root, CLOCK_PINS[pin])] += 1
            elif pin in ASYNC_PINS and (ff or lat):
                rules["R3"]["checked"] += 1
                ok, root, msg = analyze_control(nl, bits[0], test_re, f"async pin {pin} of {cn}",
                                                allow_tie_hi=True)
                if not ok:
                    rules["R3"]["violations"].append(msg)

    loops = find_loops(nl)
    rules["R4"]["checked"] = len(nl.cells)
    for comp in loops:
        names = sorted(nl.bitname(b) for b in comp)
        rules["R4"]["violations"].append(
            f"combinational loop through {len(comp)} net(s): {', '.join(names[:8])}"
            + (" ..." if len(names) > 8 else ""))

    for r in rules.values():
        if r["checked"] == 0 and not r["violations"]:
            r["status"] = "N/A"
        else:
            r["status"] = "FAIL" if r["violations"] else "PASS"

    doms = {f"{root} / {edge}": n for (root, edge), n in sorted(info["domains"].items())}
    roots = {r for (r, _e) in info["domains"]}
    edges = {e for (_r, e) in info["domains"]}
    info["domains"] = doms
    info["lockup_latches_needed"] = len(roots) > 1 or len(edges) > 1
    return {"rules": rules, "info": info, "failed": any(r["status"] == "FAIL" for r in rules.values())}


def print_report(rep, verbose=True):
    info = rep["info"]
    print(f"DFT DRC  top={info['top']}  cells={info['cells']}  flops={info['flops']}  "
          f"latches={info['latches']}  ICGs={info['icgs']}")
    if info["unmapped_cells"]:
        print(f"  WARNING: {info['unmapped_cells']} cell(s) are not sky130_fd_sc_hd cells "
              f"(netlist not fully mapped?) - results may be incomplete")
    print("-" * 78)
    for rid, r in rep["rules"].items():
        print(f"{rid}  {r['status']:<5} {r['name']}  (checked {r['checked']})")
        if verbose:
            for v in r["violations"][:10]:
                print(f"       - {v}")
            if len(r["violations"]) > 10:
                print(f"       ... and {len(r['violations']) - 10} more")
    print("-" * 78)
    print("Clock domains (root / edge: flops):")
    for k, n in info["domains"].items():
        print(f"  {k}: {n}")
    print("Lockup latches needed between chains: "
          + ("YES (multiple clock roots or both edges)" if info["lockup_latches_needed"] else "no"))
    print("RESULT: " + ("FAIL" if rep["failed"] else "PASS"))


def main():
    ap = argparse.ArgumentParser(description="DFT DRC on a Yosys JSON netlist (sky130_fd_sc_hd)")
    ap.add_argument("netlist")
    ap.add_argument("--lib", help="liberty file for pin directions (recommended)")
    ap.add_argument("--top")
    ap.add_argument("--test-regex", default=DEFAULT_TEST_RE,
                    help="regex (case-insens.) matching test-enable primary input names")
    ap.add_argument("--json", help="write the report as JSON")
    a = ap.parse_args()
    try:
        rep = run_drc(a.netlist, a.lib, a.top, a.test_regex)
    except (OSError, KeyError, json.JSONDecodeError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(2)
    print_report(rep)
    if a.json:
        with open(a.json, "w") as f:
            json.dump(rep, f, indent=2)
    sys.exit(1 if rep["failed"] else 0)


if __name__ == "__main__":
    main()
