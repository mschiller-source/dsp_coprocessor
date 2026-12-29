/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * For programs that take all samples of one or more rings, as they come: record_samples and send_samples
 *
 *     while (!ring_set_open(&set, memory, problem, sizeof problem)) ...  say what the problem is, wait a little
 *     if (!ring_set_align(&set, problem, sizeof problem)) ...            these rings do not go together
 *     for (uint64_t position = ring_set_start(&set, NULL);; position += units) {
 *         ... wait until ring_set_available(&set) is behind these units ...
 *         for each ring: if (ring_copy(...)) ... too late: go on at ring_set_landing(&set) ...
 *                        if (ring_set_over(&set, n)) ... these were not the samples of this ring, and it gets no more
 *     }
 *
 * All rings go on by steps of the same time. It is counted in units: the shortest time that is a multiple of 4 samples in each ring.
 */
#ifndef RING_READER_1_0_H
#define RING_READER_1_0_H

#include <stddef.h>
#include <stdint.h>

#include "sample_memory_1_0.h"

enum { MOST_RINGS = 16 };

typedef struct {
    const char *path;
    uint64_t inode, made;     /* of its file, to see if another program has made a new one. made: when, in ns, or 0 if Linux does not know */
    sample_ring *ring;
    sample_ring_config config;
    uint64_t capacity, unit;  /* samples */
    int64_t origin;           /* sample origin + p * unit was taken at the same instant in all rings, for each p. It is a multiple of 4 */
} ring_reader;

typedef struct {
    int number;               /* this and the paths have to be there before ring_set_open() */
    int ended_too;            /* and this: 1 to open rings whose program has ended too, as long as nobody else has written into their memory */
    ring_reader rings[MOST_RINGS];
    double unit;              /* seconds */
    sample_memory memory;
    int file;                 /* the memory, to see if another program writes into it */
    int64_t modified;         /* ns: when somebody did that, as far as it is known to be right */
    int fills;                /* that says nothing: the program that writes the samples does it all the time */
} ring_set;

double now(void);             /* seconds, of a clock that nobody sets */
void pause_for(double seconds);
uint64_t smaller(uint64_t a, uint64_t b);
/* For the beginning of a program. If stdin, stdout or stderr is closed, the next file gets its number, such as one with samples. The lines for the
 * screen would then go into that. So these become /dev/null */
void open_standard_files(void);

/* All of them, if the program that writes them runs. If not, 0 and what the problem is. It takes up to half a second for each ring */
int ring_set_open(ring_set *set, const char *memory, char *problem, size_t size);
void ring_set_close(ring_set *set);

/* The units of streams with these settings, and an origin for each. 0 and the problem if they have no samples of the same instants */
int find_units(int number, const char *const *names, const sample_ring_config *configs, uint64_t *units, int64_t *origins, char *problem, size_t size);
/* The same for rings that are open */
int ring_set_align(ring_set *set, char *problem, size_t size);

/* The first unit that is still to come in all rings. written: the next sample of the first ring at this moment, if it is not NULL */
uint64_t ring_set_start(const ring_set *set, uint64_t *written);
/* Units that are there in all rings */
uint64_t ring_set_available(const ring_set *set);
/* Where to go on when samples were written over: a quarter of the ring behind the oldest ones. Else it would be too late for a few of them again
 * and again. But no further than all rings have samples: a gap of the radio comes into one ring after the other, and only then it is known who
 * has lost these */
uint64_t ring_set_landing(const ring_set *set);

/* 1 if another program has made a new ring in the place of this one, or has begun to use the memory. To ask after samples were copied */
int ring_set_over(ring_set *set, int ring);

/* So many samples, which are there already. bytes: 2 for the upper 8 of the 16 bits, or 4 for all of them.
 * Returns how many of the first ones were written over before they were copied. These are wrong, and the others right */
uint64_t ring_copy(const sample_ring *ring, uint64_t first, uint64_t count, uint32_t bytes, void *to);

/* How far a program is with the gaps of a ring. It begins with zeros */
typedef struct {
    uint64_t looked_at;       /* how many of the list there were before */
    uint64_t unlisted;        /* and how many that are not in the list, see sample_ring_unlisted() */
    uint64_t forgotten;       /* all whose places nobody knows: these, and those of the list if there were too many since the last time */
} gap_reader;

/* The next one, or 0 if there is none. Those that forgotten grows by were before this one */
int ring_next_gap(const sample_ring *ring, gap_reader *reader, sample_ring_gap_entry *gap);

#endif
