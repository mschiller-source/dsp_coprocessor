/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Records the samples of one or more rings into files, all from the same instant on. See usage(), sample_ring_1_0.h and docs/live_samples.md
 *
 * Three threads, so that a disk or a file server that is slow for a while holds up as little as possible:
 *
 *     main    looks after the rings: what the radio has lost, if new samples still come, and when it is over. It never waits for the files
 *     copy    takes the samples out of the rings into the files. When the files take no more it waits, and the rings are the buffer
 *     keep    gets what is in the files onto the disk and its memory back, and then writes into recording.json how much that is
 *
 * All files go on by steps of the same time. It is counted in units: the shortest time that is a multiple of 4 samples in each ring.
 */
#define _GNU_SOURCE

#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <inttypes.h>
#include <math.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/timex.h>
#include <time.h>
#include <unistd.h>

#include "sample_memory_1_0.h"

enum {
    MOST_RINGS = 16,
    MOST_BYTES = 1 << 18, /* of a file in one step. It fits into the cache of a small processor */
    PAGE = 4096,
    EARLY = 1 << 22,      /* bytes that a file gets until they are sent on their way to the disk */
};
_Static_assert(sizeof(off_t) == 8, "a recording has more than 2 GB");
static const double SAVE = 2.0;   /* seconds from one recording.json to the next */
static const double ALIVE = 0.5;  /* seconds in which new samples have to come at the start */
static const char DESCRIPTION[] = "recording.json", NEW_DESCRIPTION[] = "recording.json.new";

typedef struct {
    sample_ring_gap_entry *entries; /* in the order of their samples, which are those of the file */
    size_t number, room;
    uint64_t samples;               /* in all of them */
} gap_list;

typedef struct {
    const char *path;               /* of the ring */
    ino_t inode;                    /* of this file, to see if another program has made a new one */
    sample_ring *ring;
    sample_ring_config config;
    uint64_t capacity, unit, first; /* samples. first: of the ring, with which the file begins */
    uint32_t bytes;                 /* of a sample in the file */
    char name[32];                  /* of the file */
    int file;
    uint64_t started;               /* bytes of the file that are on their way to the disk */
    uint64_t looked_at, forgotten;  /* gaps of the ring. forgotten: there were too many at once to know where they are */
    int ended;                      /* all gaps in the file are in the list, and new ones are behind its end */
    gap_list radio, recorder;       /* what is missing, and who has lost it */
} stream;

typedef struct {
    stream streams[MOST_RINGS];
    int number;
    const char *folder;
    int directory, made_folder, made_description;
    int memory;                     /* the file with the samples of the rings, to see if another program writes into it */
    int64_t modified;               /* ns: when that was at the start */
    int fills;                      /* so that says nothing: the program that writes the samples does it too */
    double unit;                    /* seconds */
    uint64_t step;                  /* units */
    double utc;                     /* of the first sample, by the clock of this computer */
    double utc_error;               /* seconds, or -1 if nobody knows */
    _Atomic uint64_t last;          /* units: where it ends */
    _Atomic uint64_t copied;        /* units that are in all files */
    uint64_t safe;                  /* units that are on the disk. Of the thread `keep`, and of main after its end */
    _Atomic int failed, over;       /* the files do not work any more; the thread `copy` has ended */
    pthread_mutex_t lock;           /* for the lists, and for all below */
    int complete;
    char reason[256];               /* why it ends at `last`, or why the files do not work any more */
} recording;

static volatile sig_atomic_t stop;

static void on_signal(int number) {
    (void)number;
    stop = 1;
}

static _Noreturn void usage(int code) {
    fputs("record_samples --memory PATH [options] FOLDER RING...\n"
          "\n"
          "  FOLDER             for the recording, one file for each ring and recording.json. It is made if there is none. It must not have a\n"
          "                     recording in it already\n"
          "  RING               such as /dev/shm/dsp-coproc-radio-0. It waits until all of them have samples. Several must have the same source\n"
          "  --memory PATH      with the samples of these rings, as given to the program that writes them\n"
          "  --seconds S        how long. Without it, it goes on until SIGINT or SIGTERM\n"
          "  --format sc8       8 bits for I and for Q each, the upper ones of 16. Or sc16: all of them. If not given, sc8 for a ring of a radio\n"
          "                     that has no more than 8 bits, and sc16 for the others\n"
          "  --silence S        seconds without new samples, after which the program that writes them counts as dead: 3 if not given\n"
          "  --report S         seconds from one line on the screen to the next: 10 if not given\n"
          "\n"
          "It ends with 0 if the recording is complete, with 3 if it is, but this program was too slow for some of the samples or to note all\n"
          "that the radio has lost, and with 1 if it has stopped early or could not begin.\n",
          code ? stderr : stdout);
    exit(code);
}

static double number(const char *text, const char *option) {
    char *end;
    const double value = strtod(text, &end);
    if (end == text || *end || !isfinite(value) || !(value > 0)) {
        fprintf(stderr, "record_samples: %s is no number above 0 for --%s\n", text, option);
        exit(2);
    }
    return value;
}

static double now(void) {
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return (double)time.tv_sec + (double)time.tv_nsec * 1e-9;
}

static void pause_for(double seconds) {
    const struct timespec time = {(time_t)seconds, (long)((seconds - floor(seconds)) * 1e9)};
    nanosleep(&time, NULL);
}

static uint64_t smaller(uint64_t a, uint64_t b) {
    return a < b ? a : b;
}

/* ------------------------------------------------------------ before it begins ------------------------------------------------------------ */

/* Ends the program, and leaves nothing behind that it has made */
static _Noreturn __attribute__((format(printf, 2, 3))) void refuse(recording *it, const char *format, ...) {
    va_list values;
    va_start(values, format);
    fputs("record_samples: ", stderr);
    vfprintf(stderr, format, values);
    fputc('\n', stderr);
    va_end(values);
    for (int n = 0; n < it->number; n++)
        if (it->streams[n].file >= 0) {
            close(it->streams[n].file); /* NFS only gives a file that is open another name, and then the folder is not empty */
            unlinkat(it->directory, it->streams[n].name, 0);
        }
    if (it->made_description)
        unlinkat(it->directory, NEW_DESCRIPTION, 0);
    if (it->made_folder)
        rmdir(it->folder);
    exit(1);
}

/* The folder is ours from here on: of two programs only one can make this file. It becomes the first recording.json */
static void take_folder(recording *it) {
    it->made_folder = mkdir(it->folder, 0755) == 0;
    if (!it->made_folder && errno != EEXIST)
        refuse(it, "cannot make %s: %s", it->folder, strerror(errno));
    it->directory = open(it->folder, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (it->directory < 0)
        refuse(it, "cannot open %s: %s", it->folder, strerror(errno));
    if (faccessat(it->directory, DESCRIPTION, F_OK, 0) == 0)
        refuse(it, "there is a recording in %s already", it->folder);
    const int file = openat(it->directory, NEW_DESCRIPTION, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0644);
    if (file < 0 && errno == EEXIST)
        refuse(it, "%s/%s is there already. Another record_samples waits for samples there, or it was killed while it did. If none runs, delete this file",
               it->folder, NEW_DESCRIPTION);
    if (file < 0)
        refuse(it, "cannot make %s/%s: %s", it->folder, NEW_DESCRIPTION, strerror(errno));
    close(file);
    it->made_description = 1;
    if (faccessat(it->directory, DESCRIPTION, F_OK, 0) == 0) /* another program was faster */
        refuse(it, "there is a recording in %s already", it->folder);
}

static ino_t inode(const char *path) {
    struct stat info;
    return stat(path, &info) == 0 ? info.st_ino : 0;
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

/* All of them, if the program that writes them runs. If not, what the problem is */
static int open_rings(recording *it, const char *memory_path, sample_memory *memory, char *problem, size_t size) {
    if (access(memory_path, F_OK) < 0 || sample_memory_open(memory, memory_path, 0, 0) < 0) { /* which would make a file */
        snprintf(problem, size, "%s: %s", memory_path, strerror(errno));
        return 0;
    }
    /* So that a mistake here can never change samples */
    (void)mprotect(memory->ring.data, memory->ring.bytes, PROT_READ);
    const char *found = NULL;
    int good = 1;
    for (int n = 0; n < it->number && good; n++) {
        stream *from = &it->streams[n];
        from->inode = inode(from->path);
        from->ring = sample_ring_open(from->path, &memory->ring);
        if (!from->ring)
            snprintf(problem, size, "%s: %s", from->path, errno == EPROTO ? "is no ring of this version in this memory" : strerror(errno));
        else if (sample_ring_ended(from->ring) != SAMPLE_RING_RUNS)
            snprintf(problem, size, "%s: the program that has written it has ended", from->path);
        else if ((found = look_at(from->ring, !memory->ring.address)))
            snprintf(problem, size, "%s: %s", from->path, found);
        else
            continue;
        good = 0;
    }
    if (good)
        return 1;
    for (int n = 0; n < it->number; n++) {
        sample_ring_close(it->streams[n].ring);
        it->streams[n].ring = NULL;
    }
    sample_memory_close(memory);
    return 0;
}

/* When the memory was modified. A file in memory gets a new time before a program writes into one of its pages for the first time. Later it does not */
static int64_t modified(const recording *it) {
    struct stat info;
    return fstat(it->memory, &info) == 0 ? (int64_t)info.st_mtim.tv_sec * 1000000000 + info.st_mtim.tv_nsec : 0;
}

static void wait_for_rings(recording *it, const char *memory_path, sample_memory *memory) {
    char problem[1024], said[1024] = "";
    while (!open_rings(it, memory_path, memory, problem, sizeof problem)) {
        if (strcmp(problem, said))
            printf("waiting for samples: %s\n", problem);
        snprintf(said, sizeof said, "%s", problem);
        if (!stop)
            pause_for(0.2);
        if (stop)
            refuse(it, "stopped before there were samples");
    }
    it->memory = open(memory_path, O_PATH | O_CLOEXEC);
    if (it->memory < 0)
        refuse(it, "cannot open %s: %s", memory_path, strerror(errno));
    /* usrp_source has written into all of it before it begins. Others may still get new pages for their samples */
    it->modified = modified(it);
    pause_for(0.05);
    it->fills = modified(it) != it->modified;
}

static uint64_t common_divisor(uint64_t a, uint64_t b) {
    while (b) {
        const uint64_t rest = a % b;
        a = b;
        b = rest;
    }
    return a;
}

/* What a file has, and how all of them go on together. format: bytes of a sample, or 0 to choose */
static void plan(recording *it, uint32_t format) {
    uint64_t divisor = 0;
    for (int n = 0; n < it->number; n++) {
        stream *from = &it->streams[n];
        from->config = sample_ring_settings(from->ring);
        from->capacity = sample_ring_capacity(from->ring);
        from->bytes = format ? format : from->config.bits <= 8 ? 2 : SAMPLE_BYTES;
        snprintf(from->name, sizeof from->name, "samples-%d.%s", n, from->bytes == 2 ? "sc8" : "sc16");
        if (it->number > 1 && (from->config.rate != floor(from->config.rate) || from->config.rate > 1e12))
            refuse(it, "%s has %.6f samples a second. For several rings that has to be a whole number", from->path, from->config.rate);
        divisor = common_divisor(divisor, (uint64_t)from->config.rate);
    }
    it->unit = 4 / (it->number > 1 ? (double)divisor : it->streams[0].config.rate);
    it->step = UINT64_MAX;
    for (int n = 0; n < it->number; n++) {
        stream *from = &it->streams[n];
        from->unit = it->number > 1 ? 4 * ((uint64_t)from->config.rate / divisor) : 4;
        it->step = smaller(it->step, smaller(MOST_BYTES / from->bytes, from->capacity / 8) / from->unit);
    }
    if (!it->step)
        refuse(it, "the rates of these rings have no short time in common that is a whole number of samples in each");
    /* In whole pages: a page that is on its way to the disk must not change, and so would hold up the next write */
    const uint64_t pages = PAGE / (4 * 2);
    if (it->step > pages)
        it->step = it->step / pages * pages;
}

/* The first sample of each file: all of the same instant, all with a number that is a multiple of 4, and all still to come */
static void choose_start(recording *it) {
    stream *streams = it->streams;
    int64_t shift[MOST_RINGS];
    uint64_t place = 0; /* a sample of the first ring. After a unit all comes again */
    for (int fits = 0; !fits; place += fits ? 0 : 4) {
        if (place >= streams[0].unit)
            refuse(it, "these rings have no samples of the same instant");
        fits = 1;
        for (int n = 0; n < it->number; n++) {
            const double exact = (streams[0].config.begin - streams[n].config.begin) * streams[n].config.rate +
                                 (double)(place * streams[n].unit) / (double)streams[0].unit;
            const double whole = nearbyint(exact / 4) * 4;
            fits &= fabs(exact - whole) < 0.01;
            shift[n] = (int64_t)whole;
        }
    }
    int64_t units = 0;
    uint64_t written = 0;
    for (int n = it->number - 1; n >= 0; n--) {
        written = sample_ring_written(streams[n].ring);
        const int64_t missing = (int64_t)written - shift[n], unit = (int64_t)streams[n].unit;
        if (missing > units * unit)
            units = (missing + unit - 1) / unit;
    }
    struct timespec time;
    clock_gettime(CLOCK_REALTIME, &time); /* when so many of the first ring were there */
    for (int n = 0; n < it->number; n++)
        streams[n].first = (uint64_t)(units * (int64_t)streams[n].unit + shift[n]);
    it->utc = (double)time.tv_sec + (double)time.tv_nsec * 1e-9 + (double)(streams[0].first - written) / streams[0].config.rate;
    struct timex clock = {0};
    it->utc_error = adjtimex(&clock) >= 0 && !(clock.status & STA_UNSYNC) ? (double)clock.maxerror * 1e-6 : -1;
}

/* Says how much comes, and ends if there is no room for it. seconds: 0 if nobody knows */
static void check_room(recording *it, double seconds) {
    double rate = 0;
    for (int n = 0; n < it->number; n++)
        rate += it->streams[n].config.rate * it->streams[n].bytes;
    struct statvfs info;
    const int known = fstatvfs(it->directory, &info) == 0 && info.f_blocks;
    const double room = known ? (double)info.f_bavail * (double)info.f_frsize : 0;
    if (known && room < seconds * rate)
        refuse(it, "%.0f s need %.1f GB, and %s has only room for %.1f GB", seconds, seconds * rate / 1e9, it->folder, room / 1e9);
    printf("%.1f MB a second into %s, which has room for ", rate / 1e6, it->folder);
    if (known)
        printf("%.1f minutes\n", room / rate / 60);
    else
        printf("nobody knows how many\n");
}

static void make_files(recording *it) {
    for (int n = 0; n < it->number; n++) {
        stream *to = &it->streams[n];
        to->file = openat(it->directory, to->name, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0644);
        if (to->file < 0)
            refuse(it, "cannot make %s/%s: %s", it->folder, to->name, strerror(errno));
    }
}

/* ------------------------------------------------------------ what is missing ------------------------------------------------------------ */

static void add(gap_list *list, uint64_t first, uint64_t end) {
    list->samples += end - first;
    if (list->number) {
        sample_ring_gap_entry *before = &list->entries[list->number - 1];
        if (before->first + before->count == first) {
            before->count += end - first;
            return;
        }
    }
    if (list->number == list->room) {
        list->room = list->room ? 2 * list->room : 64;
        list->entries = realloc(list->entries, list->room * sizeof *list->entries);
        if (!list->entries) { /* recording.json is right up to the last time that it was written */
            fputs("record_samples: no memory\n", stderr);
            exit(1);
        }
    }
    list->entries[list->number++] = (sample_ring_gap_entry){first, end - first};
}

/* The new gaps of the ring, with the lock. A gap is in the ring's list before anybody can see its zeros as written */
static void take_gaps(stream *from) {
    if (from->ended)
        return;
    const uint64_t gaps = sample_ring_gaps(from->ring, NULL);
    if (gaps - from->looked_at > SAMPLE_RING_GAPS) {
        from->forgotten += gaps - from->looked_at - SAMPLE_RING_GAPS;
        from->looked_at = gaps - SAMPLE_RING_GAPS;
    }
    for (; from->looked_at < gaps; from->looked_at++) {
        sample_ring_gap_entry gap;
        if (!sample_ring_gap(from->ring, from->looked_at, &gap))
            from->forgotten++;
        else if (gap.first + gap.count > from->first)
            add(&from->radio, gap.first > from->first ? gap.first - from->first : 0, gap.first + gap.count - from->first);
    }
}

/* This program was too slow for these samples of the file. What the radio has lost as well is not its fault */
static void add_late(recording *it, stream *to, uint64_t first, uint64_t end) {
    pthread_mutex_lock(&it->lock);
    take_gaps(to);
    for (size_t n = 0; n < to->radio.number && first < end; n++) {
        const sample_ring_gap_entry *gap = &to->radio.entries[n];
        if (gap->first + gap->count <= first)
            continue;
        if (gap->first >= end)
            break;
        if (gap->first > first)
            add(&to->recorder, first, gap->first);
        first = gap->first + gap->count;
    }
    if (first < end)
        add(&to->recorder, first, end);
    pthread_mutex_unlock(&it->lock);
}

/* ------------------------------------------------------------ how it ends ------------------------------------------------------------ */

/* Nothing behind this position gets into the files. The earliest end counts, and none after an error of the files */
static __attribute__((format(printf, 4, 5))) void end_at(recording *it, uint64_t position, int complete, const char *format, ...) {
    pthread_mutex_lock(&it->lock);
    if (!atomic_load(&it->failed) && position < atomic_load(&it->last)) {
        va_list values;
        va_start(values, format);
        vsnprintf(it->reason, sizeof it->reason, format, values);
        va_end(values);
        it->complete = complete;
        atomic_store(&it->last, position);
    }
    pthread_mutex_unlock(&it->lock);
}

/* A file does not take any more. The first problem counts, as the others come from it */
static void cannot_write(recording *it, const char *name) {
    const int problem = errno;
    pthread_mutex_lock(&it->lock);
    if (!atomic_load(&it->failed)) {
        it->complete = 0;
        snprintf(it->reason, sizeof it->reason, "cannot write %s: %s", name, strerror(problem));
        atomic_store(&it->failed, 1);
    }
    pthread_mutex_unlock(&it->lock);
}

/* ------------------------------------------------------------ the thread `copy` ------------------------------------------------------------ */

/* Units that are there in all rings */
static uint64_t available(const recording *it) {
    uint64_t least = UINT64_MAX;
    for (int n = 0; n < it->number; n++) {
        const stream *from = &it->streams[n];
        const uint64_t written = sample_ring_written(from->ring);
        least = smaller(least, written > from->first ? (written - from->first) / from->unit : 0);
    }
    return least;
}

static int put(recording *it, stream *to, const uint8_t *data, uint64_t bytes, uint64_t offset) {
    while (bytes) {
        const ssize_t done = pwrite(to->file, data, bytes, (off_t)offset);
        if (done < 0 && errno == EINTR)
            continue;
        if (done <= 0) {
            errno = done ? errno : ENOSPC;
            cannot_write(it, to->name);
            return 0;
        }
        data += done;
        offset += (uint64_t)done;
        bytes -= (uint64_t)done;
    }
    return 1;
}

/* The upper 8 of 16 bits. The inner loop has a fixed length, so that gcc makes vectors of it with -O2 already */
static void narrow(int8_t *restrict to, const int16_t *restrict from, uint64_t count) {
    enum { BLOCK = 64 };
    for (; count >= BLOCK; count -= BLOCK, to += BLOCK, from += BLOCK)
        for (int n = 0; n < BLOCK; n++)
            to[n] = (int8_t)(from[n] >> 8);
    for (uint64_t n = 0; n < count; n++)
        to[n] = (int8_t)(from[n] >> 8);
}

/* Whether another program has made a new ring in the place of this one. It writes into the same memory, and this ring knows nothing of that */
static int replaced(const stream *from) {
    const ino_t found = inode(from->path);
    return found && found != from->inode;
}

/* Whether another program has begun to use the memory, although there is no new ring yet: usrp_source fills all of it with zeros before it makes its rings.
 * If more samples come into this ring, it was the program that writes them */
static int touched(recording *it, const stream *from) {
    if (it->fills || modified(it) == it->modified)
        return 0;
    it->fills = sample_ring_wait(from->ring, sample_ring_written(from->ring) + 1, ALIVE) == SAMPLE_RING_READY;
    return !it->fills;
}

/* So many units of one ring into its file. 0 if it cannot go on */
static int copy_part(recording *it, stream *from, uint64_t position, uint64_t units, uint8_t *buffer) {
    const uint64_t start = position * from->unit, first = from->first + start, samples = units * from->unit;
    for (uint64_t done = 0, part; done < samples; done += part) {
        part = smaller(samples - done, from->config.repeat);
        const void *place = sample_ring_samples(from->ring, first + done);
        if (from->bytes == 2)
            narrow((int8_t *)buffer + 2 * done, place, 2 * part);
        else
            memcpy(buffer + SAMPLE_BYTES * done, place, part * SAMPLE_BYTES);
    }
    /* Only now it is known if these were the right ones */
    if (!sample_ring_intact(from->ring, first)) {
        uint64_t late = 0, good = samples; /* a sample that was written over, and the first one behind it that was not */
        while (good - late > 1) {
            const uint64_t middle = late + (good - late) / 2;
            *(sample_ring_intact(from->ring, first + middle) ? &good : &late) = middle;
        }
        memset(buffer, 0, good * from->bytes);
        add_late(it, from, start, start + good);
    }
    if (replaced(from) || touched(it, from)) {
        end_at(it, position, 0, "another program has begun to write samples into this memory");
        return 0;
    }
    return put(it, from, buffer, samples * from->bytes, start * from->bytes);
}

/* Goes on with samples that will be there for a while, a quarter of the ring behind the oldest ones. Else it would come too late for a few of
 * them again and again. The files get a hole, which reads as zeros: writing them would take time that is missing already.
 * But it goes no further than all rings have samples: a gap of the radio comes into one ring after the other, and only then it is known who has
 * lost these. Returns the new position, or the old one if there is nothing to leave out */
static uint64_t skip(recording *it, uint64_t position) {
    uint64_t next = position;
    for (int n = 0; n < it->number; n++) {
        const stream *from = &it->streams[n];
        const uint64_t written = sample_ring_written(from->ring), kept = from->first + from->capacity / 4 * 3;
        if (written > kept && (written - kept) / from->unit > next)
            next = (written - kept) / from->unit;
    }
    next = smaller((next + it->step - 1) / it->step, available(it) / it->step) * it->step;
    next = smaller(next, atomic_load(&it->last));
    if (next <= position)
        return position;
    for (int n = 0; n < it->number; n++) {
        stream *to = &it->streams[n];
        const uint8_t zeros[SAMPLE_BYTES] = {0};
        add_late(it, to, position * to->unit, next * to->unit);
        if (!put(it, to, zeros, to->bytes, (next * to->unit - 1) * to->bytes)) /* the last one, so that the file is as long as it should be */
            return position;
    }
    return next;
}

static void *copy(void *argument) {
    static _Alignas(64) uint8_t buffer[MOST_BYTES];
    recording *it = argument;
    for (uint64_t position = 0; !atomic_load(&it->failed);) {
        const uint64_t last = atomic_load(&it->last);
        if (position >= last)
            break;
        /* A whole step, or what is left of one. But what is there does not wait longer than this for the rest: if the program that writes the samples
         * is dead, the next one may write over them */
        uint64_t units = smaller(it->step - position % it->step, last - position);
        int found = SAMPLE_RING_READY;
        for (int n = 0; n < it->number && found == SAMPLE_RING_READY; n++)
            found = sample_ring_wait(it->streams[n].ring, it->streams[n].first + (position + units) * it->streams[n].unit, 0.1);
        const uint64_t there = available(it);
        units = there > position ? smaller(units, there - position) : 0;
        if (!units) {
            if (found == SAMPLE_RING_NO_MORE)
                pause_for(0.01); /* main finds the end */
            continue;
        }
        int ready = 1, late = 0;
        for (int n = 0; n < it->number; n++)
            late |= !sample_ring_intact(it->streams[n].ring, it->streams[n].first + position * it->streams[n].unit);
        const uint64_t next = late ? skip(it, position) : position;
        if (next == position) {
            for (int n = 0; n < it->number && ready; n++)
                ready = copy_part(it, &it->streams[n], position, units, buffer);
            position += units;
        } else {
            position = next;
        }
        if (ready && !atomic_load(&it->failed))
            atomic_store(&it->copied, position);
    }
    /* At once: until all is on the disk, the radio may lose more than the ring can remember */
    pthread_mutex_lock(&it->lock);
    for (int n = 0; n < it->number; n++) {
        take_gaps(&it->streams[n]);
        it->streams[n].ended = 1;
    }
    pthread_mutex_unlock(&it->lock);
    atomic_store(&it->over, 1);
    return NULL;
}

/* ------------------------------------------------------------ the thread `keep` ------------------------------------------------------------ */

/* Of a list as far as it is in the file */
static void describe_gaps(FILE *out, const char *name, const gap_list *list, uint64_t samples) {
    fprintf(out, "\"%s\": [", name);
    for (size_t n = 0; n < list->number && list->entries[n].first < samples; n++) {
        const sample_ring_gap_entry *gap = &list->entries[n];
        fprintf(out, "%s[%" PRIu64 ", %" PRIu64 "]", n ? ", " : "", gap->first, smaller(gap->count, samples - gap->first));
    }
    fputc(']', out);
}

/* recording.json, about what is safe on the disk. Whenever the power goes off, it is either the old one or the new one. -1 with errno */
static int describe(recording *it, const char *state, const char *reason) {
    char *text = NULL, utc[32], clock[256];
    size_t size = 0;
    FILE *out = open_memstream(&text, &size);
    if (!out)
        return -1;
    const time_t seconds = (time_t)floor(it->utc);
    struct tm parts;
    strftime(utc, sizeof utc, "%Y-%m-%dT%H:%M:%S", gmtime_r(&seconds, &parts));
    if (it->utc_error < 0)
        snprintf(clock, sizeof clock, "The clock of the computer. No time server had set it, so nobody knows how wrong it was");
    else
        snprintf(clock, sizeof clock, "The clock of the computer. A time server had set it, and Linux says that it was wrong by no more than %.3f s", it->utc_error);
    fprintf(out, "{\"program\": \"record_samples\",\n \"version\": 1,\n \"state\": \"%s\",\n \"reason\": \"%s\",\n \"seconds\": %.9f,\n", state, reason,
            (double)it->safe * it->unit);
    fprintf(out, " \"utc\": \"%s.%03dZ\",\n \"utc_remark\": \"%s. The time on the way from the radio, some milliseconds, is not taken off\",\n \"files\": [", utc,
            (int)((it->utc - floor(it->utc)) * 1000), clock);
    pthread_mutex_lock(&it->lock);
    for (int n = 0; n < it->number; n++) {
        stream *from = &it->streams[n];
        const uint64_t samples = it->safe * from->unit;
        take_gaps(from);
        fprintf(out, "%s\n  {\"name\": \"%s\", \"format\": \"%s\", \"rate\": %.17g, \"center\": %.17g, \"bits\": %" PRIu32 ", \"begin\": %.17g,\n   \"samples\": %" PRIu64
                     ",\n   ", n ? "," : "", from->name, from->bytes == 2 ? "sc8" : "sc16", from->config.rate, from->config.center, from->config.bits,
                it->streams[0].config.begin + (double)it->streams[0].first / it->streams[0].config.rate, samples);
        describe_gaps(out, "lost_by_radio", &from->radio, samples);
        fprintf(out, ",\n   \"unlisted_gaps_of_radio\": %" PRIu64 ",\n   ", from->forgotten);
        describe_gaps(out, "lost_by_recorder", &from->recorder, samples);
        fputc('}', out);
    }
    pthread_mutex_unlock(&it->lock);
    fputs("]}\n", out);
    if (fclose(out)) {
        free(text);
        return -1;
    }
    int file = openat(it->directory, NEW_DESCRIPTION, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    int good = file >= 0;
    for (size_t done = 0; good && done < size;) {
        const ssize_t part = write(file, text + done, size - done);
        good = part > 0 || (part < 0 && errno == EINTR);
        done += part > 0 ? (size_t)part : 0;
    }
    good = good && fsync(file) == 0;
    int problem = errno;
    if (file >= 0 && close(file) < 0 && good) {
        good = 0;
        problem = errno;
    }
    if (good && renameat(it->directory, NEW_DESCRIPTION, it->directory, DESCRIPTION) < 0) {
        good = 0;
        problem = errno;
    }
    if (good)
        (void)fsync(it->directory); /* the new name. Not every file system can do that */
    else
        unlinkat(it->directory, NEW_DESCRIPTION, 0);
    free(text);
    errno = problem;
    return good ? 0 : -1;
}

/* All that is in the files is on the disk afterwards, or nobody knows what is there of the newest part */
static int settle(recording *it) {
    const uint64_t copied = atomic_load(&it->copied);
    for (int n = 0; n < it->number; n++)
        if (fdatasync(it->streams[n].file) < 0) {
            cannot_write(it, it->streams[n].name);
            return 0;
        }
    it->safe = copied;
    /* Linux would keep it in memory, and take that from other programs. Only what is on the disk can go, so this is the right moment */
    for (int n = 0; n < it->number; n++)
        (void)posix_fadvise(it->streams[n].file, 0, (off_t)(copied * it->streams[n].unit * it->streams[n].bytes), POSIX_FADV_DONTNEED);
    return 1;
}

static void *keep(void *argument) {
    recording *it = argument;
    for (double saved = now(); !atomic_load(&it->over); pause_for(0.1)) {
        for (int n = 0; n < it->number; n++) {
            stream *to = &it->streams[n];
            const uint64_t there = atomic_load(&it->copied) * to->unit * to->bytes;
            if (there - to->started >= EARLY) {
                (void)sync_file_range(to->file, (off_t)to->started, (off_t)(there - to->started), SYNC_FILE_RANGE_WRITE);
                to->started = there;
            }
        }
        if (now() - saved < SAVE)
            continue;
        if (!settle(it))
            break;
        if (describe(it, "running", "") < 0) {
            cannot_write(it, DESCRIPTION);
            break;
        }
        saved = now();
    }
    return NULL;
}

/* ------------------------------------------------------------ main ------------------------------------------------------------ */

typedef struct {
    double radio, recorder; /* seconds, of the ring that has lost most */
    size_t gaps;
    uint64_t forgotten;
} losses;

/* How many entries begin before this sample of the file. samples: that are missing before it */
static size_t count_gaps(const gap_list *list, uint64_t end, uint64_t *samples) {
    size_t number = list->number;
    *samples = list->samples;
    for (; number && list->entries[number - 1].first >= end; number--)
        *samples -= list->entries[number - 1].count;
    if (number && list->entries[number - 1].first + list->entries[number - 1].count > end)
        *samples -= list->entries[number - 1].first + list->entries[number - 1].count - end;
    return number;
}

/* Samples that nobody can copy any more, although the thread `copy` cannot say so as long as the files hold it up. What it has in its hands is no more
 * than a step behind `copied`. there: units that were in the ring before that */
static uint64_t count_gone(const recording *it, const stream *from, uint64_t copied, uint64_t there) {
    const uint64_t first = (copied + it->step) * from->unit, written = there * from->unit;
    const uint64_t end = written > from->capacity ? smaller(written - from->capacity, smaller(there, atomic_load(&it->last)) * from->unit) : 0;
    uint64_t before, all;
    if (end <= first)
        return 0;
    count_gaps(&from->radio, first, &before);
    count_gaps(&from->radio, end, &all);
    return end - first - (all - before);
}

/* In so many units of the files, and in what comes behind them if there are so many units in the rings */
static losses count_losses(recording *it, uint64_t units, uint64_t there) {
    losses result = {0, 0, 0, 0};
    pthread_mutex_lock(&it->lock);
    for (int n = 0; n < it->number; n++) {
        stream *from = &it->streams[n];
        uint64_t radio, recorder;
        take_gaps(from);
        const size_t gaps = count_gaps(&from->radio, units * from->unit, &radio);
        count_gaps(&from->recorder, units * from->unit, &recorder);
        recorder += count_gone(it, from, units, there);
        result.radio = fmax(result.radio, (double)radio / from->config.rate);
        result.recorder = fmax(result.recorder, (double)recorder / from->config.rate);
        result.gaps = gaps > result.gaps ? gaps : result.gaps;
        result.forgotten = from->forgotten > result.forgotten ? from->forgotten : result.forgotten;
    }
    pthread_mutex_unlock(&it->lock);
    return result;
}

/* Until the thread `copy` has ended */
static void watch(recording *it, int limited, double silence, double report) {
    const double begin = now();
    double reach = INFINITY, changed = begin, next = begin + report, told = 0, told_at = -INFINITY, behind = 0;
    uint64_t newest = 0;
    for (int n = 0; n < it->number; n++)
        reach = fmin(reach, (double)it->streams[n].capacity / it->streams[n].config.rate);
    for (; !atomic_load(&it->over); pause_for(0.05)) {
        sample_ring_state state = SAMPLE_RING_RUNS;
        for (int n = 0; n < it->number; n++) { /* first the state: what was written before the end is there then */
            const sample_ring_state found = sample_ring_ended(it->streams[n].ring);
            state = found > state ? found : state;
        }
        const uint64_t there = available(it), copied = atomic_load(&it->copied);
        const double time = now();
        if (there != newest) {
            newest = there;
            changed = time;
        }
        if (stop)
            end_at(it, there, !limited, "stopped by a signal");
        else if (state != SAMPLE_RING_RUNS)
            end_at(it, there, !limited && state == SAMPLE_RING_ENDED, "the program that writes the samples has ended%s",
                   state == SAMPLE_RING_ENDED ? "" : " with an error");
        else if (time - changed > silence)
            end_at(it, there, 0, "no new samples for %.1f s", silence);
        behind = fmax(behind, there > copied ? (double)(there - copied) * it->unit : 0);
        const losses lost = count_losses(it, copied, there);
        if (lost.recorder > told && time - told_at >= 1) {
            fprintf(stderr, "record_samples: LOST %.3f s OF SAMPLES, now %.3f s in all: %s does not take them as fast as they come\n", lost.recorder - told,
                    lost.recorder, it->folder);
            told = lost.recorder;
            told_at = time;
        }
        if (time < next)
            continue;
        next += report * ceil((time - next) / report + 1e-9);
        printf("%.0f s: up to %.2f s behind, and the rings hold %.1f s; lost by the radio %.4f s in %zu gaps, by the recorder %.4f s\n",
               (double)copied * it->unit, behind, reach, lost.radio, lost.gaps, lost.recorder);
        behind = 0; /* the most since the line before */
    }
}

static void cut(const recording *it) {
    for (int n = 0; n < it->number; n++) {
        const stream *to = &it->streams[n];
        /* If that does not work the file is longer than recording.json says, which counts */
        if (ftruncate(to->file, (off_t)(it->safe * to->unit * to->bytes)) == 0)
            (void)fdatasync(to->file);
    }
}

/* The last recording.json, for files of the same length. 0 if there is none */
static int finish(recording *it) {
    if (!atomic_load(&it->failed))
        settle(it);
    /* After an error only what was on the disk before is sure: a file server may say much later that it has not taken something */
    cut(it);
    for (int tries = 0; describe(it, it->complete ? "complete" : "stopped", it->reason) < 0; tries++) {
        if ((errno != ENOSPC && errno != EDQUOT) || tries == 40) {
            fprintf(stderr, "record_samples: cannot write %s/%s: %s\n", it->folder, DESCRIPTION, strerror(errno));
            return 0;
        }
        /* A little less of the samples makes room for it. It may take the file system a moment to give that */
        const uint64_t part = (uint64_t)(0.05 / it->unit) + 1;
        cannot_write(it, DESCRIPTION);
        it->safe -= smaller(part, it->safe);
        cut(it);
        pause_for(0.25);
    }
    return 1;
}

int main(int argc, char **argv) {
    static const struct option options[] = {{"memory", 1, 0, 'm'}, {"seconds", 1, 0, 's'}, {"format", 1, 0, 'f'}, {"silence", 1, 0, 'S'},
                                            {"report", 1, 0, 'r'}, {"help", 0, 0, 'h'},    {0, 0, 0, 0}};
    static recording it = {.directory = -1, .memory = -1, .lock = PTHREAD_MUTEX_INITIALIZER, .complete = 1};
    const char *memory_path = NULL;
    double seconds = 0, silence = 3, report = 10;
    uint32_t format = 0;
    for (int option; (option = getopt_long(argc, argv, "", options, NULL)) != -1;) {
        switch (option) {
        case 'm': memory_path = optarg; break;
        case 's': seconds = number(optarg, "seconds"); break;
        case 'f':
            format = !strcmp(optarg, "sc8") ? 2 : !strcmp(optarg, "sc16") ? SAMPLE_BYTES : 0;
            if (!format)
                usage(2);
            break;
        case 'S': silence = number(optarg, "silence"); break;
        case 'r': report = number(optarg, "report"); break;
        case 'h': usage(0);
        default: usage(2);
        }
    }
    it.number = argc - optind - 1;
    if (!memory_path || it.number < 1 || it.number > MOST_RINGS)
        usage(2);
    it.folder = argv[optind];
    for (int n = 0; n < it.number; n++) {
        it.streams[n].path = argv[optind + 1 + n];
        it.streams[n].file = -1;
    }
    setvbuf(stdout, NULL, _IOLBF, 0);

    /* The second signal of a kind ends it at once. A recording also ends well when the terminal goes away, but nohup is stronger */
    const struct sigaction action = {.sa_handler = on_signal, .sa_flags = (int)SA_RESETHAND}, ignore = {.sa_handler = SIG_IGN};
    struct sigaction before;
    sigaction(SIGINT, &action, NULL);
    sigaction(SIGTERM, &action, NULL);
    if (sigaction(SIGHUP, NULL, &before) == 0 && before.sa_handler != SIG_IGN)
        sigaction(SIGHUP, &action, NULL);
    sigaction(SIGPIPE, &ignore, NULL); /* nobody reads the lines any more */
    sigaction(SIGXFSZ, &ignore, NULL); /* a file that is too large is an error like others */

    take_folder(&it);
    sample_memory memory;
    wait_for_rings(&it, memory_path, &memory);
    plan(&it, format);
    check_room(&it, seconds);
    make_files(&it);
    choose_start(&it);
    count_losses(&it, 0, 0); /* a gap of now may reach into the recording */
    for (int n = 0; n < it.number; n++)
        it.streams[n].forgotten = 0; /* older ones do not matter */
    atomic_store(&it.last, UINT64_MAX);
    if (seconds > 0)
        end_at(&it, (uint64_t)llround(fmax(seconds / it.unit, 1)), 1, "the time is over");
    if (describe(&it, "running", "") < 0)
        refuse(&it, "cannot write %s/%s: %s", it.folder, DESCRIPTION, strerror(errno));

    pthread_t copier, keeper;
    sigset_t all, old;
    sigfillset(&all);
    pthread_sigmask(SIG_SETMASK, &all, &old); /* signals go to main */
    const int problem = pthread_create(&copier, NULL, copy, &it) || pthread_create(&keeper, NULL, keep, &it);
    pthread_sigmask(SIG_SETMASK, &old, NULL);
    if (problem) {
        fputs("record_samples: cannot make a thread\n", stderr);
        return 1; /* recording.json says that nothing was recorded */
    }
    watch(&it, seconds > 0, silence, report);
    pthread_join(copier, NULL);
    pthread_join(keeper, NULL);
    const int written = finish(&it);

    const losses lost = count_losses(&it, it.safe, 0);
    printf("%.3f s in %s; lost by the radio %.4f s in %zu gaps, by the recorder %.4f s\n", (double)it.safe * it.unit, it.folder, lost.radio, lost.gaps,
           lost.recorder);
    if (lost.forgotten)
        fprintf(stderr, "record_samples: the places of %" PRIu64 " more gaps of the radio are not known\n", lost.forgotten);
    if (lost.recorder > 0)
        fprintf(stderr, "record_samples: %.3f s OF SAMPLES ARE MISSING, because %s did not take them as fast as they came\n", lost.recorder, it.folder);
    if (!it.complete)
        fprintf(stderr, "record_samples: stopped early: %s\n", it.reason);
    return !written || !it.complete ? 1 : lost.recorder > 0 || lost.forgotten ? 3 : 0;
}
