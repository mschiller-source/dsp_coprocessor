# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# make -C software/usrp_source                  build/software/usrp_source, with UHD of Ettus Research: sudo apt install libuhd-dev
# make -C software/usrp_source UHD=stand_in     the same for tests, without UHD and without a radio
BUILD ?= ../../build/software
CFLAGS ?= -O2
SOURCES := usrp_source_1_0.c ../sample_ring/sample_ring_1_0.c ../sample_ring/sample_memory_1_0.c ../dsp_dma/dsp_dma_1_0.c
WARNINGS := -Wall -Wextra -Wpedantic -Wconversion -Wshadow -Werror
ifeq ($(UHD),stand_in)
SOURCES += stand_in/uhd_1_0.c
UHD_FLAGS := -Istand_in
else
UHD_FLAGS := $(shell pkg-config --cflags uhd) -luhd
endif

$(BUILD)/usrp_source: $(SOURCES) $(wildcard stand_in/*.h ../sample_ring/*.h ../dsp_dma/*.h) Makefile
	mkdir -p $(BUILD)
	$(CC) -std=c11 $(WARNINGS) $(CFLAGS) -o $@ $(SOURCES) $(UHD_FLAGS) -lm
