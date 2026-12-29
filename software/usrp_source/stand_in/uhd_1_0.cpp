/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * A radio that is not there, for tests of usrp_source_1_0.cpp. It sends as fast as it is asked, and what the environment says goes wrong:
 *
 *     STAND_IN_REFUSE   the name of a function that fails, such as set_rx_rate
 *     STAND_IN_CHANGE   what the radio makes of a setting: "rate 1.5" or "freq -200", in Hz, is added
 *     STAND_IN_FPGA     none: the FPGA has no channelizer. size: one with other blocks. stuck: its registers do not keep what is written.
 *                       old: it does not measure the oscillator. uncorrected: it has no correction of the clock
 *                       left: somebody has left the correction switched on
 *     STAND_IN_CLOCK    what the oscillator and the correction of the clock do, see clock_correction_1_0.hpp
 *     STAND_IN_EVENTS   "8180 overflow 500,20000 jump 7": at sample 8180, or at the next packet after it, UHD says that there was an overflow, and
 *                       500 samples are missing. In their order. The others are
 *                       jump: the same without a word. bad: a bad packet. back: the time goes back. to: goes on with this sample.
 *                       short: this packet has only so many samples, and the next one comes in its time
 *                       timeout, ended and usb: nothing comes any more
 *                       notime: the samples have no time
 *     STAND_IN_GPS      "100 FILE": there is a GPS receiver on the board, and each time that the program asks how much it has sent, there are 100 bytes
 *                       more of this file. The oscillator is 0.7 ppm too fast, and each time that the program asks for it 5 more seconds were measured
 *     STAND_IN_GPS_GONE after so many questions how much it has sent, reading a register fails
 *
 * Sample n is n * 2654435761 modulo 2^32, with the lowest bit set. The first one is taken 5.25 seconds after the radio has started its clock.
 * Each packet has the 4090 samples, or how many the program asks for with spp=. What does not fit comes with the next call, as with UHD.
 * With the correction of the clock the time is the number of the corrected sample, from the next block on when the stream begins.
 */
#include <chrono>
#include <cinttypes>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <thread>
#include <vector>

#include "clock_correction_1_0.hpp"
#include "uhd/exception.hpp"
#include "uhd/usrp/multi_usrp.hpp"
#include "uhd/utils/thread.hpp"

namespace {

struct {
    double rate, frequency, gain;
    size_t packet, length, offset;  /* samples: in a packet, in this one, and of this one that were taken before */
    uint64_t next;                  /* the first sample of this packet */
    const char *events;
    bool no_time;
    uint64_t corrected;             /* number of the corrected sample that is the first of all, or 0 */
    uint32_t start;                 /* of the correction */
    std::thread::id thread;         /* that takes the samples */
} radio;

/* The registers are for more than one thread */
std::mutex in_use;
clock_registers clock_block;
bool has_clock, streams;

const char *environment(const char *name) {
    const char *value = std::getenv(name);
    return value ? value : "";
}

void answer(const char *name) {
    if (!std::strcmp(environment("STAND_IN_REFUSE"), name))
        throw uhd::exception(std::string(name) + " was refused");
}

double change(const char *name) {
    const char *text = environment("STAND_IN_CHANGE");
    const size_t length = std::strlen(name);
    return !std::strncmp(text, name, length) ? std::strtod(text + length, nullptr) : 0;
}

/* What happens at this packet. If it is something else than samples, it is in the metadata */
void event(uhd::rx_metadata_t &metadata) {
    char kind[16];
    uint64_t sample, amount = 0;
    int length = 0;
    if (!radio.events || std::sscanf(radio.events, "%" SCNu64 " %15[a-z] %" SCNu64 "%n", &sample, kind, &amount, &length) < 3 || radio.next < sample)
        return;
    const auto is = [&](const char *name) { return !std::strcmp(kind, name); };
    if (is("timeout") || is("ended")) {
        metadata.error_code = is("timeout") ? uhd::rx_metadata_t::ERROR_CODE_TIMEOUT : uhd::rx_metadata_t::ERROR_CODE_BROKEN_CHAIN;
        return;
    }
    if (is("usb"))
        throw uhd::exception("the cable is not there any more");
    radio.events += length;
    radio.events += *radio.events == ',';
    radio.no_time = is("notime");
    if (is("short"))
        radio.length = amount;
    else
        radio.next = is("back") ? radio.next - amount : is("to") ? amount : radio.next + amount;
    if (is("overflow"))
        metadata.error_code = uhd::rx_metadata_t::ERROR_CODE_OVERFLOW;
    if (is("bad"))
        metadata.error_code = uhd::rx_metadata_t::ERROR_CODE_BAD_PACKET;
}

/* Before each access to a register */
void wait_for_answer() {
    int time;
    {
        const std::lock_guard<std::mutex> lock(in_use);
        time = clock_block.delay();
        if (streams && radio.thread == std::this_thread::get_id())
            std::puts("stand-in for UHD: the samples wait for a register");
    }
    if (time < 0)
        throw uhd::exception("the radio does not answer");
    std::this_thread::sleep_for(std::chrono::milliseconds(time));
}

/* The GPS receiver on the board. Its bytes and the seconds of its clock were counted before the program begins, and both counters begin again at 0 soon */
struct {
    bool there;
    uint32_t step, questions, sent = 0xFFFFFF00;
    uint16_t seconds = 0xFFF8;
    uint64_t periods = 0xFFFF00000000;
    size_t used;
    std::vector<unsigned char> bytes;
    unsigned char last[256];
} gps;

void find_gps() {
    const char *text = environment("STAND_IN_GPS");
    int length = 0;
    if (std::sscanf(text, "%" SCNu32 " %n", &gps.step, &length) != 1)
        return;
    gps.there = true;
    if (std::FILE *file = std::fopen(text + length, "rb")) {
        for (int next; (next = std::fgetc(file)) != EOF;)
            gps.bytes.push_back(static_cast<unsigned char>(next));
        std::fclose(file);
    }
}

uint64_t gps_register(uint32_t number) {
    switch (number) {
    case 0:
        return uint64_t{0x4B374F50} << 32 | 1 << 16 | (std::strcmp(environment("STAND_IN_FPGA"), "old") ? 8 : 5);
    case 9:
        gps.questions++;
        if (*environment("STAND_IN_GPS_GONE") && gps.questions > std::strtoul(environment("STAND_IN_GPS_GONE"), nullptr, 10))
            throw uhd::exception("the radio does not answer");
        for (uint32_t n = 0; gps.questions > 1 && n < gps.step && gps.used < gps.bytes.size(); n++)
            gps.last[gps.sent++ % 256] = gps.bytes[gps.used++];
        return gps.sent;
    case 12:
        if (has_clock)
            return clock_block.measured();
        gps.seconds = static_cast<uint16_t>(gps.seconds + 5);
        gps.periods = (gps.periods + 500000350) & 0xFFFFFFFFFFFF;
        return uint64_t{gps.seconds} << 48 | gps.periods;
    default:
        uint64_t eight = 0;
        for (uint32_t n = 0; n < 8; n++)
            eight |= uint64_t{gps.last[(number - 16) * 8 + n]} << 8 * n;
        return eight;
    }
}

}  // namespace

namespace uhd {

bool set_thread_priority_safe(float, bool) {
    return std::strcmp(environment("STAND_IN_REFUSE"), "set_thread_priority") != 0;
}

size_t rx_streamer::get_max_num_samps() const {
    return radio.packet;
}

void rx_streamer::issue_stream_cmd(const stream_cmd_t &command) {
    const bool starts = command.stream_mode == stream_cmd_t::STREAM_MODE_START_CONTINUOUS;
    std::printf("stand-in for UHD: %s\n", starts ? "streams" : "stopped");
    std::fflush(stdout);
    answer("issue_stream_cmd");
    const std::lock_guard<std::mutex> lock(in_use);
    streams = starts;
    const uint64_t first = clock_block.run(streams);
    if (streams) {
        radio.events = std::getenv("STAND_IN_EVENTS");
        radio.length = radio.packet;
        radio.corrected = clock_block.corrects() ? first : 0;
        radio.start = clock_block.number_of_starts();
    }
}

size_t rx_streamer::recv(void *buffer, size_t room, rx_metadata_t &metadata, double, bool) {
    metadata = rx_metadata_t();
    if (!radio.offset)
        event(metadata);
    if (radio.corrected) {
        const std::lock_guard<std::mutex> lock(in_use);
        radio.thread = std::this_thread::get_id();
        if (clock_block.has_stopped())
            metadata.error_code = rx_metadata_t::ERROR_CODE_TIMEOUT;
        if (radio.start != clock_block.number_of_starts()) { /* It begins again with block 1 */
            radio.start = clock_block.number_of_starts();
            radio.corrected = 7680 - 2 * radio.next;
        }
    }
    if (metadata.error_code != rx_metadata_t::ERROR_CODE_NONE)
        return 0;
    auto *samples = static_cast<uint32_t *>(buffer);
    const size_t left = radio.length - radio.offset, count = room < left ? room : left;
    for (size_t n = 0; n < count; n++)
        samples[n] = static_cast<uint32_t>((radio.next + radio.offset + n) * 2654435761u) | 1;
    const auto rate = static_cast<uint64_t>(radio.rate);
    const uint64_t time = radio.next + 5 * rate + rate / 4;
    metadata.has_time_spec = !radio.no_time;
    metadata.time_spec = time_spec_t(static_cast<int64_t>(time / rate), static_cast<double>(time % rate) / radio.rate);
    if (radio.corrected) { /* Two of them for each sample of the bands, and UHD divides by what it takes for the rate of the radio */
        const long double seconds = static_cast<long double>(radio.corrected + 2 * radio.next) / (2 * static_cast<long double>(radio.rate));
        metadata.time_spec = time_spec_t(static_cast<int64_t>(seconds), static_cast<double>(seconds - std::floor(seconds)));
    }
    metadata.fragment_offset = radio.offset;
    radio.offset += count;
    metadata.more_fragments = radio.offset < radio.length;
    if (!metadata.more_fragments) {
        radio.next += radio.packet;
        radio.length = radio.packet;
        radio.offset = 0;
    }
    return count;
}

/* Registers of 32 bits to write at multiples of 4, and of 64 bits to read at multiples of 8: the channelizer's from 96 on */
void wb_iface::poke32(uint32_t address, uint32_t value) {
    answer("poke32");
    wait_for_answer();
    const std::lock_guard<std::mutex> lock(in_use);
    if (std::strcmp(environment("STAND_IN_FPGA"), "stuck") != 0)
        clock_block.write(address / 4, value);
    if (clock_block.loses_answer())
        throw uhd::exception("the radio does not answer");
    if (address / 4 == 96)
        std::printf("stand-in for UHD: channelizer %s\n", value ? "on" : "off");
}

uint64_t wb_iface::peek64(uint32_t address) {
    answer("peek64");
    wait_for_answer();
    const std::lock_guard<std::mutex> lock(in_use);
    const uint32_t number = address / 8;
    const char *fpga = environment("STAND_IN_FPGA");
    if (!std::strcmp(fpga, "none"))
        return 0;
    if (number == 104 && !std::strcmp(fpga, "size"))
        return uint64_t{7680} << 32 | 1920;
    if ((gps.there || has_clock) && number < 48)
        return gps_register(number);
    const uint64_t value = clock_block.read(number);
    if (number == 98 || number == 100 || number == 102)
        std::printf("stand-in for UHD: register %" PRIu32 " is %012" PRIx64 "\n", number, value);
    return value;
}

namespace usrp {

multi_usrp::sptr multi_usrp::make(const device_addr_t &arguments) {
    std::printf("stand-in for UHD: %s\n", arguments.to_string().c_str());
    answer("make");
    find_gps();
    has_clock = clock_block.set(environment("STAND_IN_CLOCK"));
    clock_block.there = std::strcmp(environment("STAND_IN_FPGA"), "uncorrected") != 0;
    if (!std::strcmp(environment("STAND_IN_FPGA"), "left"))
        clock_block.leave_on();
    return std::make_shared<multi_usrp>();
}

multi_usrp::~multi_usrp() {
    std::puts("stand-in for UHD: closed");
}

void multi_usrp::set_clock_source(const std::string &, size_t) {
    answer("set_clock_source");
}

void multi_usrp::set_rx_rate(double rate, size_t) {
    radio.rate = rate + change("rate ");
    clock_block.raw_rate = 2 * radio.rate; /* if that is the rate of the bands */
    answer("set_rx_rate");
}

double multi_usrp::get_rx_rate(size_t) {
    answer("get_rx_rate");
    return radio.rate;
}

tune_result_t multi_usrp::set_rx_freq(const tune_request_t &request, size_t) {
    if (request.dsp_freq_policy == tune_request_t::POLICY_MANUAL)
        std::printf("stand-in for UHD: oscillator in the FPGA at %.1f Hz\n", request.dsp_freq);
    radio.frequency = request.target_freq + change("freq ");
    answer("set_rx_freq");
    return {radio.frequency, 0};
}

double multi_usrp::get_rx_freq(size_t) {
    answer("get_rx_freq");
    return radio.frequency;
}

void multi_usrp::set_rx_antenna(const std::string &, size_t) {
    answer("set_rx_antenna");
}

void multi_usrp::set_rx_bandwidth(double, size_t) {
    answer("set_rx_bandwidth");
}

void multi_usrp::set_rx_agc(bool, size_t) {
    answer("set_rx_agc");
}

void multi_usrp::set_rx_gain(double gain, size_t) {
    radio.gain = gain;
    answer("set_rx_gain");
}

double multi_usrp::get_rx_gain(size_t) {
    answer("get_rx_gain");
    return radio.gain;
}

rx_streamer::sptr multi_usrp::get_rx_stream(const stream_args_t &arguments) {
    const std::string text = arguments.args.to_string();
    const size_t size = text.find("spp=");
    std::printf("stand-in for UHD: %s to %s, %s\n", arguments.otw_format.c_str(), arguments.cpu_format.c_str(), text.c_str());
    radio.packet = size == std::string::npos ? 4090 : std::strtoul(text.c_str() + size + 4, nullptr, 10);
    answer("get_rx_stream");
    {
        const std::lock_guard<std::mutex> lock(in_use);
        clock_block.stream_opens();
    }
    return std::make_shared<rx_streamer>();
}

wb_iface::sptr multi_usrp::get_user_settings_iface(size_t) {
    answer("get_user_settings_iface");
    return std::make_shared<wb_iface>();
}

}  // namespace usrp

}  // namespace uhd
