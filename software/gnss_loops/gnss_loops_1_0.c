/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See gnss_loops_1_0.h
 */
#include "gnss_loops_1_0.h"

#include <math.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

/* These have the same names and values in tracking_1_0.py */
#define CODE_BANDWIDTH 1.0
#define DAMPING 0.7071
#define SIDE_PEAK 0.5
#define SIDE_RECORDS 50
#define SETTLING 0.5
#define SECONDARY_SIGMAS 7.0
#define LOCKED 0.3
#define SETTLED 2

#define PI 3.14159265358979323846
#define KIND_RECORD 3
#define KIND_REST 4
#define ONE_CHIP 17179869184.0      /* 2^34 */
#define TURN 281474976710656.0      /* 2^48 */
#define TURN_MASK 0xFFFFFFFFFFFFull

enum { EARLY, PROMPT, LATE, PROMPT_DATA, VERY_EARLY, VERY_LATE };

typedef struct {
    double re, im;
} number;

typedef struct {
    double first, count, code_phase, code_rate, carrier_phase, carrier;  /* Settings */
    double turns, moves;                                                 /* Forecast */
} replica;

typedef struct {
    replica from;
    number sums[GNSS_TAPS];
} part;

struct gnss_satellite {
    gnss_config config;
    double period;  /* seconds */

    /* What the loops expect at the sample `first` */
    double doppler, first, code_phase, carrier_phase, turns, moves;

    /* Packets, and the periods in them */
    int64_t expected;  /* the number of the period that code_phase is in */
    struct {
        int64_t period;
        replica settings;
    } waiting[GNSS_MOST_WAITING];
    uint32_t oldest, count;
    int64_t next;      /* period that is taken next */
    bool started;      /* `begun` has some of it */
    part begun;

    /* What has been measured */
    int64_t taken;
    double sides[3], moved_at;
    int32_t side_records;
    double real, power;  /* of the prompt sums in the third second */
    bool hopeless;

    /* The secondary code */
    int32_t secondary, sign;
    double prompt_power;
    double *match;  /* the prompt sums, all those that belong to the same chip together */
    int8_t signs[];
};

/* As % in Python: never negative */
static double modulo(double value, double divisor) {
    double rest = fmod(value, divisor);
    return rest < 0 ? rest + divisor : rest;
}

static double code_rate(const gnss_satellite *s) {
    return s->config.chip_rate * (1 + s->doppler / s->config.carrier);
}

/* value / rate * unit to the nearest whole number. unit is a power of 2, so only the quotient is not exact, and what it lacks is added */
static double steps(double value, double rate, double unit) {
    double quotient = value / rate;
    double lacks = fma(-quotient, rate, value) / rate * unit;
    double whole = rint(quotient * unit);
    return whole + rint(quotient * unit - whole + lacks);
}

static replica expect(gnss_satellite *s, double count) {
    double rate = code_rate(s), carrier = s->config.offset + s->doppler, time = count / s->config.rate;
    replica result = {s->first, count, s->code_phase, rate, s->carrier_phase, carrier, s->turns, s->moves};
    s->first += count;
    s->code_phase += rate * time;
    s->carrier_phase = modulo(s->carrier_phase + carrier * time, 1);
    s->turns += s->doppler * time;
    return result;
}

gnss_satellite *gnss_new(const gnss_config *config, double first, double phase, double doppler) {
    int32_t length = config->secondary ? config->secondary_chips : 0;
    if (!(config->rate > 0 && config->chip_rate > 0 && config->carrier > 0) || config->chips < 1 || config->chips >= 1 << 14
        || (config->taps != 4 && config->taps != GNSS_TAPS) || length < 0 || (config->secondary && length < 2))
        return NULL;
    gnss_satellite *s = calloc(1, sizeof *s + (size_t)length);
    if (!s)
        return NULL;
    s->config = *config;
    s->config.secondary_chips = length;
    if (length) {
        s->match = calloc((size_t)length, sizeof *s->match);
        if (!s->match) {
            free(s);
            return NULL;
        }
        memcpy(s->signs, config->secondary, (size_t)length);
    }
    s->config.secondary = NULL;  /* it belongs to the caller */
    s->period = config->chips / config->chip_rate;
    s->first = first;
    s->code_phase = phase;
    s->doppler = doppler;
    s->secondary = GNSS_NOT_KNOWN;
    s->sign = 1;
    expect(s, -first);  /* the first packet begins at sample 0, before the first whole period */
    return s;
}

void gnss_free(gnss_satellite *s) {
    if (s)
        free(s->match);
    free(s);
}

int gnss_hopeless(const gnss_satellite *s) {
    return s->hopeless;
}

int32_t gnss_secondary(const gnss_satellite *s, int32_t *sign) {
    if (sign)
        *sign = s->sign;
    return s->secondary;
}

int gnss_settings(gnss_satellite *s, uint32_t samples, uint64_t words[GNSS_CHANNEL_WORDS]) {
    const gnss_config *c = &s->config;
    double step = steps(code_rate(s), c->rate, ONE_CHIP);
    /* The last one: a phase that is not a number, or that no int64_t has room for */
    if (s->count == GNSS_MOST_WAITING || !(step >= 1 && step < ONE_CHIP) || !(fabs(s->code_phase) < 1e9))
        return -1;
    double phase = rint(s->code_phase * ONE_CHIP) / ONE_CHIP;  /* as the block gets it */
    double periods = floor(phase / c->chips);
    s->code_phase = phase - periods * c->chips;
    s->expected += (int64_t)periods;
    replica settings = expect(s, samples);
    uint32_t place = (s->oldest + s->count++) % GNSS_MOST_WAITING;
    s->waiting[place].period = s->expected;
    s->waiting[place].settings = settings;

    uint64_t chip = (uint64_t)settings.code_phase;
    words[0] = (uint64_t)(int64_t)steps(settings.carrier, c->rate, TURN) & TURN_MASK;
    words[1] = (uint64_t)rint(settings.carrier_phase * TURN) & TURN_MASK;
    words[2] = 0;
    words[3] = (uint64_t)(settings.code_phase * ONE_CHIP);
    words[4] = (uint64_t)step | (uint64_t)c->chips << 34;
    words[5] = ((uint64_t)c->chips - chip) | (uint64_t)c->chips << 16 | (uint64_t)c->base_a << 32 | (uint64_t)c->base_b << 48;
    words[6] = c->correlators[0];
    words[7] = c->correlators[1];
    return 0;
}

static number turned(number value, double turns) {
    double c = cos(2 * PI * turns), s = sin(2 * PI * turns);
    return (number){value.re * c - value.im * s, value.re * s + value.im * c};
}

static double size(number value) {
    return hypot(value.re, value.im);
}

/* The next part of a period comes from another packet, whose replica is a little different */
static void join(part *a, const part *b, double rate) {
    double time = (b->from.first - a->from.first) / rate, count = a->from.count + b->from.count, share = b->from.count / count;
    double turns = b->from.carrier_phase - a->from.carrier_phase - a->from.carrier * time
                   + (b->from.carrier - a->from.carrier) * b->from.count / 2 / rate;
    double chips = b->from.code_phase - a->from.code_phase - a->from.code_rate * time;
    a->from.moves += (b->from.moves - a->from.moves) * share;
    a->from.count = count;
    a->from.code_phase += chips * share;
    for (int tap = 0; tap < GNSS_TAPS; tap++) {
        number sum = turned(b->sums[tap], turns);
        a->sums[tap].re += sum.re;
        a->sums[tap].im += sum.im;
    }
}

/* BOC(1,1) has peaks of half the height beside the right one */
static void leave_side_peak(gnss_satellite *s, const number *sums) {
    static const int taps[3] = {VERY_EARLY, PROMPT, VERY_LATE};
    for (int k = 0; k < 3; k++)
        s->sides[k] += 0.02 * (size(sums[taps[k]]) - s->sides[k]);
    if (++s->side_records < SIDE_RECORDS)
        return;
    for (int side = 0; side < 3; side += 2)
        if (s->sides[side] > 1.3 * s->sides[1]) {
            s->code_phase += side ? -SIDE_PEAK : SIDE_PEAK;
            memset(s->sides, 0, sizeof s->sides);
            s->side_records = 0;
            s->moved_at = s->first;
            return;
        }
}

/* With all prompt sums there are. This takes the square of the length of the secondary code, but only every 25 periods, and only until
 * the place is found */
static void find_secondary(gnss_satellite *s, double prompt) {
    int32_t length = s->config.secondary_chips;
    int64_t skip = (int64_t)(SETTLING / s->period), count = s->taken - skip;
    if (count < 1)
        return;
    s->match[(count - 1) % length] += prompt;
    s->prompt_power += prompt * prompt;
    if (count < 2 * (length < 100 ? length : 100) || count % 25)
        return;
    double scale = sqrt(s->prompt_power / (double)count);
    scale = 1 / ((scale > 0 ? scale : 1) * sqrt((double)count));
    double best = 0, largest = -1, others = -1;
    int32_t place = 0;
    for (int32_t k = 0; k < length; k++) {
        double sum = 0;
        for (int32_t j = 0; j < length - k; j++)
            sum += s->signs[j + k] * s->match[j];
        for (int32_t j = length - k; j < length; j++)
            sum += s->signs[j + k - length] * s->match[j];
        double value = fabs(sum) * scale;
        if (value > largest) {
            others = largest;
            largest = value;
            best = sum;
            place = k;
        } else if (value > others) {
            others = value;
        }
    }
    if (largest < SECONDARY_SIGMAS || largest < 1.5 * others)
        return;
    s->secondary = (int32_t)(((place - skip) % length + length) % length);
    s->sign = best < 0 ? -1 : 1;
}

/* 0 without a signal, 1 when all of the power is where the carrier loop puts it */
static void look_if_hopeless(gnss_satellite *s, double re, double im) {
    int64_t second = (int64_t)rint(1 / s->period);
    if (s->taken <= SETTLED * second || s->taken > (SETTLED + 1) * second)
        return;
    s->real += re * re - im * im;
    s->power += re * re + im * im;
    if (s->taken == (SETTLED + 1) * second)
        s->hopeless = s->config.stop && s->real < LOCKED * (s->power > 0 ? s->power : 1);
}

/* The mean of the samples times each replica, for the next period of the code */
static void add(gnss_satellite *s, const replica *from, number *sums, gnss_period *result) {
    const gnss_config *c = &s->config;
    double half = from->count / 2 / c->rate, behind = (s->first - from->first - from->count) / c->rate;
    double turns = s->turns - s->doppler * (half + behind);
    double moved = turns - (from->turns + (from->carrier - c->offset) * half);
    for (int tap = 0; tap < c->taps; tap++)
        sums[tap] = turned(sums[tap], -moved);

    number prompt = sums[PROMPT];
    double carrier_error;
    if (prompt.re == 0 && prompt.im == 0) {
        carrier_error = 0;
    } else if (s->secondary != GNSS_NOT_KNOWN) {
        int sign = s->signs[(s->taken + s->secondary) % c->secondary_chips] * s->sign;
        carrier_error = atan2(prompt.im * sign, prompt.re * sign) / (2 * PI);
    } else {
        carrier_error = prompt.re != 0 ? atan(prompt.im / prompt.re) / (2 * PI) : 0.25;
    }
    double early = size(sums[EARLY]), late = size(sums[LATE]);
    double code_error = early + late > 0 ? (early - late) / (early + late) * (1 - c->slope * c->spacing) / c->slope : 0;

    result->first = from->first;
    result->code_phase = from->code_phase + code_error;
    result->doppler = s->doppler;
    result->turns = turns - s->doppler * half;
    memset(result->sums, 0, sizeof result->sums);
    for (int tap = 0; tap < c->taps; tap++) {
        result->sums[tap][0] = (float)sums[tap].re;
        result->sums[tap][1] = (float)sums[tap].im;
    }
    s->taken++;

    code_error -= s->moves - from->moves;
    /* The carrier: a loop of second order. A change of the frequency counts from the end of the period on */
    double natural = c->bandwidth * 8 * DAMPING / (4 * DAMPING * DAMPING + 1);
    double change = natural * natural * s->period * carrier_error;
    double correction = 2 * DAMPING * natural * s->period * carrier_error + change * behind;
    s->carrier_phase = modulo(s->carrier_phase + correction, 1);
    s->turns += correction;
    s->doppler += change;
    /* The code: first order */
    double move = 4 * CODE_BANDWIDTH * s->period * code_error;
    s->code_phase += move;
    s->moves += move;
    if (c->taps == GNSS_TAPS && from->first >= s->moved_at)
        leave_side_peak(s, sums);
    if (c->secondary_chips && s->secondary == GNSS_NOT_KNOWN)
        find_secondary(s, result->sums[PROMPT][0]);
    look_if_hopeless(s, result->sums[PROMPT][0], result->sums[PROMPT][1]);
}

/* The period that has begun is complete. Returns how many measurements there are now */
static uint32_t finish(gnss_satellite *s, gnss_period *periods, uint32_t count) {
    s->started = false;
    s->next++;
    if (s->hopeless)
        return count;
    for (int tap = 0; tap < GNSS_TAPS; tap++) {
        s->begun.sums[tap].re /= s->begun.from.count;
        s->begun.sums[tap].im /= s->begun.from.count;
    }
    add(s, &s->begun.from, s->begun.sums, &periods[count]);
    return count + 1;
}

static int give_up(gnss_satellite *s) {
    s->hopeless = true;
    return -1;
}

int gnss_take(gnss_satellite *s, const gnss_record *records, uint32_t number_of_records, uint8_t channel, double scale, gnss_period *periods,
              uint32_t room) {
    if (!s->count)
        return -1;
    const replica settings = s->waiting[s->oldest].settings;
    const int64_t first_period = s->waiting[s->oldest].period;
    s->oldest = (s->oldest + 1) % GNSS_MOST_WAITING;
    s->count--;

    /* First look if all is there. After a gap the number of a period would not fit the secondary code any more */
    uint32_t own = 0, before = 0;
    bool complete = false;
    for (uint32_t n = 0; n < number_of_records; n++) {
        const gnss_record *record = &records[n];
        if (record->channel != channel)
            continue;
        if (complete || record->end < before || record->end > settings.count || (record->kind != KIND_RECORD && record->kind != KIND_REST))
            return give_up(s);
        complete = record->kind == KIND_REST;
        before = record->end;
        own++;
    }
    if (!complete || before != settings.count || own > room)
        return give_up(s);

    double doppler = settings.carrier - s->config.offset;
    uint32_t start = 0, count = 0;
    int64_t period = first_period;
    for (uint32_t n = 0; n < number_of_records; n++) {
        const gnss_record *record = &records[n];
        if (record->channel != channel)
            continue;
        if (record->end > start && period >= s->next) {  /* a correction of the code can move the end of a period over that of a packet */
            double time = start / s->config.rate;
            part piece = {.from = settings};
            piece.from.first += start;
            piece.from.count = record->end - start;
            piece.from.code_phase = settings.code_phase + settings.code_rate * time - (double)(period - first_period) * s->config.chips;
            piece.from.carrier_phase = modulo(settings.carrier_phase + settings.carrier * time, 1);
            piece.from.turns += doppler * time;
            for (int tap = 0; tap < s->config.taps; tap++) {
                piece.sums[tap].re = record->sums[tap][0] * scale;
                piece.sums[tap].im = record->sums[tap][1] * scale;
            }
            if (period > s->next && s->started)
                count = finish(s, periods, count);
            if (s->started)
                join(&s->begun, &piece, s->config.rate);
            else
                s->begun = piece;
            s->started = true;
            if (record->kind == KIND_RECORD)
                count = finish(s, periods, count);
        }
        period++;
        start = record->end;
    }
    return (int)count;
}
