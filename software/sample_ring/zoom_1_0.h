/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * A part of the spectrum at a lower rate, for a zoom: filters samples of a ring and leaves most of them out
 *
 *     zoom *z = zoom_create(stages, decimations, taps, coefficients);
 *     points = zoom_take(z, samples, capacity, first, count, out);      any number of times, for samples that follow each other
 *
 * Each stage is a filter with complex coefficients and a decimation. The coefficients are those of a low pass that was moved to the wanted part of the
 * spectrum. So nothing has to be multiplied at the full rate before the first filter, there is no oscillator with lines of its own, and all stages are the
 * same code. The decimation moves the wanted part to another place. dsp_coproc_python/zoom_1_0.py knows where, and makes the coefficients.
 *
 * It only reads the samples, each one once. So it is all right if they are in memory without a cache.
 */
#ifndef ZOOM_1_0_H
#define ZOOM_1_0_H

#include <stddef.h>
#include <stdint.h>

typedef struct zoom zoom;

/* A decimation is at least 2. taps: a multiple of 4 for each stage, and at least its decimation. coefficients: for each stage all real parts, then all
 * imaginary ones. Result n of a stage is the sum of coefficient[k] * input[n * decimation + k]. NULL with errno if something does not work */
zoom *zoom_create(uint32_t stages, const uint32_t *decimations, const uint32_t *taps, const float *coefficients);
void zoom_free(zoom *z);

/* What comes next does not follow the samples before */
void zoom_begin(zoom *z);

/* So many results come from so many samples that follow each other */
uint64_t zoom_points(const zoom *z, uint64_t samples);

/* Samples `first` to `first + count - 1` of a ring with so many samples: I and Q in turns. Returns how many results it has written to out, I and Q in turns
 * too: at most count / decimation + 1, with the decimation of all stages. The other samples wait for the next call */
size_t zoom_take(zoom *z, const int16_t *samples, uint64_t capacity, uint64_t first, uint64_t count, float *out);

/* `pieces` pieces of `count` samples each, that have nothing to do with each other. Their results are one behind the other, zoom_points(count) of each */
void zoom_take_pieces(zoom *z, const int16_t *samples, uint64_t capacity, const uint64_t *firsts, size_t pieces, uint64_t count, float *out);

#endif
