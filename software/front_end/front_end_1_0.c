/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See front_end_1_0.h
 */
#include "front_end_1_0.h"

#include <stdlib.h>
#include <string.h>

#define TAG 1                /* the word of the header with the tag, in its lowest 32 bits. The FPGA does not change it */
#define TURN_MASK 0xFFFFFFFFFFFFull
#define LONGEST_SLEEP 1.0    /* seconds. A channel that somebody else stops makes no interrupt */
enum { MOST_PIECES = 3 };    /* of an answer: the header, and the results up to the end of the ring and from its beginning on */

/* One packet for one band, from when it has got its place in the ring of the band until it is done */
typedef struct {
    uint64_t packet;
    uint32_t band, tag;
    int is_sent;             /* 0: its samples were not there any more */
    uint32_t pieces, bytes[MOST_PIECES];
    uint64_t header;         /* where its header comes back to, from the start of the buffers of to_software */
} job;

struct front_end {
    front_end_config config;
    front_end_band bands[FRONT_END_BANDS];
    uint64_t *headers, *answer;  /* header_words for each band, and for one that has come back */
    job *jobs;                   /* a ring of most_jobs */
    uint32_t most_jobs, oldest, count, taken;  /* taken: pieces of the oldest one that have come back */
    int waits;                   /* the newest job has its memory for the results, but there was no room to send it */
    uint64_t next;               /* the packet of the next job */
    uint32_t next_band, next_tag, next_header;
    uint32_t reach;              /* samples from the start of a packet to the end of the longest band */
    uint64_t reserved[FRONT_END_BANDS];  /* results of the jobs of each band that are not done */
    front_end_counts done;
    double moved;                /* when a job has begun or ended for the last time */
    int error;
};

static int is_wrong(const front_end_config *config) {
    const uint64_t jobs = (uint64_t)config->number * config->packets, header_bytes = (uint64_t)config->header_words * 8;
    if (!config->source || !config->bands || !config->number || config->number > FRONT_END_BANDS || !config->header_words || config->header_words % 32 ||
        config->phase_word <= TAG || config->phase_word >= config->header_words || !config->samples || config->samples % 4 || !config->packets ||
        !(config->timeout > 0) || jobs > UINT32_MAX / 4 || config->from_software.descriptors < 2 * jobs + 1 ||
        config->to_software.descriptors < 3 * jobs + 1 || config->from_software.buffer_bytes < header_bytes || config->to_software.buffer_bytes < header_bytes ||
        config->to_software.buffer_bytes % 256)
        return 1;
    for (uint32_t n = 0; n < config->number; n++) {
        const front_end_band *band = &config->bands[n];
        if (!band->header || !band->ring || band->start % 4 || !band->count || band->count > sample_ring_settings(config->source).repeat ||
            !band->results || band->results % 64 || sample_ring_capacity(band->ring) / band->results <= config->packets ||
            sample_ring_address(band->ring, 0) % 256 || sample_ring_reserve(band->ring, 0) < 0)
            return 1;
    }
    return 0;
}

front_end *front_end_new(const front_end_config *config) {
    if (is_wrong(config))
        return NULL;
    front_end *f = calloc(1, sizeof *f);
    if (!f)
        return NULL;
    const size_t header_bytes = config->header_words * sizeof *f->headers;
    f->config = *config;
    f->most_jobs = config->number * config->packets;
    f->next = config->first;
    f->jobs = calloc(f->most_jobs, sizeof *f->jobs);
    f->headers = calloc(config->number, header_bytes);
    f->answer = calloc(1, header_bytes);
    if (!f->jobs || !f->headers || !f->answer) {
        front_end_free(f);
        return NULL;
    }
    for (uint32_t n = 0; n < config->number; n++) {
        f->bands[n] = config->bands[n];
        memcpy(f->headers + (size_t)n * config->header_words, config->bands[n].header, header_bytes);
        f->bands[n].header = NULL;
        if (f->reach < config->bands[n].start + config->bands[n].count)
            f->reach = config->bands[n].start + config->bands[n].count;
    }
    f->config.bands = NULL;
    return f;
}

void front_end_free(front_end *f) {
    if (!f)
        return;
    free(f->jobs);
    free(f->headers);
    free(f->answer);
    free(f);
}

front_end_counts front_end_done(const front_end *f) {
    return f->done;
}

static uint64_t first_sample(const front_end *f, uint64_t packet, uint32_t band) {
    return packet * f->config.samples + f->bands[band].start;
}

/* So many samples of the source have to be there for the next packet. It is the same number for all bands: so they all end with the same packet */
static uint64_t needed(const front_end *f) {
    return f->next * f->config.samples + f->reach;
}

/* Gives the DMA the memory for the answer: for the header a buffer of the channel, and for the results the ring of the band */
static int offer(front_end *f, job *new) {
    dsp_channel *channel = &f->config.to_software;
    const front_end_band *band = &f->bands[new->band];
    sample_ring *ring = band->ring;
    const uint64_t capacity = sample_ring_capacity(ring), first = sample_ring_written(ring) + f->reserved[new->band];
    const uint64_t left = capacity - first % capacity;
    const uint32_t part = left < band->results ? (uint32_t)left : band->results;
    new->pieces = part < band->results ? 3 : 2;
    new->bytes[0] = f->config.header_words * 8;
    new->bytes[1] = part * SAMPLE_BYTES;
    new->bytes[2] = (band->results - part) * SAMPLE_BYTES;
    new->header = (uint64_t)f->next_header * channel->buffer_bytes;
    f->next_header = (f->next_header + 1) % f->most_jobs;
    /* From here on readers know that these samples are written over */
    if (sample_ring_reserve(ring, f->reserved[new->band] + band->results) < 0)
        return FRONT_END_WRONG;
    channel->buffers.sync_for_device(channel->buffers.context, new->header, new->bytes[0]);
    const uint64_t places[MOST_PIECES] = {channel->buffers.address + new->header, sample_ring_address(ring, first), sample_ring_address(ring, first + part)};
    /* Not for the header, which never comes alone. A packet with an error can end in any of the others */
    for (uint32_t n = 0; n < new->pieces; n++)
        if (dsp_offer(&f->config.hardware, channel, places[n], new->bytes[n], n > 0) != DSP_DONE)
            return FRONT_END_WRONG;  /* there are enough descriptors for all jobs */
    return DSP_DONE;
}

static int send(front_end *f, const job *new) {
    const front_end_band *band = &f->bands[new->band];
    const uint64_t first = first_sample(f, new->packet, new->band);
    uint64_t *header = f->headers + (size_t)new->band * f->config.header_words;
    const uint64_t phase = header[f->config.phase_word];
    header[TAG] = (header[TAG] & ~0xFFFFFFFFull) | new->tag;
    /* 2^64 is a multiple of a turn, so nothing is lost when the product gets larger than that */
    header[f->config.phase_word] = (phase + new->packet * f->config.samples * band->phase_step) & TURN_MASK;
    const int state = dsp_send(&f->config.hardware, &f->config.from_software, header, f->config.header_words * 8,
                               sample_ring_address(f->config.source, first), band->count * SAMPLE_BYTES);
    header[f->config.phase_word] = phase;
    f->waits = state == DSP_NOT_YET;
    return state == DSP_TOO_LARGE ? FRONT_END_WRONG : state;
}

/* The next job, if its samples have come. DSP_DONE, DSP_NOT_YET or an error */
static int begin(front_end *f) {
    if (f->waits)
        return send(f, &f->jobs[(f->oldest + f->count - 1) % f->most_jobs]);
    if (f->count == f->most_jobs || sample_ring_written(f->config.source) < needed(f))
        return DSP_NOT_YET;
    const uint64_t first = first_sample(f, f->next, f->next_band);
    job *new = &f->jobs[(f->oldest + f->count) % f->most_jobs];
    *new = (job){.packet = f->next, .band = f->next_band, .tag = f->next_tag++, .is_sent = sample_ring_intact(f->config.source, first)};
    if (new->is_sent) {
        const int state = offer(f, new);
        if (state != DSP_DONE)
            return state;
    }
    f->reserved[new->band] += f->bands[new->band].results;
    f->count++;
    if (++f->next_band == f->config.number) {
        f->next_band = 0;
        f->next++;
    }
    return new->is_sent && send(f, new) < 0 ? FRONT_END_WRONG : DSP_DONE;
}

/* The oldest job, if its results have come */
static int finish(front_end *f) {
    if (!f->count)
        return DSP_NOT_YET;
    const job *old = &f->jobs[f->oldest];
    const front_end_band *band = &f->bands[old->band];
    dsp_channel *channel = &f->config.to_software;
    int is_good = old->is_sent;
    while (old->is_sent && f->taken < old->pieces) {
        uint32_t bytes, flags;
        if (dsp_filled(&f->config.hardware, channel, &bytes, &flags) != DSP_DONE)
            return DSP_NOT_YET;
        if (flags & DSP_ERROR)
            return FRONT_END_REFUSED;
        if (bytes != old->bytes[f->taken] || !(flags & DSP_START) != (f->taken > 0) || !(flags & DSP_END) != (f->taken + 1 < old->pieces))
            return FRONT_END_WRONG;
        if (!f->taken) {
            const dsp_memory *buffers = &channel->buffers;
            buffers->sync_for_cpu(buffers->context, old->header, bytes);
            buffers->read(buffers->context, old->header, f->answer, bytes);
            if (f->answer[0] != f->headers[(size_t)old->band * f->config.header_words] || (uint32_t)f->answer[TAG] != old->tag)
                return FRONT_END_WRONG;
        }
        f->taken++;
        f->done.saturated += !!(flags & DSP_SATURATED);
        /* The DMA has read all samples now. Were they still those of this packet? */
        is_good = sample_ring_intact(f->config.source, first_sample(f, old->packet, old->band));
    }
    if (is_good) {
        sample_ring_done_by_device(band->ring, band->results);
    } else {
        sample_ring_lost(band->ring, band->results);
        f->done.lost++;
    }
    f->reserved[old->band] -= band->results;
    f->done.packets += old->band + 1 == f->config.number;
    f->taken = 0;
    f->oldest = (f->oldest + 1) % f->most_jobs;
    f->count--;
    return DSP_DONE;
}

/* Ends one job and begins one, if that is possible. DSP_DONE if it was for one of them */
static int step(front_end *f) {
    const int finished = finish(f);
    if (finished < 0)
        return finished;
    const int begun = begin(f);
    return begun == DSP_NOT_YET ? finished : begun;
}

int front_end_run(front_end *f, double seconds) {
    const dsp_hardware *hardware = &f->config.hardware;
    dsp_channel *const channels[2] = {&f->config.from_software, &f->config.to_software};
    double now = hardware->now(hardware->context);
    const double end = now + seconds;
    while (!f->error) {
        dsp_clear(hardware, channels[0]);
        dsp_clear(hardware, channels[1]);
        const sample_ring_state source = sample_ring_ended(f->config.source);  /* before the look at what is there */
        int state = step(f);
        const int runs = dsp_runs(hardware, channels[0]) && dsp_runs(hardware, channels[1]);
        if (state == DSP_NOT_YET && !runs)
            state = step(f);  /* it was done before the channel stopped */
        now = hardware->now(hardware->context);
        if (state < 0) {
            f->error = runs ? state : FRONT_END_STOPPED;  /* a channel that stops cuts its packet short, which comes back with an error */
        } else if (state == DSP_DONE) {
            f->moved = now;
            if (now >= end)
                return FRONT_END_RUNS;
        } else if (!runs) {
            f->error = FRONT_END_STOPPED;
        } else if (!f->count && source != SAMPLE_RING_RUNS) {
            for (uint32_t n = 0; n < f->config.number; n++)
                sample_ring_end(f->bands[n].ring, source);
            return FRONT_END_ENDED;
        } else if (f->count && now - f->moved >= f->config.timeout) {
            f->error = FRONT_END_TIMEOUT;
        } else if (now >= end) {
            return FRONT_END_RUNS;
        } else if (!f->count) {
            /* Nothing is on its way, so only the source can go on */
            sample_ring_wait(f->config.source, needed(f), end - now < LONGEST_SLEEP ? end - now : LONGEST_SLEEP);
        } else {
            double left = f->moved + f->config.timeout - now;
            left = left < end - now ? left : end - now;
            dsp_sleep(hardware, channels, 2, left < LONGEST_SLEEP ? left : LONGEST_SLEEP);
        }
    }
    return f->error;
}
