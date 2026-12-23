read_liberty $::env(SKY130_LIB)
read_verilog netlist/baseline/spi_master_sky130.v
link_design spi_master

# 10 ns clock, matching abc -D 10000
create_clock -name clk -period 10 [get_ports clk]
set_clock_uncertainty 0.2 [get_clocks clk]

set data_in [all_inputs -no_clocks]
set_input_delay  2.0 -clock clk $data_in
set_output_delay 2.0 -clock clk [all_outputs]

report_checks -path_delay max -group_path_count 1 -format full_clock_expanded -digits 3
report_checks -path_delay min -group_path_count 1 -digits 3

puts "=== Per-category worst setup paths ==="
puts "--- in2reg ---"
report_checks -path_delay max -from $data_in -to [all_registers -data_pins] -digits 3
puts "--- reg2reg ---"
report_checks -path_delay max -from [all_registers -clock_pins] -to [all_registers -data_pins] -digits 3
puts "--- reg2out ---"
report_checks -path_delay max -from [all_registers -clock_pins] -to [all_outputs] -digits 3
puts "--- in2out ---"
report_checks -path_delay max -from $data_in -to [all_outputs] -digits 3

puts "=== Summary ==="
report_worst_slack -max
report_worst_slack -min
report_wns
report_tns
report_check_types -max_slew -max_capacitance -violators
