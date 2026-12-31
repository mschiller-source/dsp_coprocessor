/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * The little of UHD that usrp_source_1_0.cpp uses, for tests without UHD and without a radio. See uhd_1_0.cpp for what it does.
 *
 * This is not from UHD. Names, types and numbers are the same, as the program has to compile with either of them.
 */
#ifndef STAND_IN_UHD_MULTI_USRP_HPP
#define STAND_IN_UHD_MULTI_USRP_HPP

#include <cstddef>
#include <cstdint>
#include <memory>
#include <string>
#include <vector>

namespace uhd {

class device_addr_t {
public:
    device_addr_t(const std::string &arguments = "") : text(arguments) {}
    std::string to_string() const { return text; }

private:
    std::string text;
};

class time_spec_t {
public:
    time_spec_t(double seconds) : full(static_cast<int64_t>(seconds)), fraction(seconds - static_cast<double>(full)) {}
    time_spec_t(int64_t full_seconds, double fraction_of_one) : full(full_seconds), fraction(fraction_of_one) {}
    int64_t get_full_secs() const { return full; }
    double get_frac_secs() const { return fraction; }

private:
    int64_t full;
    double fraction;
};

class meta_range_t {
public:
    meta_range_t(double first, double last, double difference = 0) : least(first), most(last), between(difference) {}
    double start() const { return least; }
    double stop() const { return most; }
    double step() const { return between; }

private:
    double least, most, between;
};

struct sensor_value_t {
    sensor_value_t(const std::string &its_name, double its_value, const std::string &its_unit) : name(its_name), value(std::to_string(its_value)), unit(its_unit) {}
    double to_real() const { return std::stod(value); }
    std::string name, value, unit;
};

struct tune_request_t {
    enum policy_t { POLICY_NONE = 'N', POLICY_AUTO = 'A', POLICY_MANUAL = 'M' };
    tune_request_t(double frequency = 0) : target_freq(frequency) {}
    double target_freq;
    policy_t rf_freq_policy = POLICY_AUTO;
    double rf_freq = 0;
    policy_t dsp_freq_policy = POLICY_AUTO;
    double dsp_freq = 0;
};

struct tune_result_t {
    double actual_rf_freq, actual_dsp_freq;
};

struct stream_args_t {
    stream_args_t(const std::string &cpu, const std::string &otw) : cpu_format(cpu), otw_format(otw) {}
    std::string cpu_format, otw_format;
    device_addr_t args;
    std::vector<size_t> channels;
};

struct stream_cmd_t {
    enum stream_mode_t { STREAM_MODE_START_CONTINUOUS = 'a', STREAM_MODE_STOP_CONTINUOUS = 'o' };
    stream_cmd_t(stream_mode_t mode) : stream_mode(mode) {}
    stream_mode_t stream_mode;
    bool stream_now = true;
};

struct rx_metadata_t {
    enum error_code_t {
        ERROR_CODE_NONE = 0x0,
        ERROR_CODE_TIMEOUT = 0x1,
        ERROR_CODE_BROKEN_CHAIN = 0x4,
        ERROR_CODE_OVERFLOW = 0x8,
        ERROR_CODE_BAD_PACKET = 0xf
    };
    bool has_time_spec = false;
    time_spec_t time_spec = {0.0};
    bool more_fragments = false;
    size_t fragment_offset = 0;
    error_code_t error_code = ERROR_CODE_NONE;
    bool out_of_sequence = false;
};

class rx_streamer {
public:
    using sptr = std::shared_ptr<rx_streamer>;
    rx_streamer();
    ~rx_streamer();
    rx_streamer(const rx_streamer &) = delete;
    rx_streamer &operator=(const rx_streamer &) = delete;
    size_t get_max_num_samps() const;
    size_t recv(void *buffer, size_t room, rx_metadata_t &metadata, double timeout, bool one_packet);
    void issue_stream_cmd(const stream_cmd_t &command);
};

class wb_iface {
public:
    using sptr = std::shared_ptr<wb_iface>;
    explicit wb_iface(size_t its_channel) : channel(its_channel) {}
    void poke32(uint32_t address, uint32_t value);
    uint64_t peek64(uint32_t address);

private:
    size_t channel;
};

namespace usrp {
class multi_usrp {
public:
    using sptr = std::shared_ptr<multi_usrp>;
    static sptr make(const device_addr_t &arguments);
    ~multi_usrp();
    void set_clock_source(const std::string &source, size_t board);
    size_t get_rx_num_channels();
    void set_rx_rate(double rate, size_t channel);
    double get_rx_rate(size_t channel);
    tune_result_t set_rx_freq(const tune_request_t &request, size_t channel);
    double get_rx_freq(size_t channel);
    meta_range_t get_fe_rx_freq_range(size_t channel);
    std::vector<std::string> get_rx_antennas(size_t channel);
    void set_rx_antenna(const std::string &antenna, size_t channel);
    void set_rx_bandwidth(double bandwidth, size_t channel);
    void set_rx_agc(bool on, size_t channel);
    void set_rx_gain(double gain, size_t channel);
    double get_rx_gain(size_t channel);
    meta_range_t get_rx_gain_range(size_t channel);
    std::vector<std::string> get_rx_sensor_names(size_t channel);
    sensor_value_t get_rx_sensor(const std::string &name, size_t channel);
    rx_streamer::sptr get_rx_stream(const stream_args_t &arguments);
    wb_iface::sptr get_user_settings_iface(size_t channel);
};
}  // namespace usrp

}  // namespace uhd

#endif
