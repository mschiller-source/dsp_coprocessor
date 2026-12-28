/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * The memory for a ring of samples: a device of u-dma-buf on the board, or a file in memory for tests without one
 */
#ifndef SAMPLE_MEMORY_1_0_H
#define SAMPLE_MEMORY_1_0_H

#include <stddef.h>

#include "../dsp_dma/dsp_dma_1_0.h"
#include "sample_ring_1_0.h"

typedef struct {
    sample_ring_memory ring;  /* for sample_ring_create() and sample_ring_open() */
    dsp_board_memory board;
} sample_memory;

/* path: a device of u-dma-buf below /dev. Anything else is a file, which is made if there is none and gets at least `bytes`.
 * cached: 0 to go around the cache of the processor. Writes are still collected to bursts then, but it is slow to read.
 *         It is only for a device. A program that only has to know the address can take either.
 * 0, or -1 with errno. The memory has to stay where it is until sample_memory_close() */
int sample_memory_open(sample_memory *memory, const char *path, size_t bytes, int cached);
void sample_memory_close(sample_memory *memory);

#endif
