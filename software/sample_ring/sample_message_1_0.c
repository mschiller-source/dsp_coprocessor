/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See sample_message_1_0.h
 */
#define _GNU_SOURCE

#include "sample_message_1_0.h"

#include <fcntl.h>
#include <math.h>
#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/time.h>
#include <unistd.h>

/* ------------------------------------------------------------ messages ------------------------------------------------------------ */

enum { COLUMNS = 8, ROW = COLUMNS * 4 };

typedef struct {
    uint32_t a[COLUMNS];
} sums;

/* bytes: a multiple of ROW. The inner loops have a fixed length, so that gcc makes vectors of them with -O2 already */
static void sum_up(sums *all, const uint8_t *data, size_t bytes) {
    sums result = *all; /* here gcc knows that nothing else is in the same place */
    for (; bytes; bytes -= ROW, data += ROW) {
        uint32_t words[COLUMNS];
        memcpy(words, data, ROW);
        for (int n = 0; n < COLUMNS; n++) {
            const uint32_t sum = result.a[n] + words[n] * 0x85EBCA77u;
            result.a[n] = (sum << 13 | sum >> 19) * 0x9E3779B1u;
        }
    }
    *all = result;
}

static uint32_t check_of(const sample_message *header, const uint8_t *data) {
    sums all = {{0}};
    sample_message copy = *header;
    const size_t rest = header->bytes % ROW;
    copy.check = 0;
    sum_up(&all, (const uint8_t *)&copy, sizeof copy);
    sum_up(&all, data, header->bytes - rest);
    if (rest) {
        uint8_t last[ROW] = {0};
        memcpy(last, data + header->bytes - rest, rest);
        sum_up(&all, last, ROW);
    }
    uint32_t check = 0;
    for (int n = 0; n < COLUMNS; n++) {
        check = (check ^ all.a[n]) * 0x9E3779B1u;
        check ^= check >> 15;
    }
    return check;
}

void sample_message_seal(sample_message *header, uint16_t kind, uint32_t bytes) {
    header->magic = SAMPLE_MESSAGE_MAGIC;
    header->kind = kind;
    header->bytes = bytes;
    header->check = check_of(header, (const uint8_t *)(header + 1));
}

int sample_message_starts(const sample_message *header) {
    return header->magic == SAMPLE_MESSAGE_MAGIC && header->bytes <= MOST_MESSAGE_BYTES;
}

int sample_message_right(const sample_message *header, const void *data) {
    return sample_message_starts(header) && header->check == check_of(header, data);
}

/* ------------------------------------------------------------ addresses and connections ------------------------------------------------------------ */

socklen_t read_address(const char *text, int has_port, struct sockaddr_storage *address) {
    char host[256];
    const char *port = NULL, *end = text + strlen(text);
    if (has_port) {
        port = strrchr(text, ':');
        if (!port)
            return 0;
        end = port++;
        const size_t digits = strspn(port, "0123456789");
        if (!digits || digits > 5 || port[digits] || atoi(port) > UINT16_MAX) /* getaddrinfo() would take another one in its place, without a word */
            return 0;
    }
    if (*text == '[' && end > text && end[-1] == ']') {
        text++;
        end--;
    } else if (has_port && memchr(text, ':', (size_t)(end - text))) { /* nobody can tell where the port begins */
        return 0;
    }
    const size_t length = (size_t)(end - text);
    if (!length || length >= sizeof host)
        return 0;
    memcpy(host, text, length);
    host[length] = 0;
    const struct addrinfo wanted = {.ai_flags = AI_NUMERICHOST | AI_NUMERICSERV, .ai_family = AF_UNSPEC, .ai_socktype = SOCK_STREAM};
    struct addrinfo *found;
    if (getaddrinfo(host, port, &wanted, &found))
        return 0;
    const socklen_t size = found->ai_addrlen;
    memset(address, 0, sizeof *address);
    memcpy(address, found->ai_addr, size);
    freeaddrinfo(found);
    return size;
}

/* All as IPv6. One of IPv4 can also come in this form, if somebody listens on [::] */
static struct in6_addr host_of(const struct sockaddr_storage *address, uint32_t *scope) {
    *scope = 0;
    if (address->ss_family == AF_INET6) {
        const struct sockaddr_in6 *six = (const struct sockaddr_in6 *)address;
        *scope = six->sin6_scope_id;
        return six->sin6_addr;
    }
    struct in6_addr result = {{{0}}};
    result.s6_addr[10] = result.s6_addr[11] = 0xFF;
    memcpy(&result.s6_addr[12], &((const struct sockaddr_in *)address)->sin_addr, 4);
    return result;
}

int same_host(const struct sockaddr_storage *a, const struct sockaddr_storage *b) {
    uint32_t scope_a, scope_b;
    const struct in6_addr host_a = host_of(a, &scope_a), host_b = host_of(b, &scope_b);
    return !memcmp(&host_a, &host_b, sizeof host_a) && (!scope_a || !scope_b || scope_a == scope_b);
}

void prepare_connection(int socket, double wait) {
    const int yes = 1;
    const unsigned patience = (unsigned)(PATIENCE * 1000);
    const struct timeval time = {(time_t)wait, (suseconds_t)((wait - floor(wait)) * 1e6)};
    /* None of these can fail for a connection */
    (void)setsockopt(socket, IPPROTO_TCP, TCP_NODELAY, &yes, sizeof yes);
    (void)setsockopt(socket, IPPROTO_TCP, TCP_USER_TIMEOUT, &patience, sizeof patience);
    (void)setsockopt(socket, SOL_SOCKET, SO_RCVTIMEO, &time, sizeof time);
    (void)setsockopt(socket, SOL_SOCKET, SO_SNDTIMEO, &time, sizeof time);
}

/* ------------------------------------------------------------ the programs ------------------------------------------------------------ */

volatile sig_atomic_t stop;

static void on_signal(int number) {
    (void)number;
    stop = 1;
}

void catch_signals(void) {
    const struct sigaction action = {.sa_handler = on_signal, .sa_flags = (int)SA_RESETHAND}, ignore = {.sa_handler = SIG_IGN};
    struct sigaction before;
    sigaction(SIGINT, &action, NULL);
    sigaction(SIGTERM, &action, NULL);
    if (sigaction(SIGHUP, NULL, &before) == 0 && before.sa_handler != SIG_IGN) /* nohup is stronger */
        sigaction(SIGHUP, &action, NULL);
    sigaction(SIGPIPE, &ignore, NULL); /* nobody reads the lines any more */
}

double read_number(const char *program, const char *text, const char *option) {
    char *end;
    const double value = strtod(text, &end);
    if (end == text || *end || !isfinite(value) || !(value > 0)) {
        fprintf(stderr, "%s: %s is no number above 0 for --%s\n", program, text, option);
        exit(2);
    }
    return value;
}

/* Where the lines go. If only a part of a line fits into a terminal, poll() says that there is room, and write() waits for the rest. So a terminal is opened
 * once more, to write without waiting: the flag for that would else count for all programs that share it with this one, such as the shell */
static int screen_of(FILE *stream) {
    static int screens[STDERR_FILENO + 1] = {-1, -1, -1};
    const int shared = fileno(stream);
    int *own = &screens[shared];
    if (*own < 0 && isatty(shared)) {
        char path[32];
        snprintf(path, sizeof path, "/proc/self/fd/%d", shared);
        *own = open(path, O_WRONLY | O_NONBLOCK | O_NOCTTY | O_CLOEXEC);
    }
    *own = *own < 0 ? shared : *own; /* also if it is the terminal of somebody else, who does not allow that */
    return *own;
}

static void tell_all(FILE *stream, const char *format, va_list values, const char *end) {
    char line[2048];
    struct pollfd screen = {screen_of(stream), POLLOUT, 0};
    const int length = vsnprintf(line, sizeof line / 2, format, values);
    const size_t text = length < 0 ? 0 : (size_t)smaller((uint64_t)length, sizeof line / 2 - 1);
    const size_t more = (size_t)snprintf(line + text, sizeof line - text, "%s\n", end);
    if (poll(&screen, 1, 0) == 1 && screen.revents & POLLOUT)
        (void)!write(screen.fd, line, text + more);
}

void tell(FILE *stream, const char *format, ...) {
    va_list values;
    va_start(values, format);
    tell_all(stream, format, values, "");
    va_end(values);
}

static int said;

void say(const char *format, ...) {
    enum { MOST = 10 };
    if (said >= MOST)
        return;
    said++;
    va_list values;
    va_start(values, format);
    tell_all(stdout, format, values, said == MOST ? " (and nothing more of this kind until the next line about the losses)" : "");
    va_end(values);
}

void say_again(void) {
    said = 0;
}

losses add_up(int number, const ring_losses *rings, const double *rates) {
    losses all = {0, 0, 0, 0, 0};
    for (int n = 0; n < number; n++) {
        all.radio = fmax(all.radio, (double)rings[n].radio / rates[n]);
        all.network = fmax(all.network, (double)rings[n].network / rates[n]);
        all.radio_gaps = rings[n].radio_gaps > all.radio_gaps ? rings[n].radio_gaps : all.radio_gaps;
        all.network_gaps = rings[n].network_gaps > all.network_gaps ? rings[n].network_gaps : all.network_gaps;
        all.unlisted = rings[n].unlisted > all.unlisted ? rings[n].unlisted : all.unlisted;
    }
    return all;
}

void say_lost(const char *program, told_losses *told, double seconds, const char *reason) {
    const double time = now();
    if (!(seconds > told->seconds) || (told->seconds > 0 && time - told->at < 1))
        return;
    tell(stderr, "%s: LOST %.3f s OF SAMPLES, now %.3f s in all: %s", program, seconds - told->seconds, seconds, reason);
    told->seconds = seconds;
    told->at = time;
}
