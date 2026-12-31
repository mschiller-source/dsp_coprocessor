/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Plays a recording into a ring of samples, as fast as a radio would do it. See usage() and sample_ring_1_0.h
 */
#define _GNU_SOURCE

#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <inttypes.h>
#include <math.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "sample_memory_1_0.h"

enum { MOST_LOSSES = 64 };

static volatile sig_atomic_t stop;

static void on_signal(int number) {
    (void)number;
    stop = 1;
}

static _Noreturn void usage(int code) {
    fputs("play_samples --memory PATH --rate HZ --center HZ [options] RECORDING\n"
          "\n"
          "  RECORDING          I and Q in turns, I first. It should fit into memory, as no disk is fast enough\n"
          "  --format sc16      16 bits each, little endian. Or sc8: 8 bits each\n"
          "  --memory PATH      for the samples: a device of u-dma-buf such as /dev/dsp-coproc-samples, or a file for tests\n"
          "  --bytes N          size of that file. A device has a size already\n"
          "  --cached           use the cache of the processor for a device\n"
          "  --ring FILE        for the readers, /dev/shm/dsp-coproc-samples if not given\n"
          "  --repeat N         the longest piece that a reader reads, in samples: 65536 if not given\n"
          "  --block N          samples that come at once: 4096 if not given\n"
          "  --speed X          times real time, 1 if not given\n"
          "  --lose FIRST,COUNT leave these samples out, as if the radio had lost them. Can be given several times, in their order\n",
          code ? stderr : stdout);
    exit(code);
}

static double number(const char *text, const char *option) {
    char *end;
    const double value = strtod(text, &end);
    if (end == text || *end || !isfinite(value) || value < 0) {
        fprintf(stderr, "play_samples: %s is no number for --%s\n", text, option);
        exit(2);
    }
    return value;
}

static _Noreturn void fail(const char *what, const char *which) {
    fprintf(stderr, "play_samples: %s %s: %s\n", what, which, strerror(errno));
    exit(1);
}

static double now(void) {
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return (double)time.tv_sec + (double)time.tv_nsec * 1e-9;
}

int main(int argc, char **argv) {
    static const struct option options[] = {{"format", 1, 0, 'f'}, {"memory", 1, 0, 'm'}, {"bytes", 1, 0, 'b'}, {"cached", 0, 0, 'c'},
                                            {"ring", 1, 0, 'r'},   {"repeat", 1, 0, 'p'}, {"block", 1, 0, 'k'}, {"speed", 1, 0, 's'},
                                            {"lose", 1, 0, 'l'},   {"rate", 1, 0, 'R'},   {"center", 1, 0, 'C'}, {"help", 0, 0, 'h'},
                                            {0, 0, 0, 0}};
    const char *memory_path = NULL, *ring_path = "/dev/shm/dsp-coproc-samples";
    double rate = 0, center = -1, speed = 1, bytes = 0, repeat = 65536, block = 4096;
    int cached = 0, narrow = 0, losses = 0;
    sample_ring_gap_entry lost[MOST_LOSSES];
    for (int option; (option = getopt_long(argc, argv, "", options, NULL)) != -1;) {
        switch (option) {
        case 'f':
            narrow = !strcmp(optarg, "sc8");
            if (!narrow && strcmp(optarg, "sc16"))
                usage(2);
            break;
        case 'm': memory_path = optarg; break;
        case 'b': bytes = number(optarg, "bytes"); break;
        case 'c': cached = 1; break;
        case 'r': ring_path = optarg; break;
        case 'p': repeat = number(optarg, "repeat"); break;
        case 'k': block = number(optarg, "block"); break;
        case 's': speed = number(optarg, "speed"); break;
        case 'R': rate = number(optarg, "rate"); break;
        case 'C': center = number(optarg, "center"); break;
        case 'l': {
            char rest;
            if (losses == MOST_LOSSES || sscanf(optarg, "%" SCNu64 ",%" SCNu64 "%c", &lost[losses].first, &lost[losses].count, &rest) != 2 ||
                (losses && lost[losses].first < lost[losses - 1].first + lost[losses - 1].count))
                usage(2);
            losses++;
            break;
        }
        case 'h': usage(0);
        default: usage(2);
        }
    }
    if (optind != argc - 1 || !memory_path || !(rate > 0) || center < 0 || !(speed > 0) || repeat < 1 || repeat > UINT32_MAX || block < 1 ||
        block > UINT32_MAX)
        usage(2);

    const char *name = argv[optind];
    struct stat info;
    const int file = open(name, O_RDONLY | O_CLOEXEC);
    if (file < 0 || fstat(file, &info) < 0)
        fail("cannot open", name);
    const uint64_t samples = (uint64_t)info.st_size / (narrow ? 2 : SAMPLE_BYTES);
    if (!samples) {
        fprintf(stderr, "play_samples: %s has no samples\n", name);
        return 1;
    }
    /* All of it is read from the disk now, and not while it plays */
    const uint8_t *recording = mmap(NULL, (size_t)info.st_size, PROT_READ, MAP_PRIVATE | MAP_POPULATE, file, 0);
    if (recording == MAP_FAILED)
        fail("cannot read", name);
    close(file);

    sample_memory memory;
    if (sample_memory_open(&memory, memory_path, (size_t)bytes, cached) < 0)
        fail("cannot use the memory", memory_path);
    const sample_ring_config config = {rate, center, (uint32_t)repeat, narrow ? 8 : 16, 0, 0};
    sample_ring *ring = sample_ring_create(ring_path, &memory.ring, &config);
    if (!ring)
        fail("cannot make the ring", ring_path);
    const struct sigaction action = {.sa_handler = on_signal};
    sigaction(SIGINT, &action, NULL);
    sigaction(SIGTERM, &action, NULL);
    printf("%" PRIu64 " samples, %.3f s, in a ring of %.3f s\n", samples, (double)samples / rate, (double)sample_ring_capacity(ring) / rate);
    fflush(stdout);

    const double start = now();
    double latest = 0;
    int loss = 0;
    for (uint64_t next = 0; next < samples && !stop;) {
        const uint64_t due = next + (uint64_t)block < samples ? next + (uint64_t)block : samples; /* they come when the last one is there */
        const double time = start + (double)due / (rate * speed), late = now() - time;
        if (late > latest)
            latest = late;
        if (late < 0) {
            const struct timespec until = {(time_t)time, (long)((time - floor(time)) * 1e9)};
            if (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &until, NULL))
                continue; /* a signal */
        }
        while (next < due) {
            uint64_t end = due;
            if (loss < losses && lost[loss].first <= next) {
                const uint64_t count = lost[loss].first + lost[loss].count - next;
                loss++;
                sample_ring_lost(ring, count < samples - next ? count : samples - next);
                next += count;
                continue;
            }
            if (loss < losses && lost[loss].first < end)
                end = lost[loss].first;
            uint32_t count;
            int16_t *place = sample_ring_room(ring, (uint32_t)(end - next), &count);
            if (narrow) {
                const int8_t *from = (const int8_t *)recording + 2 * next;
                for (uint32_t n = 0; n < 2 * count; n++)
                    place[n] = (int16_t)(from[n] * 256);
            } else {
                memcpy(place, recording + SAMPLE_BYTES * next, (size_t)count * SAMPLE_BYTES);
            }
            sample_ring_done(ring, count);
            next += count;
        }
    }
    sample_ring_end(ring, SAMPLE_RING_ENDED);
    /* A radio would have lost samples if this is more than the driver has buffers for */
    printf("%" PRIu64 " samples in %.3f s, at most %.1f ms late\n", sample_ring_written(ring), now() - start, latest * 1e3);
    sample_ring_close(ring);
    sample_memory_close(&memory);
    return 0;
}
