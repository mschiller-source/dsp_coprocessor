/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Power spectra of recorded samples, many of them added up: the rows of a waterfall
 *
 *     waterfall *w = waterfall_create(points, transform, size, window, NULL);
 *     waterfall_add(w, samples, count, first, distance, transforms);          any number of times
 *     waterfall_take(w, low, bins, sum, peak);                                what came together since the last time
 *
 * One transform has `points` samples, each multiplied with its value of the window, and zeros behind them up to `transform`. dsp_coproc_python/analysis_1_0.py
 * decides which transforms belong to which row.
 *
 * Each waterfall is for one thread. The samples are only read. Those of several threads can use the same tables, so that they need less memory.
 */
#ifndef WATERFALL_1_0_H
#define WATERFALL_1_0_H

#include <stddef.h>
#include <stdint.h>

typedef struct waterfall waterfall;

/* transform: a power of 2 from 64 to 2^20. points: 1 to transform. size: bytes of a sample, I and Q in turns: 2 for int8, 4 for int16, 8 for float.
 * other: NULL, or one that was made with the same values. This one uses its tables then, and must not be there for longer.
 * NULL with errno if something does not work */
waterfall *waterfall_create(size_t points, size_t transform, size_t size, const float *window, const waterfall *other);
void waterfall_free(waterfall *w);

/* Transforms of the samples from `first` on, from `first + distance` on, and so on. There are `count` samples. Before and behind them there are zeros */
void waterfall_add(waterfall *w, const void *samples, int64_t count, int64_t first, int64_t distance, size_t transforms);

/* One more transform, for a piece that is too short for the others: of these samples, at most `points`, with a window of its own that has as many values.
 * -1 if there is no memory */
int waterfall_add_short(waterfall *w, const void *samples, size_t count, const float *window);

/* Adds the power of each bin to sum, and leaves the highest one of a transform in peak if it is higher than what is there. Then all begins anew.
 * low: the first bin, counted from 0 Hz, which can be negative. The bins repeat themselves after `transform` */
void waterfall_take(waterfall *w, int64_t low, size_t bins, double *sum, float *peak);

/* How bins become columns of a picture, and these become bytes. Column n has the strongest of the bins from firsts[n] to ends[n] - 1, at least one.
 * correction: what the power of each bin has to be multiplied with. A byte is (dB - low_level) / step */
typedef struct {
    int64_t low;
    size_t bins, columns;
    const uint32_t *firsts, *ends;
    const float *correction;
    float low_level, step;
} waterfall_view;

/* One row: scale is 1 / the number of transforms in sum. mean, highest: a byte for each column */
void waterfall_row(const waterfall_view *view, const double *sum, const float *peak, double scale, uint8_t *mean, uint8_t *highest);

/* Rows that have one transform each, which begins with the sample `first` of its row. rows: their numbers in the picture, which begins at mean and highest.
 * Takes what waterfall_add() has left too, so there must be nothing. Returns 0, or -1 without memory */
int waterfall_rows(waterfall *w, const waterfall_view *view, const void *samples, int64_t count, const int64_t *firsts, const uint32_t *rows, size_t number,
                   uint8_t *mean, uint8_t *highest);

#endif
