/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See zoom_1_0.h
 */
#include "zoom_1_0.h"

#include <errno.h>
#include <stdlib.h>
#include <string.h>

/* BLOCK: samples that go through all stages in one go. With the coefficients they fit into the first cache of a small processor, which has 32 KB.
 * LANES: of a vector. GROUP: results that are made at the same time. So each coefficient is loaded once for all of them: loads are what limits a Cortex-A72 */
enum { BLOCK = 2048, LANES = 4, GROUP = 4, MOST_STAGES = 8 };

typedef struct {
    size_t decimation, taps, room, have; /* have: samples that wait in i and q */
    float *real, *imag, *i, *q;
} stage;

struct zoom {
    size_t stages;
    stage stage[MOST_STAGES];
    float i[BLOCK], q[BLOCK]; /* results of the last stage, before they are put together */
};

/* GROUP results. The compiler makes vectors of the loops over the lanes, which it may not do with one long sum: that would change the rounding */
static void filter_group(const stage *s, const float *restrict i, const float *restrict q, float *restrict out_i, float *restrict out_q) {
    const float *restrict real = s->real, *restrict imag = s->imag;
    const size_t taps = s->taps, decimation = s->decimation;
    float a[GROUP][LANES] = {{0}}, b[GROUP][LANES] = {{0}};
    for (size_t k = 0; k < taps; k += LANES)
        for (size_t g = 0; g < GROUP; g++) {
            const float *x = i + g * decimation + k, *y = q + g * decimation + k;
            for (size_t l = 0; l < LANES; l++) {
                a[g][l] += real[k + l] * x[l];
                a[g][l] -= imag[k + l] * y[l];
                b[g][l] += real[k + l] * y[l];
                b[g][l] += imag[k + l] * x[l];
            }
        }
    for (size_t g = 0; g < GROUP; g++) {
        out_i[g] = a[g][0] + a[g][1] + a[g][2] + a[g][3];
        out_q[g] = b[g][0] + b[g][1] + b[g][2] + b[g][3];
    }
}

static void filter_one(const stage *s, const float *restrict i, const float *restrict q, float *restrict out_i, float *restrict out_q) {
    float a[LANES] = {0}, b[LANES] = {0};
    for (size_t k = 0; k < s->taps; k += LANES)
        for (size_t l = 0; l < LANES; l++) {
            a[l] += s->real[k + l] * i[k + l];
            a[l] -= s->imag[k + l] * q[k + l];
            b[l] += s->real[k + l] * q[k + l];
            b[l] += s->imag[k + l] * i[k + l];
        }
    *out_i = a[0] + a[1] + a[2] + a[3];
    *out_q = b[0] + b[1] + b[2] + b[3];
}

/* All results that are possible with what waits in the stage. If more samples come at once, what is left over from the groups can wait for them */
static size_t reduce(stage *s, int last, float *out_i, float *out_q) {
    size_t count = s->have < s->taps ? 0 : (s->have - s->taps) / s->decimation + 1, n = 0;
    if (!last)
        count -= count % GROUP;
    for (; n + GROUP <= count; n += GROUP)
        filter_group(s, s->i + n * s->decimation, s->q + n * s->decimation, out_i + n, out_q + n);
    for (; n < count; n++)
        filter_one(s, s->i + n * s->decimation, s->q + n * s->decimation, out_i + n, out_q + n);
    s->have -= count * s->decimation;
    memmove(s->i, s->i + count * s->decimation, s->have * sizeof *s->i);
    memmove(s->q, s->q + count * s->decimation, s->have * sizeof *s->q);
    return count;
}

zoom *zoom_create(uint32_t stages, const uint32_t *decimations, const uint32_t *taps, const float *coefficients) {
    int good = stages >= 1 && stages <= MOST_STAGES;
    for (size_t n = 0; good && n < stages; n++)
        good = decimations[n] >= 2 && taps[n] >= decimations[n] && taps[n] % LANES == 0 && taps[n] <= 1u << 16;
    if (!good) {
        errno = EINVAL;
        return NULL;
    }
    zoom *z = calloc(1, sizeof *z);
    if (!z)
        return NULL;
    size_t most = BLOCK; /* samples that come into a stage in one go */
    for (; z->stages < stages; z->stages++) {
        stage *s = &z->stage[z->stages];
        s->decimation = decimations[z->stages];
        s->taps = taps[z->stages];
        s->room = s->taps + GROUP * s->decimation + most; /* what is left over from the last time, with less than a group of results, and what comes */
        s->real = malloc(2 * (s->taps + s->room) * sizeof(float));
        if (!s->real) {
            zoom_free(z);
            errno = ENOMEM;
            return NULL;
        }
        s->imag = s->real + s->taps;
        s->i = s->imag + s->taps;
        s->q = s->i + s->room;
        memcpy(s->real, coefficients, 2 * s->taps * sizeof(float));
        coefficients += 2 * s->taps;
        most = most / s->decimation + GROUP;
    }
    return z;
}

void zoom_free(zoom *z) {
    if (!z)
        return;
    for (size_t n = 0; n < MOST_STAGES; n++)
        free(z->stage[n].real);
    free(z);
}

void zoom_begin(zoom *z) {
    for (size_t n = 0; n < z->stages; n++)
        z->stage[n].have = 0;
}

uint64_t zoom_points(const zoom *z, uint64_t samples) {
    for (size_t n = 0; n < z->stages; n++)
        samples = samples < z->stage[n].taps ? 0 : (samples - z->stage[n].taps) / z->stage[n].decimation + 1;
    return samples;
}

size_t zoom_take(zoom *z, const int16_t *samples, uint64_t capacity, uint64_t first, uint64_t count, float *out) {
    size_t done = 0;
    uint64_t place = first % capacity;
    while (count) {
        const uint64_t left = capacity - place, part = left < count ? left : count;
        const size_t block = part < BLOCK ? (size_t)part : BLOCK;
        const int16_t *restrict from = samples + 2 * place;
        stage *s = z->stage;
        float *restrict i = s->i + s->have, *restrict q = s->q + s->have;
        for (size_t k = 0; k < block; k++) {
            i[k] = from[2 * k];
            q[k] = from[2 * k + 1];
        }
        s->have += block;
        count -= block;
        place = part == left && block == part ? 0 : place + block;
        size_t got = 0;
        for (size_t n = 0; n < z->stages; n++) {
            stage *next = n + 1 < z->stages ? &z->stage[n + 1] : NULL;
            got = reduce(&z->stage[n], !count, next ? next->i + next->have : z->i, next ? next->q + next->have : z->q);
            if (next)
                next->have += got;
        }
        for (size_t k = 0; k < got; k++) {
            out[2 * (done + k)] = z->i[k];
            out[2 * (done + k) + 1] = z->q[k];
        }
        done += got;
    }
    return done;
}

void zoom_take_pieces(zoom *z, const int16_t *samples, uint64_t capacity, const uint64_t *firsts, size_t pieces, uint64_t count, float *out) {
    for (size_t n = 0; n < pieces; n++) {
        zoom_begin(z);
        out += 2 * zoom_take(z, samples, capacity, firsts[n], count, out);
    }
}
