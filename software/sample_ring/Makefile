# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# make -C software/sample_ring     build/software/play_samples and record_samples
BUILD ?= ../../build/software
CFLAGS ?= -O2
RING := sample_ring_1_0.c sample_memory_1_0.c ../dsp_dma/dsp_dma_1_0.c
WARNINGS := -Wall -Wextra -Wpedantic -Wconversion -Wshadow -Werror

all: $(BUILD)/play_samples $(BUILD)/record_samples

$(BUILD)/%: %_1_0.c $(RING) $(wildcard *.h ../dsp_dma/*.h) Makefile
	mkdir -p $(BUILD)
	$(CC) -std=c11 $(WARNINGS) $(CFLAGS) -o $@ $< $(RING) -lm -pthread

.PHONY: all
