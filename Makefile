SHELL := /bin/bash
CXX ?= g++
CXXFLAGS ?= -O2 -std=c++17 -Wall -Wextra
PYTHON ?= python3
IVERILOG ?= iverilog
VVP ?= vvp
IVERILOG_ARGS ?=
BUILD := build

KERNEL_SRC := $(shell find xnu-t2m -type f \( -name '*.s' -o -name '*.inc' \) | sort)
EMU_SRC := emu/t2emu.cpp
ASM := tools/t2asm.py

.PHONY: all emu kernel init run-os isa-test rtl-emu-test bench test rtl-test die die-check dieshot clean help

all: emu kernel init

help:
	@echo "Thingmabob / Kestrel T2M build targets"
	@echo "  make emu          build the full-system emulator (build/t2emu)"
	@echo "  make kernel       assemble XNU-T2M (build/xnu-t2m.bin)"
	@echo "  make init         assemble /sbin/init as a T2X executable"
	@echo "  make run-os       boot XNU-T2M on the emulator with stats"
	@echo "  make isa-test     assemble and run tests/isa_test.s on the emulator"
	@echo "  make rtl-emu-test run tests/rtl_test.s on the emulator (4 strands)"
	@echo "  make bench        run bench/vector_bench.s on the emulator"
	@echo "  make rtl-test     simulate the RTL core with Icarus Verilog"
	@echo "  make test         run all emulator tests (+ RTL test if iverilog is on PATH)"
	@echo "  make die-check    validate the real GDSII die, manifest, annotated die-diagram PNG and reports"
	@echo "  make die          alias for die-check (the GDS is built by LibreLane in flow/)"
	@echo "  make dieshot      render the annotated die diagram PNG directly from the GDSII file"
	@echo "  make clean        remove build/"

$(BUILD):
	@mkdir -p $(BUILD)

emu: $(BUILD)/t2emu

$(BUILD)/t2emu: $(EMU_SRC) | $(BUILD)
	$(CXX) $(CXXFLAGS) -o $@ $(EMU_SRC)

kernel: $(BUILD)/xnu-t2m.bin

$(BUILD)/xnu-t2m.bin: $(KERNEL_SRC) $(ASM) | $(BUILD)
	$(PYTHON) $(ASM) xnu-t2m/arch/t2m/kernel.s -o $@ -l $(BUILD)/xnu-t2m.lst

init: $(BUILD)/init.t2x

$(BUILD)/init.t2x: user/init.s $(ASM) | $(BUILD)
	$(PYTHON) $(ASM) user/init.s -o $@ -f t2x -l $(BUILD)/init.lst

$(BUILD)/isa_test.bin: tests/isa_test.s $(ASM) | $(BUILD)
	$(PYTHON) $(ASM) tests/isa_test.s -o $@ -l $(BUILD)/isa_test.lst

$(BUILD)/rtl_test.bin: tests/rtl_test.s $(ASM) | $(BUILD)
	$(PYTHON) $(ASM) tests/rtl_test.s -o $@ -l $(BUILD)/rtl_test.lst

$(BUILD)/rtl_test.hex: tests/rtl_test.s $(ASM) | $(BUILD)
	$(PYTHON) $(ASM) tests/rtl_test.s -o $(BUILD)/rtl_test.bin --hexbytes $@ -l $(BUILD)/rtl_test.lst

$(BUILD)/vector_bench.bin: bench/vector_bench.s $(ASM) | $(BUILD)
	$(PYTHON) $(ASM) bench/vector_bench.s -o $@ -l $(BUILD)/vector_bench.lst

run-os: emu kernel init
	$(BUILD)/t2emu --kernel $(BUILD)/xnu-t2m.bin --init $(BUILD)/init.t2x --stats

isa-test: emu $(BUILD)/isa_test.bin
	$(BUILD)/t2emu --kernel $(BUILD)/isa_test.bin --stats

rtl-emu-test: emu $(BUILD)/rtl_test.bin
	$(BUILD)/t2emu --kernel $(BUILD)/rtl_test.bin --stats

bench: emu $(BUILD)/vector_bench.bin
	$(BUILD)/t2emu --kernel $(BUILD)/vector_bench.bin --stats

rtl-test: $(BUILD)/rtl_test.hex
	$(IVERILOG) $(IVERILOG_ARGS) -g2005 -o $(BUILD)/rtl_test.vvp rtl/kestrel_t2m_core.v rtl/tb_kestrel.v
	$(VVP) $(BUILD)/rtl_test.vvp +HEX=$(BUILD)/rtl_test.hex | tee $(BUILD)/rtl_test.log
	@grep -q '^PASS:' $(BUILD)/rtl_test.log

test: emu kernel init $(BUILD)/isa_test.bin $(BUILD)/rtl_test.bin $(BUILD)/vector_bench.bin
	IVERILOG="$(IVERILOG)" VVP="$(VVP)" IVERILOG_ARGS="$(IVERILOG_ARGS)" bash tests/run_tests.sh

die: die-check

die-check:
	$(PYTHON) tests/asic_check.py die

dieshot:
	$(PYTHON) tools/render_asic_dieshot.py --input die/thingmabob.gds --output die/thingmabob_dieshot.png

clean:
	rm -rf $(BUILD)
