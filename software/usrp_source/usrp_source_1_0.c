/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Live samples of a USRP, such as a B205mini, for a ring of samples. See usage(), sample_ring_1_0.h and README.md
 *
 * This source is ours. But it links to UHD of Ettus Research, which is under the GPL, version 3 or later. So the compiled program can only be
 * passed on under the terms of the GPL. Nothing else in this repository needs this folder: see README.md for how to remove it.
 */
#define _DEFAULT_SOURCE

#include <errno.h>
#include <getopt.h>
#include <inttypes.h>
#include <math.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <uhd.h>

#include "../sample_ring/sample_memory_1_0.h"

static volatile sig_atomic_t stop;

static void on_signal(int number) {
    (void)number;
    stop = 1;
}

static _Noreturn void usage(int code) {
    fputs("usrp_source --memory PATH [options]\n"
          "\n"
          "  --memory PATH      for the samples: a device of u-dma-buf such as /dev/dsp-coproc-samples, or a file for tests\n"
          "  --bytes N          size of that file. A device has a size already\n"
          "  --cached           use the cache of the processor for a device\n"
          "  --ring FILE        for the readers, /dev/shm/dsp-coproc-samples if not given\n"
          "  --repeat N         the longest piece that a reader reads, in samples: 65536 if not given\n"
          "  --rate HZ          56e6 if not given, the most that Ettus recommends\n"
          "  --center HZ        1582.5e6 if not given: L1 of GPS, Galileo, BeiDou and GLONASS\n"
          "  --gain DB          50 if not given. The level should be about -30 dB, so that also 8 bits are enough and there is room for disturbances\n"
          "  --format sc8       over USB: sc8, sc12 or sc16, the bits for I and for Q each. sc8 if not given\n"
          "  --antenna NAME     RX2 if not given, or TX/RX\n"
          "  --clock SOURCE     internal if not given, or external for 10 MHz at the input REF\n"
          "  --device ARGS      for UHD, type=b200,num_recv_frames=1000 if not given\n"
          "  --stream ARGS      for UHD, spp=4090 for sc8 and nothing for the others if not given\n"
          "  --seconds X        stop after so much time. Without it, it runs until SIGINT or SIGTERM\n"
          "  --report X         seconds between two lines about losses and level: 10 if not given\n",
          code ? stderr : stdout);
    exit(code);
}

static double number(const char *text, const char *option) {
    char *end;
    const double value = strtod(text, &end);
    if (end == text || *end || !isfinite(value) || value < 0) {
        fprintf(stderr, "usrp_source: %s is no number for --%s\n", text, option);
        exit(2);
    }
    return value;
}

static _Noreturn void fail(const char *what) {
    fprintf(stderr, "usrp_source: %s: %s\n", what, strerror(errno));
    exit(1);
}

/* 1 if UHD did it */
static int did(uhd_error error, const char *what) {
    char text[1024] = "";
    if (error == UHD_ERROR_NONE)
        return 1;
    uhd_get_last_error(text, sizeof text);
    fprintf(stderr, "usrp_source: cannot %s: %s (error %d of UHD)\n", what, text[0] ? text : "no reason given", (int)error);
    return 0;
}

typedef struct {
    uhd_usrp_handle usrp;
    uhd_rx_streamer_handle streamer;
    uhd_rx_metadata_handle metadata;
    double rate, center;
    size_t most;             /* samples in a packet */
    int started;
} radio;

typedef struct {
    double rate, center, gain;
    char *format, *antenna, *clock, *device, *stream;
} radio_settings;

static int start_radio(radio *usrp, const radio_settings *settings) {
    char device[512];
    size_t channel = 0;
    uhd_stream_args_t stream = {"sc16", settings->format, settings->stream, &channel, 1};
    uhd_tune_request_t tune = {.target_freq = settings->center, .rf_freq_policy = UHD_TUNE_REQUEST_POLICY_AUTO,
                               .dsp_freq_policy = UHD_TUNE_REQUEST_POLICY_AUTO, .args = ""};
    uhd_tune_result_t tuned;
    double gain;
    /* Then a sample is one period of its clock, and nothing in the radio changes the rate */
    const int length = snprintf(device, sizeof device, "%s%smaster_clock_rate=%.0f", settings->device, *settings->device ? "," : "", settings->rate);
    if (length < 0 || length >= (int)sizeof device) {
        fputs("usrp_source: --device is too long\n", stderr);
        return 0;
    }
    if (!did(uhd_usrp_make(&usrp->usrp, device), "open the radio") ||
        !did(uhd_usrp_set_clock_source(usrp->usrp, settings->clock, 0), "set the clock") ||
        !did(uhd_usrp_set_rx_rate(usrp->usrp, settings->rate, 0), "set the rate") ||
        !did(uhd_usrp_get_rx_rate(usrp->usrp, 0, &usrp->rate), "read the rate") ||
        !did(uhd_usrp_set_rx_freq(usrp->usrp, &tune, 0, &tuned), "set the frequency") ||
        !did(uhd_usrp_get_rx_freq(usrp->usrp, 0, &usrp->center), "read the frequency") ||
        !did(uhd_usrp_set_rx_antenna(usrp->usrp, settings->antenna, 0), "choose the antenna") ||
        !did(uhd_usrp_set_rx_bandwidth(usrp->usrp, settings->rate, 0), "set the bandwidth") ||
        !did(uhd_usrp_set_rx_agc(usrp->usrp, false, 0), "switch the automatic gain off") ||
        !did(uhd_usrp_set_rx_gain(usrp->usrp, settings->gain, 0, ""), "set the gain") ||
        !did(uhd_usrp_get_rx_gain(usrp->usrp, 0, "", &gain), "read the gain"))
        return 0;
    if (fabs(usrp->rate - settings->rate) > 1e-3 || fabs(usrp->center - settings->center) > 100) {
        fprintf(stderr, "usrp_source: the radio makes %.3f Hz at %.3f Hz of what was asked for\n", usrp->rate, usrp->center);
        return 0;
    }
    if (!did(uhd_rx_streamer_make(&usrp->streamer), "make a stream") || !did(uhd_rx_metadata_make(&usrp->metadata), "make a stream") ||
        !did(uhd_usrp_get_rx_stream(usrp->usrp, &stream, usrp->streamer), "open the stream") ||
        !did(uhd_rx_streamer_max_num_samps(usrp->streamer, &usrp->most), "read the size of the packets"))
        return 0;
    printf("%.6f MSPS around %.6f MHz, %s over USB, gain %.1f dB, %zu samples in a packet\n", usrp->rate / 1e6, usrp->center / 1e6, settings->format, gain,
           usrp->most);
    fflush(stdout);
    if (uhd_set_thread_priority(0.5f, true) != UHD_ERROR_NONE)
        fputs("usrp_source: no real-time priority, so samples may get lost. See README.md\n", stderr);
    const uhd_stream_cmd_t start = {.stream_mode = UHD_STREAM_MODE_START_CONTINUOUS, .stream_now = true};
    usrp->started = did(uhd_rx_streamer_issue_stream_cmd(usrp->streamer, &start), "start the stream");
    return usrp->started;
}

static void stop_radio(radio *usrp) {
    const uhd_stream_cmd_t end = {.stream_mode = UHD_STREAM_MODE_STOP_CONTINUOUS, .stream_now = true};
    if (usrp->started)
        (void)did(uhd_rx_streamer_issue_stream_cmd(usrp->streamer, &end), "stop the stream");
    if (usrp->metadata)
        uhd_rx_metadata_free(&usrp->metadata);
    if (usrp->streamer)
        uhd_rx_streamer_free(&usrp->streamer);
    if (usrp->usrp)
        uhd_usrp_free(&usrp->usrp);
}

/* The time of the first sample that came, and what has gone wrong */
typedef struct {
    int known;
    int64_t seconds;
    double fraction;
    uint64_t overflows, bad;
} progress;

/* Takes up to one packet into the ring. 0 if it cannot go on */
static int take(radio *usrp, sample_ring *ring, progress *state, int16_t *spare) {
    uint32_t room;
    int16_t *place = sample_ring_room(ring, (uint32_t)usrp->most, &room);
    void *buffers[1] = {place};
    size_t count = 0, offset = 0;
    uhd_rx_metadata_error_code_t error;
    /* One packet each time, because only the first sample has its time in the metadata */
    if (!did(uhd_rx_streamer_recv(usrp->streamer, buffers, room, &usrp->metadata, 1.0, true, &count), "receive samples") ||
        !did(uhd_rx_metadata_error_code(usrp->metadata, &error), "read what came with the samples"))
        return 0;
    switch (error) {
    case UHD_RX_METADATA_ERROR_CODE_NONE:
        break;
    case UHD_RX_METADATA_ERROR_CODE_OVERFLOW: /* UHD starts the stream again. The time of the next packet says how many are missing */
        state->overflows++;
        return 1;
    case UHD_RX_METADATA_ERROR_CODE_BAD_PACKET:
        state->bad++;
        return 1;
    default:
        if (!stop)
            fprintf(stderr, "usrp_source: %s (code %d of UHD)\n",
                    error == UHD_RX_METADATA_ERROR_CODE_TIMEOUT ? "the radio sends nothing any more" : "the stream has ended", (int)error);
        return stop;
    }
    if (!count)
        return 1;
    /* The rest of a packet that did not fit into one piece of the ring comes right after its first part, and there is no loss in between */
    if (!did(uhd_rx_metadata_fragment_offset(usrp->metadata, &offset), "read what came with the samples"))
        return 0;
    if (!offset) {
        bool has_time = false;
        int64_t seconds;
        double fraction;
        if (!did(uhd_rx_metadata_has_time_spec(usrp->metadata, &has_time), "read the time of the samples") ||
            !did(uhd_rx_metadata_time_spec(usrp->metadata, &seconds, &fraction), "read the time of the samples"))
            return 0;
        if (!has_time) {
            fputs("usrp_source: the samples have no time, so nobody can know if some are missing\n", stderr);
            return 0;
        }
        if (!state->known) {
            state->known = 1;
            state->seconds = seconds;
            state->fraction = fraction;
        }
        const uint64_t written = sample_ring_written(ring);
        /* Good for years: 53 bits, and the rate is a whole number */
        const double first = (double)(seconds - state->seconds) * usrp->rate + (fraction - state->fraction) * usrp->rate;
        const int64_t missing = llround(first) - (int64_t)written;
        if (missing < 0) {
            fprintf(stderr, "usrp_source: the time of the radio went back by %" PRId64 " samples\n", -missing);
            return 0;
        }
        if (missing) {
            /* They are in the place of those that are missing */
            memcpy(spare, place, count * SAMPLE_BYTES);
            sample_ring_lost(ring, (uint64_t)missing);
            for (size_t done = 0; done < count; done += room) {
                place = sample_ring_room(ring, (uint32_t)(count - done), &room);
                memcpy(place, spare + 2 * done, (size_t)room * SAMPLE_BYTES);
                sample_ring_done(ring, room);
            }
            return 1;
        }
    }
    sample_ring_done(ring, (uint32_t)count);
    return 1;
}

/* dB of full scale, of the last samples */
static double level(const sample_ring *ring) {
    enum { NUMBER = 4096 };
    const uint64_t written = sample_ring_written(ring);
    const uint32_t number = (uint32_t)(written < NUMBER ? written : NUMBER);
    double sum = 0;
    if (!number || number > sample_ring_settings(ring).repeat)
        return -INFINITY;
    const int16_t *samples = sample_ring_samples(ring, written - number);
    for (uint32_t n = 0; n < 2 * number; n++)
        sum += (double)samples[n] * samples[n];
    return 10 * log10(sum / (2.0 * number) / (32768.0 * 32768.0));
}

static void report(const sample_ring *ring, const progress *state) {
    uint64_t missing;
    const uint64_t gaps = sample_ring_gaps(ring, &missing), written = sample_ring_written(ring);
    printf("%.1f s: %" PRIu64 " gaps with %" PRIu64 " samples, %.2g of all; %" PRIu64 " overflows, %" PRIu64 " bad packets; level %.1f dB\n",
           (double)written / sample_ring_settings(ring).rate, gaps, missing, written ? (double)missing / (double)written : 0, state->overflows, state->bad,
           level(ring));
    fflush(stdout);
}

int main(int argc, char **argv) {
    static const struct option options[] = {{"memory", 1, 0, 'm'}, {"bytes", 1, 0, 'b'},  {"cached", 0, 0, 'c'},  {"ring", 1, 0, 'r'},
                                            {"repeat", 1, 0, 'p'}, {"rate", 1, 0, 'R'},   {"center", 1, 0, 'C'},  {"gain", 1, 0, 'g'},
                                            {"format", 1, 0, 'f'}, {"antenna", 1, 0, 'a'}, {"clock", 1, 0, 'k'},  {"device", 1, 0, 'd'},
                                            {"stream", 1, 0, 's'}, {"seconds", 1, 0, 'S'}, {"report", 1, 0, 'e'}, {"help", 0, 0, 'h'},
                                            {0, 0, 0, 0}};
    const char *memory_path = NULL, *ring_path = "/dev/shm/dsp-coproc-samples";
    radio_settings settings = {56e6, 1582.5e6, 50, "sc8", "RX2", "internal", "type=b200,num_recv_frames=1000", NULL};
    double bytes = 0, repeat = 65536, seconds = INFINITY, interval = 10;
    int cached = 0;
    for (int option; (option = getopt_long(argc, argv, "", options, NULL)) != -1;) {
        switch (option) {
        case 'm': memory_path = optarg; break;
        case 'b': bytes = number(optarg, "bytes"); break;
        case 'c': cached = 1; break;
        case 'r': ring_path = optarg; break;
        case 'p': repeat = number(optarg, "repeat"); break;
        case 'R': settings.rate = number(optarg, "rate"); break;
        case 'C': settings.center = number(optarg, "center"); break;
        case 'g': settings.gain = number(optarg, "gain"); break;
        case 'f': settings.format = optarg; break;
        case 'a': settings.antenna = optarg; break;
        case 'k': settings.clock = optarg; break;
        case 'd': settings.device = optarg; break;
        case 's': settings.stream = optarg; break;
        case 'S': seconds = number(optarg, "seconds"); break;
        case 'e': interval = number(optarg, "report"); break;
        case 'h': usage(0);
        default: usage(2);
        }
    }
    const uint32_t bits = !strcmp(settings.format, "sc8") ? 8 : !strcmp(settings.format, "sc12") ? 12 : !strcmp(settings.format, "sc16") ? 16 : 0;
    if (optind != argc || !memory_path || !bits || !(settings.rate > 0) || floor(settings.rate) != settings.rate || repeat < 1 || repeat > UINT32_MAX ||
        !(interval > 0))
        usage(2);
    /* With the 4092 samples that UHD takes for 8 bits, the buffer in the radio overflows at the full rate */
    if (!settings.stream)
        settings.stream = bits == 8 ? "spp=4090" : "";

    sample_memory memory;
    if (sample_memory_open(&memory, memory_path, (size_t)bytes, cached) < 0)
        fail(memory_path);
    memset(memory.ring.data, 0, memory.ring.bytes); /* so that Linux does not have to get each page when a sample waits for it */
    const struct sigaction action = {.sa_handler = on_signal};
    sigaction(SIGINT, &action, NULL);
    sigaction(SIGTERM, &action, NULL);

    radio usrp = {0};
    progress state = {0};
    sample_ring *ring = NULL;
    int16_t *spare = NULL;
    int good = start_radio(&usrp, &settings);
    if (good) {
        const sample_ring_config config = {usrp.rate, usrp.center, (uint32_t)repeat, bits, 0};
        ring = sample_ring_create(ring_path, &memory.ring, &config);
        spare = malloc(usrp.most * SAMPLE_BYTES);
        if (!ring || !spare)
            perror("usrp_source: cannot make the ring");
        good = ring && spare;
    }
    if (good) {
        const double most = seconds * usrp.rate, step = interval * usrp.rate;
        double next = step;
        while (good && !stop && (double)sample_ring_written(ring) < most) {
            good = take(&usrp, ring, &state, spare);
            if ((double)sample_ring_written(ring) >= next) {
                report(ring, &state);
                next = (double)sample_ring_written(ring) + step;
            }
        }
        report(ring, &state);
        sample_ring_end(ring, good ? SAMPLE_RING_ENDED : SAMPLE_RING_FAILED);
    }
    stop_radio(&usrp);
    free(spare);
    sample_ring_close(ring);
    sample_memory_close(&memory);
    return good ? 0 : 1;
}
