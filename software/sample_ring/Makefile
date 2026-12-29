# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# make -C software/sample_ring     build/software/play_samples, record_samples, send_samples and receive_samples
BUILD ?= ../../build/software
CFLAGS ?= -O2
PROGRAMS := play_samples record_samples send_samples receive_samples
COMMON := sample_ring_1_0.c sample_memory_1_0.c ring_reader_1_0.c sample_message_1_0.c ../dsp_dma/dsp_dma_1_0.c
WARNINGS := -Wall -Wextra -Wpedantic -Wconversion -Wshadow -Werror

all: $(PROGRAMS:%=$(BUILD)/%)

$(BUILD)/%: %_1_0.c $(COMMON) $(wildcard *.h ../dsp_dma/*.h) Makefile
	mkdir -p $(BUILD)
	$(CC) -std=c11 $(WARNINGS) $(CFLAGS) -o $@ $< $(COMMON) -lm -pthread

.PHONY: all
