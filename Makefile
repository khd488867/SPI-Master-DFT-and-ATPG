# SPI Master scan insertion + stuck-at ATPG. Lives in the project root.
#   make            run whatever is missing or out of date, then print the report
#   make rebuild    run everything from synthesis on (ATPG takes several minutes)
#   make -n         show what would run
SHELL       := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DELETE_ON_ERROR:
.NOTPARALLEL:

FAULT_VENV  ?= $(HOME)/venvs/fault
SHIFT_MHZ   ?= 10
export SHIFT_MHZ
export PATH := $(PATH):$(HOME)/.cargo/bin

ifeq ($(strip $(SKY130_LIB)),)
$(error SKY130_LIB is not set)
endif
ifeq ($(strip $(SKY130_V)),)
$(error SKY130_V is not set)
endif
export SKY130_LIB SKY130_V

B     := netlist/baseline/spi_master_sky130
CUT   := netlist/scan/spi_master.cut.v
BENCH := netlist/scan/spi_master.bench
TV    := netlist/scan/spi_master.quaigh_full.tv.json
ATPG  := reports/atpg_quaigh_full.txt
FAULT := source "$(FAULT_VENV)/bin/activate" &&

.PHONY: all rebuild synth sta drc scan atpg replay grade report
all: report
rebuild:
	$(MAKE) -B all

synth:  $(B).v
sta:    reports/baseline/sta_baseline.txt
drc:    reports/baseline/drc.txt
scan:   reports/scan/.done
atpg:   $(TV)
replay: reports/replay/.done
grade:  reports/coverage_grade.json

# 1. synthesis and baseline timing
$(B).v: spi_master.sv scripts/synth_sky130.ys.in
	mkdir -p netlist/baseline reports/baseline logs
	sed 's|@SKY130_LIB@|$(SKY130_LIB)|g' scripts/synth_sky130.ys.in > logs/synth_make.ys
	yosys -Q -T -l logs/synth_make.log logs/synth_make.ys > /dev/null
$(B).json: $(B).v ;

reports/baseline/sta_baseline.txt: $(B).v scripts/sta.tcl
	mkdir -p $(@D)
	sta -no_splash -exit scripts/sta.tcl > $@ 2>&1
	grep -q "worst slack" $@

# 2-3. DFT rule check
reports/baseline/drc.txt: $(B).json scripts/dft_drc.py
	mkdir -p $(@D)
	python3 scripts/dft_drc.py $(B).json --lib "$(SKY130_LIB)" > $@

# 4-5. scan insertion, area, DRC, timing and flush test for 1 and 4 chains
reports/scan/.done: $(B).v $(addprefix scripts/,run_scan.sh insert_scan.py dft_drc.py sta_scan.tcl tb_flush.sv)
	bash scripts/run_scan.sh
	touch $@

# 6. ATPG on the cut netlist, then replay through the scan chains
$(CUT): $(B).v
	mkdir -p $(@D)
	$(FAULT) fault cut --clock clk --reset rst_n --reset-active-low \
	  --dff sky130_fd_sc_hd__dfxtp_1 -o $@ $<
$(BENCH): $(CUT)
	$(FAULT) nl2bench -l "$(SKY130_LIB)" -o $@ $<
$(TV): $(CUT) $(BENCH)
	@echo "ATPG: this takes several minutes, log in $(ATPG)"
	mkdir -p reports
	$(FAULT) fault atpg -g Quaigh -b $(BENCH) --clock clk --reset rst_n --reset-active-low \
	  -c "$(SKY130_V)/sky130_fd_sc_hd.v" -I "$(SKY130_V)/primitives.v" -D FUNCTIONAL -v 640 \
	  --output-coverage-metadata netlist/scan/coverage_quaigh_full.yml -o $@ $(CUT) > $(ATPG) 2>&1
	grep "Simulations concluded" $(ATPG)

reports/replay/.done: $(TV) reports/scan/.done $(addprefix scripts/,run_replay.sh make_replay.py tb_replay.sv)
	bash scripts/run_replay.sh
	touch $@

reports/coverage_grade.json: $(TV) $(B).v scripts/grade_faults.py scripts/insert_scan.py
	python3 scripts/grade_faults.py $(B).v $(TV) --json $@

# report
report: reports/baseline/sta_baseline.txt reports/baseline/drc.txt reports/scan/.done \
        reports/replay/.done reports/coverage_grade.json
	python3 scripts/make_report.py
