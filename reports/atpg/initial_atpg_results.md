# Initial Stuck-at ATPG Results

## Design Information
- Design: SPI Master
- Top module: spi_master
- Technology: Sky130A
- Fault model: Stuck-at faults
- Gates analysed: 1,433
- Ports analysed: 822
- Total fault sites: 6,397

## ATPG Results
- Test vectors generated: 634
- Initial vector count before compaction: 100
- Essential test vectors identified: 91
- Compacted test vectors: 97
- Compaction ratio: 3.00%
- Final fault coverage: 95.45099%
- Target fault coverage: 99%
- Runtime: 44.87 seconds

## Observations
- ATPG achieved 95.45099% fault coverage.
- The configured 99% coverage target was not achieved.
- 91 essential test vectors were identified.
- Test-vector compaction reduced the vector count from 100 to 97.
- Further investigation of undetected and potentially untestable faults is required.

## Generated Files
- Test vectors: netlist/scan/spi_master.quaigh.tv.json
- Coverage metadata: netlist/scan/coverage_quaigh.yml

## Warnings
- Sky130 standard-cell simulation models reported undefined UNIT_DELAY macro warnings.
- These warnings require investigation and resolution.

## Project Status
Initial stuck-at ATPG completed.
Fault-coverage analysis and investigation of remaining faults are pending.
This result is not yet a 99% ATPG sign-off.

