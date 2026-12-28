/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * The loops that follow navigation satellites with the tracking block of the FPGA: all that has to be done for each packet
 *
 * It is the same as Channel in dsp_coproc_python/gnss/tracking_1_0.py and Follower in packets_1_0.py, and gives the same numbers. The reasons for
 * what it does are there. ip/pkt_tracker/docs/pkt_tracker_1_0.md has the settings in the header and the records.
 *
 *     gnss_satellite *satellite = gnss_new(&config, first, code_phase, doppler);
 *     for each packet of samples:
 *         gnss_settings(satellite, samples, words);    8 words of the header. This may be some packets ahead
 *         ... the packet goes through the FPGA ...
 *         count = gnss_take(satellite, records, number, channel, scale, periods, room);
 *     gnss_free(satellite);
 *
 * Only gnss_new() takes memory. Different satellites can be used in different threads at the same time.
 */
#ifndef GNSS_LOOPS_1_0_H
#define GNSS_LOOPS_1_0_H

#include <stdint.h>

enum {
    GNSS_TAPS = 6,           /* early, prompt, late, the prompt one of the data, very early, very late */
    GNSS_CORRELATORS = 8,    /* in a record */
    GNSS_CHANNEL_WORDS = 8,  /* in the header, for each satellite */
    GNSS_MOST_WAITING = 16,  /* packets that have settings, and no records yet */
    GNSS_NOT_KNOWN = -1      /* the place in the secondary code */
};

/* As it comes from the FPGA, little endian */
typedef struct {
    uint32_t end;  /* samples of the packet up to the end of the record */
    uint8_t channel, flags, reserved, kind;
    int32_t sums[GNSS_CORRELATORS][2];
} gnss_record;

/* What the loops have measured in one period of the code */
typedef struct {
    double first;       /* sample number, from the first one of the first packet */
    double code_phase;  /* chips at that sample */
    double doppler;     /* Hz */
    double turns;       /* of the Doppler shift since the start */
    float sums[GNSS_TAPS][2];
} gnss_period;

typedef struct {
    double rate;                  /* samples a second */
    double chip_rate;             /* Hz */
    double carrier;               /* Hz, of the satellite without its Doppler shift */
    double offset;                /* Hz, from the centre of the samples to that carrier */
    double bandwidth;             /* Hz, of the carrier loop */
    double spacing;               /* chips from the prompt correlator to the early and the late one */
    double slope;                 /* how fast the correlation falls beside its peak, for each chip */
    uint64_t correlators[2];      /* the last two words of the settings, as they are */
    const int8_t *secondary;      /* +1 and -1, the secondary code of the pilot. It is copied. NULL without one */
    int32_t secondary_chips;
    int32_t chips;                /* in a period of the code */
    int32_t taps;                 /* 6 if there are side peaks, as with BOC(1,1), and 4 if not */
    uint16_t base_a, base_b;      /* where the codes are in the code memory */
    int32_t stop;                 /* not 0: gives a satellite up that is not there after 3 seconds, see gnss_hopeless() */
} gnss_config;

typedef struct gnss_satellite gnss_satellite;

/* first: the sample at which a period of the code begins, or up to half a chip away from it, with this phase of the code in chips.
 * The first packet begins at sample 0. NULL without memory, or if the configuration makes no sense. */
gnss_satellite *gnss_new(const gnss_config *config, double first, double code_phase, double doppler);
void gnss_free(gnss_satellite *satellite);

/* The settings of the satellite in the next packet, which has so many samples. 0, or -1 if too many packets wait for their records, or
 * if the block cannot work with these settings. Then nothing has changed. */
int gnss_settings(gnss_satellite *satellite, uint32_t samples, uint64_t words[GNSS_CHANNEL_WORDS]);

/* The records of the oldest packet that has none yet. Those of other channels are passed over.
 * scale: what a sum is multiplied with
 * periods: gets the measurements, one for each period of the code that is complete now
 * room: how many fit in there. There are never more than the packet has records of this channel
 * Returns how many there are, or -1 if no packet waits, if there is not enough room, or if a record of the channel is missing.
 * Behind such a gap the loops cannot go on, so the satellite is hopeless then. It takes a new one to follow it again. */
int gnss_take(gnss_satellite *satellite, const gnss_record *records, uint32_t number, uint8_t channel, double scale, gnss_period *periods,
              uint32_t room);

/* 1 if there was no satellite in the third second, or after a gap. From then on gnss_take() measures nothing any more */
int gnss_hopeless(const gnss_satellite *satellite);

/* The chip of the secondary code in the first period, or GNSS_NOT_KNOWN.
 * sign: gets -1 if the carrier loop holds the pilot half a turn away, otherwise 1. NULL if nobody wants to know */
int32_t gnss_secondary(const gnss_satellite *satellite, int32_t *sign);

#endif
