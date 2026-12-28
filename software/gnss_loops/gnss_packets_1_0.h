/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Takes satellites through the tracking block of the FPGA: samples in, measurements out, with the loops of gnss_loops_1_0
 *
 *     gnss_packets *packets = gnss_packets_new(&config);
 *     for each piece of the samples, such as 5 ms:
 *         gnss_packets_send(packets, satellites, number, address, samples, seconds);   one packet for every 4 satellites
 *         gnss_packets_take(packets, scale, periods, room, counts, seconds);           what has come of the oldest piece
 *
 * The block works while the program sends the next piece, if gnss_packets_take() begins some pieces behind gnss_packets_send(). What comes back
 * is kept until it is taken. So the measurements do not depend on how fast the block or the program is.
 *
 * It is the same as send() and take() of Block in dsp_coproc_python/gnss/packets_1_0.py. After an error only gnss_packets_free() is of use, and
 * the DMA channels have to be stopped and started.
 */
#ifndef GNSS_PACKETS_1_0_H
#define GNSS_PACKETS_1_0_H

#include <stdint.h>

#include "../dsp_dma/dsp_dma_1_0.h"
#include "gnss_loops_1_0.h"

enum { GNSS_CHANNELS = 4 };  /* satellites in a packet */

enum {
    GNSS_OK = 0,
    GNSS_TIMEOUT = -1,    /* the block, or the DMA, did not move on in time */
    GNSS_STOPPED = -2,    /* a DMA channel has stopped */
    GNSS_REFUSED = -3,    /* the block has refused a packet */
    GNSS_WRONG = -4,      /* what came back is not the answer to the oldest packet, or has no room. It may be that the FPGA has dropped one */
    GNSS_TOO_MANY = -5,   /* more pieces wait than there is room for, or none does */
    GNSS_SETTINGS = -6,   /* the loops have no settings for this piece */
    GNSS_NO_SEND = -7     /* the DMA cannot send such a packet */
};

typedef struct {
    dsp_hardware hardware;
    dsp_channel from_software, to_software;  /* just started */
    const uint64_t *header;     /* of a packet, a multiple of 16 bytes: the route, and settings with no satellite. It is copied, and each
                                 * packet gets its number as the tag */
    uint32_t header_words;
    uint32_t common;            /* the word of the header with the mask of the satellites in its lowest 8 bits */
    uint32_t first;             /* the word of the header where the settings of the first satellite begin */
    uint32_t most_packets;      /* that have been sent, and not taken */
    uint32_t most_records;      /* in one packet, of all satellites */
} gnss_packets_config;

typedef struct gnss_packets gnss_packets;

/* NULL without memory, or if the configuration makes no sense */
gnss_packets *gnss_packets_new(const gnss_packets_config *config);
void gnss_packets_free(gnss_packets *packets);

/* Sends a piece of the samples once for every 4 of these satellites.
 * address: of the samples, for the DMA, after their sync_for_device. They have to stay there until gnss_packets_take() has taken this piece
 * seconds: how long it may take until something moves on */
int gnss_packets_send(gnss_packets *packets, gnss_satellite *const *satellites, uint32_t number, uint64_t address, uint32_t samples,
                      double seconds);

/* Gives the loops what has come back of the oldest piece, and waits for it if it has to.
 * scale: what a sum is multiplied with
 * periods: gets the measurements, those of satellite n of that piece from periods[n * room] on
 * counts: gets how many each satellite has. 0 for one that is hopeless, see gnss_take() */
int gnss_packets_take(gnss_packets *packets, double scale, gnss_period *periods, uint32_t room, uint32_t *counts, double seconds);

#endif
