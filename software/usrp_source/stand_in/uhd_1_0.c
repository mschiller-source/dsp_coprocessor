/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * A radio that is not there, for tests of usrp_source_1_0.c. It sends as fast as it is asked, and what the environment says goes wrong:
 *
 *     STAND_IN_REFUSE   the end of the name of a function that fails, such as set_rx_rate
 *     STAND_IN_CHANGE   what the radio makes of a setting: "rate 1.5" or "freq -200", in Hz, is added
 *     STAND_IN_EVENTS   "8180 overflow 500,20000 jump 7": at sample 8180, or at the next packet after it, UHD says that there was an overflow, and
 *                       500 samples are missing. In their order. The others are
 *                       jump: the same without a word. bad: a bad packet. back: the time goes back. to: goes on with this sample.
 *                       timeout, ended and usb: nothing comes any more
 *                       notime: the samples have no time
 *
 * Sample n is n * 2654435761 modulo 2^32, with the lowest bit set. The first one is taken 5.25 seconds after the radio has started its clock.
 * Each packet has the 4090 samples, or how many the program asks for with spp=. What does not fit comes with the next call, as with UHD.
 */
#include "uhd.h"

#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct stand_in {
    int unused;
};

static struct stand_in handle;
static struct {
    double rate, frequency, gain;
    char refused[64];
    size_t packet, offset;    /* samples: in a packet, and of this packet that were taken before */
    size_t metadata_offset;
    uint64_t next;            /* the first sample of this packet */
    uint64_t metadata_time;   /* in samples */
    uhd_rx_metadata_error_code_t error;
    const char *events;
    int streams, no_time;
} radio;

static uhd_error answer(const char *name) {
    const char *refused = getenv("STAND_IN_REFUSE");
    if (!refused || strcmp(refused, name))
        return UHD_ERROR_NONE;
    snprintf(radio.refused, sizeof radio.refused, "%s was refused", name);
    return UHD_ERROR_LOOKUP;
}

static double change(const char *name) {
    const char *text = getenv("STAND_IN_CHANGE");
    const size_t length = strlen(name);
    return text && !strncmp(text, name, length) ? strtod(text + length, NULL) : 0;
}

uhd_error uhd_get_last_error(char *text, size_t room) {
    snprintf(text, room, "%s", radio.refused);
    return UHD_ERROR_NONE;
}

uhd_error uhd_set_thread_priority(float priority, bool realtime) {
    (void)priority, (void)realtime;
    return answer("set_thread_priority");
}

uhd_error uhd_usrp_make(uhd_usrp_handle *usrp, const char *arguments) {
    printf("stand-in for UHD: %s\n", arguments);
    *usrp = &handle;
    return answer("make");
}

uhd_error uhd_usrp_free(uhd_usrp_handle *usrp) {
    *usrp = NULL;
    puts("stand-in for UHD: closed");
    return UHD_ERROR_NONE;
}

uhd_error uhd_usrp_set_clock_source(uhd_usrp_handle usrp, const char *source, size_t board) {
    (void)usrp, (void)source, (void)board;
    return answer("set_clock_source");
}

uhd_error uhd_usrp_set_rx_rate(uhd_usrp_handle usrp, double rate, size_t channel) {
    (void)usrp, (void)channel;
    radio.rate = rate + change("rate ");
    return answer("set_rx_rate");
}

uhd_error uhd_usrp_get_rx_rate(uhd_usrp_handle usrp, size_t channel, double *rate) {
    (void)usrp, (void)channel;
    *rate = radio.rate;
    return answer("get_rx_rate");
}

uhd_error uhd_usrp_set_rx_freq(uhd_usrp_handle usrp, uhd_tune_request_t *request, size_t channel, uhd_tune_result_t *result) {
    (void)usrp, (void)channel;
    radio.frequency = request->target_freq + change("freq ");
    *result = (uhd_tune_result_t){radio.frequency, 0};
    return answer("set_rx_freq");
}

uhd_error uhd_usrp_get_rx_freq(uhd_usrp_handle usrp, size_t channel, double *frequency) {
    (void)usrp, (void)channel;
    *frequency = radio.frequency;
    return answer("get_rx_freq");
}

uhd_error uhd_usrp_set_rx_antenna(uhd_usrp_handle usrp, const char *antenna, size_t channel) {
    (void)usrp, (void)antenna, (void)channel;
    return answer("set_rx_antenna");
}

uhd_error uhd_usrp_set_rx_bandwidth(uhd_usrp_handle usrp, double bandwidth, size_t channel) {
    (void)usrp, (void)bandwidth, (void)channel;
    return answer("set_rx_bandwidth");
}

uhd_error uhd_usrp_set_rx_agc(uhd_usrp_handle usrp, bool on, size_t channel) {
    (void)usrp, (void)on, (void)channel;
    return answer("set_rx_agc");
}

uhd_error uhd_usrp_set_rx_gain(uhd_usrp_handle usrp, double gain, size_t channel, const char *name) {
    (void)usrp, (void)channel, (void)name;
    radio.gain = gain;
    return answer("set_rx_gain");
}

uhd_error uhd_usrp_get_rx_gain(uhd_usrp_handle usrp, size_t channel, const char *name, double *gain) {
    (void)usrp, (void)channel, (void)name;
    *gain = radio.gain;
    return answer("get_rx_gain");
}

uhd_error uhd_usrp_get_rx_stream(uhd_usrp_handle usrp, uhd_stream_args_t *arguments, uhd_rx_streamer_handle streamer) {
    (void)usrp, (void)streamer;
    const char *size = strstr(arguments->args, "spp=");
    printf("stand-in for UHD: %s to %s, %s\n", arguments->otw_format, arguments->cpu_format, arguments->args);
    radio.packet = size ? strtoul(size + 4, NULL, 10) : 4090;
    return answer("get_rx_stream");
}

uhd_error uhd_rx_streamer_make(uhd_rx_streamer_handle *streamer) {
    *streamer = &handle;
    return UHD_ERROR_NONE;
}

uhd_error uhd_rx_streamer_free(uhd_rx_streamer_handle *streamer) {
    *streamer = NULL;
    return UHD_ERROR_NONE;
}

uhd_error uhd_rx_streamer_max_num_samps(uhd_rx_streamer_handle streamer, size_t *most) {
    (void)streamer;
    *most = radio.packet;
    return UHD_ERROR_NONE;
}

uhd_error uhd_rx_streamer_issue_stream_cmd(uhd_rx_streamer_handle streamer, const uhd_stream_cmd_t *command) {
    (void)streamer;
    radio.streams = command->stream_mode == UHD_STREAM_MODE_START_CONTINUOUS;
    radio.events = getenv("STAND_IN_EVENTS");
    printf("stand-in for UHD: %s\n", radio.streams ? "streams" : "stopped");
    return answer("issue_stream_cmd");
}

/* What happens at this packet. 1 if it says something else than samples */
static int event(uhd_error *result) {
    char kind[16];
    uint64_t sample, amount = 0;
    int length = 0;
    if (!radio.events || sscanf(radio.events, "%" SCNu64 " %15[a-z] %" SCNu64 "%n", &sample, kind, &amount, &length) < 3 || radio.next < sample)
        return 0;
    if (!strcmp(kind, "timeout")) {
        radio.error = UHD_RX_METADATA_ERROR_CODE_TIMEOUT;
        return 1;
    }
    if (!strcmp(kind, "ended")) {
        radio.error = UHD_RX_METADATA_ERROR_CODE_BROKEN_CHAIN;
        return 1;
    }
    if (!strcmp(kind, "usb")) {
        snprintf(radio.refused, sizeof radio.refused, "the cable is not there any more");
        *result = UHD_ERROR_USB;
        return 1;
    }
    radio.events += length;
    radio.events += *radio.events == ',';
    radio.no_time = !strcmp(kind, "notime");
    radio.next = !strcmp(kind, "back") ? radio.next - amount : !strcmp(kind, "to") ? amount : radio.next + amount;
    if (!strcmp(kind, "overflow"))
        radio.error = UHD_RX_METADATA_ERROR_CODE_OVERFLOW;
    if (!strcmp(kind, "bad"))
        radio.error = UHD_RX_METADATA_ERROR_CODE_BAD_PACKET;
    return radio.error != UHD_RX_METADATA_ERROR_CODE_NONE;
}

uhd_error uhd_rx_streamer_recv(uhd_rx_streamer_handle streamer, void **buffers, size_t room, uhd_rx_metadata_handle *metadata, double timeout,
                               bool one_packet, size_t *count) {
    (void)streamer, (void)metadata, (void)timeout, (void)one_packet;
    uhd_error result = UHD_ERROR_NONE;
    radio.error = UHD_RX_METADATA_ERROR_CODE_NONE;
    *count = 0;
    if (!radio.offset && event(&result))
        return result;
    uint32_t *samples = buffers[0];
    const size_t left = radio.packet - radio.offset;
    *count = room < left ? room : left;
    for (size_t n = 0; n < *count; n++)
        samples[n] = (uint32_t)((radio.next + radio.offset + n) * 2654435761u) | 1;
    radio.metadata_offset = radio.offset;
    radio.metadata_time = radio.next;
    radio.offset += *count;
    if (radio.offset == radio.packet) {
        radio.next += radio.packet;
        radio.offset = 0;
    }
    return result;
}

uhd_error uhd_rx_metadata_make(uhd_rx_metadata_handle *metadata) {
    *metadata = &handle;
    return UHD_ERROR_NONE;
}

uhd_error uhd_rx_metadata_free(uhd_rx_metadata_handle *metadata) {
    *metadata = NULL;
    return UHD_ERROR_NONE;
}

uhd_error uhd_rx_metadata_error_code(uhd_rx_metadata_handle metadata, uhd_rx_metadata_error_code_t *code) {
    (void)metadata;
    *code = radio.error;
    return UHD_ERROR_NONE;
}

uhd_error uhd_rx_metadata_fragment_offset(uhd_rx_metadata_handle metadata, size_t *offset) {
    (void)metadata;
    *offset = radio.metadata_offset;
    return UHD_ERROR_NONE;
}

uhd_error uhd_rx_metadata_has_time_spec(uhd_rx_metadata_handle metadata, bool *has_time) {
    (void)metadata;
    *has_time = !radio.no_time;
    return UHD_ERROR_NONE;
}

uhd_error uhd_rx_metadata_time_spec(uhd_rx_metadata_handle metadata, int64_t *seconds, double *fraction) {
    (void)metadata;
    const uint64_t rate = (uint64_t)radio.rate, time = radio.metadata_time + 5 * rate + rate / 4;
    *seconds = (int64_t)(time / rate);
    *fraction = (double)(time % rate) / radio.rate;
    return UHD_ERROR_NONE;
}
