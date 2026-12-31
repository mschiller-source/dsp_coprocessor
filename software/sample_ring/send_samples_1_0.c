/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Sends the samples of one or more rings to receive_samples on another computer. See usage(), sample_message_1_0.h and docs/live_samples.md
 *
 * One thread does all of it. It never waits longer than some hundredths of a second for anything, so that it always finds out in time what the radio
 * has lost, who wants to connect, and when a connection is over. While the network takes no more samples, the rings are the buffer.
 */
#define _GNU_SOURCE

#include <errno.h>
#include <getopt.h>
#include <inttypes.h>
#include <math.h>
#include <netdb.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include "sample_message_1_0.h"

enum {
    KNOWN_GAPS = 4096,         /* that this program remembers of each ring. The ring itself only has the last 256 */
    KNOWN_JUMPS = 256,         /* the same for what it had to leave out itself */
    MOST_VISITORS = 64,        /* that are looked at in one go */
    MOST_WAITING = 1024,       /* visitors that Linux keeps until then. The next one would have to try again after a second */
};
static const double PIECE = 0.004;   /* seconds of samples in a message, or less */
static const double WAIT = 0.05;     /* seconds at most until it looks after everything else */
static const double LOOK = 0.1;      /* seconds from one look at who wants to connect to the next, while a receiver gets samples */
static const double CHECK = 0.2;     /* seconds from one look at the files of the rings to the next */

typedef struct {
    uint64_t first, count;     /* samples of the ring */
    uint64_t before;           /* all gaps before this one, also those whose places nobody knows */
} known_gap;

typedef struct {
    uint64_t first, samples;   /* where samples were left out, and how many of them the radio had */
} known_jump;

typedef struct {
    uint32_t bytes;            /* of a sample on the way */
    uint64_t next;             /* the sample that the receiver gets next */
    known_gap known[KNOWN_GAPS];  /* gap n at n % KNOWN_GAPS */
    uint64_t gaps, at;         /* how many there were in the list of the ring, and the first one that was not sent yet */
    gap_reader reader;
    uint64_t told;             /* so many gaps the receiver knows of, as this program believes: one that was sent can still get lost with the connection */
    uint64_t asked, sure;      /* the sample with which this connection has begun, and what `told` was then */
    known_jump jumps[KNOWN_JUMPS];  /* jump n at n % KNOWN_JUMPS */
    uint64_t jumped, kept;     /* how many there were, and how many of the last ones are still known */
    uint64_t old_gaps, old_samples; /* what was missing before this program came */
} stream;

typedef struct {
    ring_set rings;
    int open;                  /* there are rings */
    int over;                  /* but another program has begun to write into their memory */
    stream streams[MOST_RINGS];
    ring_losses lost[MOST_RINGS];
    double rates[MOST_RINGS], holds;  /* holds: seconds of samples in the rings */
    uint64_t step;             /* units in a piece */
    uint8_t boot[16];

    int listener, socket;      /* socket: of the receiver, or -1 */
    struct sockaddr_storage from;
    int greets;                /* it gets the first messages, which nothing else may come between */
    int running;               /* the receiver has said where to begin */
    uint8_t inbox[sizeof(sample_message) + MOST_RINGS * sizeof(uint64_t)]; /* what has come of its next message */
    size_t has;
    double heard, told;        /* when its last message came, and when the last one went to it */
    uint64_t connections, refused;

    double begun, report, next_report, visited, checked, tried, behind;
    told_losses said;
    int ever_open, ever_lost;
    char problem[1024];        /* why there are no rings */
} sender;

static _Noreturn void usage(int code) {
    fputs("send_samples --memory PATH --listen ADDRESS:PORT --from ADDRESS [options] RING...\n"
          "\n"
          "  RING                    such as /dev/shm/dsp-coproc-radio-0. It waits until all of them have samples. Several must have the same source.\n"
          "                          When the program that writes them has ended, it waits for the next one\n"
          "  --memory PATH           with the samples of these rings, as given to the program that writes them\n"
          "  --listen ADDRESS:PORT   where receive_samples can connect: an address of this computer, as a number. [ADDRESS]:PORT for IPv6\n"
          "  --from ADDRESS          of the computer with receive_samples. Nobody else gets anything\n"
          "  --seconds S             ends after this time. Without it, it goes on until SIGINT or SIGTERM\n"
          "  --report S              seconds from one line on the screen to the next: 10 if not given\n"
          "\n"
          "Nothing is encrypted, and there is no password: only for a network where you trust everybody.\n"
          "It ends with 0, with 3 if samples got lost because the network was too slow or not there, and with 1 if it could not begin or there were\n"
          "no samples.\n",
          code ? stderr : stdout);
    exit(code);
}

/* ------------------------------------------------------------ connections ------------------------------------------------------------ */

/* The connection is over. The receiver comes back, and says where to go on. What was not sent yet is forgotten at once, so that somebody who connects
 * again and again gets no memory of Linux for it. Returns 0 */
static int lose(sender *it, const char *why) {
    const struct linger at_once = {1, 0};
    if (it->socket < 0)
        return 0;
    (void)setsockopt(it->socket, SOL_SOCKET, SO_LINGER, &at_once, sizeof at_once);
    close(it->socket);
    it->socket = -1;
    it->running = 0;
    say("the connection is over: %s", why);
    return 0;
}

/* A first message without rings, to somebody who does not get any */
static void send_away(int socket, uint64_t state) {
    sample_message message = {.first = SAMPLE_MESSAGE_VERSION, .count = state};
    sample_message_seal(&message, MESSAGE_HELLO, 0);
    (void)send(socket, &message, sizeof message, MSG_NOSIGNAL | MSG_DONTWAIT);
    close(socket);
}

static int look_after(sender *it);

/* All of these bytes. 0 if the connection is over */
static int put(sender *it, const void *data, size_t bytes) {
    const uint8_t *from = data;
    double moved = now();
    while (bytes) {
        const ssize_t done = send(it->socket, from, bytes, MSG_NOSIGNAL); /* at most WAIT */
        if (done > 0) {
            from += done;
            bytes -= (size_t)done;
            moved = now();
        } else if (errno != EAGAIN && errno != EINTR) {
            return lose(it, strerror(errno));
        }
        if (bytes && (!look_after(it) || stop))
            return 0;
        if (now() - moved > PATIENCE)
            return lose(it, "it takes no more samples");
    }
    it->told = now();
    return 1;
}

/* HELLO and START */
static int put_first(sender *it, const void *data, size_t bytes) {
    it->greets = 1;
    const int good = put(it, data, bytes);
    it->greets = 0;
    return good;
}

static int put_simple(sender *it, uint16_t kind, sample_message message) {
    sample_message_seal(&message, kind, 0);
    return put(it, &message, sizeof message);
}

/* What the rings are, to somebody who may have them */
static int greet(sender *it) {
    struct {
        sample_message header;
        sample_message_ring rings[MOST_RINGS];
    } hello = {.header = {.first = SAMPLE_MESSAGE_VERSION, .ring = (uint16_t)it->rings.number}};
    for (int n = 0; n < it->rings.number; n++) {
        const ring_reader *ring = &it->rings.rings[n];
        const sample_ring_state state = sample_ring_ended(ring->ring);
        hello.header.count = state > hello.header.count ? state : hello.header.count;
        hello.rings[n] = (sample_message_ring){ring->config.rate, ring->config.center, ring->config.begin, ring->capacity, ring->config.repeat, ring->config.bits,
                                               it->streams[n].bytes, ring->config.connector, ring->inode, ring->made, {0}};
        memcpy(hello.rings[n].boot, it->boot, sizeof it->boot);
    }
    const uint32_t bytes = (uint32_t)((size_t)it->rings.number * sizeof hello.rings[0]);
    sample_message_seal(&hello.header, MESSAGE_HELLO, bytes);
    return put_first(it, &hello, sizeof hello.header + bytes);
}

/* Who wants to connect. Only the right computer can, and only once. Nobody else costs more than this */
static void look_at_visitors(sender *it) {
    for (int n = 0; n < MOST_VISITORS; n++) {
        struct sockaddr_storage peer = {0};
        socklen_t size = sizeof peer;
        const int visitor = accept4(it->listener, (struct sockaddr *)&peer, &size, SOCK_CLOEXEC);
        if (visitor < 0)
            return; /* there is none, or it has gone already */
        if (!same_host(&peer, &it->from)) {
            const struct linger at_once = {1, 0};
            (void)setsockopt(visitor, SOL_SOCKET, SO_LINGER, &at_once, sizeof at_once);
            close(visitor);
            it->refused++;
            say("refused a connection that is not from the address of --from");
        } else if (it->socket >= 0 || !it->open) {
            send_away(visitor, it->socket >= 0 ? SENDER_IS_BUSY : SENDER_HAS_NO_SAMPLES);
        } else {
            it->socket = visitor;
            it->has = 0;
            it->heard = now();
            prepare_connection(visitor, WAIT);
            (void)greet(it);
        }
    }
}

/* ------------------------------------------------------------ the gaps of the radio ------------------------------------------------------------ */

static uint64_t oldest_gap(const stream *from) {
    return from->gaps > KNOWN_GAPS ? from->gaps - KNOWN_GAPS : 0;
}

/* The new ones. A gap is in the list of the ring before anybody can see its zeros as written */
static void take_gaps(sender *it) {
    for (int n = 0; n < it->rings.number; n++) {
        const sample_ring *ring = it->rings.rings[n].ring;
        stream *from = &it->streams[n];
        for (sample_ring_gap_entry gap; ring_next_gap(ring, &from->reader, &gap); from->gaps++) /* the oldest one is forgotten for that */
            from->known[from->gaps % KNOWN_GAPS] = (known_gap){gap.first, gap.count, from->gaps + from->reader.forgotten};
        uint64_t samples;
        it->lost[n].radio_gaps = sample_ring_gaps(ring, &samples) - from->old_gaps;
        it->lost[n].radio = samples - from->old_samples;
    }
}

/* The first one that ends behind the next sample of the receiver, or NULL */
static known_gap *next_gap(stream *from) {
    const uint64_t oldest = oldest_gap(from);
    from->at = from->at < oldest ? oldest : from->at;
    for (; from->at < from->gaps; from->at++) {
        known_gap *gap = &from->known[from->at % KNOWN_GAPS];
        if (gap->first + gap->count > from->next)
            return gap;
    }
    return NULL;
}

/* The receiver gets this one now. Returns how many there were before it that it has not heard of */
static uint64_t pass(stream *from, const known_gap *gap) {
    const uint64_t unlisted = gap->before - from->told;
    from->told = gap->before + 1;
    from->at++;
    return unlisted;
}

/* What the receiver has got of all that was sent on the connections before. wanted: it goes on with the sample from->next */
static void find_place(sender *it, int n, int wanted) {
    stream *from = &it->streams[n];
    from->at = 0;
    const known_gap *gap = next_gap(from);
    if (!wanted) /* all up to now were before that */
        from->told = gap ? gap->before : from->gaps + from->reader.forgotten;
    else if (from->at > oldest_gap(from)) /* it needs samples from behind the one before this, so it has that one */
        from->told = from->known[(from->at - 1) % KNOWN_GAPS].before + 1;
    else /* it may have some that this program has forgotten: better too many that nobody knows than too few */
        from->told = from->next >= from->asked ? from->sure : 0;
    from->asked = from->next;
    from->sure = from->told;
    /* It has not got these gaps of the network. They come again, and may be longer then */
    for (; from->kept && from->jumps[(from->jumped - 1) % KNOWN_JUMPS].first >= from->next; from->kept--, from->jumped--) {
        it->lost[n].network -= from->jumps[(from->jumped - 1) % KNOWN_JUMPS].samples;
        it->lost[n].network_gaps--;
    }
}

/* ------------------------------------------------------------ what the receiver says ------------------------------------------------------------ */

/* Where to go on. wanted: what the receiver needs next, or NULL if it begins */
static int begin(sender *it, const uint64_t *wanted) {
    struct {
        sample_message header;
        uint64_t next[MOST_RINGS];
    } answer = {.header = {.ring = (uint16_t)it->rings.number}};
    take_gaps(it);
    const uint64_t units = wanted ? 0 : ring_set_start(&it->rings, NULL);
    double missing = 0;
    for (int n = 0; n < it->rings.number; n++) {
        const ring_reader *ring = &it->rings.rings[n];
        stream *from = &it->streams[n];
        /* A gap may have been sent before all of its zeros were in the ring */
        const known_gap *last = from->gaps ? &from->known[(from->gaps - 1) % KNOWN_GAPS] : NULL;
        const uint64_t written = sample_ring_written(ring->ring), end = last ? last->first + last->count : 0;
        if (wanted && wanted[n] > (written > end ? written : end))
            return lose(it, "it asks for samples that nobody has taken yet");
        from->next = wanted ? wanted[n] : (uint64_t)(ring->origin + (int64_t)(units * ring->unit));
        find_place(it, n, wanted != NULL);
        answer.next[n] = from->next;
        missing = fmax(missing, written > from->next ? (double)(written - from->next) / it->rates[n] : 0);
    }
    const uint32_t bytes = (uint32_t)((size_t)it->rings.number * sizeof answer.next[0]);
    sample_message_seal(&answer.header, MESSAGE_START, bytes);
    if (!put_first(it, &answer, sizeof answer.header + bytes))
        return 0;
    it->running = 1;
    it->connections++;
    if (wanted)
        say("the receiver is connected, and goes on %.2f s behind the newest sample", missing);
    else
        say("the receiver is connected, and begins with new samples");
    return 1;
}

/* A whole message with the right check */
static int understand(sender *it) {
    const sample_message *message = (const sample_message *)it->inbox;
    if (it->running)
        return message->kind == MESSAGE_ALIVE && !message->bytes ? 1 : lose(it, "it has sent something that makes no sense");
    if (message->kind == MESSAGE_REQUEST && message->first != SAMPLE_MESSAGE_VERSION)
        return lose(it, "it is of another version than this program");
    if (message->kind != MESSAGE_REQUEST || message->ring != it->rings.number || message->bytes != message->ring * sizeof(uint64_t) || message->count > 1)
        return lose(it, "it has sent something that makes no sense");
    uint64_t wanted[MOST_RINGS];
    memcpy(wanted, message + 1, message->bytes);
    return begin(it, message->count ? wanted : NULL);
}

/* What has come from the receiver, without waiting for more. 0 if the connection is over */
static int listen_to_receiver(sender *it) {
    for (int n = 0; n < 16; n++) { /* one that sends more than this has to wait */
        const sample_message *message = (const sample_message *)it->inbox;
        const size_t size = sizeof *message, whole = it->has < size ? size : size + message->bytes;
        if (it->has < whole) {
            const ssize_t got = recv(it->socket, it->inbox + it->has, whole - it->has, MSG_DONTWAIT);
            if (!got)
                return lose(it, "the receiver has ended it");
            if (got < 0 && (errno == EAGAIN || errno == EINTR))
                break;
            if (got < 0)
                return lose(it, strerror(errno));
            it->has += (size_t)got;
        }
        if (it->has == size && (!sample_message_starts(message) || message->bytes > sizeof it->inbox - size))
            return lose(it, "it has sent something that makes no sense");
        if (it->has < size || it->has < size + message->bytes)
            continue;
        if (!sample_message_right(message, message + 1))
            return lose(it, "bytes were changed on the way");
        it->has = 0;
        it->heard = now(); /* only whole messages count. So nobody can stay without saying something */
        if (!understand(it))
            return 0;
    }
    return now() - it->heard > PATIENCE ? lose(it, "nothing has come from the receiver for 2 s") : 1;
}

/* ------------------------------------------------------------ everything besides the samples ------------------------------------------------------------ */

static void report(sender *it) {
    const losses lost = add_up(it->open ? it->rings.number : 0, it->lost, it->rates);
    char refused[64] = "";
    if (it->refused)
        snprintf(refused, sizeof refused, ", %" PRIu64 " refused", it->refused);
    tell(stdout, "%.0f s: %s, up to %.2f s behind, and the rings hold %.1f s; lost by the radio %.4f s in %" PRIu64 " gaps, by the network %.4f s in %" PRIu64
                 " gaps; %" PRIu64 " connections%s",
         now() - it->begun, !it->open ? "no samples" : it->running ? "connected" : "no receiver", it->behind, it->open ? it->holds : 0, lost.radio,
         lost.radio_gaps, lost.network, lost.network_gaps, it->connections, refused);
    it->behind = 0; /* the most since the line before */
}

/* Often enough, also while the network takes nothing. 0 if there is no connection */
static int look_after(sender *it) {
    const double time = now();
    if (it->greets)
        return it->socket >= 0;
    if (it->open) {
        take_gaps(it);
        for (int n = 0; it->running && n < it->rings.number; n++) {
            const uint64_t written = sample_ring_written(it->rings.rings[n].ring), next = it->streams[n].next;
            it->behind = fmax(it->behind, written > next ? (double)(written - next) / it->rates[n] : 0);
        }
    }
    if (!it->running || time - it->visited > LOOK) {
        it->visited = time;
        look_at_visitors(it);
    }
    if (time >= it->next_report) {
        it->next_report += it->report * ceil((time - it->next_report) / it->report + 1e-9);
        report(it);
        say_again();
    }
    return it->socket >= 0 && listen_to_receiver(it);
}

/* ------------------------------------------------------------ rings ------------------------------------------------------------ */

static void read_boot(uint8_t *boot) {
    FILE *file = fopen("/proc/sys/kernel/random/boot_id", "re");
    int digits = 0;
    for (int next; file && digits < 32 && (next = fgetc(file)) != EOF;) {
        const char *hex = "0123456789abcdef", *found = next ? strchr(hex, next) : NULL;
        if (found) {
            boot[digits / 2] = (uint8_t)(boot[digits / 2] << 4 | (found - hex));
            digits++;
        }
    }
    if (file)
        fclose(file);
}

/* 1 if there are rings with new samples now */
static int open_rings(sender *it, const char *memory) {
    char problem[1024];
    if (!ring_set_open(&it->rings, memory, problem, sizeof problem)) {
        if (strcmp(problem, it->problem))
            say("waiting for samples: %s", problem);
        snprintf(it->problem, sizeof it->problem, "%s", problem);
        return 0;
    }
    if (!ring_set_align(&it->rings, problem, sizeof problem)) {
        tell(stderr, "send_samples: %s", problem);
        exit(1);
    }
    double wire = 0;
    it->step = (uint64_t)fmax(PIECE / it->rings.unit, 1);
    it->holds = INFINITY;
    for (int n = 0; n < it->rings.number; n++) {
        const ring_reader *ring = &it->rings.rings[n];
        stream *from = &it->streams[n];
        if (ring->config.repeat < LEAST_REPEAT) {
            tell(stderr, "send_samples: %s is for pieces of up to %" PRIu32 " samples (--repeat). For the network it has to be %d at least", ring->path,
                 ring->config.repeat, LEAST_REPEAT);
            exit(1);
        }
        *from = (stream){.bytes = ring->config.bits <= 8 ? 2 : SAMPLE_BYTES};
        from->old_gaps = sample_ring_gaps(ring->ring, &from->old_samples);
        it->lost[n] = (ring_losses){0};
        it->rates[n] = ring->config.rate;
        it->holds = fmin(it->holds, (double)ring->capacity / ring->config.rate);
        it->step = smaller(it->step, smaller(MOST_MESSAGE_BYTES / from->bytes, ring->capacity / 16) / ring->unit);
        wire += ring->config.rate * from->bytes;
    }
    if (!it->step) {
        tell(stderr, "send_samples: the rates of these rings have no short time in common that is a whole number of samples in each");
        exit(1);
    }
    it->said = (told_losses){0};
    it->problem[0] = 0;
    it->open = it->ever_open = 1;
    it->over = 0;
    tell(stdout, "samples in %d rings, which hold %.1f s: %.1f MB a second over the network%s", it->rings.number, it->holds, wire / 1e6,
         sample_ring_ended(it->rings.rings[0].ring) == SAMPLE_RING_RUNS ? "" : ". Their program has ended, so only a receiver that has the others gets them");
    return 1;
}

/* So that the other side gets all that was sent before, and then sees the end */
static void say_goodbye(sender *it, sample_ring_state state) {
    char rest[256];
    if (!put_simple(it, MESSAGE_END, (sample_message){.count = state}))
        return;
    shutdown(it->socket, SHUT_WR);
    for (const double end = now() + PATIENCE; now() < end && !stop;) {
        const ssize_t got = recv(it->socket, rest, sizeof rest, 0); /* at most WAIT */
        if (!got || (got < 0 && errno != EAGAIN && errno != EINTR))
            break;
    }
    lose(it, "the program with the radio has ended");
}

/* Another program writes into the memory. What the receiver has not got yet is gone */
static void close_rings(sender *it) {
    tell(stdout, "another program has begun to write samples into this memory");
    if (it->running)
        say_goodbye(it, SAMPLE_RING_FAILED);
    lose(it, "the samples are those of another program now");
    report(it);
    ring_set_close(&it->rings);
    it->open = 0;
}

/* ------------------------------------------------------------ the samples ------------------------------------------------------------ */

static int put_gap(sender *it, int n, uint64_t end, uint64_t by_radio, uint64_t unlisted) {
    stream *from = &it->streams[n];
    const sample_message message = {.ring = (uint16_t)n, .first = from->next, .count = end - from->next, .by_radio = by_radio, .unlisted = unlisted,
                                    .newest = sample_ring_written(it->rings.rings[n].ring)};
    from->next = end;
    return put_simple(it, MESSAGE_GAP, message);
}

/* The first sample of a ring after so many units */
static uint64_t sample_at(const ring_reader *ring, uint64_t units) {
    const int64_t sample = ring->origin + (int64_t)(units * ring->unit);
    return sample > 0 ? (uint64_t)sample : 0;
}

/* The next samples of ring `late` are not there any more. All rings leave out the same time, up to samples that will be there for a while.
 * It is one gap, also if the radio has lost some of these samples: a few long ones are better than many short ones */
static int jump(sender *it, int late) {
    /* Where a ring that has ended still has samples, unless its program has given up the memory for others, as usrp_source does for other settings: then
     * all of the rest is gone. First the state: what was written before the end is there then */
    const int ended = sample_ring_ended(it->rings.rings[late].ring) != SAMPLE_RING_RUNS;
    const uint64_t units = ring_set_landing(&it->rings);
    const int gone = ended && sample_at(&it->rings.rings[late], units) <= it->streams[late].next;
    int moved = 0;
    take_gaps(it);
    for (int n = 0; n < it->rings.number; n++) {
        const ring_reader *ring = &it->rings.rings[n];
        stream *from = &it->streams[n];
        uint64_t end = gone ? sample_ring_written(ring->ring) : sample_at(ring, units), by_radio = 0, unlisted = 0;
        if (end <= from->next)
            continue;
        moved = 1;
        for (const known_gap *gap; (gap = next_gap(from)) && gap->first < end;) {
            const uint64_t first = gap->first > from->next ? gap->first : from->next, last = gap->first + gap->count;
            end = last > end ? last : end;
            by_radio += last - first;
            unlisted += pass(from, gap);
        }
        const uint64_t samples = end - from->next - by_radio;
        if (samples) {
            from->jumps[from->jumped++ % KNOWN_JUMPS] = (known_jump){from->next, samples};
            from->kept = smaller(from->kept + 1, KNOWN_JUMPS);
            it->lost[n].network += samples;
            it->lost[n].network_gaps++;
        }
        if (!put_gap(it, n, end, by_radio, unlisted))
            return 0;
    }
    if (!moved) /* another ring has not got what this one has, such as a long gap of the radio. That takes a moment */
        pause_for(0.001);
    const losses lost = add_up(it->rings.number, it->lost, it->rates);
    it->ever_lost |= lost.network > 0;
    say_lost("send_samples", &it->said, lost.network, "the network did not take them before they were written over");
    return 1;
}

/* What there is of a ring before this sample, with the gaps. 0 if it cannot go on */
static int send_part(sender *it, int n, uint64_t goal) {
    static struct {
        sample_message header;
        uint8_t samples[MOST_MESSAGE_BYTES];
    } message;
    const sample_ring *ring = it->rings.rings[n].ring;
    stream *from = &it->streams[n];
    const uint64_t written = sample_ring_written(ring);
    take_gaps(it); /* now all that begin before `written` are known */
    while (!stop) {
        const known_gap *gap = next_gap(from);
        if (gap && gap->first <= from->next) {
            const uint64_t end = gap->first + gap->count;
            if (!put_gap(it, n, end, end - from->next, pass(from, gap)))
                return 0;
            continue;
        }
        uint64_t end = smaller(smaller(goal, written), from->next + MOST_MESSAGE_BYTES / from->bytes);
        end = gap ? smaller(end, gap->first) : end;
        if (end <= from->next)
            return 1;
        const uint64_t count = end - from->next;
        if (ring_copy(ring, from->next, count, from->bytes, message.samples))
            return jump(it, n);
        if (ring_set_over(&it->rings, n)) {
            it->over = 1;
            return 0;
        }
        message.header = (sample_message){.ring = (uint16_t)n, .first = from->next, .count = count, .newest = sample_ring_written(ring)};
        sample_message_seal(&message.header, MESSAGE_SAMPLES, (uint32_t)(count * from->bytes));
        if (!put(it, &message, sizeof message.header + message.header.bytes))
            return 0;
        from->next = end;
    }
    return 0;
}

/* The next piece of all rings, or what is there of it after a while */
static void send_piece(sender *it) {
    sample_ring_state state = SAMPLE_RING_RUNS;
    uint64_t least = UINT64_MAX, least_left = UINT64_MAX, goals[MOST_RINGS];
    for (int n = 0; n < it->rings.number; n++) {
        const ring_reader *ring = &it->rings.rings[n];
        /* First the state: what was written before the end is there then */
        const sample_ring_state found = sample_ring_ended(ring->ring);
        const uint64_t next = it->streams[n].next;
        const int64_t samples = (int64_t)next - ring->origin;
        const uint64_t position = samples > 0 ? (uint64_t)samples / ring->unit : 0;
        state = found > state ? found : state;
        least = smaller(least, position);
        if (next < sample_ring_written(ring->ring))
            least_left = smaller(least_left, position);
    }
    /* It is the turn of the ring that is behind the others. But one that has nothing more does not hold them up: they do not end at the same sample */
    const uint64_t units = ((least_left < UINT64_MAX ? least_left : least) / it->step + 1) * it->step;
    const double end = now() + WAIT;
    for (int n = 0; n < it->rings.number; n++) {
        const ring_reader *ring = &it->rings.rings[n];
        goals[n] = sample_at(ring, units);
        if (goals[n] > it->streams[n].next)
            (void)sample_ring_wait(ring->ring, goals[n], end - now());
    }
    int left = 0;
    for (int n = 0; n < it->rings.number; n++) {
        if (!send_part(it, n, goals[n]))
            return;
        left |= it->streams[n].next < sample_ring_written(it->rings.rings[n].ring);
    }
    if (state != SAMPLE_RING_RUNS && !left)
        say_goodbye(it, state);
    else if (now() - it->told > SIGN_OF_LIFE)
        put_simple(it, MESSAGE_ALIVE, (sample_message){.newest = sample_ring_written(it->rings.rings[0].ring)});
}

/* ------------------------------------------------------------ main ------------------------------------------------------------ */

static int start_listening(const char *text) {
    struct sockaddr_storage address;
    const socklen_t size = read_address(text, 1, &address);
    const int yes = 1;
    if (!size) {
        tell(stderr, "send_samples: --listen %s is no address with a port, such as 192.0.2.1:5000 or [2001:db8::1]:5000", text);
        exit(2);
    }
    const int listener = socket(address.ss_family, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    /* Without this it could not start again for a minute, because of its old connections */
    if (listener < 0 || setsockopt(listener, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof yes) < 0 || bind(listener, (struct sockaddr *)&address, size) < 0 ||
        listen(listener, MOST_WAITING) < 0) {
        tell(stderr, "send_samples: cannot listen on %s: %s", text, strerror(errno));
        exit(1);
    }
    socklen_t length = sizeof address;
    char host[256], port[32];
    if (getsockname(listener, (struct sockaddr *)&address, &length) == 0 &&
        getnameinfo((struct sockaddr *)&address, length, host, sizeof host, port, sizeof port, NI_NUMERICHOST | NI_NUMERICSERV) == 0)
        tell(stdout, "listens on %s port %s", host, port);
    return listener;
}

int main(int argc, char **argv) {
    static const struct option options[] = {{"memory", 1, 0, 'm'}, {"listen", 1, 0, 'l'}, {"from", 1, 0, 'f'}, {"seconds", 1, 0, 's'},
                                            {"report", 1, 0, 'r'}, {"help", 0, 0, 'h'},   {0, 0, 0, 0}};
    static sender it; /* too large for the stack */
    const char *memory = NULL, *address = NULL, *from = NULL;
    double seconds = INFINITY;
    open_standard_files();
    it.socket = -1;
    it.report = 10;
    it.rings.ended_too = 1; /* a receiver may still need the rest of them */
    for (int option; (option = getopt_long(argc, argv, "", options, NULL)) != -1;) {
        switch (option) {
        case 'm': memory = optarg; break;
        case 'l': address = optarg; break;
        case 'f': from = optarg; break;
        case 's': seconds = read_number("send_samples", optarg, "seconds"); break;
        case 'r': it.report = read_number("send_samples", optarg, "report"); break;
        case 'h': usage(0);
        default: usage(2);
        }
    }
    it.rings.number = argc - optind;
    if (!memory || !address || !from || it.rings.number < 1 || it.rings.number > MOST_RINGS)
        usage(2);
    if (!read_address(from, 0, &it.from)) {
        tell(stderr, "send_samples: --from %s is no address, such as 192.0.2.2", from);
        return 2;
    }
    for (int n = 0; n < it.rings.number; n++)
        it.rings.rings[n].path = argv[optind + n];
    catch_signals();
    read_boot(it.boot);
    it.listener = start_listening(address);
    it.begun = now();
    it.next_report = it.begun + it.report;
    while (!stop && now() - it.begun < seconds) {
        look_after(&it);
        if (!it.open) {
            if (now() - it.tried > CHECK) {
                it.open = open_rings(&it, memory);
                it.tried = now();
            }
        } else if (now() - it.checked > CHECK) {
            for (int n = 0; n < it.rings.number && !it.over; n++)
                it.over = ring_set_over(&it.rings, n);
            it.checked = now();
        }
        if (it.open && it.running && !it.over)
            send_piece(&it);
        else
            pause_for(0.01);
        if (it.open && it.over)
            close_rings(&it);
    }
    if (it.open)
        report(&it);
    if (!it.ever_open)
        tell(stderr, "send_samples: stopped before there were samples");
    if (it.ever_lost)
        tell(stderr, "send_samples: SAMPLES ARE MISSING, because the network did not take them as fast as they came, or was not there");
    return !it.ever_open ? 1 : it.ever_lost ? 3 : 0;
}
