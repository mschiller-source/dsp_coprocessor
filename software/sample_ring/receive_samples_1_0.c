/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Makes the rings of another computer here, with the samples that send_samples sends. See usage(), sample_message_1_0.h and docs/live_samples.md
 *
 * One thread. It takes one message after the other. Only when all of a message is there and right, its samples get into the ring. So how far the rings
 * are is all that it has to know to go on after a connection was cut.
 *
 * What comes from the network is not trusted: every field is checked before it is used, and no message makes this program take more memory.
 */
#define _GNU_SOURCE

#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <inttypes.h>
#include <math.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

#include "sample_message_1_0.h"

enum { NEW_RADIO = 4 }; /* what the program ends with, so that it can be started again */
static const double WAIT = 0.1;     /* seconds at most until it looks after everything else */
static const double CONNECT = 1.0;  /* seconds that a connection may take */
static const double AGAIN = 0.1;    /* seconds from one try to the next */

/* The memory of one ring, in the memory of all */
typedef struct {
    const sample_ring_memory *whole;
    uint64_t offset;
} memory_part;

typedef struct {
    sample_memory memory;
    const char *name;              /* of the rings, or NULL for the usual ones */
    int number;                    /* of the rings. 0 until there are any */
    sample_ring *rings[MOST_RINGS];
    memory_part parts[MOST_RINGS];
    sample_message_ring sender[MOST_RINGS];  /* what the sender has said about its rings */
    uint64_t first[MOST_RINGS];    /* the sample of the sender that is number 0 here */
    double rates[MOST_RINGS], holds;  /* holds: seconds of samples in the rings of the sender */
    ring_losses lost[MOST_RINGS];

    struct sockaddr_storage address;
    socklen_t address_size;
    int socket;                    /* or -1 */
    int asked;                     /* the sender knows where to go on, and wants signs of life */
    int running;                   /* it has said that it will */
    double deadline, heard, told;  /* until it has to run, when the last message came, and when the last sign of life went out */
    const char *silence;           /* what it means if nothing comes until the deadline */
    uint64_t connections;
    char problem[256];             /* of the last try */

    double seconds, report, next_report;
    double late, updated, behind;  /* seconds behind the sender: at the last message, when that was, and the most since the last line */
    told_losses said;
    int ends;                      /* there is nothing more to do */
    sample_ring_state state;       /* of the rings then */
    int code;                      /* of the program */

    struct {
        sample_message header;
        _Alignas(64) uint8_t data[MOST_MESSAGE_BYTES];
    } message;
} receiver;

static _Noreturn void usage(int code) {
    fputs("receive_samples --memory PATH [options] ADDRESS:PORT\n"
          "\n"
          "  ADDRESS:PORT       where send_samples listens, as a number. [ADDRESS]:PORT for IPv6\n"
          "  --memory PATH      for the samples: a device of u-dma-buf such as /dev/dsp-coproc-bands, or a file such as /dev/shm/bands\n"
          "  --bytes N          size of that file. A device has a size already\n"
          "  --cached           use the cache of the processor for a device\n"
          "  --ring FILE        for the readers. Several rings get the names FILE-0, FILE-1 and so on. If not given, they have the names that usrp_source\n"
          "                     takes: /dev/shm/dsp-coproc-samples for one, and /dev/shm/dsp-coproc-radio-0 and so on for several\n"
          "  --seconds S        ends after so many seconds of samples. Without it, it goes on until SIGINT or SIGTERM\n"
          "  --report S         seconds from one line on the screen to the next: 10 if not given\n"
          "\n"
          "It connects again by itself, for as long as it runs. It ends with\n"
          "  0  when it was stopped, or after --seconds\n"
          "  3  the same, but samples got lost on the way, or it does not know all places where the radio has lost some\n"
          "  4  when the program with the radio has ended or was started again. Start this one again too, and it makes new rings\n"
          "  1  if it could not begin, or was stopped before there were samples\n",
          code ? stderr : stdout);
    exit(code);
}

/* ------------------------------------------------------------ how it goes on or ends ------------------------------------------------------------ */

/* The next sample of the sender that this ring needs */
static uint64_t next_sample(const receiver *it, int n) {
    return it->first[n] + sample_ring_written(it->rings[n]);
}

/* Seconds of samples that all rings have */
static double seconds_here(const receiver *it) {
    double least = it->number ? INFINITY : 0;
    for (int n = 0; n < it->number; n++)
        least = fmin(least, (double)sample_ring_written(it->rings[n]) / it->rates[n]);
    return least;
}

/* No connection, or not any more. Returns 0 */
static int lose(receiver *it, const char *why) {
    if (it->socket >= 0)
        close(it->socket);
    it->socket = -1;
    it->asked = it->running = 0;
    if (!it->ends && strcmp(why, it->problem)) /* else it would say the same with each try */
        say("no connection: %s", why);
    snprintf(it->problem, sizeof it->problem, "%s", why);
    return 0;
}

/* There is nothing more to come. Returns 0 */
static int finish(receiver *it, sample_ring_state state, int code, const char *why) {
    it->ends = 1;
    it->state = state;
    it->code = code;
    tell(stdout, "%s", why);
    return lose(it, "");
}

static void report(receiver *it) {
    const losses lost = add_up(it->number, it->lost, it->rates);
    char unlisted[96] = "";
    if (lost.unlisted)
        snprintf(unlisted, sizeof unlisted, "; the places of %" PRIu64 " more gaps of the radio are not known", lost.unlisted);
    it->behind = fmax(it->behind, it->late + (it->running || !it->number ? 0 : now() - it->updated));
    tell(stdout, "%.0f s: %s, up to %.2f s behind, and the rings of the sender hold %.1f s; lost by the radio %.4f s in %" PRIu64
                 " gaps, by the network %.4f s in %" PRIu64 " gaps; %" PRIu64 " connections%s",
         seconds_here(it), it->running ? "connected" : "no connection", it->behind, it->holds, lost.radio, lost.radio_gaps, lost.network, lost.network_gaps,
         it->connections, unlisted);
    it->behind = 0; /* the most since the line before */
}

/* Whatever has to be done in time, also while nothing comes. 0 if the connection is over, or the program */
static int look_after(receiver *it) {
    const double time = now();
    if (time >= it->next_report) {
        it->next_report += it->report * ceil((time - it->next_report) / it->report + 1e-9);
        report(it);
        say_again();
    }
    if (stop || it->ends)
        return 0;
    if (it->socket < 0)
        return 1;
    if (it->asked && time - it->told > SIGN_OF_LIFE) {
        sample_message alive = {0};
        sample_message_seal(&alive, MESSAGE_ALIVE, 0);
        if (send(it->socket, &alive, sizeof alive, MSG_NOSIGNAL | MSG_DONTWAIT) != sizeof alive)
            return lose(it, "the sender takes nothing any more");
        it->told = time;
    }
    if (time > (it->running ? it->heard + PATIENCE : it->deadline))
        return lose(it, it->silence);
    return 1;
}

/* ------------------------------------------------------------ messages ------------------------------------------------------------ */

/* All of these bytes. 0 if the connection is over, or the program */
static int get(receiver *it, void *to, size_t bytes) {
    uint8_t *place = to;
    while (bytes) {
        const ssize_t got = recv(it->socket, place, bytes, MSG_WAITALL); /* at most WAIT */
        if (got > 0) {
            place += got;
            bytes -= (size_t)got;
        } else if (!got) {
            return lose(it, "the sender has ended it");
        } else if (errno != EAGAIN && errno != EINTR) {
            return lose(it, strerror(errno));
        }
        if (!look_after(it))
            return 0;
    }
    return 1;
}

/* The next one, whole and right. Its fields can still have any value */
static int get_message(receiver *it) {
    if (!get(it, &it->message.header, sizeof it->message.header))
        return 0;
    if (!sample_message_starts(&it->message.header))
        return lose(it, "what has come is no message of send_samples");
    if (!get(it, it->message.data, it->message.header.bytes))
        return 0;
    if (!sample_message_right(&it->message.header, it->message.data))
        return lose(it, "bytes were changed on the way");
    it->heard = now(); /* only whole messages count */
    return 1;
}

static int no_sense(receiver *it) {
    return lose(it, "the sender has sent something that makes no sense");
}

/* 8 bits to the upper ones of 16. The inner loop has a fixed length, so that gcc makes vectors of it with -O2 already */
static void widen(int16_t *restrict to, const int8_t *restrict from, uint64_t count) {
    enum { BLOCK = 64 };
    for (; count >= BLOCK; count -= BLOCK, to += BLOCK, from += BLOCK)
        for (int n = 0; n < BLOCK; n++)
            to[n] = (int16_t)(from[n] * 256);
    for (uint64_t n = 0; n < count; n++)
        to[n] = (int16_t)(from[n] * 256);
}

static int take_samples(receiver *it) {
    const sample_message *message = &it->message.header;
    const int n = message->ring;
    if (n >= it->number || message->first != next_sample(it, n) || !message->count || message->count > MOST_MESSAGE_BYTES ||
        message->bytes != message->count * it->sender[n].sample_bytes || message->first > MOST_SAMPLES - message->count)
        return no_sense(it);
    const uint8_t *from = it->message.data;
    for (uint32_t left = (uint32_t)message->count, part; left; left -= part) {
        void *place = sample_ring_room(it->rings[n], left, &part);
        const size_t bytes = (size_t)part * it->sender[n].sample_bytes;
        if (it->sender[n].sample_bytes == 2)
            widen(place, (const int8_t *)from, bytes);
        else
            memcpy(place, from, bytes);
        sample_ring_done(it->rings[n], part);
        from += bytes;
    }
    return 1;
}

static int take_gap(receiver *it) {
    const sample_message *message = &it->message.header;
    const int n = message->ring;
    if (n >= it->number || message->first != next_sample(it, n) || !message->count || message->bytes || message->count > MOST_SAMPLES ||
        message->first > MOST_SAMPLES - message->count || message->by_radio > message->count || message->unlisted > MOST_SAMPLES)
        return no_sense(it);
    ring_losses *lost = &it->lost[n];
    lost->radio += message->by_radio;
    lost->network += message->count - message->by_radio;
    ++*(message->by_radio == message->count ? &lost->radio_gaps : &lost->network_gaps);
    lost->unlisted += message->unlisted;
    sample_ring_lost_somewhere(it->rings[n], message->unlisted); /* so that those who read this ring know it too */
    sample_ring_lost(it->rings[n], message->count); /* at most, it fills the whole ring with zeros */
    say_lost("receive_samples", &it->said, add_up(it->number, it->lost, it->rates).network, "the network did not take them before they were written over");
    return 1;
}

/* Until the connection is over, or the program */
static void take_messages(receiver *it) {
    while (get_message(it)) {
        const sample_message *message = &it->message.header;
        int good = 1;
        switch (message->kind) {
        case MESSAGE_SAMPLES: good = take_samples(it); break;
        case MESSAGE_GAP: good = take_gap(it); break;
        case MESSAGE_ALIVE: good = !message->bytes && !message->ring ? 1 : no_sense(it); break;
        case MESSAGE_END:
            if (message->bytes || (message->count != SENDER_ENDED && message->count != SENDER_FAILED))
                good = no_sense(it);
            else
                good = finish(it, (sample_ring_state)message->count, NEW_RADIO,
                              message->count == SENDER_ENDED ? "the program with the radio has ended"
                                                             : "the program with the radio has ended with an error, or another one has begun");
            break;
        default: good = no_sense(it);
        }
        if (!good)
            return;
        const uint64_t next = next_sample(it, message->ring);
        it->late = message->newest > next ? (double)(message->newest - next) / it->rates[message->ring] : 0;
        it->behind = fmax(it->behind, it->late);
        it->updated = now();
        if (seconds_here(it) >= it->seconds) {
            finish(it, SAMPLE_RING_ENDED, 0, "the time is over");
            return;
        }
    }
}

/* ------------------------------------------------------------ rings ------------------------------------------------------------ */

static void sync_part(void *context, uint64_t offset, uint64_t size) {
    const memory_part *part = context;
    part->whole->sync_for_device(part->whole->context, part->offset + offset, size);
}

/* Whether these can be rings at all */
static int is_sane(const sample_message_ring *rings, int number) {
    for (int n = 0; n < number; n++) {
        const sample_message_ring *ring = &rings[n];
        if (!isfinite(ring->rate) || !(ring->rate >= 1) || ring->rate > 1e12 || !isfinite(ring->center) || !isfinite(ring->begin) || fabs(ring->begin) > 1e12 ||
            !ring->capacity || ring->capacity > MOST_SAMPLES || ring->repeat < LEAST_REPEAT || ring->bits < 1 || ring->bits > 16 ||
            ring->sample_bytes != (ring->bits <= 8 ? 2 : SAMPLE_BYTES))
            return 0;
    }
    return 1;
}

/* Whether these samples were all taken at the same instant, and have numbers that are multiples of 4 */
static int same_instant(const sample_message_ring *rings, int number, const uint64_t *first) {
    static const char *const names[MOST_RINGS]; /* the problem does not matter here */
    sample_ring_config configs[MOST_RINGS];
    uint64_t units[MOST_RINGS];
    int64_t origins[MOST_RINGS];
    char problem[256];
    for (int n = 0; n < number; n++)
        configs[n] = (sample_ring_config){rings[n].rate, rings[n].center, rings[n].repeat, rings[n].bits, rings[n].begin, rings[n].connector};
    if (!find_units(number, names, configs, units, origins, problem, sizeof problem))
        return 0;
    const int64_t position = ((int64_t)first[0] - origins[0]) / (int64_t)units[0];
    for (int n = 0; n < number; n++)
        if (position < 0 || (uint64_t)position > MOST_SAMPLES / units[n] || (int64_t)first[n] - origins[n] != position * (int64_t)units[n])
            return 0;
    return 1;
}

/* Rings as those of the sender, which begin with these samples of it. 0 if that cannot work */
static int make_rings(receiver *it, const sample_message_ring *rings, int number, const uint64_t *first) {
    const char *name = it->name ? it->name : number > 1 ? "/dev/shm/dsp-coproc-radio" : "/dev/shm/dsp-coproc-samples";
    const double begin = rings[0].begin + (double)first[0] / rings[0].rate;
    const uint64_t unit = 256;
    double all = 0, wire = 0, holds = INFINITY;
    uint64_t offset = 0;
    for (int n = 0; n < number; n++)
        all += rings[n].rate;
    for (int n = 0; n < number; n++) {
        /* Each gets the part of the memory that its rate needs, so that all reach back equally far. As usrp_source */
        const uint64_t bytes = number > 1 ? (uint64_t)((double)it->memory.ring.bytes * (rings[n].rate / all) / (double)unit) * unit : it->memory.ring.bytes;
        it->parts[n] = (memory_part){&it->memory.ring, offset};
        const sample_ring_memory memory = {(uint8_t *)it->memory.ring.data + offset, bytes, it->memory.ring.address + offset,
                                           it->memory.ring.sync_for_device ? sync_part : NULL, &it->parts[n]};
        const sample_ring_config config = {rings[n].rate, rings[n].center, rings[n].repeat, rings[n].bits, begin, rings[n].connector};
        char file[4096];
        const int length = number > 1 ? snprintf(file, sizeof file, "%s-%d", name, n) : snprintf(file, sizeof file, "%s", name);
        it->rings[n] = length < (int)sizeof file ? sample_ring_create(file, &memory, &config) : NULL;
        if (!it->rings[n]) {
            tell(stderr, "receive_samples: cannot make the ring %s: %s%s", file, strerror(errno),
                 bytes / SAMPLE_BYTES / 3 < rings[n].repeat ? ". There is not enough memory for it: --bytes" : "");
            while (n--) {
                sample_ring_end(it->rings[n], SAMPLE_RING_FAILED);
                sample_ring_close(it->rings[n]);
            }
            return 0;
        }
        it->sender[n] = rings[n];
        it->first[n] = first[n];
        it->rates[n] = rings[n].rate;
        wire += rings[n].rate * rings[n].sample_bytes;
        holds = fmin(holds, (double)sample_ring_capacity(it->rings[n]) / rings[n].rate);
        it->holds = fmin(n ? it->holds : INFINITY, (double)rings[n].capacity / rings[n].rate);
        offset += bytes;
    }
    it->number = number;
    tell(stdout, "samples for %d rings, %s%s: %.1f MB a second. They hold %.1f s, and those of the sender %.1f s", number, name,
         number > 1 ? "-0 and so on" : "", wire / 1e6, holds, it->holds);
    return 1;
}

/* ------------------------------------------------------------ the connection ------------------------------------------------------------ */

static int connect_to_sender(receiver *it) {
    it->deadline = now() + CONNECT;
    it->silence = "nobody answers at this address";
    it->socket = socket(it->address.ss_family, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (it->socket < 0)
        return lose(it, strerror(errno));
    if (connect(it->socket, (const struct sockaddr *)&it->address, it->address_size) < 0) {
        struct pollfd ready = {it->socket, POLLOUT, 0};
        if (errno != EINPROGRESS && errno != EINTR)
            return lose(it, strerror(errno));
        while (poll(&ready, 1, (int)(WAIT * 1000)) <= 0)
            if (!look_after(it))
                return 0;
        int problem = 0;
        socklen_t size = sizeof problem;
        if (getsockopt(it->socket, SOL_SOCKET, SO_ERROR, &problem, &size) < 0 || problem)
            return lose(it, problem == ECONNREFUSED ? "send_samples does not run there (connection refused)" : strerror(problem ? problem : errno));
    }
    (void)fcntl(it->socket, F_SETFL, 0); /* from now on it waits, but not for long */
    prepare_connection(it->socket, WAIT);
    return 1;
}

/* Finds out what the sender has, and says where to go on. 1 if samples will come */
static int greet(receiver *it) {
    const sample_message *message = &it->message.header;
    sample_message_ring rings[MOST_RINGS];
    struct {
        sample_message header;
        uint64_t next[MOST_RINGS];
    } request = {.header = {.first = SAMPLE_MESSAGE_VERSION}};
    it->deadline = now() + PATIENCE;
    it->silence = "nothing has come from the sender for 2 s";
    if (!get_message(it))
        return 0;
    if (message->kind != MESSAGE_HELLO)
        return no_sense(it);
    if (message->first != SAMPLE_MESSAGE_VERSION)
        return finish(it, SAMPLE_RING_FAILED, 1, "send_samples there is of another version than this program");
    const int number = message->ring;
    if (!number)
        return lose(it, message->count == SENDER_IS_BUSY ? "the sender has a receiver already" : "the sender has no samples yet");
    if (number > MOST_RINGS || message->bytes != (size_t)number * sizeof rings[0] || message->count > SENDER_FAILED)
        return no_sense(it);
    memcpy(rings, it->message.data, message->bytes);
    if (!it->number && message->count != SENDER_RUNS)
        return lose(it, "the program with the radio has ended, and the next one has not begun yet");
    if (!it->number && !is_sane(rings, number))
        return no_sense(it);
    if (it->number && (number != it->number || memcmp(rings, it->sender, message->bytes)))
        return finish(it, SAMPLE_RING_FAILED, NEW_RADIO, "the sender has other rings now: the program with the radio was started again");

    request.header.ring = (uint16_t)number;
    request.header.count = it->number > 0;
    for (int n = 0; n < it->number; n++)
        request.next[n] = next_sample(it, n);
    const size_t size = (size_t)number * sizeof request.next[0];
    sample_message_seal(&request.header, MESSAGE_REQUEST, (uint32_t)size);
    if (send(it->socket, &request, sizeof request.header + size, MSG_NOSIGNAL) != (ssize_t)(sizeof request.header + size))
        return lose(it, "the sender takes nothing");
    it->asked = 1;
    it->told = now();

    uint64_t first[MOST_RINGS];
    if (!get_message(it))
        return 0;
    if (message->kind != MESSAGE_START || message->ring != number || message->bytes != size)
        return no_sense(it);
    memcpy(first, it->message.data, size);
    if (it->number) {
        if (memcmp(first, request.next, size))
            return no_sense(it);
    } else {
        for (int n = 0; n < number; n++)
            if (first[n] > MOST_SAMPLES)
                return no_sense(it);
        if (!same_instant(rings, number, first))
            return no_sense(it);
        if (!make_rings(it, rings, number, first))
            return finish(it, SAMPLE_RING_FAILED, 1, "there are no rings");
    }
    it->running = 1;
    it->heard = it->updated = now();
    it->problem[0] = 0;
    it->connections++;
    say("connected, and goes on at %.3f s", seconds_here(it));
    return 1;
}

/* ------------------------------------------------------------ main ------------------------------------------------------------ */

/* All of the memory, before anything comes. A file gets its pages now. That changes nothing in those that it has already, so another program that uses
 * them is not disturbed */
static void open_memory(receiver *it, const char *path, size_t bytes, int cached) {
    struct stat info;
    const int is_new = stat(path, &info) < 0;
    if (is_new && !bytes) {
        tell(stderr, "receive_samples: %s: %s. To make a file, it needs --bytes", path, strerror(errno));
        exit(1);
    }
    if (sample_memory_open(&it->memory, path, bytes, cached) < 0) {
        tell(stderr, "receive_samples: %s: %s", path, strerror(errno));
        if (is_new)
            unlink(path);
        exit(1);
    }
    /* It stays open, and so locked, until the program ends, however it ends. If two had the same memory, one could write over the samples of the other */
    const int file = open(path, O_RDWR | O_CLOEXEC);
    if (file < 0 || flock(file, LOCK_EX | LOCK_NB) < 0) {
        tell(stderr, "receive_samples: %s: %s", path, errno == EWOULDBLOCK ? "another receive_samples uses this memory" : strerror(errno));
        exit(1);
    }
    if (fstat(file, &info) == 0 && S_ISREG(info.st_mode)) {
        const int problem = posix_fallocate(file, 0, (off_t)it->memory.ring.bytes); /* without room for it, the program would be killed later */
        if (problem) {
            tell(stderr, "receive_samples: %s with %.0f MB: %s", path, (double)it->memory.ring.bytes / 1e6, strerror(problem));
            if (is_new)
                unlink(path);
            exit(1);
        }
        /* If it does not work, they come one after the other */
        (void)madvise(it->memory.ring.data, it->memory.ring.bytes, MADV_POPULATE_WRITE);
    }
}

int main(int argc, char **argv) {
    static const struct option options[] = {{"memory", 1, 0, 'm'},  {"bytes", 1, 0, 'b'},  {"cached", 0, 0, 'c'}, {"ring", 1, 0, 'R'},
                                            {"seconds", 1, 0, 's'}, {"report", 1, 0, 'r'}, {"help", 0, 0, 'h'},   {0, 0, 0, 0}};
    static receiver it; /* too large for the stack */
    const char *memory = NULL;
    double bytes = 0;
    int cached = 0;
    open_standard_files();
    it.socket = -1;
    it.seconds = INFINITY;
    it.report = 10;
    it.state = SAMPLE_RING_ENDED;
    for (int option; (option = getopt_long(argc, argv, "", options, NULL)) != -1;) {
        switch (option) {
        case 'm': memory = optarg; break;
        case 'b': bytes = read_number("receive_samples", optarg, "bytes"); break;
        case 'c': cached = 1; break;
        case 'R': it.name = optarg; break;
        case 's': it.seconds = read_number("receive_samples", optarg, "seconds"); break;
        case 'r': it.report = read_number("receive_samples", optarg, "report"); break;
        case 'h': usage(0);
        default: usage(2);
        }
    }
    if (!memory || argc - optind != 1 || bytes > 1e15)
        usage(2);
    it.address_size = read_address(argv[optind], 1, &it.address);
    if (!it.address_size) {
        tell(stderr, "receive_samples: %s is no address with a port, such as 192.0.2.1:5000 or [2001:db8::1]:5000", argv[optind]);
        return 2;
    }
    catch_signals();
    open_memory(&it, memory, (size_t)bytes, cached);
    it.next_report = now() + it.report;
    while (!stop && !it.ends) {
        if (connect_to_sender(&it) && greet(&it))
            take_messages(&it);
        for (const double next = now() + AGAIN; now() < next && look_after(&it);)
            pause_for(0.02);
    }
    for (int n = 0; n < it.number; n++)
        sample_ring_end(it.rings[n], it.state);

    const losses lost = add_up(it.number, it.lost, it.rates);
    if (it.number)
        report(&it);
    else
        tell(stderr, "receive_samples: stopped before there were samples");
    if (lost.unlisted)
        tell(stderr, "receive_samples: the places of %" PRIu64 " more gaps of the radio are not known", lost.unlisted);
    if (lost.network > 0)
        tell(stderr, "receive_samples: %.3f s OF SAMPLES ARE MISSING, because the network did not take them as fast as they came, or was not there",
             lost.network);
    return it.code ? it.code : !it.number ? 1 : lost.network > 0 || lost.unlisted ? 3 : 0;
}
