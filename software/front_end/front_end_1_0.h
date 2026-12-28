/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * From one ring of samples to several narrower ones, by the FPGA: the DMA reads the wide stream from its ring, sends it through the NCO, the
 * multiplier and the FIR once for each band, and writes the results into the ring of the band. The processor touches no sample.
 *
 * All bands of a packet begin at nearly the same time in the wide stream, and each has `samples` new ones. A packet also needs those before
 * its first result, so the packets overlap: see down_converter_1_0.py. Its headers are made there. Here only the phase of the oscillator changes.
 *
 * Nothing waits for a front end that is too slow. What was written over in the ring before the DMA has read it is missing in the bands: they
 * have zeros there, and sample_ring_gap() says so. The numbers of the samples go on. Gaps of the source are only zeros here, ask the source.
 */
#ifndef FRONT_END_1_0_H
#define FRONT_END_1_0_H

#include <stdint.h>

#include "../dsp_dma/dsp_dma_1_0.h"
#include "../sample_ring/sample_ring_1_0.h"

enum { FRONT_END_BANDS = 8 };

typedef struct {
    const uint64_t *header;  /* header_words of them */
    uint64_t phase_step;     /* of the oscillator for each sample, in 1 / 2^48 turns */
    uint32_t start;          /* the first sample of packet 0 in the source. A multiple of 4 */
    uint32_t count;          /* samples in a packet, with those that overlap. At most the `repeat` of the source */
    uint32_t results;        /* that come back. A multiple of 64 */
    sample_ring *ring;       /* for them. Nobody else may write to it. Its memory is not in the cache */
} front_end_band;

typedef struct {
    dsp_hardware hardware;
    dsp_channel from_software;    /* its buffers have room for a header. At least 2 * bands * packets + 1 descriptors */
    dsp_channel to_software;      /* started without buffers. As above, and at least 3 * bands * packets + 1 descriptors */
    const sample_ring *source;
    const front_end_band *bands;
    uint32_t number;              /* of the bands */
    uint32_t header_words;        /* a multiple of 32, so that the results begin in a buffer of their own */
    uint32_t phase_word;          /* the one of the header with the phase of the first sample. In the header it is that of sample `start` */
    uint32_t samples;             /* from the start of a packet to that of the next one. A multiple of 4 */
    uint32_t packets;             /* so many can be on their way */
    uint64_t first;               /* the packet to begin with: sample 0 of the bands is its first result */
    double timeout;               /* seconds until something has to come back from the FPGA */
} front_end_config;

typedef struct {
    uint64_t packets;    /* that are done, for all bands */
    uint64_t lost;       /* results that are missing in the bands. For each band one packet counts by itself */
    uint64_t saturated;  /* the same for those with samples that were too large for the filter or the memory */
} front_end_counts;

typedef struct front_end front_end;

/* What front_end_run() returns. After an error both channels have to be stopped */
enum {
    FRONT_END_RUNS = 0,
    FRONT_END_ENDED = 1,      /* the source has ended, and all of it is done. Its state is now that of the bands too */
    FRONT_END_TIMEOUT = -1,
    FRONT_END_STOPPED = -2,   /* a DMA channel has stopped */
    FRONT_END_REFUSED = -3,   /* a block has marked a packet with an error */
    FRONT_END_WRONG = -4      /* what has come back is not the answer to the oldest packet */
};

/* NULL if the settings make no sense, or without memory */
front_end *front_end_new(const front_end_config *config);
/* Not before both channels are stopped */
void front_end_free(front_end *f);

/* Works for so many seconds, and not longer than until the source ends */
int front_end_run(front_end *f, double seconds);

front_end_counts front_end_done(const front_end *f);

#endif
