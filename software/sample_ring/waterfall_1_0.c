/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See waterfall_1_0.h
 *
 * A transform of a * b points is done as in a table with a rows and b columns: first a transform of each column, then a multiplication, then a transform of
 * each row. So even a long one is made of short ones that fit into the first cache, and goes through the memory only twice. LANES columns or rows are
 * transformed at the same time, which are the lanes of the vectors: the compiler has to move nothing inside of a vector. The results of a short transform
 * are in another order than the frequencies. They stay so, and so do the sums. Only waterfall_take() looks at each bin where it is.
 */
#include "waterfall_1_0.h"

#include <errno.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

/* Complex numbers are in groups: LANES real parts, then as many imaginary ones. PAIR: floats of such a group. LINE: bytes, of a line of a cache */
enum { LANES = 8, PAIR = 2 * LANES, LINE = 64, LEAST = 64, MOST = 1 << 20 };

struct waterfall {
    size_t points, transform, size, a, b, used; /* used: rows of the table that are not only zeros */
    /* These belong to `other`, if there is one. Nobody changes them afterwards */
    const waterfall *other;
    float *window, *turns_a, *turns_b, *between;
    uint32_t *place; /* in sums, for each bin */
    /* These are its own */
    float *table, *part, *sums;
    char *edge;   /* a transform that has not all of its samples */
    float *shape; /* only for waterfall_add_short(): its window */
    double *sum;  /* these two only for waterfall_rows() */
    float *peak;
};

/* ------------------------------------------------------------ short transforms ------------------------------------------------------------ */

/* One step with 4 inputs, for all lanes. turns: three complex factors, or NULL if they are 1 */
static inline void four(float *restrict x0, float *restrict x1, float *restrict x2, float *restrict x3, const float *restrict turns) {
    const float r1 = turns[0], i1 = turns[1], r2 = turns[2], i2 = turns[3], r3 = turns[4], i3 = turns[5];
    for (size_t l = 0; l < LANES; l++) {
        const float a = x0[l] + x2[l], b = x0[l + LANES] + x2[l + LANES], c = x0[l] - x2[l], d = x0[l + LANES] - x2[l + LANES];
        const float e = x1[l] + x3[l], f = x1[l + LANES] + x3[l + LANES], g = x1[l] - x3[l], h = x1[l + LANES] - x3[l + LANES];
        x0[l] = a + e;
        x0[l + LANES] = b + f;
        x1[l] = (c + h) * r1 - (d - g) * i1;
        x1[l + LANES] = (c + h) * i1 + (d - g) * r1;
        x2[l] = (a - e) * r2 - (b - f) * i2;
        x2[l + LANES] = (a - e) * i2 + (b - f) * r2;
        x3[l] = (c - h) * r3 - (d + g) * i3;
        x3[l + LANES] = (c - h) * i3 + (d + g) * r3;
    }
}

/* The same without a multiplication */
static inline void four_first(float *restrict x0, float *restrict x1, float *restrict x2, float *restrict x3) {
    for (size_t l = 0; l < LANES; l++) {
        const float a = x0[l] + x2[l], b = x0[l + LANES] + x2[l + LANES], c = x0[l] - x2[l], d = x0[l + LANES] - x2[l + LANES];
        const float e = x1[l] + x3[l], f = x1[l + LANES] + x3[l + LANES], g = x1[l] - x3[l], h = x1[l + LANES] - x3[l + LANES];
        x0[l] = a + e;
        x0[l + LANES] = b + f;
        x1[l] = c + h;
        x1[l + LANES] = d - g;
        x2[l] = a - e;
        x2[l + LANES] = b - f;
        x3[l] = c - h;
        x3[l + LANES] = d + g;
    }
}

static inline void two(float *restrict x0, float *restrict x1) {
    for (size_t l = 0; l < PAIR; l++) {
        const float a = x0[l], b = x1[l];
        x0[l] = a + b;
        x1[l] = a - b;
    }
}

/* LANES transforms of n points at the same time, n >= 4. Point k is at x + k * PAIR, and result order_of(n, k) is there afterwards */
static void transform_lanes(float *x, size_t n, const float *turns) {
    size_t size = n;
    for (; size >= 4; size /= 4) {
        const size_t step = size / 4 * PAIR;
        for (float *block = x; block < x + n * PAIR; block += size * PAIR) {
            four_first(block, block + step, block + 2 * step, block + 3 * step);
            for (size_t k = 1; k < size / 4; k++) {
                float *at = block + k * PAIR;
                four(at, at + step, at + 2 * step, at + 3 * step, turns + 6 * k);
            }
        }
        turns += 6 * (size / 4);
    }
    if (size == 2)
        for (float *block = x; block < x + n * PAIR; block += 2 * PAIR)
            two(block, block + PAIR);
}

static size_t order_of(size_t n, size_t place) {
    size_t result = 0, weight = 1;
    while (n > 1) {
        const size_t radix = n >= 4 ? 4 : 2;
        n /= radix;
        result += weight * (place / n);
        place %= n;
        weight *= radix;
    }
    return result;
}

static void turn(float *to, size_t gap, uint64_t part, uint64_t whole) {
    const double angle = -2 * 3.14159265358979323846 * (double)(part % whole) / (double)whole;
    to[0] = (float)cos(angle);
    to[gap] = (float)sin(angle);
}

/* The factors for transform_lanes() */
static void fill_turns(float *turns, size_t n) {
    for (size_t size = n; size >= 4; turns += 6 * (size / 4), size /= 4)
        for (size_t k = 0; k < size / 4; k++)
            for (size_t m = 1; m < 4; m++)
                turn(turns + 6 * k + 2 * (m - 1), 1, m * k, size);
}

/* ------------------------------------------------------------- one transform ------------------------------------------------------------- */

#define LOAD(name, type)                                                                                                                          \
    static void name(const type *restrict samples, const float *restrict window, size_t count, size_t b, float *restrict to) {                    \
        for (size_t row = 0; row < count; row++, samples += 2 * b, window += b, to += PAIR)                                                       \
            for (size_t l = 0; l < LANES; l++) {                                                                                                  \
                to[l] = (float)samples[2 * l] * window[l];                                                                                        \
                to[l + LANES] = (float)samples[2 * l + 1] * window[l];                                                                            \
            }                                                                                                                                     \
    }
LOAD(load_bytes, int8_t)
LOAD(load_words, int16_t)
LOAD(load_floats, float)

/* The a-point transforms of the columns from `column` on, and the factors behind them, into the table */
static void columns(waterfall *w, const char *samples, const float *window, size_t column) {
    const size_t a = w->a, b = w->b;
    float *restrict part = w->part;
    const char *from = samples + column * w->size;
    if (w->size == 2)
        load_bytes((const int8_t *)from, window + column, w->used, b, part);
    else if (w->size == 4)
        load_words((const int16_t *)(const void *)from, window + column, w->used, b, part);
    else
        load_floats((const float *)(const void *)from, window + column, w->used, b, part);
    memset(part + w->used * PAIR, 0, (a - w->used) * PAIR * sizeof *part);
    transform_lanes(part, a, w->turns_a);
    const float *restrict factor = w->between + 2 * column * a;
    for (size_t row = 0; row < a; row++) {
        const float *restrict x = part + row * PAIR, *restrict f = factor + row * PAIR;
        float *restrict to = w->table + 2 * (row * b + column);
        for (size_t l = 0; l < LANES; l++) {
            to[l] = x[l] * f[l] - x[l + LANES] * f[l + LANES];
            to[l + LANES] = x[l] * f[l + LANES] + x[l + LANES] * f[l];
        }
    }
}

/* The b-point transforms of the rows from `row` on, and their power */
static void rows(waterfall *w, size_t row) {
    const size_t b = w->b;
    float *restrict part = w->part;
    const float *restrict from = w->table + 2 * row * b;
    for (size_t column = 0; column < b; column += LANES)
        for (size_t k = 0; k < LANES; k++)
            for (size_t l = 0; l < LANES; l++) {
                part[(column + k) * PAIR + l] = from[2 * (l * b + column) + k];
                part[(column + k) * PAIR + l + LANES] = from[2 * (l * b + column) + k + LANES];
            }
    transform_lanes(part, b, w->turns_b);
    float *restrict sums = w->sums + 2 * row * b;
    for (size_t k = 0; k < b; k++) {
        const float *restrict x = part + k * PAIR;
        float *restrict sum = sums + k * PAIR, *restrict peak = sum + LANES;
        for (size_t l = 0; l < LANES; l++) {
            const float power = x[l] * x[l] + x[l + LANES] * x[l + LANES];
            sum[l] += power;
            peak[l] = power > peak[l] ? power : peak[l];
        }
    }
}

/* Both are read to the ends of the rows of the table */
static void one(waterfall *w, const char *samples, const float *window) {
    for (size_t column = 0; column < w->b; column += LANES)
        columns(w, samples, window, column);
    for (size_t row = 0; row < w->a; row += LANES)
        rows(w, row);
}

void waterfall_add(waterfall *w, const void *samples, int64_t count, int64_t first, int64_t distance, size_t transforms) {
    const int64_t points = (int64_t)w->points;
    for (; transforms; transforms--, first += distance) {
        const int64_t begin = first < 0 ? 0 : first, end = first + points > count ? count : first + points;
        const char *from = (const char *)samples + begin * (int64_t)w->size;
        if (begin != first || end != first + points || w->points % w->b) {
            if (begin >= end)
                continue;
            memset(w->edge, 0, w->used * w->b * w->size);
            memcpy(w->edge + (size_t)(begin - first) * w->size, from, (size_t)(end - begin) * w->size);
            from = w->edge;
        }
        one(w, from, w->window);
    }
}

int waterfall_add_short(waterfall *w, const void *samples, size_t count, const float *window) {
    const size_t room_for = w->used * w->b;
    if (!w->shape)
        w->shape = malloc(room_for * sizeof *w->shape);
    if (!w->shape || count > w->points)
        return -1;
    memset(w->shape, 0, room_for * sizeof *w->shape);
    memcpy(w->shape, window, count * sizeof *window);
    memset(w->edge, 0, room_for * w->size);
    memcpy(w->edge, samples, count * w->size);
    one(w, w->edge, w->shape);
    return 0;
}

void waterfall_take(waterfall *w, int64_t low, size_t bins, double *sum, float *peak) {
    const uint64_t mask = w->transform - 1;
    for (size_t n = 0; n < bins; n++) {
        const float *at = w->sums + w->place[(uint64_t)(low + (int64_t)n) & mask];
        sum[n] += (double)at[0];
        peak[n] = at[LANES] > peak[n] ? at[LANES] : peak[n];
    }
    memset(w->sums, 0, 2 * w->transform * sizeof *w->sums);
}

/* ------------------------------------------------------------- the picture ------------------------------------------------------------- */

static uint8_t byte_of(float power, const waterfall_view *view) {
    const float value = (10 / 2.302585093f * logf(power + 1e-30f) - view->low_level) / view->step + 0.5f;
    return value < 1 ? 0 : value >= 255 ? 255 : (uint8_t)value;
}

void waterfall_row(const waterfall_view *view, const double *sum, const float *peak, double scale, uint8_t *mean, uint8_t *highest) {
    for (size_t n = 0; n < view->columns; n++) {
        float most = 0, top = 0;
        for (size_t k = view->firsts[n]; k < view->ends[n]; k++) {
            const float power = (float)(sum[k] * scale) * view->correction[k], other = peak[k] * view->correction[k];
            most = power > most ? power : most;
            top = other > top ? other : top;
        }
        mean[n] = byte_of(most, view);
        highest[n] = byte_of(top, view);
    }
}

int waterfall_rows(waterfall *w, const waterfall_view *view, const void *samples, int64_t count, const int64_t *firsts, const uint32_t *numbers, size_t number,
                   uint8_t *mean, uint8_t *highest) {
    if (!w->sum) {
        w->sum = malloc(w->transform * sizeof *w->sum);
        w->peak = malloc(w->transform * sizeof *w->peak);
    }
    if (!w->sum || !w->peak || view->bins > w->transform)
        return -1;
    for (size_t n = 0; n < number; n++) {
        const size_t to = numbers[n] * view->columns;
        memset(w->sum, 0, view->bins * sizeof *w->sum);
        memset(w->peak, 0, view->bins * sizeof *w->peak);
        waterfall_add(w, samples, count, firsts[n], 0, 1);
        waterfall_take(w, view->low, view->bins, w->sum, w->peak);
        waterfall_row(view, w->sum, w->peak, 1, mean + to, highest + to);
    }
    return 0;
}

/* ------------------------------------------------------------- the memory ------------------------------------------------------------- */

static void *room(size_t bytes) {
    void *found = aligned_alloc(LINE, (bytes + LINE - 1) / LINE * LINE);
    if (found)
        memset(found, 0, bytes);
    return found;
}

waterfall *waterfall_create(size_t points, size_t transform, size_t size, const float *window, const waterfall *other) {
    if (transform < LEAST || transform > MOST || transform & (transform - 1) || points < 1 || points > transform || (size != 2 && size != 4 && size != 8) ||
        (other && (other->points != points || other->transform != transform || other->size != size))) {
        errno = EINVAL;
        return NULL;
    }
    waterfall *w = calloc(1, sizeof *w);
    if (!w)
        return NULL;
    size_t bits = 0;
    while ((size_t)1 << bits < transform)
        bits++;
    /* Steps with 4 inputs are the best ones, so both are powers of 4 if that is possible, or one of them. The rows are the longer ones: they are what is
     * next to each other in memory */
    size_t first = bits / 2;
    if (first % 2 && first > 3)
        first--;
    w->a = (size_t)1 << first;
    w->b = transform / w->a;
    w->points = points;
    w->transform = transform;
    w->size = size;
    w->used = (points + w->b - 1) / w->b;
    const size_t longer = w->a > w->b ? w->a : w->b;
    w->table = room(2 * transform * sizeof(float));
    w->part = room(longer * PAIR * sizeof(float));
    w->sums = room(2 * transform * sizeof(float));
    w->edge = room(w->used * w->b * size);
    if (other) {
        w->other = other;
        w->window = other->window;
        w->turns_a = other->turns_a;
        w->turns_b = other->turns_b;
        w->between = other->between;
        w->place = other->place;
    } else {
        w->window = room(w->used * w->b * sizeof(float));
        w->turns_a = room(2 * w->a * sizeof(float));
        w->turns_b = room(2 * w->b * sizeof(float));
        w->between = room(2 * transform * sizeof(float));
        w->place = room(transform * sizeof(uint32_t));
    }
    if (!w->window || !w->turns_a || !w->turns_b || !w->between || !w->table || !w->part || !w->sums || !w->place || !w->edge) {
        waterfall_free(w);
        errno = ENOMEM;
        return NULL;
    }
    if (other)
        return w;
    memcpy(w->window, window, points * sizeof *window);
    fill_turns(w->turns_a, w->a);
    fill_turns(w->turns_b, w->b);
    for (size_t column = 0; column < w->b; column++)
        for (size_t row = 0; row < w->a; row++)
            turn(w->between + 2 * (column / LANES * LANES) * w->a + row * PAIR + column % LANES, LANES, column * order_of(w->a, row), transform);
    for (size_t row = 0; row < w->a; row++)
        for (size_t k = 0; k < w->b; k++)
            w->place[order_of(w->a, row) + w->a * order_of(w->b, k)] = (uint32_t)(2 * (row / LANES * LANES) * w->b + k * PAIR + row % LANES);
    return w;
}

void waterfall_free(waterfall *w) {
    if (!w)
        return;
    if (!w->other) {
        free(w->window);
        free(w->turns_a);
        free(w->turns_b);
        free(w->between);
        free(w->place);
    }
    free(w->table);
    free(w->part);
    free(w->sums);
    free(w->edge);
    free(w->shape);
    free(w->sum);
    free(w->peak);
    free(w);
}
