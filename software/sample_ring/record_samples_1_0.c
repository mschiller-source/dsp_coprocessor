/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Records the samples of one or more rings into files, all from the same instant on. See usage(), sample_ring_1_0.h and docs/live_samples.md
 *
 * Several threads, so that a disk or a file server that is slow for a while holds up as little as possible:
 *
 *     main    looks after the rings: what the radio has lost, if new samples still come, and when it is over. It never waits for the files
 *     take    takes the samples out of the rings into the buffer, in the format of the files. When that is full it waits, and the rings are a second one
 *     store   writes the buffer into the files. It waits when they take no more
 *     keep    gets what is in the files onto the disk and its memory back, and then writes into recording.json how much that is
 *     ask     only with --control: what the program with the radio says: about the correction of its clock, and more
 *
 * All files go on by steps of the same time. It is counted in the units of ring_reader_1_0.h, from the beginning of the files on.
 */
#define _GNU_SOURCE

#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <inttypes.h>
#include <math.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/timex.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#include "ring_reader_1_0.h"

enum {
    MOST_BYTES = 1 << 18, /* of a file in one step. It fits into the cache of a small processor */
    MOST_STEPS = 16,      /* in one write, if there is much to catch up with */
    MOST_PIECES = 1024,   /* of the buffer. More than one only if samples are missing between them, or at its end */
    PAGE = 4096,
    EARLY = 1 << 22,      /* bytes that a file gets until they are sent on their way to the disk */
    MOST_ANSWERS = 1024,  /* about the correction, one a second, that wait until the files are that far too */
};
_Static_assert(sizeof(off_t) == 8, "a recording has more than 2 GB");
static const double SAVE = 2.0;   /* seconds from one recording.json to the next */
static const double BUFFER = 256; /* MB, if nobody says how much. But no more than a third of the memory that is available */
static const double SHARE = 0.75; /* of the memory that is available: more than that the buffer never gets */
static const double ASK = 1.0;    /* seconds from one question to the program with the radio to the next, and for its answer */
static const double NEAR = 0.05;  /* ppm: so near to what GPS says, the correction has arrived. usrp_source takes the same number: correction::far */
enum { ANTENNA = 20 };            /* letters that the name of an antenna can have, as in usrp_source --connected */
static const char DESCRIPTION[] = "recording.json", NEW_DESCRIPTION[] = "recording.json.new";

typedef struct {
    sample_ring_gap_entry *entries; /* in the order of their samples, which are those of the file */
    size_t number, room;
    uint64_t samples;               /* in all of them */
} gap_list;

typedef struct {
    const sample_ring *ring;
    sample_ring_config config;
    uint64_t capacity, unit, first; /* samples. first: of the ring, with which the file begins */
    uint32_t bytes;                 /* of a sample in the file */
    char name[32];                  /* of the file */
    int file;
    uint64_t started;               /* bytes of the file that are on their way to the disk */
    gap_reader gaps;                /* of the ring */
    int ended;                      /* all gaps in the file are in the list, and new ones are behind its end */
    gap_list radio, recorder;       /* what is missing, and who has lost it */
    uint8_t *buffer;                /* its part of the buffer */
} stream;

/* Units that follow each other in the files and in the buffer */
typedef struct {
    uint64_t position, place, units; /* place: from the beginning of the buffer */
} piece;

/* What the program with the radio has said about the correction of its clock, about power saving in its FPGA, and about the antenna */
typedef struct {
    uint64_t units;                  /* that were there when the answer had come. If there are more in the files, it was about these samples */
    const char *mode;                /* off, gps or fixed */
    double ppm;                      /* that were in use, if it is not off */
    int unsettled;                     /* with gps: it was not there yet, or GPS had not measured anything. Also if that is only true for an answer before */
    int power_saving;                /* 1: on, 0: off, -1: this program is older than that */
    char antenna[ANTENNA + 1];       /* the name of the one at the connector of these rings, or "" */
} correction;

typedef struct {
    ring_set rings;
    stream streams[MOST_RINGS];
    int number;
    const char *folder;
    int directory, made_folder, made_description;
    uint32_t connector;             /* of all rings, or 0. The program with the radio is not asked for it: it may use the next one already */
    double unit;                    /* seconds */
    uint64_t step;                  /* units */
    double utc;                     /* of the first sample, by the clock of this computer */
    double utc_error;               /* seconds, or -1 if nobody knows */
    _Atomic uint64_t last;          /* units: where it ends */
    _Atomic uint64_t taken;         /* units that are out of the rings: in the buffer, in the files, or lost */
    _Atomic uint64_t copied;        /* units that are in all files */
    uint64_t safe;                  /* units that are on the disk. Of the thread `keep`, and of main after its end */
    _Atomic int failed, over;       /* the files do not work any more; the thread `store` has ended */
    double spare;                   /* bytes that stay free on the disk */
    _Atomic int full;               /* there is no more than that */
    uint64_t room;                  /* units that fit into the buffer */
    int locked;                     /* Linux never swaps the buffer out */
    pthread_mutex_t lock;           /* for the lists, and for all below */
    pthread_cond_t changed;         /* there is more in the buffer, or more room in it, or it is over */
    piece pieces[MOST_PIECES];      /* what is in the buffer, the oldest first: a ring too */
    size_t first_piece, number_of_pieces;
    uint64_t held, end;             /* units: in all pieces, and the place behind the last one */
    int all_taken;                  /* the thread `take` has ended */
    int complete;
    char reason[256];               /* why it ends at `last`, or why the files do not work any more */
    const char *control;            /* the socket of the program with the radio, or NULL */
    correction first_said;          /* mode: NULL if there was no answer yet */
    correction said[MOST_ANSWERS];  /* the oldest first. Those that nobody needs any more are not there */
    size_t answers;
} recording;

static volatile sig_atomic_t stop;
static pid_t parent; /* 0 if it does not matter which program has started this one */

static void on_signal(int number) {
    (void)number;
    stop = 1;
}

/* A signal, or --parent. PR_SET_PDEATHSIG would be no help: when a program with threads is killed it can send its signal once for each of them, and the
 * second one ends this program at once */
static int has_to_stop(void) {
    if (parent && getppid() != parent)
        stop = 1;
    return stop;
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
          "  --buffer MB        memory between the rings and the files, for the time in which a file server takes nothing. It is taken at the start.\n"
          "                     256 if not given, but at most a third of what is available. 0: as little as possible.\n"
          "                     It never gets more than three quarters of what is available\n"
          "  --silence S        seconds without new samples, after which the program that writes them counts as dead: 3 if not given\n"
          "  --report S         seconds from one line on the screen to the next: 10 if not given\n"
          "  --keep BYTES       ends when no more than that is free on the disk, also if other programs have filled it\n"
          "  --parent PID       ends as with SIGINT when the program that has started this one, with this process ID, has ended or was killed\n"
          "  --control PATH     the socket of the program that writes these rings, usrp_source --control. Then recording.json also says if the clock\n"
          "                     of the samples was corrected, if the FPGA of the radio was saving power, and the name of the antenna\n"
          "\n"
          "It ends with 0 if the recording is complete, with 3 if it is, but this program was too slow for some of the samples or to note all\n"
          "that the radio has lost, and with 1 if it has stopped early or could not begin.\n",
          code ? stderr : stdout);
    exit(code);
}

static double number(const char *text, const char *option) {
    char *end;
    const double value = strtod(text, &end);
    const int zero = !strcmp(option, "buffer"); /* only this one may also be 0 */
    if (end == text || *end || !isfinite(value) || value < 0 || (value == 0 && !zero)) {
        fprintf(stderr, "record_samples: %s is no number %s for --%s\n", text, zero ? "from 0 on" : "above 0", option);
        exit(2);
    }
    return value;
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

static void wait_for_rings(recording *it, const char *memory) {
    char problem[1024], said[1024] = "";
    while (!ring_set_open(&it->rings, memory, problem, sizeof problem)) {
        if (strcmp(problem, said))
            printf("waiting for samples: %s\n", problem);
        snprintf(said, sizeof said, "%s", problem);
        if (!has_to_stop())
            pause_for(0.2);
        if (has_to_stop())
            refuse(it, "stopped before there were samples");
    }
}

/* Of all files together */
static uint64_t unit_bytes(const recording *it) {
    uint64_t bytes = 0;
    for (int n = 0; n < it->number; n++)
        bytes += it->streams[n].unit * it->streams[n].bytes;
    return bytes;
}

/* What a file has, and how all of them go on together. format: bytes of a sample, or 0 to choose */
static void plan(recording *it, uint32_t format) {
    char problem[1024];
    if (!ring_set_align(&it->rings, problem, sizeof problem))
        refuse(it, "%s", problem);
    it->unit = it->rings.unit;
    it->step = UINT64_MAX;
    it->connector = it->rings.rings[0].config.connector;
    for (int n = 0; n < it->number; n++) {
        const ring_reader *ring = &it->rings.rings[n];
        stream *from = &it->streams[n];
        from->ring = ring->ring;
        from->config = ring->config;
        it->connector = from->config.connector == it->connector ? it->connector : 0;
        from->capacity = ring->capacity;
        from->unit = ring->unit;
        from->bytes = format ? format : from->config.bits <= 8 ? 2 : SAMPLE_BYTES;
        snprintf(from->name, sizeof from->name, "samples-%d.%s", n, from->bytes == 2 ? "sc8" : "sc16");
        it->step = smaller(it->step, smaller(MOST_BYTES / from->bytes, from->capacity / 8) / from->unit);
    }
    if (!it->step)
        refuse(it, "the rates of these rings have no short time in common that is a whole number of samples in each");
    /* In whole pages: a page that is on its way to the disk must not change, and so would hold up the next write */
    const uint64_t pages = PAGE / (4 * 2);
    if (it->step > pages)
        it->step = it->step / pages * pages;
}

/* What /proc/meminfo says, in MB. name: of its line. unknown: kB, if there is no such line */
static double memory_info(const char *name, double unknown) {
    double kilobytes = unknown;
    char line[256];
    FILE *file = fopen("/proc/meminfo", "re");
    while (file && fgets(line, sizeof line, file))
        if (!strncmp(line, name, strlen(name)))
            kilobytes = strtod(line + strlen(name), NULL);
    if (file)
        fclose(file);
    return kilobytes * 1024 / 1e6;
}

/* MB that programs can still get. Linux before 3.14 does not say it, and then it is more than any computer has */
static double available_memory(void) {
    return memory_info("MemAvailable:", 1e15);
}

/* Linux needs some memory too, for what is on its way to the files. If that is missing it ends a program in the middle, maybe the one with the radio */
static void check_memory(recording *it, double megabytes) {
    const double available = available_memory();
    if (megabytes > SHARE * available)
        refuse(it, "a buffer of %.0f MB is too much: of the %.0f MB of memory that are available it can have %.0f. Give less with --buffer", megabytes,
               available, floor(SHARE * available));
}

/* megabytes: or less than 0 to choose. It takes all of the memory now, so that none can be missing later */
static void make_buffer(recording *it, double megabytes) {
    const double unit = (double)unit_bytes(it) / 1e6, step = (double)it->step * unit;
    const double steps = fmax(floor((megabytes < 0 ? fmin(BUFFER, available_memory() / 3) : megabytes) / step), 1);
    check_memory(it, steps * step);
    it->room = (uint64_t)steps * it->step;
    const size_t bytes = it->room * unit_bytes(it);
    uint8_t *data = mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (data == MAP_FAILED)
        refuse(it, "cannot get %.0f MB of memory for the buffer: %s", steps * step, strerror(errno));
    for (size_t n = 0; n < bytes; n += PAGE)
        data[n] = 0;
    it->locked = mlock(data, bytes) == 0; /* most of it is not used for a long time, and that is what Linux swaps out first. Not every user may do this */
    for (int n = 0; n < it->number; n++) {
        it->streams[n].buffer = data;
        data += it->room * it->streams[n].unit * it->streams[n].bytes;
    }
}

/* The first sample of each file: all of the same instant, all with a number that is a multiple of 4, and all still to come */
static void choose_start(recording *it) {
    uint64_t written;
    const uint64_t units = ring_set_start(&it->rings, &written);
    struct timespec time;
    clock_gettime(CLOCK_REALTIME, &time); /* when so many of the first ring were there */
    for (int n = 0; n < it->number; n++) {
        ring_reader *ring = &it->rings.rings[n];
        ring->origin += (int64_t)(units * ring->unit); /* so that units count from the beginning of the files on */
        it->streams[n].first = (uint64_t)ring->origin;
    }
    it->utc = (double)time.tv_sec + (double)time.tv_nsec * 1e-9 + (double)(it->streams[0].first - written) / it->streams[0].config.rate;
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
    const double room = known ? fmax(0, (double)info.f_bavail * (double)info.f_frsize - it->spare) : 0;
    if (known && room < fmax(1, seconds * rate))
        refuse(it, "%.0f s need %.1f GB, and %s has only room for %.1f GB", seconds, seconds * rate / 1e9, it->folder, room / 1e9);
    printf("%.1f MB a second into %s, which has room for ", rate / 1e6, it->folder);
    if (known)
        printf("%.1f minutes", room / rate / 60);
    else
        printf("nobody knows how many");
    printf(". The buffer has %.1f MB, for %.2f s\n", (double)(it->room * unit_bytes(it)) / 1e6, (double)it->room * it->unit);
    if (!it->locked && memory_info("SwapTotal:", 0) > 0)
        printf("Linux can swap the buffer out, and then it is slow when it is needed. This user may not lock so much memory: see ulimit -l\n");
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
    for (sample_ring_gap_entry gap; ring_next_gap(from->ring, &from->gaps, &gap);)
        if (gap.first + gap.count > from->first)
            add(&from->radio, gap.first > from->first ? gap.first - from->first : 0, gap.first + gap.count - from->first);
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
        pthread_cond_broadcast(&it->changed);
    }
    pthread_mutex_unlock(&it->lock);
}

/* ------------------------------------------------------------ the thread `ask` ------------------------------------------------------------ */

/* The answer of the program with the radio to `state`. 0 if there is none in time: a program that hangs must not hold up the end of a recording */
static int get_state(const recording *it, char *answer, size_t size) {
    struct sockaddr_un address = {.sun_family = AF_UNIX};
    const int whole = snprintf(address.sun_path, sizeof address.sun_path, "%s", it->control) < (int)sizeof address.sun_path;
    const int link = whole ? socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0) : -1;
    if (link < 0)
        return 0;
    const double end = now() + ASK;
    size_t length = 0;
    char *last = NULL;
    int good = connect(link, (const struct sockaddr *)&address, sizeof address) == 0 && send(link, "state\n", 6, MSG_NOSIGNAL) == 6;
    while (good && !last) {
        struct pollfd place = {link, POLLIN, 0};
        if (poll(&place, 1, 50) > 0) {
            const ssize_t part = recv(link, answer + length, size - length, 0);
            good = part > 0; /* also if there is no more room */
            last = good ? memchr(answer + length, '\n', (size_t)part) : NULL;
            length += good ? (size_t)part : 0;
        } else {
            good = now() < end && !atomic_load(&it->over);
        }
    }
    close(link);
    if (last)
        *last = 0;
    return last != NULL;
}

/* NAN if this is no number */
static double ppm_in(const char *text) {
    char *end = NULL;
    const double value = strtod(text, &end);
    return end != text && !*end && fabs(value) < 1000 ? value + 0.0 : NAN; /* so that it is never -0 */
}

/* The name of the antenna at this connector, or "". list: such as A-RX2:GNSS:30,B-RX2:900_MHz, where 30 is a gain. It is written over */
static void find_antenna(char *list, const char *connector, char name[ANTENNA + 1]) {
    char *rest = NULL;
    const size_t length = strlen(connector);
    name[0] = 0;
    for (const char *entry = strtok_r(list, ",", &rest); entry; entry = strtok_r(NULL, ",", &rest)) {
        if (strncmp(entry, connector, length) || entry[length] != ':')
            continue;
        const char *from = entry + length + 1;
        const size_t letters = strspn(from, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789.-_"); /* so it can be in recording.json as it is */
        if (letters <= ANTENNA && (!from[letters] || from[letters] == ':'))
            snprintf(name, ANTENNA + 1, "%.*s", (int)letters, from);
        return;
    }
}

/* 0 if nobody knows: no program answers, or it is older than the word `correct` */
static int ask_for_correction(const recording *it, correction *said) {
    char answer[4096], *rest = NULL, *connected = NULL;
    const char *mode = "", *correct = "", *ppm = "", *gear = "", *measured = "", *power_saving = "";
    if (!get_state(it, answer, sizeof answer))
        return 0;
    char *word = strtok_r(answer, " \r", &rest);
    if (!word || strcmp(word, "ok"))
        return 0;
    while ((word = strtok_r(NULL, " \r", &rest))) {
        if (!strncmp(word, "mode=", 5))
            mode = word + 5;
        else if (!strncmp(word, "correct=", 8))
            correct = word + 8;
        else if (!strncmp(word, "ppm=", 4))
            ppm = word + 4;
        else if (!strncmp(word, "gear=", 5))
            gear = word + 5;
        else if (!strncmp(word, "known_ppm=", 10))
            measured = word + 10;
        else if (!strncmp(word, "power_saving=", 13))
            power_saving = word + 13;
        else if (!strncmp(word, "connected=", 10))
            connected = word + 10;
    }
    said->ppm = ppm_in(ppm);
    const int known = !isnan(said->ppm);
    if (!strcmp(correct, "off") || (*correct && !strcmp(mode, "wide"))) /* The wide stream is never corrected. What else is said is for later then */
        said->mode = "off";
    else if (known && !strcmp(correct, "gps"))
        said->mode = "gps";
    else if (known && !strcmp(correct, "fixed"))
        said->mode = "fixed";
    else
        return 0;
    /* In the fast gear it is on its way to the value. But if there are no more pulses then, as in a tunnel, it stays in this gear when it is there */
    said->unsettled = !strcmp(said->mode, "gps") && !strcmp(gear, "fast") && !(fabs(said->ppm - ppm_in(measured)) <= NEAR);
    said->power_saving = !*power_saving ? -1 : !strcmp(power_saving, "on");
    const char *connector = sample_ring_connector_name(it->connector);
    if (connected && connector)
        find_antenna(connected, connector, said->antenna);
    return 1;
}

static void note(recording *it, correction said) {
    pthread_mutex_lock(&it->lock);
    said.unsettled |= it->answers && it->said[it->answers - 1].unsettled;
    if (!it->first_said.mode)
        it->first_said = said;
    if (it->answers < MOST_ANSWERS)
        it->said[it->answers++] = said;
    pthread_mutex_unlock(&it->lock);
}

static void *ask(void *argument) {
    recording *it = argument;
    for (double next = now() + ASK; !atomic_load(&it->over); pause_for(0.05)) {
        correction said = {.units = 0};
        if (now() < next)
            continue;
        next = now() + ASK;
        if (ask_for_correction(it, &said)) {
            said.units = ring_set_available(&it->rings);
            note(it, said);
        }
    }
    return NULL;
}

/* What was said last before the end of so many units of the files, with the lock. NULL if nobody knows. An answer counts as soon as there is a sample behind it:
 * after other settings, or a new start of the program, it is about new rings, and these here get no more samples */
static const correction *last_said(const recording *it, uint64_t units) {
    size_t number = it->answers;
    while (number && it->said[number - 1].units >= units)
        number--;
    return number ? &it->said[number - 1] : NULL;
}

/* What recording.json does not need any more, now that it is on the disk for so many units. Before that the files can still get shorter */
static void forget_answers(recording *it, uint64_t units) {
    pthread_mutex_lock(&it->lock);
    const correction *last = last_said(it, units);
    if (last) {
        it->answers -= (size_t)(last - it->said);
        memmove(it->said, last, it->answers * sizeof *last);
    }
    pthread_mutex_unlock(&it->lock);
}

/* For a line on the screen, behind the rest. Nothing if nobody knows */
static void print_correction(recording *it, uint64_t units) {
    pthread_mutex_lock(&it->lock);
    const correction first = it->first_said, *last = last_said(it, units);
    const double ppm = last ? last->ppm : 0;
    const int unsettled = last && last->unsettled;
    pthread_mutex_unlock(&it->lock);
    if (last)
        printf("; clock correction %s", first.mode);
    if (last && strcmp(first.mode, "off"))
        printf(", %.10g to %.10g ppm%s", first.ppm, ppm, unsettled ? ", not settled" : "");
    putchar('\n');
}

/* ------------------------------------------------------------ the thread `take` ------------------------------------------------------------ */

/* Waits until so many units fit into the buffer, and returns how many of them fit in one piece, and its place. 0 if the files do not work any more */
static uint64_t find_room(recording *it, uint64_t units, uint64_t *place) {
    pthread_mutex_lock(&it->lock);
    while (!atomic_load(&it->failed) && (it->room - it->held < units || it->number_of_pieces == MOST_PIECES))
        pthread_cond_wait(&it->changed, &it->lock);
    if (!it->held)
        it->end = 0; /* its beginning is still in the cache of the processor, and the rest is not. So nearly all goes through a small part of it */
    *place = it->end;
    units = atomic_load(&it->failed) ? 0 : smaller(units, it->room - it->end);
    pthread_mutex_unlock(&it->lock);
    return units;
}

/* These are in the buffer now */
static void hand_over(recording *it, piece added) {
    pthread_mutex_lock(&it->lock);
    piece *last = &it->pieces[(it->first_piece + it->number_of_pieces + MOST_PIECES - 1) % MOST_PIECES];
    if (it->number_of_pieces && last->position + last->units == added.position && last->place + last->units == added.place)
        last->units += added.units;
    else
        it->pieces[(it->first_piece + it->number_of_pieces++) % MOST_PIECES] = added;
    it->held += added.units;
    it->end = (added.place + added.units) % it->room;
    pthread_mutex_unlock(&it->lock);
    pthread_cond_broadcast(&it->changed); /* not before: the other thread would run into the lock */
}

/* So much of a ring into its part of the buffer. 0 if it cannot go on */
static int take_part(recording *it, int ring, piece part) {
    stream *from = &it->streams[ring];
    const uint64_t start = part.position * from->unit, samples = part.units * from->unit;
    uint8_t *to = from->buffer + part.place * from->unit * from->bytes;
    const uint64_t late = ring_copy(from->ring, from->first + start, samples, from->bytes, to);
    if (late) {
        memset(to, 0, late * from->bytes);
        add_late(it, from, start, start + late);
    }
    if (ring_set_over(&it->rings, ring)) {
        end_at(it, part.position, 0, "another program has begun to write samples into this memory");
        return 0;
    }
    return 1;
}

/* Goes on with samples that will be there for a while. The files get a hole, which reads as zeros: writing them would take time that is missing already.
 * Returns the new position, or the old one if there is nothing to leave out */
static uint64_t skip(recording *it, uint64_t position) {
    uint64_t next = ring_set_landing(&it->rings);
    next = smaller((next + it->step - 1) / it->step, ring_set_available(&it->rings) / it->step) * it->step;
    next = smaller(next, atomic_load(&it->last));
    if (next <= position)
        return position;
    for (int n = 0; n < it->number; n++)
        add_late(it, &it->streams[n], position * it->streams[n].unit, next * it->streams[n].unit);
    return next;
}

static void *take(void *argument) {
    recording *it = argument;
    for (uint64_t position = 0; !atomic_load(&it->failed); atomic_store(&it->taken, position)) {
        const uint64_t last = atomic_load(&it->last);
        if (position >= last)
            break;
        /* A whole step, or what is left of one. But what is there does not wait longer than this for the rest: if the program that writes the samples
         * is dead, the next one may write over them */
        uint64_t units = smaller(it->step - position % it->step, last - position);
        int found = SAMPLE_RING_READY;
        for (int n = 0; n < it->number && found == SAMPLE_RING_READY; n++)
            found = sample_ring_wait(it->streams[n].ring, it->streams[n].first + (position + units) * it->streams[n].unit, 0.1);
        const uint64_t there = ring_set_available(&it->rings);
        units = there > position ? smaller(units, there - position) : 0;
        if (!units) {
            if (found == SAMPLE_RING_NO_MORE)
                pause_for(0.01); /* main finds the end */
            continue;
        }
        piece part = {.position = position};
        part.units = find_room(it, units, &part.place); /* this can take long, so only then: are the samples still there? */
        if (!part.units)
            break;
        int ready = 1, late = 0;
        for (int n = 0; n < it->number; n++)
            late |= !sample_ring_intact(it->streams[n].ring, it->streams[n].first + position * it->streams[n].unit);
        const uint64_t next = late ? skip(it, position) : position;
        if (next != position) {
            position = next;
            continue;
        }
        for (int n = 0; n < it->number && ready; n++)
            ready = take_part(it, n, part);
        if (ready) {
            hand_over(it, part);
            position += part.units;
        }
    }
    /* At once: until all is on the disk, the radio may lose more than the ring can remember */
    pthread_mutex_lock(&it->lock);
    for (int n = 0; n < it->number; n++) {
        take_gaps(&it->streams[n]);
        it->streams[n].ended = 1;
    }
    it->all_taken = 1;
    pthread_cond_broadcast(&it->changed);
    pthread_mutex_unlock(&it->lock);
    return NULL;
}

/* ------------------------------------------------------------ the thread `store` ------------------------------------------------------------ */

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

/* Waits for the oldest units in the buffer, and returns how many of them to write at once: up to `most`. They stay there until they are in the files.
 * 0 if there will be no more */
static uint64_t find_oldest(recording *it, uint64_t most, piece *part) {
    pthread_mutex_lock(&it->lock);
    while (!it->number_of_pieces && !it->all_taken && !atomic_load(&it->failed))
        pthread_cond_wait(&it->changed, &it->lock);
    *part = it->pieces[it->first_piece];
    part->units = it->number_of_pieces && !atomic_load(&it->failed) ? smaller(part->units, most - part->position % most) : 0;
    pthread_mutex_unlock(&it->lock);
    return part->units;
}

static void give_back(recording *it, uint64_t units) {
    pthread_mutex_lock(&it->lock);
    piece *oldest = &it->pieces[it->first_piece];
    oldest->position += units;
    oldest->place += units;
    oldest->units -= units;
    if (!oldest->units) {
        it->first_piece = (it->first_piece + 1) % MOST_PIECES;
        it->number_of_pieces--;
    }
    it->held -= units;
    pthread_mutex_unlock(&it->lock);
    pthread_cond_broadcast(&it->changed);
}

static void *store(void *argument) {
    recording *it = argument;
    /* Not too much of the buffer: its room only comes back when all of a write is done */
    const uint64_t steps = smaller(MOST_STEPS, it->room / it->step / 4), most = (steps ? steps : 1) * it->step;
    int ready = 1;
    for (piece part; ready && find_oldest(it, most, &part);) {
        for (int n = 0; n < it->number && ready; n++) {
            stream *to = &it->streams[n];
            const uint64_t bytes = to->unit * to->bytes; /* of a unit */
            ready = put(it, to, to->buffer + part.place * bytes, part.units * bytes, part.position * bytes);
        }
        if (ready) {
            atomic_store(&it->copied, part.position + part.units);
            give_back(it, part.units);
        }
    }
    /* If the last samples are missing there was nothing to write for them, and the files are too short */
    const uint64_t taken = atomic_load(&it->taken);
    if (taken > atomic_load(&it->copied)) {
        for (int n = 0; n < it->number && !atomic_load(&it->failed); n++)
            if (ftruncate(it->streams[n].file, (off_t)(taken * it->streams[n].unit * it->streams[n].bytes)) < 0)
                cannot_write(it, it->streams[n].name);
        if (!atomic_load(&it->failed))
            atomic_store(&it->copied, taken);
    }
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
    fprintf(out, " \"utc\": \"%s.%03dZ\",\n \"utc_remark\": \"%s. The time on the way from the radio is not taken off: some milliseconds, or as much as "
                 "receive_samples was behind\",\n ", utc, (int)((it->utc - floor(it->utc)) * 1000), clock);
    pthread_mutex_lock(&it->lock);
    const correction *last = last_said(it, it->safe);
    if (last) {
        fprintf(out, "\"clock_correction\": {\"mode\": \"%s\"", it->first_said.mode);
        if (strcmp(it->first_said.mode, "off"))
            fprintf(out, ", \"ppm_first\": %.10g, \"ppm_last\": %.10g%s", it->first_said.ppm, last->ppm, last->unsettled ? ", \"settled\": false" : "");
        fputs("},\n ", out);
    }
    if (last && it->first_said.power_saving >= 0) /* Another choice means new rings, so it stays the same in a recording */
        fprintf(out, "\"power_saving\": %s,\n ", it->first_said.power_saving ? "true" : "false");
    if (sample_ring_connector_name(it->connector))
        fprintf(out, "\"connector\": \"%s\",\n ", sample_ring_connector_name(it->connector));
    if (last && *it->first_said.antenna)
        fprintf(out, "\"antenna\": \"%s\",\n ", it->first_said.antenna);
    fputs("\"files\": [", out);
    for (int n = 0; n < it->number; n++) {
        stream *from = &it->streams[n];
        const uint64_t samples = it->safe * from->unit;
        take_gaps(from);
        fprintf(out, "%s\n  {\"name\": \"%s\", \"format\": \"%s\", \"rate\": %.17g, \"center\": %.17g, \"bits\": %" PRIu32 ", \"begin\": %.17g,\n   \"samples\": %" PRIu64
                     ",\n   ", n ? "," : "", from->name, from->bytes == 2 ? "sc8" : "sc16", from->config.rate, from->config.center, from->config.bits,
                it->streams[0].config.begin + (double)it->streams[0].first / it->streams[0].config.rate, samples);
        describe_gaps(out, "lost_by_radio", &from->radio, samples);
        fprintf(out, ",\n   \"unlisted_gaps_of_radio\": %" PRIu64 ",\n   ", from->gaps.forgotten);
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
    if (good) {
        (void)fsync(it->directory); /* the new name. Not every file system can do that */
        forget_answers(it, it->safe);
    } else {
        unlinkat(it->directory, NEW_DESCRIPTION, 0);
    }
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
        /* Now, when all is on the disk: before, a file server does not count it. Not in main, which must not wait for the disk */
        struct statvfs info;
        if (it->spare > 0 && fstatvfs(it->directory, &info) == 0 && (double)info.f_bavail * (double)info.f_frsize <= it->spare)
            atomic_store(&it->full, 1);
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

/* Samples that nobody can copy any more, although the thread `take` cannot say so as long as the buffer is full. What it has in its hands is no more
 * than a step behind `taken`. there: units that were in the ring before that */
static uint64_t count_gone(const recording *it, const stream *from, uint64_t taken, uint64_t there) {
    const uint64_t first = (taken + it->step) * from->unit, written = there * from->unit;
    const uint64_t end = written > from->capacity ? smaller(written - from->capacity, smaller(there, atomic_load(&it->last)) * from->unit) : 0;
    uint64_t before, all;
    if (end <= first)
        return 0;
    count_gaps(&from->radio, first, &before);
    count_gaps(&from->radio, end, &all);
    return end - first - (all - before);
}

/* In so many units of the files, or of what will be there, and in what comes behind them if there are so many units in the rings */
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
        result.forgotten = from->gaps.forgotten > result.forgotten ? from->gaps.forgotten : result.forgotten;
    }
    pthread_mutex_unlock(&it->lock);
    return result;
}

/* Until the thread `store` has ended */
static void watch(recording *it, int limited, double silence, double report) {
    const double begin = now();
    double reach = INFINITY, changed = begin, next = begin + report, told = 0, told_at = -INFINITY, behind = 0;
    uint64_t newest = 0;
    for (int n = 0; n < it->number; n++)
        reach = fmin(reach, (double)it->streams[n].capacity / it->streams[n].config.rate);
    reach += (double)it->room * it->unit;
    for (; !atomic_load(&it->over); pause_for(0.05)) {
        sample_ring_state state = SAMPLE_RING_RUNS;
        for (int n = 0; n < it->number; n++) { /* first the state: what was written before the end is there then */
            const sample_ring_state found = sample_ring_ended(it->streams[n].ring);
            state = found > state ? found : state;
        }
        const uint64_t there = ring_set_available(&it->rings), taken = atomic_load(&it->taken), copied = atomic_load(&it->copied);
        const double time = now();
        if (there != newest) {
            newest = there;
            changed = time;
        }
        if (has_to_stop())
            end_at(it, there, !limited, "stopped by a signal");
        else if (state != SAMPLE_RING_RUNS)
            end_at(it, there, !limited && state == SAMPLE_RING_ENDED, "the program that writes the samples has ended%s",
                   state == SAMPLE_RING_ENDED ? "" : " with an error");
        else if (time - changed > silence)
            end_at(it, there, 0, "no new samples for %.1f s", silence);
        else if (atomic_load(&it->full))
            end_at(it, there, !limited, "there is no more room: the last %g GB always stays free", it->spare / 1e9);
        behind = fmax(behind, there > copied ? (double)(there - copied) * it->unit : 0);
        const losses lost = count_losses(it, taken, there);
        if (lost.recorder > told && time - told_at >= 1) {
            fprintf(stderr, "record_samples: LOST %.3f s OF SAMPLES, now %.3f s in all: %s does not take them as fast as they come\n", lost.recorder - told,
                    lost.recorder, it->folder);
            told = lost.recorder;
            told_at = time;
        }
        if (time < next)
            continue;
        next += report * ceil((time - next) / report + 1e-9);
        printf("%.0f s: up to %.2f s behind, and the rings and the buffer hold %.1f s; lost by the radio %.4f s in %zu gaps, by the recorder %.4f s",
               (double)copied * it->unit, behind, reach, lost.radio, lost.gaps, lost.recorder);
        print_correction(it, copied);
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

/* Signals go to main */
static int start(pthread_t *thread, void *(*work)(void *), recording *it) {
    sigset_t all, old;
    sigfillset(&all);
    pthread_sigmask(SIG_SETMASK, &all, &old);
    const int problem = pthread_create(thread, NULL, work, it);
    pthread_sigmask(SIG_SETMASK, &old, NULL);
    return problem;
}

int main(int argc, char **argv) {
    static const struct option options[] = {{"buffer", 1, 0, 'b'},
                                            {"memory", 1, 0, 'm'}, {"seconds", 1, 0, 's'}, {"format", 1, 0, 'f'}, {"silence", 1, 0, 'S'},
                                            {"report", 1, 0, 'r'}, {"parent", 1, 0, 'p'},  {"keep", 1, 0, 'k'},
                                            {"control", 1, 0, 'c'}, {"help", 0, 0, 'h'},    {0, 0, 0, 0}};
    static recording it = {.directory = -1, .lock = PTHREAD_MUTEX_INITIALIZER, .changed = PTHREAD_COND_INITIALIZER, .complete = 1};
    const char *memory_path = NULL;
    double seconds = 0, silence = 3, report = 10;
    double buffer = -1; /* choose */
    uint32_t format = 0;
    open_standard_files();
    for (int option; (option = getopt_long(argc, argv, "", options, NULL)) != -1;) {
        switch (option) {
        case 'b': buffer = number(optarg, "buffer"); break;
        case 'm': memory_path = optarg; break;
        case 's': seconds = number(optarg, "seconds"); break;
        case 'f':
            format = !strcmp(optarg, "sc8") ? 2 : !strcmp(optarg, "sc16") ? SAMPLE_BYTES : 0;
            if (!format)
                usage(2);
            break;
        case 'S': silence = number(optarg, "silence"); break;
        case 'r': report = number(optarg, "report"); break;
        case 'p': parent = (pid_t)number(optarg, "parent"); break;
        case 'k': it.spare = number(optarg, "keep"); break;
        case 'c': it.control = optarg; break;
        case 'h': usage(0);
        default: usage(2);
        }
    }
    it.number = argc - optind - 1;
    if (!memory_path || it.number < 1 || it.number > MOST_RINGS)
        usage(2);
    it.folder = argv[optind];
    it.rings.number = it.number;
    for (int n = 0; n < it.number; n++) {
        it.rings.rings[n].path = argv[optind + 1 + n];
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

    check_memory(&it, buffer); /* before it waits for the rings, as nobody may be there any more when they come */
    take_folder(&it);
    wait_for_rings(&it, memory_path);
    plan(&it, format);
    make_buffer(&it, buffer);
    check_room(&it, seconds);
    make_files(&it);
    /* Before the first sample, so that also a recording of some milliseconds knows it. All samples are behind this answer */
    correction said = {.units = 0};
    if (it.control && ask_for_correction(&it, &said))
        note(&it, said);
    choose_start(&it);
    count_losses(&it, 0, 0); /* a gap of now may reach into the recording */
    for (int n = 0; n < it.number; n++)
        it.streams[n].gaps.forgotten = 0; /* older ones do not matter */
    atomic_store(&it.last, UINT64_MAX);
    if (seconds > 0)
        end_at(&it, (uint64_t)llround(fmax(seconds / it.unit, 1)), 1, "the time is over");
    pthread_t taker, storer, keeper, asker;
    if (start(&taker, take, &it)) /* before recording.json: a file server may be slow with that too, and then the buffer is there already */
        refuse(&it, "cannot make a thread");
    if (describe(&it, "running", "") < 0)
        refuse(&it, "cannot write %s/%s: %s", it.folder, DESCRIPTION, strerror(errno));
    if (start(&storer, store, &it) || start(&keeper, keep, &it) || (it.control && start(&asker, ask, &it))) {
        fputs("record_samples: cannot make a thread\n", stderr);
        return 1; /* recording.json says that nothing was recorded */
    }
    watch(&it, seconds > 0, silence, report);
    pthread_join(taker, NULL);
    pthread_join(storer, NULL);
    pthread_join(keeper, NULL);
    if (it.control)
        pthread_join(asker, NULL);
    const int written = finish(&it);

    const losses lost = count_losses(&it, it.safe, 0);
    if (it.complete)
        printf("complete: %s\n", it.reason);
    printf("%.3f s in %s; lost by the radio %.4f s in %zu gaps, by the recorder %.4f s", (double)it.safe * it.unit, it.folder, lost.radio, lost.gaps,
           lost.recorder);
    print_correction(&it, it.safe);
    if (lost.forgotten)
        fprintf(stderr, "record_samples: the places of %" PRIu64 " more gaps of the radio are not known\n", lost.forgotten);
    if (lost.recorder > 0)
        fprintf(stderr, "record_samples: %.3f s OF SAMPLES ARE MISSING, because %s did not take them as fast as they came\n", lost.recorder, it.folder);
    if (!it.complete)
        fprintf(stderr, "record_samples: stopped early: %s\n", it.reason);
    return !written || !it.complete ? 1 : lost.recorder > 0 || lost.forgotten ? 3 : 0;
}
