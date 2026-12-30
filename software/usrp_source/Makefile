# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# make -C software/usrp_source                  build/software/usrp_source, with UHD of Ettus Research: sudo apt install libuhd-dev g++
# make -C software/usrp_source UHD=stand_in     the same for tests, without UHD and without a radio
BUILD ?= ../../build/software
CFLAGS ?= -O2
CXXFLAGS ?= -O2
C_SOURCES := ../sample_ring/sample_ring_1_0.c ../sample_ring/sample_memory_1_0.c ../dsp_dma/dsp_dma_1_0.c
SOURCES := usrp_source_1_0.cpp control_1_0.cpp satellites_1_0.cpp sensors_1_0.cpp
WARNINGS := -Wall -Wextra -Wpedantic -Wconversion -Wshadow -Werror
ifeq ($(UHD),stand_in)
SOURCES += stand_in/uhd_1_0.cpp stand_in/clock_correction_1_0.cpp stand_in/gps_module_1_0.cpp stand_in/fpga_blocks_1_0.cpp
UHD_FLAGS := -Istand_in
else
# As headers of the system, whose warnings are not ours
UHD_FLAGS := $(patsubst -I%,-isystem %,$(shell pkg-config --cflags uhd)) -luhd
endif

$(BUILD)/usrp_source: $(SOURCES) $(C_SOURCES) $(wildcard *.hpp) $(shell find stand_in -name '*.hpp') $(wildcard ../sample_ring/*.h ../dsp_dma/*.h) Makefile
	mkdir -p $(BUILD)/usrp_source.parts
	for file in $(C_SOURCES); do $(CC) -std=c11 $(WARNINGS) $(CFLAGS) -c -o $(BUILD)/usrp_source.parts/$$(basename $$file .c).o $$file || exit 1; done
	$(CXX) -std=c++17 $(WARNINGS) $(CXXFLAGS) -o $@ $(SOURCES) $(BUILD)/usrp_source.parts/*.o $(UHD_FLAGS) -lm -pthread
