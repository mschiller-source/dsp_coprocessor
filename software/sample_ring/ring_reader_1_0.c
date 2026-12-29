/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See ring_reader_1_0.h
 */
#define _GNU_SOURCE

#include "ring_reader_1_0.h"

#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

static const double ALIVE = 0.5;  /* seconds in which new samples have to come */

double now(void) {
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return (double)time.tv_sec + (double)time.tv_nsec * 1e-9;
}

void pause_for(double seconds) {
    const struct timespec time = {(time_t)seconds, (long)((seconds - floor(seconds)) * 1e9)};
    nanosleep(&time, NULL);
}

uint64_t smaller(uint64_t a, uint64_t b) {
    return a < b ? a : b;
}

void open_standard_files(void) {
    for (int number = 0; number <= STDERR_FILENO; number++)
        if (fcntl(number, F_GETFD) < 0)
            (void)!open("/dev/null", O_RDWR); /* gets the lowest number that is free, which is this one */
}

/* ------------------------------------------------------------ the rings and their memory ------------------------------------------------------------ */

/* Which file this is. 0 if there is none */
static int identify(const char *path, uint64_t *inode, uint64_t *made) {
    struct statx info;
    if (statx(AT_FDCWD, path, 0, STATX_INO | STATX_BTIME, &info) < 0)
        return 0;
    *inode = info.stx_ino;
    *made = info.stx_mask & STATX_BTIME ? (uint64_t)info.stx_btime.tv_sec * 1000000000 + info.stx_btime.tv_nsec : 0;
    return 1;
}

/* What is wrong with the samples that come now, or NULL. is_file: the memory is one, and not a device. Such a ring does not know which file it is, and
 * in a wrong one nothing changes when samples come. Where the radio loses some, there may be zeros before and after that, which says nothing */
static const char *look_at(const sample_ring *ring, int is_file) {
    uint32_t before[256];
    const uint32_t repeat = sample_ring_settings(ring).repeat;
    const uint64_t count = smaller(256, repeat);
    uint64_t first = sample_ring_written(ring);
    int same = 0;
    /* The writer may have put up to `repeat` samples there already, before the ring says so. So it looks for longer than that */
    for (const uint64_t end = first + 4 * (uint64_t)repeat + 4096; first < end; first = sample_ring_written(ring)) {
        const uint64_t gaps = sample_ring_gaps(ring, NULL);
        memcpy(before, sample_ring_samples(ring, first), count * SAMPLE_BYTES);
        if (sample_ring_wait(ring, first + count, ALIVE) != SAMPLE_RING_READY)
            return "no new samples";
        if (!is_file || memcmp(before, sample_ring_samples(ring, first), count * SAMPLE_BYTES))
            return NULL;
        same |= sample_ring_gaps(ring, NULL) == gaps;
    }
    return same ? "its samples change nothing in the file of --memory. Is that the one of other rings, or are all samples the same?" : NULL;
}

/* When the memory was modified. A file in memory gets a new time before a program writes into one of its pages for the first time. Later it does not */
static int64_t modified(const ring_set *set) {
    struct stat info;
    return fstat(set->file, &info) == 0 ? (int64_t)info.st_mtim.tv_sec * 1000000000 + info.st_mtim.tv_nsec : 0;
}

/* Whether the samples of a program that has ended must still be there: usrp_source writes into all of the memory before it makes its rings, and nobody has
 * done so since. Of a device nobody knows that */
static int left_alone(const ring_set *set, const ring_reader *from) {
    return set->ended_too && !set->memory.ring.address && set->modified <= (int64_t)from->made;
}

int ring_set_open(ring_set *set, const char *memory, char *problem, size_t size) {
    for (int n = 0; n < set->number; n++)
        set->rings[n].ring = NULL;
    set->file = open(memory, O_PATH | O_CLOEXEC); /* sample_memory_open() would make a file if there is none */
    if (set->file < 0 || sample_memory_open(&set->memory, memory, 0, 0) < 0) {
        snprintf(problem, size, "%s: %s", memory, strerror(errno));
        if (set->file >= 0)
            close(set->file);
        return 0;
    }
    /* So that a mistake here can never change samples */
    (void)mprotect(set->memory.ring.data, set->memory.ring.bytes, PROT_READ);
    set->modified = modified(set); /* first this: what another program does from now on is seen in ring_set_over() */
    set->fills = 0;
    const char *found = NULL;
    int ended = 0;
    for (int n = 0; n < set->number; n++) {
        ring_reader *from = &set->rings[n];
        sample_ring_state state = SAMPLE_RING_RUNS;
        if (!identify(from->path, &from->inode, &from->made) || !(from->ring = sample_ring_open(from->path, &set->memory.ring)))
            snprintf(problem, size, "%s: %s", from->path, errno == EPROTO ? "is no ring of this version in this memory" : strerror(errno));
        else if ((state = sample_ring_ended(from->ring)) != SAMPLE_RING_RUNS && !left_alone(set, from))
            snprintf(problem, size, "%s: the program that has written it has ended", from->path);
        else if (state == SAMPLE_RING_RUNS && (found = look_at(from->ring, !set->memory.ring.address)))
            snprintf(problem, size, "%s: %s", from->path, found);
        else {
            ended |= state != SAMPLE_RING_RUNS;
            from->config = sample_ring_settings(from->ring);
            from->capacity = sample_ring_capacity(from->ring);
            continue;
        }
        ring_set_close(set);
        return 0;
    }
    if (ended)
        return 1;
    /* usrp_source has written into all of it before it begins. Others may still get new pages for their samples */
    set->modified = modified(set);
    pause_for(0.05);
    set->fills = modified(set) != set->modified;
    return 1;
}

void ring_set_close(ring_set *set) {
    for (int n = 0; n < set->number; n++) {
        sample_ring_close(set->rings[n].ring);
        set->rings[n].ring = NULL;
    }
    sample_memory_close(&set->memory);
    close(set->file);
}

/* Whether another program has made a new ring in the place of this one. It writes into the same memory, and this ring knows nothing of that */
static int replaced(const ring_reader *from) {
    uint64_t inode, made;
    return identify(from->path, &inode, &made) && (inode != from->inode || made != from->made);
}

/* Whether another program has begun to use the memory, although there is no new ring yet: usrp_source fills all of it with zeros before it makes its rings.
 * If more samples come into this ring, it was the program that writes them: Linux had taken a page of it, as it does when it needs memory and has swap.
 * That counts only for this time, as the other program can still come */
static int touched(ring_set *set, const ring_reader *from) {
    const int64_t found = modified(set);
    if (set->fills || found == set->modified)
        return 0;
    if (sample_ring_wait(from->ring, sample_ring_written(from->ring) + 1, ALIVE) != SAMPLE_RING_READY)
        return 1;
    set->modified = found;
    return 0;
}

int ring_set_over(ring_set *set, int ring) {
    return replaced(&set->rings[ring]) || touched(set, &set->rings[ring]);
}

/* ------------------------------------------------------------ the same time in all rings ------------------------------------------------------------ */

static uint64_t common_divisor(uint64_t a, uint64_t b) {
    while (b) {
        const uint64_t rest = a % b;
        a = b;
        b = rest;
    }
    return a;
}

int find_units(int number, const char *const *names, const sample_ring_config *configs, uint64_t *units, int64_t *origins, char *problem, size_t size) {
    uint64_t divisor = 0;
    for (int n = 0; n < number && number > 1; n++) {
        const double rate = configs[n].rate;
        if (rate != floor(rate) || rate > 1e12) {
            snprintf(problem, size, "%s has %.6f samples a second. For several rings that has to be a whole number", names[n], rate);
            return 0;
        }
        divisor = common_divisor(divisor, (uint64_t)rate);
    }
    for (int n = 0; n < number; n++) {
        units[n] = number > 1 ? 4 * ((uint64_t)configs[n].rate / divisor) : 4;
        if (units[n] > 1 << 24) { /* about a second. The search below would take long, and no ring has room for a few of them */
            snprintf(problem, size, "the rates of these rings have no short time in common that is a whole number of samples in each");
            return 0;
        }
    }
    /* place: a sample of the first ring. After a unit all comes again */
    for (uint64_t place = 0; place < units[0]; place += 4) {
        int fits = 1;
        for (int n = 0; n < number && fits; n++) {
            const double exact = (configs[0].begin - configs[n].begin) * configs[n].rate + (double)(place * (units[n] / 4)) / (double)(units[0] / 4);
            const double whole = nearbyint(exact / 4) * 4;
            fits = fabs(exact - whole) < 0.01 && fabs(whole) < 0x1p62;
            if (fits)
                origins[n] = (int64_t)whole;
        }
        if (fits)
            return 1;
    }
    snprintf(problem, size, "these rings have no samples of the same instant");
    return 0;
}

int ring_set_align(ring_set *set, char *problem, size_t size) {
    const char *names[MOST_RINGS];
    sample_ring_config configs[MOST_RINGS];
    uint64_t units[MOST_RINGS];
    int64_t origins[MOST_RINGS];
    for (int n = 0; n < set->number; n++) {
        names[n] = set->rings[n].path;
        configs[n] = set->rings[n].config;
    }
    if (!find_units(set->number, names, configs, units, origins, problem, size))
        return 0;
    for (int n = 0; n < set->number; n++) {
        set->rings[n].unit = units[n];
        set->rings[n].origin = origins[n];
    }
    set->unit = (double)units[0] / configs[0].rate;
    return 1;
}

uint64_t ring_set_start(const ring_set *set, uint64_t *written) {
    int64_t units = 0;
    for (int n = set->number - 1; n >= 0; n--) {
        const ring_reader *from = &set->rings[n];
        const uint64_t there = sample_ring_written(from->ring);
        const int64_t missing = (int64_t)there - from->origin, unit = (int64_t)from->unit;
        if (missing > units * unit)
            units = (missing + unit - 1) / unit;
        if (written)
            *written = there;
    }
    return (uint64_t)units;
}

/* Units from the origin to this sample. up: 1 to round up, 0 to round down */
static uint64_t units_to(const ring_reader *from, uint64_t sample, int up) {
    const int64_t samples = (int64_t)sample - from->origin, unit = (int64_t)from->unit;
    return samples > 0 ? (uint64_t)((samples + (up ? unit - 1 : 0)) / unit) : 0;
}

uint64_t ring_set_available(const ring_set *set) {
    uint64_t least = UINT64_MAX;
    for (int n = 0; n < set->number; n++)
        least = smaller(least, units_to(&set->rings[n], sample_ring_written(set->rings[n].ring), 0));
    return least;
}

uint64_t ring_set_landing(const ring_set *set) {
    uint64_t next = 0;
    for (int n = 0; n < set->number; n++) {
        const ring_reader *from = &set->rings[n];
        const uint64_t written = sample_ring_written(from->ring), kept = from->capacity / 4 * 3;
        const uint64_t units = written > kept ? units_to(from, written - kept, 0) : 0;
        next = units > next ? units : next;
    }
    return smaller(next, ring_set_available(set));
}

/* ------------------------------------------------------------ samples and gaps ------------------------------------------------------------ */

/* The upper 8 of 16 bits. The inner loop has a fixed length, so that gcc makes vectors of it with -O2 already */
static void narrow(int8_t *restrict to, const int16_t *restrict from, uint64_t count) {
    enum { BLOCK = 64 };
    for (; count >= BLOCK; count -= BLOCK, to += BLOCK, from += BLOCK)
        for (int n = 0; n < BLOCK; n++)
            to[n] = (int8_t)(from[n] >> 8);
    for (uint64_t n = 0; n < count; n++)
        to[n] = (int8_t)(from[n] >> 8);
}

uint64_t ring_copy(const sample_ring *ring, uint64_t first, uint64_t count, uint32_t bytes, void *to) {
    const uint32_t repeat = sample_ring_settings(ring).repeat;
    for (uint64_t done = 0, part; done < count; done += part) {
        part = smaller(count - done, repeat);
        const void *place = sample_ring_samples(ring, first + done);
        if (bytes == 2)
            narrow((int8_t *)to + 2 * done, place, 2 * part);
        else
            memcpy((uint8_t *)to + SAMPLE_BYTES * done, place, part * SAMPLE_BYTES);
    }
    /* Only now it is known if these were the right ones */
    if (sample_ring_intact(ring, first))
        return 0;
    uint64_t late = 0, good = count; /* a sample that was written over, and the first one behind it that was not */
    while (good - late > 1) {
        const uint64_t middle = late + (good - late) / 2;
        *(sample_ring_intact(ring, first + middle) ? &good : &late) = middle;
    }
    return good;
}

int ring_next_gap(const sample_ring *ring, gap_reader *reader, sample_ring_gap_entry *gap) {
    for (;;) {
        const uint64_t gaps = sample_ring_gaps(ring, NULL), unlisted = sample_ring_unlisted(ring);
        reader->forgotten += unlisted - reader->unlisted;
        reader->unlisted = unlisted;
        if (gaps - reader->looked_at > SAMPLE_RING_GAPS) {
            reader->forgotten += gaps - reader->looked_at - SAMPLE_RING_GAPS;
            reader->looked_at = gaps - SAMPLE_RING_GAPS;
        }
        if (reader->looked_at == gaps)
            return 0;
        if (sample_ring_gap(ring, reader->looked_at++, gap))
            return 1;
        reader->forgotten++;
    }
}
