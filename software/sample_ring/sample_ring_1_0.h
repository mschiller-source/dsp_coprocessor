/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Samples that never stop, from the program that has them to those that use them, in memory that the FPGA can read
 *
 * One program writes: for a radio, or one that plays a recording. It never waits for anybody, because a radio does not. Any number of others
 * read, and find out if they were too slow. They only share two files: a small one with what this header describes, and the samples.
 *
 *     writer:  for (;;) {
 *                  place = sample_ring_room(ring, wanted, &count);
 *                  ... write up to count samples to place ...
 *                  sample_ring_done(ring, count);            after sample_ring_lost(ring, n), if n samples are missing before them
 *              }
 *     reader:  while (sample_ring_wait(ring, first + count, seconds) == SAMPLE_RING_READY) {
 *                  ... let the FPGA read count samples at sample_ring_address(ring, first) ...
 *                  if (!sample_ring_intact(ring, first)) ...  they were written over in the meantime
 *                  first += count;
 *              }
 *
 * A sample has 4 bytes: I and Q, 16 bits each, I first. Its number is its time: sample n was taken n / rate seconds after the first one, which
 * has the time `begin`. So samples that got lost are there too, as zeros. sample_ring_gap() says which ones.
 *
 * The DMA begins at multiples of 16 bytes, so a piece for the FPGA begins at a multiple of 4 samples.
 *
 * The samples at the beginning of the ring are also behind its end. So every piece of up to `repeat` samples is in one piece in memory.
 */
#ifndef SAMPLE_RING_1_0_H
#define SAMPLE_RING_1_0_H

#include <stdint.h>

enum { SAMPLE_BYTES = 4, SAMPLE_RING_GAPS = 256 };

/* Of the writer */
typedef enum { SAMPLE_RING_RUNS = 0, SAMPLE_RING_ENDED = 1, SAMPLE_RING_FAILED = 2 } sample_ring_state;

/* What sample_ring_wait() returns */
enum { SAMPLE_RING_READY = 1, SAMPLE_RING_TIMEOUT = 0, SAMPLE_RING_NO_MORE = -1 };

/* Where the samples are */
typedef struct {
    void *data;        /* in this program */
    uint64_t bytes;
    uint64_t address;  /* for the DMA, a multiple of 64 */
    /* Writes the cache to memory, before the FPGA reads there. NULL if there is no cache in between. Only the writer needs it */
    void (*sync_for_device)(void *context, uint64_t offset, uint64_t size);
    void *context;
} sample_ring_memory;

typedef struct {
    double rate, center;     /* Hz */
    uint32_t repeat;         /* the longest piece that somebody reads, in samples */
    uint32_t bits;           /* that the radio has for I and for Q each. They are the upper ones of 16 */
    double begin;            /* seconds: the time of sample 0. For rings that come from the same source, and begin later than it */
    uint32_t connector;      /* of the radio, where the samples came in: see sample_ring_connector_name(). 0: nobody has said it */
} sample_ring_config;

typedef struct {
    uint64_t first, count;   /* samples that are missing */
} sample_ring_gap_entry;

typedef struct sample_ring sample_ring;

/* For the writer. Makes the file, which must be on a file system in memory such as /dev/shm. If there is one, readers of it keep the old one.
 * NULL if something does not work, with errno. EINVAL: the memory has no room for three times `repeat`, or something else makes no sense */
sample_ring *sample_ring_create(const char *file, const sample_ring_memory *memory, const sample_ring_config *config);

/* For a reader. memory: the same samples in this program, or more memory that they are a part of. data can be NULL if only the FPGA reads them.
 * NULL with errno. EPROTO: this is no such file, or one of another version, or not for this memory */
sample_ring *sample_ring_open(const char *file, const sample_ring_memory *memory);

/* The writer has to say how it ended before */
void sample_ring_close(sample_ring *ring);

/* Writer: where the next samples go, and how many of those that it wants fit there in one piece. At least one */
void *sample_ring_room(sample_ring *ring, uint32_t wanted, uint32_t *count);
/* Writer: these are there now. count is at most what sample_ring_room() has said */
void sample_ring_done(sample_ring *ring, uint32_t count);
/* Writer: so many are missing here. Any number, also more than fit into the ring. It takes the time to write the zeros */
void sample_ring_lost(sample_ring *ring, uint64_t count);
/* Writer: so many more gaps are somewhere before the next sample. Nobody knows where, so their zeros came as samples. That can happen to one that copies
 * another ring, such as receive_samples */
void sample_ring_lost_somewhere(sample_ring *ring, uint64_t gaps);
/* Writer, if the FPGA writes the samples: up to count of the next ones may be written from now on. They go to sample_ring_address() of their
 * numbers, and what does not fit in front of the end of the ring goes to its beginning. count is at most the capacity.
 * -1 with EINVAL if the memory is in the cache, which has a sync_for_device: a reader that is too slow could then make the cache forget what
 * the writer has just put there */
int sample_ring_reserve(sample_ring *ring, uint64_t count);
/* Writer: the FPGA has written these, the next ones. In the place of sample_ring_done(). Any number up to what was reserved */
void sample_ring_done_by_device(sample_ring *ring, uint64_t count);
/* Writer: there will be no more */
void sample_ring_end(sample_ring *ring, sample_ring_state state);

sample_ring_config sample_ring_settings(const sample_ring *ring);
/* The connectors of a radio with two sides, A and B: 1 A-TXRX, 2 A-RX2, 3 B-RX2, 4 B-TXRX. All programs take the names from here.
 * NULL for 0, and for a number that this program does not know, which also counts as not said */
const char *sample_ring_connector_name(uint32_t number);
uint64_t sample_ring_capacity(const sample_ring *ring);  /* in samples */
uint64_t sample_ring_written(const sample_ring *ring);   /* the number of the next sample */
sample_ring_state sample_ring_ended(const sample_ring *ring);

/* Until all samples before this one are there. SAMPLE_RING_NO_MORE if the writer has ended before that.
 * A writer that was killed cannot say so. Then there is only a timeout */
int sample_ring_wait(const sample_ring *ring, uint64_t sample, double seconds);

/* For the DMA, and in this program. Good for `repeat` samples */
uint64_t sample_ring_address(const sample_ring *ring, uint64_t sample);
const void *sample_ring_samples(const sample_ring *ring, uint64_t sample);

/* 1 if this sample and all behind it are still there. To ask after they were read. The writer tells before it writes over something */
int sample_ring_intact(const sample_ring *ring, uint64_t sample);

/* The number of gaps so far, and of samples in all of them */
uint64_t sample_ring_gaps(const sample_ring *ring, uint64_t *samples);
/* Gap number n, from 0. Only the last SAMPLE_RING_GAPS are known: 0 if this one is not, or not any more */
int sample_ring_gap(const sample_ring *ring, uint64_t n, sample_ring_gap_entry *gap);
/* How many more there were whose places the writer does not know. sample_ring_gaps() does not count them, and they are in no list. 0 for a radio */
uint64_t sample_ring_unlisted(const sample_ring *ring);

#endif
