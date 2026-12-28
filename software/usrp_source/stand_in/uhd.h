/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * The few functions of UHD that usrp_source_1_0.c calls, for tests without UHD and without a radio. See uhd_1_0.c for what they do.
 *
 * This is not from UHD. Names, types and numbers are the same, as the program has to compile with either of them. The order of the members
 * in the structures matters only for this one.
 */
#ifndef STAND_IN_UHD_H
#define STAND_IN_UHD_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef enum { UHD_ERROR_NONE = 0, UHD_ERROR_USB = 21, UHD_ERROR_LOOKUP = 41 } uhd_error;

typedef enum { UHD_TUNE_REQUEST_POLICY_AUTO = 65 } uhd_tune_request_policy_t;

typedef enum { UHD_STREAM_MODE_START_CONTINUOUS = 97, UHD_STREAM_MODE_STOP_CONTINUOUS = 111 } uhd_stream_mode_t;

typedef enum {
    UHD_RX_METADATA_ERROR_CODE_NONE = 0,
    UHD_RX_METADATA_ERROR_CODE_TIMEOUT = 1,
    UHD_RX_METADATA_ERROR_CODE_BROKEN_CHAIN = 4,
    UHD_RX_METADATA_ERROR_CODE_OVERFLOW = 8,
    UHD_RX_METADATA_ERROR_CODE_BAD_PACKET = 15
} uhd_rx_metadata_error_code_t;

typedef struct {
    double target_freq;
    uhd_tune_request_policy_t rf_freq_policy;
    double rf_freq;
    uhd_tune_request_policy_t dsp_freq_policy;
    double dsp_freq;
    char *args;
} uhd_tune_request_t;

typedef struct {
    double actual_rf_freq, actual_dsp_freq;
} uhd_tune_result_t;

typedef struct {
    char *cpu_format, *otw_format, *args;
    size_t *channel_list;
    int n_channels;
} uhd_stream_args_t;

typedef struct {
    uhd_stream_mode_t stream_mode;
    size_t num_samps;
    bool stream_now;
    int64_t time_spec_full_secs;
    double time_spec_frac_secs;
} uhd_stream_cmd_t;

typedef struct stand_in *uhd_usrp_handle;
typedef struct stand_in *uhd_rx_streamer_handle;
typedef struct stand_in *uhd_rx_metadata_handle;

uhd_error uhd_get_last_error(char *text, size_t room);
uhd_error uhd_set_thread_priority(float priority, bool realtime);

uhd_error uhd_usrp_make(uhd_usrp_handle *usrp, const char *arguments);
uhd_error uhd_usrp_free(uhd_usrp_handle *usrp);
uhd_error uhd_usrp_set_clock_source(uhd_usrp_handle usrp, const char *source, size_t board);
uhd_error uhd_usrp_set_rx_rate(uhd_usrp_handle usrp, double rate, size_t channel);
uhd_error uhd_usrp_get_rx_rate(uhd_usrp_handle usrp, size_t channel, double *rate);
uhd_error uhd_usrp_set_rx_freq(uhd_usrp_handle usrp, uhd_tune_request_t *request, size_t channel, uhd_tune_result_t *result);
uhd_error uhd_usrp_get_rx_freq(uhd_usrp_handle usrp, size_t channel, double *frequency);
uhd_error uhd_usrp_set_rx_antenna(uhd_usrp_handle usrp, const char *antenna, size_t channel);
uhd_error uhd_usrp_set_rx_bandwidth(uhd_usrp_handle usrp, double bandwidth, size_t channel);
uhd_error uhd_usrp_set_rx_agc(uhd_usrp_handle usrp, bool on, size_t channel);
uhd_error uhd_usrp_set_rx_gain(uhd_usrp_handle usrp, double gain, size_t channel, const char *name);
uhd_error uhd_usrp_get_rx_gain(uhd_usrp_handle usrp, size_t channel, const char *name, double *gain);
uhd_error uhd_usrp_get_rx_stream(uhd_usrp_handle usrp, uhd_stream_args_t *arguments, uhd_rx_streamer_handle streamer);

uhd_error uhd_rx_streamer_make(uhd_rx_streamer_handle *streamer);
uhd_error uhd_rx_streamer_free(uhd_rx_streamer_handle *streamer);
uhd_error uhd_rx_streamer_max_num_samps(uhd_rx_streamer_handle streamer, size_t *most);
uhd_error uhd_rx_streamer_issue_stream_cmd(uhd_rx_streamer_handle streamer, const uhd_stream_cmd_t *command);
uhd_error uhd_rx_streamer_recv(uhd_rx_streamer_handle streamer, void **buffers, size_t room, uhd_rx_metadata_handle *metadata, double timeout,
                               bool one_packet, size_t *count);

uhd_error uhd_rx_metadata_make(uhd_rx_metadata_handle *metadata);
uhd_error uhd_rx_metadata_free(uhd_rx_metadata_handle *metadata);
uhd_error uhd_rx_metadata_error_code(uhd_rx_metadata_handle metadata, uhd_rx_metadata_error_code_t *code);
uhd_error uhd_rx_metadata_fragment_offset(uhd_rx_metadata_handle metadata, size_t *offset);
uhd_error uhd_rx_metadata_has_time_spec(uhd_rx_metadata_handle metadata, bool *has_time);
uhd_error uhd_rx_metadata_time_spec(uhd_rx_metadata_handle metadata, int64_t *seconds, double *fraction);

#endif
