# SPI Master: scan insertion and stuck-at ATPG

Baseline: 1,836 cells, 403 flops, one clock (`clk`, rising edge), 10 ns period.

DFT rule check (baseline, 1 chain, 4 chains): PASS, PASS, PASS

| | Baseline | 1 chain | 4 chains |
|---|---|---|---|
| Scan flops | - | 403 of 403 (100%) | 403 of 403 (100%) |
| Chain lengths | - | 403 | 101 / 101 / 101 / 100 |
| Area (µm²) | 16,908.72 | 19,429.88 (+14.9%) | 19,429.88 (+14.9%) |
| Worst setup slack (ns) | +3.74 | +3.74 | +3.74 |
| Worst reg-to-reg setup slack (ns) | +5.22 | +5.10 | +5.10 |
| Worst hold slack, shift mode (ns) | +0.21 (functional) | +0.18 | +0.18 |
| Tester cycles, 243 patterns | - | 98,575 | 24,887 |
| Test time at 10 MHz (ms) | - | 9.86 | 2.49 |
| Flush test 00110011 | - | PASS, 0 mismatches | PASS, 0 mismatches |
| Pattern replay | - | PASS, 0 mismatches | PASS, 0 mismatches |

## Coverage

| | |
|---|---|
| Patterns before / after compaction | not in log / 243 |
| Fault-reported coverage | 99.25% |
| Pin-level coverage, independent check | 96.73% (419 of 12,794 faults missed) |
| Pin-level, if the patterns are also run with rst_n=0 | 97.44% (estimate, not replayed) |

Fault's number is higher because it appears to force the whole wire when it faults one gate input. Pin-level counting faults only that input.

## Notes

- Coverage comes from the cut netlist: faults on the scan wiring (SCD, SCE), clk and the rst_n port are not in the list.
- Timing is pre-layout with an ideal clock. scan_en drives every scan flop and still needs a buffer tree.
- Tester cycles = (patterns + 1) x longest chain + patterns.
