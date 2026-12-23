# sta_scan.tcl - same constraints as sta.tcl, on a scan netlist.
# Environment: SKY130_LIB, SCAN_NETLIST, SCAN_MODE (0 = functional, 1 = shift)
read_liberty $::env(SKY130_LIB)
read_verilog $::env(SCAN_NETLIST)
link_design spi_master

create_clock -name clk -period 10 [get_ports clk]
set_clock_uncertainty 0.2 [get_clocks clk]
set_case_analysis $::env(SCAN_MODE) [get_ports scan_en]

set data_in [all_inputs -no_clocks]
set_input_delay  2.0 -clock clk $data_in
set_output_delay 2.0 -clock clk [all_outputs]

puts "=== worst setup path ==="
report_checks -path_delay max -digits 3
puts "=== worst reg2reg setup path ==="
report_checks -path_delay max -from [all_registers -clock_pins] -to [all_registers -data_pins] -digits 3
puts "=== worst hold path ==="
report_checks -path_delay min -digits 3
puts "=== Summary ==="
report_worst_slack -max
report_worst_slack -min
report_wns
report_tns
