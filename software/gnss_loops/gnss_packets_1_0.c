/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See gnss_packets_1_0.h
 */
#include "gnss_packets_1_0.h"

#include <stdlib.h>
#include <string.h>

#define TAG 1  /* the word of the header with the tag, in its lowest 32 bits. The FPGA does not change it */
#define LONGEST_SLEEP 1.0  /* seconds. A channel that somebody else stops makes no interrupt */

/* A packet that has been sent */
typedef struct {
    gnss_satellite *satellites[GNSS_CHANNELS];
    uint32_t number;  /* of them */
    uint32_t place;   /* of the first one among all of the piece */
    int is_last;      /* packet of the piece */
    uint32_t tag;     /* a number of its own. Without it nobody would see that the FPGA has dropped a packet, and the answers have moved up */
    uint32_t bytes;   /* of the answer */
} packet;

struct gnss_packets {
    dsp_hardware hardware;
    dsp_channel from_software, to_software;
    uint64_t *header;
    uint32_t header_words, common, first;
    uint32_t most_packets, answer_bytes;
    packet *sent;       /* most_packets of them, as a ring */
    uint8_t *answers;   /* answer_bytes for each */
    uint32_t oldest, count, arrived;  /* arrived: so many of the oldest ones have their answer */
    uint32_t next_tag;
    int error;
};

gnss_packets *gnss_packets_new(const gnss_packets_config *config) {
    if (!config->header || config->header_words % 2 || config->first + GNSS_CHANNELS * GNSS_CHANNEL_WORDS > config->header_words
        || config->common >= config->first || config->common <= TAG || !config->most_packets || !config->most_records
        || config->most_records > UINT32_MAX / 2 / sizeof(gnss_record) || config->from_software.descriptors < 3
        || config->to_software.descriptors < 2 || (uint64_t)config->header_words * 8 > config->from_software.buffer_bytes)
        return NULL;
    gnss_packets *p = calloc(1, sizeof *p);
    if (!p)
        return NULL;
    p->hardware = config->hardware;
    p->from_software = config->from_software;
    p->to_software = config->to_software;
    p->header_words = config->header_words;
    p->common = config->common;
    p->first = config->first;
    p->most_packets = config->most_packets;
    p->answer_bytes = config->header_words * 8 + config->most_records * (uint32_t)sizeof(gnss_record);
    p->header = malloc(config->header_words * sizeof *p->header);
    p->sent = calloc(config->most_packets, sizeof *p->sent);
    p->answers = calloc(config->most_packets, p->answer_bytes);
    if (!p->header || !p->sent || !p->answers) {
        gnss_packets_free(p);
        return NULL;
    }
    memcpy(p->header, config->header, config->header_words * sizeof *p->header);
    return p;
}

void gnss_packets_free(gnss_packets *p) {
    if (!p)
        return;
    free(p->header);
    free(p->sent);
    free(p->answers);
    free(p);
}

/* Takes in what has come back. DSP_DONE if that was at least one packet, DSP_NOT_YET, or an error */
static int receive(gnss_packets *p) {
    int result = DSP_NOT_YET;
    while (p->arrived < p->count) {
        const uint32_t place = (p->oldest + p->arrived) % p->most_packets;
        uint8_t *answer = p->answers + (size_t)place * p->answer_bytes;
        uint32_t bytes, flags, tag;
        const int state = dsp_receive(&p->hardware, &p->to_software, answer, p->answer_bytes, &bytes, &flags);
        if (state == DSP_NOT_YET)
            break;
        if (state != DSP_DONE)
            return GNSS_WRONG;
        /* The header comes back in front, and behind it are only records. There are none if the block has refused the packet */
        const uint32_t header_bytes = p->header_words * 8;
        memcpy(&tag, answer + TAG * 8, sizeof tag);
        if (bytes < header_bytes || memcmp(answer, p->header, 8) || tag != p->sent[place].tag)
            return GNSS_WRONG;
        if (flags & DSP_ERROR)
            return GNSS_REFUSED;
        if (bytes == header_bytes || (bytes - header_bytes) % sizeof(gnss_record))
            return GNSS_WRONG;
        p->sent[place].bytes = bytes;
        p->arrived++;
        result = DSP_DONE;
    }
    return result;
}

/* One step of what a wait is for. DSP_DONE if it moved on */
typedef int step(gnss_packets *p, uint64_t address, uint32_t bytes);

static int step_receive(gnss_packets *p, uint64_t address, uint32_t bytes) {
    (void)address, (void)bytes;
    return receive(p);
}

/* What comes back is taken in between. Else the block could not go on when the buffers for it are full, and take no more packets */
static int step_send(gnss_packets *p, uint64_t address, uint32_t bytes) {
    const int sent = dsp_send(&p->hardware, &p->from_software, p->header, p->header_words * 8, address, bytes);
    if (sent == DSP_TOO_LARGE)
        return GNSS_NO_SEND;
    if (sent == DSP_DONE)
        return DSP_DONE;
    const int received = receive(p);
    return received < 0 ? received : DSP_NOT_YET;
}

/* Until the step has moved on */
static int wait_for(gnss_packets *p, step *try, uint64_t address, uint32_t bytes, double seconds) {
    dsp_channel *const channels[2] = {&p->from_software, &p->to_software};
    int state = try(p, address, bytes);
    if (state != DSP_NOT_YET)
        return state;
    const double end = p->hardware.now(p->hardware.context) + seconds;
    for (;;) {
        dsp_clear(&p->hardware, channels[0]);
        dsp_clear(&p->hardware, channels[1]);
        state = try(p, address, bytes);
        if (state != DSP_NOT_YET)
            return state;
        if (!dsp_runs(&p->hardware, channels[0]) || !dsp_runs(&p->hardware, channels[1])) {
            state = try(p, address, bytes);  /* it was done before the channel stopped */
            return state == DSP_NOT_YET ? GNSS_STOPPED : state;
        }
        const double left = end - p->hardware.now(p->hardware.context);
        if (!(left > 0))
            return GNSS_TIMEOUT;
        dsp_sleep(&p->hardware, channels, 2, left < LONGEST_SLEEP ? left : LONGEST_SLEEP);
    }
}

int gnss_packets_send(gnss_packets *p, gnss_satellite *const *satellites, uint32_t number, uint64_t address, uint32_t samples, double seconds) {
    if (p->error)
        return p->error;
    const uint32_t packets = (number + GNSS_CHANNELS - 1) / GNSS_CHANNELS;
    if (!number || packets > p->most_packets - p->count || samples > UINT32_MAX / 4)
        return !number || samples > UINT32_MAX / 4 ? GNSS_NO_SEND : GNSS_TOO_MANY;
    for (uint32_t first = 0; first < number; first += GNSS_CHANNELS) {
        packet *next = &p->sent[(p->oldest + p->count) % p->most_packets];
        next->number = number - first < GNSS_CHANNELS ? number - first : GNSS_CHANNELS;
        next->place = first;
        next->is_last = first + GNSS_CHANNELS >= number;
        next->tag = p->next_tag++;
        p->header[TAG] = (p->header[TAG] & ~0xFFFFFFFFull) | next->tag;
        memset(p->header + p->first, 0, GNSS_CHANNELS * GNSS_CHANNEL_WORDS * sizeof *p->header);
        for (uint32_t n = 0; n < next->number; n++) {
            next->satellites[n] = satellites[first + n];
            if (gnss_settings(satellites[first + n], samples, p->header + p->first + n * GNSS_CHANNEL_WORDS))
                return p->error = GNSS_SETTINGS;
        }
        p->header[p->common] = (p->header[p->common] & ~0xFFull) | ((1ull << next->number) - 1);
        const int state = wait_for(p, step_send, address, samples * 4, seconds);
        if (state != DSP_DONE)
            return p->error = state;
        p->count++;
    }
    return GNSS_OK;
}

int gnss_packets_take(gnss_packets *p, double scale, gnss_period *periods, uint32_t room, uint32_t *counts, double seconds) {
    if (p->error)
        return p->error;
    if (!p->count)
        return GNSS_TOO_MANY;
    for (int is_last = 0; !is_last;) {
        while (!p->arrived) {
            const int state = wait_for(p, step_receive, 0, 0, seconds);
            if (state != DSP_DONE)
                return p->error = state;
        }
        const packet *from = &p->sent[p->oldest];
        const uint8_t *answer = p->answers + (size_t)p->oldest * p->answer_bytes + (size_t)p->header_words * 8;
        const uint32_t records = (from->bytes - p->header_words * 8) / (uint32_t)sizeof(gnss_record);
        for (uint32_t n = 0; n < from->number; n++) {
            const uint32_t place = from->place + n;
            const int count = gnss_take(from->satellites[n], (const gnss_record *)(const void *)answer, records, (uint8_t)n, scale,
                                        periods + (size_t)place * room, room);
            if (count < 0)
                return p->error = GNSS_WRONG;
            counts[place] = (uint32_t)count;
        }
        is_last = from->is_last;
        p->oldest = (p->oldest + 1) % p->most_packets;
        p->count--;
        p->arrived--;
    }
    return GNSS_OK;
}
