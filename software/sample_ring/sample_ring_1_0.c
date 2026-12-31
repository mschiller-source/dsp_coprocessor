/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See sample_ring_1_0.h
 */
#define _POSIX_C_SOURCE 200809L

#include "sample_ring_1_0.h"

#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define MAGIC 0x31676E6952706D53ull /* "SmpRing1" */
enum { VERSION = 2, LINE = 64, STEP = 256 / SAMPLE_BYTES }; /* 256: of the DMA when it writes, which is also a whole number of lines */

/* One more than there can be asked for, because the writer may be writing over the oldest one */
enum { ENTRIES = SAMPLE_RING_GAPS + 1 };

typedef struct {
    _Atomic uint64_t first, count;
} entry;

/* What is in the file. Only the writer changes it. The numbers of samples never go back, and 64 bits are enough for 10000 years */
typedef struct {
    uint64_t magic;
    uint32_t version, repeat, bits;
    uint32_t connector;                      /* This was not used before either, and 0 */
    double rate, center, begin;
    uint64_t capacity, address;
    _Atomic uint32_t state;
    _Atomic uint64_t unlisted;               /* gaps. This was not used before, and 0, so rings of older programs still fit */
    /* On lines of their own, as they change all the time */
    _Alignas(LINE) _Atomic uint64_t written; /* all samples before this one are there */
    _Atomic uint64_t begun;                  /* and the writer may have written up to here */
    _Alignas(LINE) _Atomic uint64_t gaps;
    _Atomic uint64_t missing;                /* samples, in all gaps */
    entry entries[ENTRIES];
} control;

_Static_assert(ATOMIC_LLONG_LOCK_FREE == 2 && ATOMIC_LONG_LOCK_FREE == 2, "locks would not work between two programs");

struct sample_ring {
    control *shared;
    sample_ring_memory memory;
    uint64_t written, begun; /* of the writer, so that it does not have to read the shared ones */
};

/* For everybody that sees the memory, and so for the FPGA too. A fence of C is only for the other processors */
static void barrier(void) {
    atomic_thread_fence(memory_order_seq_cst);
#ifdef __aarch64__
    __asm__ volatile("dsb sy" : : : "memory");
#endif
}

static uint32_t *place(const sample_ring *ring, uint64_t sample) {
    return (uint32_t *)ring->memory.data + sample % ring->shared->capacity;
}

static uint64_t smaller(uint64_t a, uint64_t b) {
    return a < b ? a : b;
}

static void *map_control(const char *file, int flags, int protection) {
    const int descriptor = open(file, flags | O_CLOEXEC, 0644);
    if (descriptor < 0)
        return NULL;
    void *shared = MAP_FAILED;
    struct stat info;
    if ((flags & O_CREAT) ? ftruncate(descriptor, sizeof(control)) == 0 : fstat(descriptor, &info) == 0) {
        if (!(flags & O_CREAT) && (uint64_t)info.st_size != sizeof(control))
            errno = EPROTO;
        else
            shared = mmap(NULL, sizeof(control), protection, MAP_SHARED, descriptor, 0);
    }
    const int problem = errno;
    close(descriptor);
    errno = problem;
    return shared == MAP_FAILED ? NULL : shared;
}

sample_ring *sample_ring_create(const char *file, const sample_ring_memory *memory, const sample_ring_config *config) {
    const uint64_t samples = memory->bytes / SAMPLE_BYTES;
    const uint64_t capacity = samples > config->repeat ? (samples - config->repeat) / STEP * STEP : 0;
    char name[4096];
    const int length = snprintf(name, sizeof name, "%s.%ld", file, (long)getpid());
    if (!memory->data || memory->address % LINE || !config->repeat || capacity / 2 < config->repeat || !(config->rate > 0) || !isfinite(config->rate) ||
        !isfinite(config->center) || !isfinite(config->begin) || config->bits < 1 || config->bits > 16 || length < 0 || length >= (int)sizeof name) {
        errno = EINVAL;
        return NULL;
    }
    sample_ring *ring = malloc(sizeof *ring);
    if (!ring)
        return NULL;
    (void)unlink(name); /* of a program that had the same number and was killed right here */
    control *shared = map_control(name, O_RDWR | O_CREAT | O_EXCL, PROT_READ | PROT_WRITE);
    if (!shared) {
        const int problem = errno;
        free(ring);
        errno = problem;
        return NULL;
    }
    /* The rest of a new file is 0 */
    shared->version = VERSION;
    shared->repeat = config->repeat;
    shared->bits = config->bits;
    shared->connector = config->connector;
    shared->rate = config->rate;
    shared->center = config->center;
    shared->begin = config->begin;
    shared->capacity = capacity;
    shared->address = memory->address;
    shared->magic = MAGIC;
    *ring = (sample_ring){shared, *memory, 0, 0};
    if (rename(name, file) < 0) { /* only now can others see it, and it is complete */
        const int problem = errno;
        (void)unlink(name);
        sample_ring_close(ring);
        errno = problem;
        return NULL;
    }
    return ring;
}

sample_ring *sample_ring_open(const char *file, const sample_ring_memory *memory) {
    control *shared = map_control(file, O_RDONLY, PROT_READ);
    if (!shared)
        return NULL;
    sample_ring *ring = NULL;
    const uint64_t offset = shared->address - memory->address, bytes = (shared->capacity + shared->repeat) * SAMPLE_BYTES;
    if (shared->magic != MAGIC || shared->version != VERSION || shared->address < memory->address || offset > memory->bytes ||
        bytes > memory->bytes - offset)
        errno = EPROTO;
    else if ((ring = malloc(sizeof *ring)))
        *ring = (sample_ring){shared, {memory->data ? (uint8_t *)memory->data + offset : NULL, bytes, shared->address, NULL, NULL}, 0, 0};
    if (!ring) {
        const int problem = errno;
        munmap(shared, sizeof *shared);
        errno = problem;
    }
    return ring;
}

void sample_ring_close(sample_ring *ring) {
    if (!ring)
        return;
    munmap(ring->shared, sizeof *ring->shared);
    free(ring);
}

/* Tells the readers which samples will be written over, before that is done. Never less than before: see sample_ring_lost() */
static void begin(sample_ring *ring, uint64_t end) {
    if (end <= ring->begun)
        return;
    ring->begun = end;
    atomic_store_explicit(&ring->shared->begun, end, memory_order_relaxed);
    barrier();
}

/* Repeats what has been written at the beginning of the ring behind its end, and makes sure that everybody sees all of it.
 * first and count: up to the end of the ring */
static void complete(sample_ring *ring, uint64_t first, uint64_t count) {
    const sample_ring_memory *memory = &ring->memory;
    const uint64_t capacity = ring->shared->capacity, start = first % capacity, repeat = ring->shared->repeat;
    if (memory->sync_for_device)
        memory->sync_for_device(memory->context, start * SAMPLE_BYTES, count * SAMPLE_BYTES);
    if (start < repeat) {
        const uint64_t part = smaller(count, repeat - start);
        uint32_t *data = memory->data;
        memcpy(data + capacity + start, data + start, part * SAMPLE_BYTES);
        if (memory->sync_for_device)
            memory->sync_for_device(memory->context, (capacity + start) * SAMPLE_BYTES, part * SAMPLE_BYTES);
    }
    barrier();
}

void *sample_ring_room(sample_ring *ring, uint32_t wanted, uint32_t *count) {
    const uint64_t capacity = ring->shared->capacity;
    /* Never more than what a reader reads in one piece: it would lose more of the old samples than it has to */
    *count = (uint32_t)smaller(wanted ? wanted : 1, smaller(capacity - ring->written % capacity, ring->shared->repeat));
    begin(ring, ring->written + *count);
    return place(ring, ring->written);
}

void sample_ring_done(sample_ring *ring, uint32_t count) {
    if (!count)
        return;
    complete(ring, ring->written, count);
    ring->written += count;
    atomic_store_explicit(&ring->shared->written, ring->written, memory_order_release);
}

int sample_ring_reserve(sample_ring *ring, uint64_t count) {
    if (ring->memory.sync_for_device || count > ring->shared->capacity) {
        errno = EINVAL;
        return -1;
    }
    begin(ring, ring->written + count);
    return 0;
}

void sample_ring_done_by_device(sample_ring *ring, uint64_t count) {
    const uint64_t left = ring->shared->capacity - ring->written % ring->shared->capacity, first = smaller(count, left);
    if (!count)
        return;
    complete(ring, ring->written, first);
    if (count > first)
        complete(ring, ring->written + first, count - first);
    ring->written += count;
    atomic_store_explicit(&ring->shared->written, ring->written, memory_order_release);
}

void sample_ring_lost(sample_ring *ring, uint64_t count) {
    control *shared = ring->shared;
    if (!count)
        return;
    const uint64_t number = atomic_load_explicit(&shared->gaps, memory_order_relaxed), first = ring->written, end = first + count;
    entry *gap = &shared->entries[number % ENTRIES];
    atomic_thread_fence(memory_order_release); /* the number of gaps before the entry that this one takes the place of */
    atomic_store_explicit(&gap->first, first, memory_order_relaxed);
    atomic_store_explicit(&gap->count, count, memory_order_relaxed);
    atomic_store_explicit(&shared->missing, atomic_load_explicit(&shared->missing, memory_order_relaxed) + count, memory_order_relaxed);
    atomic_store_explicit(&shared->gaps, number + 1, memory_order_release);
    /* Of a gap that is longer than the ring, only the end will be left. The samples before that are never written, so no reader may take what
     * is in their places for them, from now until the zeros are there */
    if (count > shared->capacity) {
        begin(ring, end);
        ring->written = end - shared->capacity;
    }
    while (ring->written < end) {
        uint32_t part;
        void *data = sample_ring_room(ring, (uint32_t)smaller(end - ring->written, UINT32_MAX), &part);
        memset(data, 0, (size_t)part * SAMPLE_BYTES);
        sample_ring_done(ring, part);
    }
}

void sample_ring_lost_somewhere(sample_ring *ring, uint64_t gaps) {
    atomic_store_explicit(&ring->shared->unlisted, atomic_load_explicit(&ring->shared->unlisted, memory_order_relaxed) + gaps, memory_order_release);
}

void sample_ring_end(sample_ring *ring, sample_ring_state state) {
    atomic_store_explicit(&ring->shared->state, (uint32_t)state, memory_order_release);
}

sample_ring_config sample_ring_settings(const sample_ring *ring) {
    const control *shared = ring->shared;
    return (sample_ring_config){shared->rate, shared->center, shared->repeat, shared->bits, shared->begin, shared->connector};
}

const char *sample_ring_connector_name(uint32_t number) {
    static const char *const names[] = {NULL, "A-TXRX", "A-RX2", "B-RX2", "B-TXRX"};
    return number < sizeof names / sizeof names[0] ? names[number] : NULL;
}

uint64_t sample_ring_capacity(const sample_ring *ring) {
    return ring->shared->capacity;
}

uint64_t sample_ring_written(const sample_ring *ring) {
    return atomic_load_explicit(&ring->shared->written, memory_order_acquire);
}

sample_ring_state sample_ring_ended(const sample_ring *ring) {
    return (sample_ring_state)atomic_load_explicit(&ring->shared->state, memory_order_acquire);
}

static double now(void) {
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return (double)time.tv_sec + (double)time.tv_nsec * 1e-9;
}

int sample_ring_wait(const sample_ring *ring, uint64_t sample, double seconds) {
    const double end = now() + seconds;
    for (;;) {
        /* First the state: what was written before the end is there then */
        const sample_ring_state state = sample_ring_ended(ring);
        const uint64_t written = sample_ring_written(ring);
        if (written >= sample)
            return SAMPLE_RING_READY;
        if (state != SAMPLE_RING_RUNS)
            return SAMPLE_RING_NO_MORE;
        const double left = end - now();
        if (!(left > 0))
            return SAMPLE_RING_TIMEOUT;
        /* As long as the samples take that are not there yet. So the writer never has to wake anybody */
        double pause = (double)(sample - written) / ring->shared->rate;
        pause = fmin(fmin(fmax(pause, 50e-6), 10e-3), left);
        const struct timespec time = {0, (long)(pause * 1e9)};
        nanosleep(&time, NULL);
    }
}

uint64_t sample_ring_address(const sample_ring *ring, uint64_t sample) {
    return ring->memory.address + sample % ring->shared->capacity * SAMPLE_BYTES;
}

const void *sample_ring_samples(const sample_ring *ring, uint64_t sample) {
    return ring->memory.data ? place(ring, sample) : NULL;
}

int sample_ring_intact(const sample_ring *ring, uint64_t sample) {
    barrier(); /* first the samples, then this */
    return atomic_load_explicit(&ring->shared->begun, memory_order_relaxed) <= sample + ring->shared->capacity;
}

uint64_t sample_ring_gaps(const sample_ring *ring, uint64_t *samples) {
    const uint64_t gaps = atomic_load_explicit(&ring->shared->gaps, memory_order_acquire);
    if (samples)
        *samples = atomic_load_explicit(&ring->shared->missing, memory_order_relaxed);
    return gaps;
}

uint64_t sample_ring_unlisted(const sample_ring *ring) {
    return atomic_load_explicit(&ring->shared->unlisted, memory_order_acquire);
}

int sample_ring_gap(const sample_ring *ring, uint64_t n, sample_ring_gap_entry *gap) {
    const control *shared = ring->shared;
    if (n >= atomic_load_explicit(&shared->gaps, memory_order_acquire))
        return 0;
    const entry *from = &shared->entries[n % ENTRIES];
    gap->first = atomic_load_explicit(&from->first, memory_order_relaxed);
    gap->count = atomic_load_explicit(&from->count, memory_order_relaxed);
    atomic_thread_fence(memory_order_acquire);
    /* Not if the writer may have begun to write over it */
    return atomic_load_explicit(&shared->gaps, memory_order_relaxed) - n <= SAMPLE_RING_GAPS;
}
