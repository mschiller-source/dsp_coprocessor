/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * A radio that is not there, for tests of usrp_source_1_0.cpp. It sends as fast as it is asked, and what the environment says goes wrong:
 *
 *     STAND_IN_REFUSE   the name of a function that fails, such as set_rx_rate. Behind it can be which calls fail: "set_rx_freq 2 3" is the second and
 *                       the third one. switch_correction_off: the register that does that, when it is on. read_pulse_7: the number of the pulse, after
 *                       start 7 of the correction
 *     STAND_IN_SLOW     "set_rx_freq 500": from the second call on, this function takes 500 ms. With the name of a file in place of the number it takes as long as
 *                       this file is there. So a test decides when that is over, however slow the computer is. A number in it is how many ms it takes
 *     STAND_IN_CHANGE   what the radio makes of a setting: "rate 1.5" or "freq -200", in Hz, is added
 *     STAND_IN_CARRIER  "1577e6 -30": in place of the numbers below, the samples come as fast as those of a radio, and have what it would receive from a
 *                       carrier at this frequency, with -30 dB of full scale if the gain is 50 dB, and noise of -41 dB. Also through the channelizer, if
 *                       that is on
 *     STAND_IN_FPGA     none: the FPGA has no channelizer. size: one with other blocks. stuck: its registers do not keep what is written.
 *                       old: it does not measure the oscillator. uncorrected: it has no correction of the clock
 *                       first: one of version 1.0, from before there was power saving. wasteful: a later one that was made without it
 *                       left: somebody has left the correction switched on, with power saving. saving: only that
 *     STAND_IN_CLOCK    what the oscillator and the correction of the clock do, see clock_correction_1_0.hpp
 *     STAND_IN_EVENTS   "8180 overflow 500,20000 jump 7": at sample 8180, or at the next packet after it, UHD says that there was an overflow, and
 *                       500 samples are missing. In their order. The others are
 *                       jump: the same without a word. bad: a bad packet. back: the time goes back. to: goes on with this sample.
 *                       short: this packet has only so many samples, and the next one comes in its time
 *                       timeout, ended and usb: nothing comes any more
 *                       notime: the samples have no time
 *                       That is for the first stream. Behind a ; are the events of the second one, and so on
 *     STAND_IN_GPS      "100 FILE": there is a GPS receiver on the board, and each time that the program asks how much it has sent, there are 100 bytes
 *                       more of this file. The oscillator is 0.7 ppm too fast, and each time that the program asks for it 5 more seconds were measured
 *     STAND_IN_GPS_GONE after so many questions how much it has sent, reading a register fails
 *     STAND_IN_SATELLITES and STAND_IN_PIN: what this receiver answers, and who sends to it. See gps_module_1_0.hpp
 *     STAND_IN_SENSORS and STAND_IN_VERSION: temperatures, voltages and what is in the FPGA. See fpga_blocks_1_0.hpp. For STAND_IN_REFUSE and STAND_IN_SLOW, reading
 *                       them is get_rx_sensor, read_sensors (how many values there were) and read_version (a word)
 *
 * Sample n is n * 2654435761 modulo 2^32, with the lowest bit set. The first one is taken 5.25 seconds after the radio has started its clock.
 * Each packet has the 4090 samples, or how many the program asks for with spp=. What does not fit comes with the next call, as with UHD.
 * With the correction of the clock the time is the number of the corrected sample, from the next block on when the stream begins. The samples, and the bands
 * of STAND_IN_CARRIER, know nothing of the correction.
 *
 * When a stream is stopped, 5 packets of it are still on their way. The next stream begins with sample 0 again, but its time is a second later or more. It
 * says "too early" if the program sets the radio while a stream runs or its packets are still on their way. A real radio would not say so, but mix them. It says it
 * too if somebody asks for the version or a temperature while the radio is set, that is from the end of one stream until the next one is made: its clock may stop
 *
 * If it refuses set_rx_freq, all samples are 0 until it is opened again, as with an AD9361 whose PLL has not locked. It can only be opened once at a time
 */
#include <poll.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cinttypes>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <map>
#include <mutex>
#include <thread>
#include <vector>

#include "clock_correction_1_0.hpp"
#include "fpga_blocks_1_0.hpp"
#include "gps_module_1_0.hpp"
#include "uhd/exception.hpp"
#include "uhd/usrp/multi_usrp.hpp"
#include "uhd/utils/thread.hpp"

namespace {

struct {
    double rate, frequency;
    std::atomic<double> gain;       /* can be set by another thread than the rest */
    size_t packet, length, offset;  /* samples: in a packet, in this one, and of this one that were taken before */
    uint64_t next;                  /* the first sample of this packet */
    const char *events;
    bool no_time;
    uint64_t corrected;             /* number of the corrected sample that is the first of all, or 0 */
    uint32_t start;                 /* of the correction */
    std::thread::id thread;         /* that takes the samples */
    uint64_t second = 5;            /* when this stream has begun, 0.25 s after that */
    bool open, runs, has_run;
    bool deaf;                      /* no signal gets to its converters */
    int on_their_way;               /* packets of a stream that has been stopped */
    std::atomic<int> streamers;     /* Other threads look if there is one */
    std::chrono::steady_clock::time_point begun;    /* the stream that runs */
} radio;

/* The registers are for more than one thread */
std::mutex in_use;
clock_registers clock_block;
fpga_blocks blocks;
bool has_clock, clock_known;

const char *environment(const char *name) {
    const char *value = std::getenv(name);
    return value ? value : "";
}

std::mutex counting;
std::map<std::string, int> calls;

/* time: of STAND_IN_SLOW */
void take_long(const char *name, const char *time) {
    const bool is_file = *time == '/';
    int ms = std::atoi(time);
    if (is_file && access(time, F_OK) != 0)
        return;
    std::printf("stand-in for UHD: %s takes long\n", name);
    std::fflush(stdout);
    while (is_file && !(std::ifstream(time) >> ms) && !access(time, F_OK))
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    std::this_thread::sleep_for(std::chrono::milliseconds(ms));
}

void answer(const char *name) {
    char refused[64] = "", slow[64] = "", time[256] = "";
    int first = 1, last = INT32_MAX, call;
    std::sscanf(environment("STAND_IN_REFUSE"), "%63s %d %d", refused, &first, &last);
    std::sscanf(environment("STAND_IN_SLOW"), "%63s %255s", slow, time);
    {
        const std::lock_guard<std::mutex> lock(counting);
        call = ++calls[name];
    }
    if (!std::strcmp(slow, name) && call > 1)
        take_long(name, time);
    if (!std::strcmp(refused, name) && call >= first && call <= last)
        throw uhd::exception(std::string(name) + " was refused");
}

/* At the end. If nobody takes the lines, these two would have no room either, and the program could not end. Like the program, this waits for a second */
bool somebody_listens() {
    pollfd output = {STDOUT_FILENO, POLLOUT, 0};
    return poll(&output, 1, 1000) > 0;
}

/* What would get into the samples of another setting */
void must_not_run(const char *what) {
    if (radio.runs || radio.on_their_way)
        std::printf("stand-in for UHD: %s too early\n", what);
}

void must_be_set(const char *what) {
    if (!radio.streamers)
        std::printf("stand-in for UHD: %s too early\n", what);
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
        if (radio.runs && radio.thread == std::this_thread::get_id())
            std::puts("stand-in for UHD: the samples wait for a register");
    }
    if (time < 0)
        throw uhd::exception("the radio does not answer");
    std::this_thread::sleep_for(std::chrono::milliseconds(time));
}

/* For STAND_IN_CARRIER. ip/channelizer/docs/channelizer_1_0.md has the order of the bands in a block, the steps of their oscillators and their levels */
struct {
    bool there, channelizes;
    double frequency, level;
    double away[3];                 /* Hz: the centers of the bands from that of the radio */
    uint32_t noise = 1;
    int smallest = 1;               /* step of a sample, as USB has only 8 bits for sc8 and 12 for sc12 */
    float wave[4096][2];            /* one turn: I and Q */
} carrier;

void find_carrier() {
    carrier.there = std::sscanf(environment("STAND_IN_CARRIER"), "%lf %lf", &carrier.frequency, &carrier.level) == 2;
    for (int n = 0; n < 4096; n++)
        for (int k = 0; k < 2; k++)
            carrier.wave[n][k] = static_cast<float>(32767 * std::cos(2 * M_PI * (n / 4096.0 - k / 4.0)));
}

/* When the channelizer is switched on or off. Not when samples come, as then another thread may write a register */
void find_bands(bool on) {
    carrier.channelizes = on;
    for (uint32_t band = 0; band < 3; band++) {
        const uint64_t step = clock_block.read(98 + 2 * band);  /* 48 bits, with a sign */
        carrier.away[band] = -static_cast<double>(static_cast<int64_t>(step << 16) >> 16) * 0x1p-48 * 61.44e6;
    }
}

/* first: the number of the first of these samples in its band. away: of this band. filter: how much larger the samples get in it */
void receive_carrier(int16_t *samples, uint64_t first, size_t count, double rate, double away, double filter) {
    const double offset = carrier.frequency - radio.frequency - away;
    const auto strength = static_cast<float>(std::fabs(offset) < rate / 2 ? filter * std::pow(10, (carrier.level + radio.gain - 50) / 20) : 0);
    const auto step = static_cast<uint32_t>(std::llround(offset / rate * 0x1p32));  /* 2^32 is a turn */
    auto phase = static_cast<uint32_t>(first * step);
    for (size_t n = 0; n < count; n++, phase += step) {
        carrier.noise ^= carrier.noise << 13;   /* xorshift of George Marsaglia */
        carrier.noise ^= carrier.noise >> 17;
        carrier.noise ^= carrier.noise << 5;
        for (int k = 0; k < 2; k++) {
            const int sum = static_cast<int>(strength * carrier.wave[phase >> 20][k]) + 4 * static_cast<int8_t>(carrier.noise >> 8 * k);
            *samples++ = static_cast<int16_t>(std::clamp(sum + carrier.smallest / 2, INT16_MIN, INT16_MAX) & -carrier.smallest);
        }
    }
}

/* Samples of this packet, from this one on */
void receive_carrier(int16_t *samples, size_t offset, size_t count) {
    if (!carrier.channelizes)
        return receive_carrier(samples, radio.next + offset, count, radio.rate, 0, 1);
    constexpr size_t sizes[] = {1920, 640, 1280}, block = 3840;
    constexpr double decimations[] = {4, 12, 6}, filters[] = {2, 4, 2};
    size_t begin = 0;
    for (size_t band = 0; band < 3; begin += sizes[band++]) {
        const size_t from = std::max(offset, begin), to = std::min(offset + count, begin + sizes[band]);
        if (from < to)
            receive_carrier(samples + 2 * (from - offset), radio.next / block * sizes[band] + from - begin, to - from, 61.44e6 / decimations[band],
                            carrier.away[band], filters[band]);
    }
}

/* The GPS receiver on the board. Its bytes and the seconds of its clock are counted, and at first both counters begin again at 0 soon */
struct {
    bool there;
    uint32_t step, questions, sent;
    uint16_t seconds;
    uint64_t periods;
    size_t used;
    std::vector<unsigned char> bytes;
    unsigned char last[256];
    gps_module module;
} gps;

/* Each time that the radio is opened. That is a reset for the counters */
void find_gps() {
    const char *text = environment("STAND_IN_GPS");
    int length = 0;
    if (std::sscanf(text, "%" SCNu32 " %n", &gps.step, &length) != 1)
        return;
    gps.sent = gps.there ? 0 : 0xFFFFFF00;
    gps.seconds = gps.there ? 0 : 0xFFF8;
    gps.periods = gps.there ? 0 : 0xFFFF00000000;
    if (gps.there)
        return;
    gps.there = true;
    if (std::FILE *file = std::fopen(text + length, "rb")) {
        for (int next; (next = std::fgetc(file)) != EOF;)
            gps.bytes.push_back(static_cast<unsigned char>(next));
        std::fclose(file);
    }
    gps.module.set(environment("STAND_IN_SATELLITES"), environment("STAND_IN_PIN"));
}

uint64_t gps_register(uint32_t number) {
    switch (number) {
    case 0:
        return uint64_t{0x4B374F50} << 32 | 1 << 16 | (std::strcmp(environment("STAND_IN_FPGA"), "old") ? 8 : 5);
    case 9:
        gps.questions++;
        if (*environment("STAND_IN_GPS_GONE") && gps.questions > std::strtoul(environment("STAND_IN_GPS_GONE"), nullptr, 10))
            throw uhd::exception("the radio does not answer");
        for (uint32_t n = 0; gps.questions > 1 && n < gps.step && (gps.used < gps.bytes.size() || gps.module.has_answer()); n++)
            gps.last[gps.sent++ % 256] = gps.module.has_answer() ? gps.module.next() : gps.module.passes(gps.bytes[gps.used++]);
        return gps.sent;
    case 12:
        if (has_clock)
            return clock_block.measured();
        gps.seconds = static_cast<uint16_t>(gps.seconds + 5);
        gps.periods = (gps.periods + 500000350) & 0xFFFFFFFFFFFF;
        return uint64_t{gps.seconds} << 48 | gps.periods;
    case 5: case 6: case 7: case 10:
        return gps.module.read(number);
    default:
        uint64_t eight = 0;
        for (uint32_t n = 0; n < 8; n++)
            eight |= uint64_t{gps.last[(number - 16) * 8 + n]} << 8 * n;
        return eight;
    }
}

/* While samples come. With the correction the oscillators wait for APPLY, and it can always be switched off, as for the end */
bool does_harm(uint32_t number, uint32_t value) {
    if (number == 96)
        return value || radio.runs;
    return (number >= 98 && number <= 103 && !clock_block.corrects()) || (number == 112 && value);
}

}  // namespace

namespace uhd {

bool set_thread_priority_safe(float, bool) {
    return std::strcmp(environment("STAND_IN_REFUSE"), "set_thread_priority") != 0;
}

size_t rx_streamer::get_max_num_samps() const {
    return radio.packet;
}

rx_streamer::rx_streamer() {
    if (radio.streamers++)
        std::puts("stand-in for UHD: another streamer too early");
}

rx_streamer::~rx_streamer() {
    radio.streamers--;
}

void rx_streamer::issue_stream_cmd(const stream_cmd_t &command) {
    const bool streams = command.stream_mode == stream_cmd_t::STREAM_MODE_START_CONTINUOUS;
    if (streams && !radio.has_run) {
        radio.events = std::getenv("STAND_IN_EVENTS");
        radio.length = radio.packet;
    } else if (streams) {
        must_not_run("the next stream");
        radio.events = radio.events ? std::strchr(radio.events, ';') : nullptr;
        radio.events += radio.events != nullptr;
        const auto rate = static_cast<uint64_t>(radio.rate);
        radio.second += (radio.next + rate / 4) / rate + 1;
        radio.next = radio.offset = 0;
        radio.length = radio.packet;
        radio.no_time = false;
    } else {
        radio.on_their_way = radio.runs ? 5 : 0;
    }
    radio.has_run |= streams;
    radio.begun = std::chrono::steady_clock::now();
    {
        const std::lock_guard<std::mutex> lock(in_use);
        radio.runs = streams;
        const uint64_t first = clock_block.run(streams);
        if (streams) {
            radio.corrected = clock_block.corrects() ? first : 0;
            if (radio.corrected)
                std::printf("stand-in for UHD: the first corrected sample is %" PRIu64 "\n", first);
            radio.start = clock_block.number_of_starts();
            radio.thread = std::thread::id();
        }
    }
    if (streams || somebody_listens())
        std::printf("stand-in for UHD: %s\n", streams ? "streams" : "stopped");
    std::fflush(stdout);
    answer("issue_stream_cmd");
}

size_t rx_streamer::recv(void *buffer, size_t room, rx_metadata_t &metadata, double timeout, bool) {
    metadata = rx_metadata_t();
    if (!radio.runs && !radio.on_their_way) {
        std::this_thread::sleep_for(std::chrono::duration<double>(timeout));
        metadata.error_code = rx_metadata_t::ERROR_CODE_TIMEOUT;
        return 0;
    }
    if (!radio.offset && radio.runs)
        event(metadata);
    if (radio.corrected) {
        const std::lock_guard<std::mutex> lock(in_use);
        radio.thread = std::this_thread::get_id();
        if (clock_block.has_stopped()) {
            metadata.error_code = rx_metadata_t::ERROR_CODE_TIMEOUT;
            radio.on_their_way = 0;
        }
        if (radio.start != clock_block.number_of_starts()) { /* It begins again with block 1 */
            radio.start = clock_block.number_of_starts();
            radio.corrected = 7680 - 2 * radio.next;
        }
    }
    if (metadata.error_code != rx_metadata_t::ERROR_CODE_NONE)
        return 0;
    auto *samples = static_cast<uint32_t *>(buffer);
    const size_t left = radio.length - radio.offset, count = room < left ? room : left;
    if (carrier.there) {
        const auto due = radio.begun + std::chrono::duration<double>(static_cast<double>(radio.next) / radio.rate);
        if (radio.runs && due > std::chrono::steady_clock::now() + std::chrono::milliseconds(2))    /* not for each packet */
            std::this_thread::sleep_until(due);
        receive_carrier(static_cast<int16_t *>(buffer), radio.offset, count);
    }
    for (size_t n = 0; !carrier.there && n < count; n++)
        samples[n] = static_cast<uint32_t>((radio.next + radio.offset + n) * 2654435761u) | 1;
    if (radio.deaf)
        std::fill_n(samples, count, 0);
    const auto rate = static_cast<uint64_t>(radio.rate);
    const uint64_t time = radio.next + radio.second * rate + rate / 4;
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
        radio.on_their_way -= !radio.runs;
    }
    return count;
}

/* Registers of 32 bits to write at multiples of 4, and of 64 bits to read at multiples of 8: the channelizer's from 96 on */
void wb_iface::poke32(uint32_t address, uint32_t value) {
    answer("poke32");
    if (address / 4 == 128)
        must_be_set("a word of the version");
    wait_for_answer();
    const std::lock_guard<std::mutex> lock(in_use);
    if (address / 4 == 112 && !(value & 1) && clock_block.corrects())
        answer("switch_correction_off");
    if (std::strcmp(environment("STAND_IN_FPGA"), "stuck") != 0)
        clock_block.write(address / 4, value);
    blocks.write(address / 4, value);
    if (gps.there && address / 4 <= 2)
        gps.module.write(address / 4, value);
    if (does_harm(address / 4, value))
        must_not_run("a register of the channelizer");
    if (clock_block.loses_answer())
        throw uhd::exception("the radio does not answer");
    if (address / 4 == 96) {
        std::printf("stand-in for UHD: channelizer %s\n", value ? "on" : "off");
        find_bands(value);
    }
}

uint64_t wb_iface::peek64(uint32_t address) {
    const uint32_t number = address / 8;
    answer("peek64");
    if (number == 129 || number == 140)
        answer(number == 129 ? "read_version" : "read_sensors");
    wait_for_answer();
    const std::lock_guard<std::mutex> lock(in_use);
    if (fpga_blocks::has(number))
        return blocks.read(number);
    const char *fpga = environment("STAND_IN_FPGA");
    if (number == 123)
        answer(("read_pulse_" + std::to_string(clock_block.number_of_starts())).c_str());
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
    if (radio.open)
        throw uhd::exception("the radio is in use");
    radio.open = true;
    radio.deaf = radio.runs = false;
    radio.on_their_way = 0;
    find_gps();
    find_carrier();
    blocks.set(environment("STAND_IN_SENSORS"), environment("STAND_IN_VERSION"));
    if (!clock_known) { /* UHD resets a real FPGA each time. Here it goes on, which is harder: what the program has left on is still on */
        clock_known = true;
        has_clock = clock_block.set(environment("STAND_IN_CLOCK"));
        const auto is = [](const char *name) { return !std::strcmp(environment("STAND_IN_FPGA"), name); };
        clock_block.there = !is("uncorrected");
        clock_block.minor = !is("first");
        clock_block.can_save_power = !is("wasteful");
        if (is("left") || is("saving"))
            clock_block.leave_on(is("left"));
    }
    clock_block.run(false);
    return std::make_shared<multi_usrp>();
}

multi_usrp::~multi_usrp() {
    radio.open = false;
    if (somebody_listens())
        std::puts("stand-in for UHD: closed");
}

void multi_usrp::set_clock_source(const std::string &, size_t) {
    answer("set_clock_source");
}

void multi_usrp::set_rx_rate(double rate, size_t) {
    must_not_run("another rate");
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
    must_not_run("another frequency");
    radio.frequency = request.target_freq + change("freq ");
    const bool was_deaf = radio.deaf;
    radio.deaf = true;
    answer("set_rx_freq");
    radio.deaf = was_deaf;
    return {radio.frequency, 0};
}

double multi_usrp::get_rx_freq(size_t) {
    answer("get_rx_freq");
    return radio.frequency;
}

meta_range_t multi_usrp::get_fe_rx_freq_range(size_t) {
    return {50e6, 6e9};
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
    answer("set_rx_gain");
    radio.gain = std::round(std::clamp(gain, 0.0, 76.0));
}

double multi_usrp::get_rx_gain(size_t) {
    answer("get_rx_gain");
    return radio.gain;
}

meta_range_t multi_usrp::get_rx_gain_range(size_t) {
    return {0, 76, 1};
}

std::vector<std::string> multi_usrp::get_rx_sensor_names(size_t) {
    return blocks.has_temperature() ? std::vector<std::string>{"temp", "rssi", "lo_locked"} : std::vector<std::string>{"rssi"};
}

sensor_value_t multi_usrp::get_rx_sensor(const std::string &name, size_t) {
    must_be_set("a sensor");
    {
        const std::lock_guard<std::mutex> lock(in_use);
        if (radio.runs && radio.thread == std::this_thread::get_id())
            std::puts("stand-in for UHD: the samples wait for a sensor");
    }
    answer("get_rx_sensor");
    if (name != "temp" || !blocks.has_temperature())
        throw uhd::exception("there is no sensor " + name);
    return {name, blocks.temperature(), "C"};
}

rx_streamer::sptr multi_usrp::get_rx_stream(const stream_args_t &arguments) {
    const std::string text = arguments.args.to_string();
    const size_t size = text.find("spp=");
    std::printf("stand-in for UHD: %s to %s, %s\n", arguments.otw_format.c_str(), arguments.cpu_format.c_str(), text.c_str());
    carrier.smallest = arguments.otw_format == "sc8" ? 256 : arguments.otw_format == "sc12" ? 16 : 1;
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
