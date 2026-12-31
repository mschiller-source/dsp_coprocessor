/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Rings of samples over a network: what send_samples and receive_samples say to each other, and what else both need
 *
 * There is one TCP connection for all rings. The receiver opens it. Both sides send messages: a header of 64 bytes, sample_message, and behind it
 * as many bytes as its field `bytes` says. All numbers are little endian. Fields that a message does not use are 0.
 *
 * A sample has the number that it has in the ring of the sender, in all messages. So the receiver knows at each message if something is missing.
 *
 *     sender      HELLO      what rings there are, a sample_message_ring for each. Or why there are none, and then it closes the connection
 *     receiver    REQUEST    the number of the sample that it needs next of each ring, 8 bytes for each. Or that it begins
 *     sender      START      the number of the sample that comes next of each ring, 8 bytes for each. If the receiver begins, these were all taken
 *                            at the same instant, and are multiples of 4. If not, they are what it has asked for
 *     sender      SAMPLES    of one ring. The rings take turns, with pieces of the same time, some milliseconds
 *     sender      GAP        in place of samples that are missing, because the radio has lost them, or because they were written over in the ring
 *                            of the sender before they could be sent. It is one gap for the ring of the receiver, however long it is
 *     sender      END        the program with the radio has ended, or another one has taken its place. All that there was has been sent before
 *     both        ALIVE      from REQUEST and START on, every 0.5 s, so that the other side knows that the connection works
 *
 * SAMPLES and GAP of a ring go on exactly where the one before them has ended. One that does not, or anything else that is not as described here,
 * ends the connection. So does a side that says nothing for 2 s. The receiver then connects again, and its REQUEST says where to go on. Nothing is
 * lost if the samples are still in the ring of the sender. The rings are known by the numbers that Linux gives to a computer that starts, and to a
 * new file. So samples of another ring, whose numbers and times would not fit, never get behind those that the receiver has.
 *
 * `check` finds bytes that were changed on the way, or are missing. It is made of 32 bit words, without a carry: the header with a check of 0,
 * and then the data, filled up with zeros to a multiple of 32 bytes. For each 8 words w[0] to w[7], and with all a 0 before:
 *
 *     a[n] = turn(a[n] + w[n] * 0x85EBCA77) * 0x9E3779B1        turn: 13 bits to the left, and what comes out there goes in on the right
 *
 * In the end, with check = 0 before, for a[0] to a[7]:
 *
 *     check = (check ^ a[n]) * 0x9E3779B1, and then check ^= check >> 15
 *
 * So a change in only one word is always found. A mere sum would not see two changed bits at certain distances.
 *
 * It is no protection against somebody who wants to cheat. Nothing here is secret, and nobody has to prove who he is: this is for a network at home.
 * But no message can do more than bring wrong samples: each field is checked before it is used.
 *
 * In another version, the header, `check` and the version in HELLO and REQUEST stay where they are.
 */
#ifndef SAMPLE_MESSAGE_1_0_H
#define SAMPLE_MESSAGE_1_0_H

#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/socket.h>

#include "ring_reader_1_0.h"

#define SAMPLE_MESSAGE_MAGIC 0x4D706D53u /* the bytes "SmpM" */

enum {
    SAMPLE_MESSAGE_VERSION = 1,
    MOST_MESSAGE_BYTES = 1 << 17,  /* behind a header. It fits into the cache of a small processor */
    LEAST_REPEAT = 64,             /* of a ring. With 1, the zeros of a long gap would take seconds, and nothing else could be done in this time */
};

/* kind */
enum { MESSAGE_HELLO = 1, MESSAGE_REQUEST, MESSAGE_START, MESSAGE_SAMPLES, MESSAGE_GAP, MESSAGE_END, MESSAGE_ALIVE };

/* `count` of HELLO. The first three are a sample_ring_state, and only with them there are rings. BUSY: another receiver is connected */
enum { SENDER_RUNS = SAMPLE_RING_RUNS, SENDER_ENDED = SAMPLE_RING_ENDED, SENDER_FAILED = SAMPLE_RING_FAILED, SENDER_HAS_NO_SAMPLES, SENDER_IS_BUSY };

typedef struct {
    uint32_t magic, check;
    uint16_t kind;
    uint16_t ring;      /* SAMPLES, GAP: which one, from 0. HELLO, REQUEST, START: how many there are, up to MOST_RINGS */
    uint32_t bytes;     /* behind the header, up to MOST_MESSAGE_BYTES */
    uint64_t first;     /* SAMPLES, GAP: the number of the first sample. HELLO, REQUEST: SAMPLE_MESSAGE_VERSION */
    uint64_t count;     /* SAMPLES, GAP: samples, at least 1. HELLO, END: how the program with the radio is. REQUEST: 1 if the receiver goes on, 0 if it begins */
    uint64_t newest;    /* SAMPLES, GAP, ALIVE of the sender: the next sample that its ring gets. So the receiver knows how far behind it is */
    uint64_t by_radio;  /* GAP: so many of these samples were lost by the radio, and the others on the way */
    uint64_t unlisted;  /* GAP: up to so many more gaps of the radio before the end of this one, whose places nobody knows. Their zeros came as samples */
    uint64_t unused;
} sample_message;

/* In HELLO, for each ring */
typedef struct {
    double rate, center, begin;       /* as in sample_ring_config */
    uint64_t capacity;                /* samples */
    uint32_t repeat, bits;            /* repeat: at least LEAST_REPEAT */
    uint32_t sample_bytes;            /* of a sample in SAMPLES: 2 if the ring has up to 8 bits, the upper ones of its 16, or 4. I first */
    uint32_t connector;               /* as in sample_ring_config. 0 from a sender that is older than this field */
    uint64_t inode, made;             /* the file of the ring, and when it was made in ns, or 0 if Linux does not know that */
    uint8_t boot[16];                 /* changes with each start of the computer */
} sample_message_ring;

_Static_assert(sizeof(sample_message) == 64 && offsetof(sample_message, first) == 16 && sizeof(sample_message_ring) == 80, "there are no bytes in between");
_Static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__, "the messages are as they are in memory");

/* Numbers of samples stay below this, so that a sum of two is never too large */
#define MOST_SAMPLES (UINT64_C(1) << 62)

static const double SIGN_OF_LIFE = 0.5; /* seconds from one to the next */
static const double PATIENCE = 2.0;     /* seconds without one, after which the connection is over */

/* Fills in what all messages have. The data is right behind the header */
void sample_message_seal(sample_message *header, uint16_t kind, uint32_t bytes);
/* 1 if this can be a header, so that `bytes` can be used */
int sample_message_starts(const sample_message *header);
/* 1 if a whole message has come as it was sent */
int sample_message_right(const sample_message *header, const void *data);

/* ------------------------------------------------------------ what both programs need ------------------------------------------------------------ */

/* An address as in 192.0.2.1:5000 or [2001:db8::1]:5000, or without the port. Only numbers, no names. Returns its size, or 0 */
socklen_t read_address(const char *text, int has_port, struct sockaddr_storage *address);
int same_host(const struct sockaddr_storage *a, const struct sockaddr_storage *b);
/* What a connection needs, so that its end is found in time. wait: seconds after which recv() and send() come back without having done anything */
void prepare_connection(int socket, double wait);

/* SIGINT, SIGTERM and SIGHUP make this 1. The second one of a kind ends the program at once */
extern volatile sig_atomic_t stop;
void catch_signals(void);

/* A number above 0 for an option, or the program ends */
double read_number(const char *program, const char *text, const char *option);

/* A line for stdout or stderr. If nobody takes it, it is forgotten: a terminal that was stopped, or a connection to one that hangs, must not stop the
 * samples too */
__attribute__((format(printf, 2, 3))) void tell(FILE *stream, const char *format, ...);
/* The same about a connection, for stdout. Somebody could connect again and again, so after a few lines there are no more until say_again() */
__attribute__((format(printf, 1, 2))) void say(const char *format, ...);
void say_again(void);

/* What one ring has lost, in samples */
typedef struct {
    uint64_t radio, radio_gaps, network, network_gaps;
    uint64_t unlisted;  /* gaps of the radio whose places nobody knows. Only the receiver counts these */
} ring_losses;

/* The same in seconds, of the ring that has lost most */
typedef struct {
    double radio, network;
    uint64_t radio_gaps, network_gaps, unlisted;
} losses;

losses add_up(int number, const ring_losses *rings, const double *rates);
/* On the screen at once, but not more than once a second. The state is in told, which begins with zeros */
typedef struct {
    double seconds, at;
} told_losses;
void say_lost(const char *program, told_losses *told, double seconds, const char *reason);

#endif
