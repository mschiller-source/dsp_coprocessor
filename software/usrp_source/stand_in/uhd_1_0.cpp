/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * A radio that is not there, for tests of usrp_source_1_0.cpp. It sends as fast as it is asked, and what the environment says goes wrong:
 *
 *     STAND_IN_REFUSE   the name of a function that fails, such as set_rx_rate. Behind it can be which calls fail: "set_rx_freq 2 3" is the second and
 *                       the third one. "set_rx_freq:B 1 1" is the first one for RF B, and so for all that have a channel, and for issue_stream_cmd.
 *                       switch_correction_off: the register that does that, when it is on. read_pulse_7: the number of the pulse, after
 *                       start 7 of the correction. For recv there are the events below
 *     STAND_IN_SLOW     "set_rx_freq 500": from the second call on, this function takes 500 ms. With the name of a file in place of the number it takes as long as
 *                       this file is there. So a test decides when that is over, however slow the computer is. A number in it is how many ms it takes
 *     STAND_IN_CHANGE   what the radio makes of a setting: "rate 1.5" or "freq -200", in Hz, is added
 *     STAND_IN_CARRIER  "1577e6 -30": in place of the numbers below, the samples come as fast as those of a radio, and have what it would receive from a
 *                       carrier at this frequency, with -30 dB of full scale if the gain is 50 dB, and noise of -41 dB. Also through the channelizer, if
 *                       that is on. This carrier is on all connectors. "1577e6 -30 A-RX2,1580e6 -20 B-TXRX": there is one on each of these two, and none on
 *                       the others
 *     STAND_IN_SIDES    1: the radio has only RF A, as a B200. Otherwise it has RF A and RF B, which are channel 0 and 1
 *     STAND_IN_FULL_SCALE "1": for so many ms after a stream was opened, the samples are of full scale. A program that waits for 1 ms before the start gets none of
 *                       them, however busy the computer is
 *     STAND_IN_OLD_PACKETS "3 12.5": each time that the radio is opened, the first stream gets 3 packets of another program before its own. They come 0.5 ms after it
 *                       was opened, also when it does not run yet. Their time begins at 12.5 s, and all their bytes are 0x55. "3 12.5 late": they only come
 *                       when it runs. Before the first one and before the first one of the stream itself, UHD says that packets are missing, as the numbers do
 *                       not go on
 *     STAND_IN_FPGA     none: the FPGA has no channelizer. size: one with other blocks. stuck: its registers do not keep what is written.
 *                       old: it does not measure the oscillator. uncorrected: it has no correction of the clock
 *                       first: one of version 1.0, from before there was power saving. wasteful: a later one that was made without it
 *                       left: somebody has left the correction switched on, with power saving. saving: only that
 *                       only_a: it makes the bands only from RF A, and has no register 105. When the channelizer is on, a stream of RF B is the wide one all
 *                       the same, in packets of the size that the program asks for. So it is with none, old, uncorrected and first
 *     STAND_IN_CLOCK    what the oscillator and the correction of the clock do, see clock_correction_1_0.hpp
 *     STAND_IN_EVENTS   "8180 overflow 500,20000 jump 7": at sample 8180, or at the next packet after it, UHD says that there was an overflow, and
 *                       500 samples are missing. In their order. The others are
 *                       lost: packets have got lost at USB, and UHD sees that by their numbers. The radio has not stopped, and says nothing
 *                       again: from here on there is an overflow after so many packets each time, and no sample is missing
 *                       jump: the same as overflow without a word. bad: a bad packet. back: the time goes back. to: goes on with this sample.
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
 * Sample n is n * 2654435761 + (c - 2) * 2^30 modulo 2^32, with the lowest bit set. c is the connector: 1 A-TXRX, 2 A-RX2, 3 B-RX2, 4 B-TXRX, as in the rings.
 * The first one is taken 5.25 seconds after the radio has started its clock.
 * Each packet has the 4090 samples, or how many the program asks for with spp=. What does not fit comes with the next call, as with UHD.
 * With the correction of the clock the time is the number of the corrected sample, from the next block on when the stream begins. The samples, and the bands
 * of STAND_IN_CARRIER, know nothing of the correction.
 *
 * When a stream is stopped, 5 packets of it are still on their way. The next stream begins with sample 0 again, but its time is a second later or more. It
 * says "too early" if the program sets the radio while a stream runs or its packets are still on their way. A real radio would not say so, but mix them. It says it
 * too if somebody asks for the version or a temperature while the radio is set, that is from the end of one stream until the next one is made: its clock may stop
 *
 * Each side has its own rate, port and gain, which is 0 dB after opening. The frequency is that of both, as they have one oscillator. If somebody opens a stream
 * of a side that has not got all of its settings since the radio was opened, or has wrong ones that the samples do not show, it says "too early" too. The registers
 * are only at channel 0: at channel 1 all of them are 0, nothing keeps what is written, and it says "RF B has no registers". A second stream while there is one is
 * refused.
 *
 * With the port TX/RX, the first 8124 samples that the radio takes, 0.13 ms at 61.44 MSPS, come from RX2 of the same side, after each start and after each
 * overflow. In the bands these are all of the first block and the beginning of each band in the second one. The switch of a real radio is only at TX/RX while a
 * stream runs, and the channelizer begins its first block before that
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
#include <set>
#include <string>
#include <thread>
#include <vector>

#include "clock_correction_1_0.hpp"
#include "fpga_blocks_1_0.hpp"
#include "gps_module_1_0.hpp"
#include "uhd/exception.hpp"
#include "uhd/usrp/multi_usrp.hpp"
#include "uhd/utils/thread.hpp"

namespace {

struct side {
    double rate;
    std::atomic<double> gain;       /* can be set by another thread than the rest */
    bool takes_tx_rx;               /* its port. Otherwise RX2 */
    double bandwidth;
    bool automatic_gain, shifts;    /* shifts: UHD may take a part of the frequency from the oscillator in its FPGA, where the channelizer does not see it */
} sides[2];

constexpr const char *connectors[] = {"A-TXRX", "A-RX2", "B-RX2", "B-TXRX"};

struct {
    double frequency;
    double clock;                   /* of the converters, in Hz */
    size_t there, side;             /* how many sides there are, and from which one the stream comes */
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
    int old;                        /* packets of another program */
    size_t old_offset;
    double old_time;
    bool old_is_late, old_was_last; /* old_was_last: the last packet was one of these */
    uint64_t again, since;          /* packets between two overflows, or 0, and those after the last one */
    bool sends_bands;               /* this stream */
    uint64_t from_rx2, full_scale;  /* The samples before these are from the other port, or of full scale. Numbers of raw samples, see raw() */
    std::atomic<int> streamers;     /* Other threads look if there is one */
    std::chrono::steady_clock::time_point begun, opened;    /* the stream that runs, and the last one that was made */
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
std::set<std::string> calls_since_open;     /* those for one side */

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

/* For something that has a channel. Behind its name is the side */
void answer(const char *name, size_t channel) {
    const std::string of_side = std::string(name) + (channel ? ":B" : ":A");
    {
        const std::lock_guard<std::mutex> lock(counting);
        calls_since_open.insert(of_side);
    }
    answer(name);
    answer(of_side.c_str());
}

side &side_of(size_t channel) {
    if (channel >= radio.there)
        throw uhd::exception("this radio has no channel " + std::to_string(channel));
    return sides[channel];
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

/* For a program that has set the other side by mistake, or something else than it should. With some of these nothing in the samples would show it.
 * bands: of the channelizer */
void must_have_settings(size_t channel, bool bands) {
    const auto complain = [&](const char *problem) { std::printf("stand-in for UHD: a stream of RF %c too early, %s\n", channel ? 'B' : 'A', problem); };
    const side &chosen = sides[channel];
    if (chosen.automatic_gain)
        complain("with the automatic gain");
    if (std::fabs(chosen.bandwidth - std::min(radio.clock, 56e6)) > 1)
        complain("with another bandwidth");
    if (bands && chosen.shifts)
        complain("with an oscillator behind the channelizer");
    const std::lock_guard<std::mutex> lock(counting);
    for (const char *name : {"set_rx_rate", "set_rx_freq", "set_rx_antenna", "set_rx_bandwidth", "set_rx_agc", "set_rx_gain"})
        if (!calls_since_open.count(std::string(name) + (channel ? ":B" : ":A")))
            complain((std::string("without ") + name).c_str());
}

double change(const char *name) {
    const char *text = environment("STAND_IN_CHANGE");
    const size_t length = std::strlen(name);
    return !std::strncmp(text, name, length) ? std::strtod(text + length, nullptr) : 0;
}

/* The bands have half as many samples as the radio takes */
uint64_t raw(uint64_t sample) {
    return radio.sends_bands ? 2 * sample : sample;
}

/* When the radio begins to send, with this sample */
void switch_port(uint64_t sample) {
    radio.from_rx2 = sides[radio.side].takes_tx_rx ? raw(sample) + 8124 : 0;
}

/* What happens at this packet. If it is something else than samples, it is in the metadata */
void event(uhd::rx_metadata_t &metadata) {
    char kind[16];
    uint64_t sample, amount = 0;
    int length = 0;
    if (radio.again && radio.since++ == radio.again) {
        radio.since = 0;
        metadata.error_code = uhd::rx_metadata_t::ERROR_CODE_OVERFLOW;
        switch_port(radio.next);
        return;
    }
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
    else if (is("again"))
        radio.again = amount;
    else
        radio.next = is("back") ? radio.next - amount : is("to") ? amount : radio.next + amount;
    if (is("overflow")) { /* The radio has stopped, and UHD starts it again */
        metadata.error_code = uhd::rx_metadata_t::ERROR_CODE_OVERFLOW;
        switch_port(radio.next);
    }
    if (is("lost")) {
        metadata.error_code = uhd::rx_metadata_t::ERROR_CODE_OVERFLOW;
        metadata.out_of_sequence = true;
    }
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
    double frequency[4], level[4];  /* at each connector */
    double away[3];                 /* Hz: the centers of the bands from that of the radio */
    uint32_t noise = 1;
    int smallest = 1;               /* step of a sample, as USB has only 8 bits for sc8 and 12 for sc12 */
    float wave[4096][2];            /* one turn: I and Q */
} carrier;

void find_carrier() {
    const char *text = environment("STAND_IN_CARRIER");
    double frequency, level;
    carrier.there = false;
    std::fill_n(carrier.level, 4, -INFINITY);
    for (int length = 0; std::sscanf(text, "%lf %lf%n", &frequency, &level, &length) == 2; text += *text == ',') {
        char name[16] = "";
        text += length;
        length = 0;
        std::sscanf(text, " %15[^,]%n", name, &length);
        text += length;
        if (*name && std::none_of(connectors, connectors + 4, [&](const char *each) { return !std::strcmp(each, name); }))
            throw uhd::exception(std::string("STAND_IN_CARRIER has no connector ") + name);
        for (size_t n = 0; n < 4; n++) {
            if (*name && std::strcmp(connectors[n], name))
                continue;
            carrier.frequency[n] = frequency;
            carrier.level[n] = level;
        }
        carrier.there = true;
    }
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

/* The wide stream, or one of the bands */
struct part_of_packet {
    size_t begin, size;
    uint32_t decimation;
    double away, filter;            /* Hz from the center, and how much larger the samples get in it */
};

/* first: the number of the first of these samples in its band */
void receive_carrier(int16_t *samples, uint64_t first, size_t count, const part_of_packet &part, size_t connector) {
    const double rate = radio.sends_bands ? 61.44e6 / part.decimation : sides[radio.side].rate;
    const double offset = carrier.frequency[connector] - radio.frequency - part.away;
    const double level = carrier.level[connector] + sides[radio.side].gain - 50;
    const auto strength = static_cast<float>(std::fabs(offset) < rate / 2 ? part.filter * std::pow(10, level / 20) : 0);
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

/* Numbers that say which sample of the stream it is, and from which connector. offset: in this packet */
void receive_numbers(int16_t *samples, size_t offset, size_t count, size_t connector) {
    const uint32_t first = static_cast<uint32_t>(radio.next + offset) * 2654435761u + (static_cast<uint32_t>(connector + 1) - 2) * (1u << 30);
    for (size_t n = 0; n < count; n++) {
        const uint32_t both = (first + static_cast<uint32_t>(n) * 2654435761u) | 1;
        std::memcpy(samples + 2 * n, &both, sizeof both);
    }
}

/* Samples of this packet, from this one on */
void receive_samples(int16_t *samples, size_t offset, size_t count) {
    const part_of_packet wide[] = {{0, SIZE_MAX, 1, 0, 1}};
    const part_of_packet bands[] = {{0, 1920, 4, carrier.away[0], 2}, {1920, 640, 12, carrier.away[1], 4}, {2560, 1280, 6, carrier.away[2], 2}};
    const size_t rx2 = 1 + radio.side, connector = !sides[radio.side].takes_tx_rx ? rx2 : radio.side ? 3 : 0;
    for (size_t place = offset, n = 0; place < offset + count && n < (radio.sends_bands ? 3 : 1); n++) {
        const part_of_packet &part = radio.sends_bands ? bands[n] : wide[0];
        if (place - part.begin >= part.size)
            continue;
        const size_t in_part = place - part.begin, size = std::min(offset + count - place, part.size - in_part);
        const uint64_t first = (radio.sends_bands ? radio.next / 3840 * part.size : radio.next) + in_part;
        /* How many of them are before this raw sample */
        const auto before = [&](uint64_t end) {
            const uint64_t begin = raw(radio.next) + in_part * part.decimation;
            return end <= begin ? 0 : static_cast<size_t>(std::min<uint64_t>(size, (end - begin + part.decimation - 1) / part.decimation));
        };
        const auto take = [&](size_t from, size_t to, size_t which) {
            if (carrier.there)
                receive_carrier(samples + 2 * from, first + from, to - from, part, which);
            else
                receive_numbers(samples + 2 * from, place + from, to - from, which);
        };
        const size_t switched = before(radio.from_rx2);
        take(0, switched, rx2);
        take(switched, size, connector);
        std::fill_n(samples, 2 * before(radio.full_scale), static_cast<int16_t>(INT16_MAX & -carrier.smallest));
        samples += 2 * size;
        place += size;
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

/* Whether the FPGA makes the bands from the side that receives. Older images make them only from RF A */
bool bands_follow() {
    const auto is = [](const char *name) { return !std::strcmp(environment("STAND_IN_FPGA"), name); };
    return !is("only_a") && !is("none") && !is("old") && !is("uncorrected") && !is("first");
}

/* Whether the next packet is one of another program, which was still in the radio or in the USB driver */
bool has_old_packet() {
    return radio.old && !radio.offset && (radio.old_is_late ? radio.runs : std::chrono::steady_clock::now() - radio.opened > std::chrono::microseconds(500));
}

/* This packet, or a part of it */
size_t receive_old(void *buffer, size_t room, uhd::rx_metadata_t &metadata) {
    const size_t count = std::min(room, radio.packet - radio.old_offset);
    std::memset(buffer, 0x55, 4 * count);
    metadata.has_time_spec = true;
    metadata.time_spec = uhd::time_spec_t(radio.old_time);
    metadata.fragment_offset = radio.old_offset;
    radio.old_offset += count;
    metadata.more_fragments = radio.old_offset < radio.packet;
    if (!metadata.more_fragments) {
        radio.old--;
        radio.old_offset = 0;
        radio.old_time += static_cast<double>(radio.packet) / sides[radio.side].rate;
    }
    return count;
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
    radio.streamers++;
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
        const auto rate = static_cast<uint64_t>(sides[radio.side].rate);
        radio.second += (radio.next + rate / 4) / rate + 1;
        radio.next = radio.offset = 0;
        radio.length = radio.packet;
        radio.no_time = false;
    } else {
        radio.on_their_way = radio.runs ? 5 : 0;
    }
    radio.has_run |= streams;
    radio.again = radio.since = 0;
    radio.begun = std::chrono::steady_clock::now();
    if (streams) {
        radio.sends_bands = carrier.channelizes && (!radio.side || bands_follow());
        switch_port(0);
        const double missing = std::atof(environment("STAND_IN_FULL_SCALE")) / 1000 - std::chrono::duration<double>(radio.begun - radio.opened).count();
        radio.full_scale = raw(static_cast<uint64_t>(std::max(missing, 0.0) * sides[radio.side].rate));
    }
    {
        const std::lock_guard<std::mutex> lock(in_use);
        radio.runs = streams;
        const uint64_t first = clock_block.run(streams);
        if (streams) {
            radio.corrected = clock_block.corrects() && (radio.sends_bands || !radio.side) ? first : 0;
            if (radio.corrected)
                std::printf("stand-in for UHD: the first corrected sample is %" PRIu64 "\n", first);
            radio.start = clock_block.number_of_starts();
            radio.thread = std::thread::id();
        }
    }
    if (streams || somebody_listens())
        std::printf("stand-in for UHD: %s\n", streams ? "streams" : "stopped");
    std::fflush(stdout);
    answer("issue_stream_cmd", radio.side);
}

size_t rx_streamer::recv(void *buffer, size_t room, rx_metadata_t &metadata, double timeout, bool) {
    metadata = rx_metadata_t();
    const double its_rate = sides[radio.side].rate;
    const bool old = has_old_packet();
    if (!old && !radio.runs && !radio.on_their_way) {
        std::this_thread::sleep_for(std::chrono::duration<double>(timeout));
        metadata.error_code = rx_metadata_t::ERROR_CODE_TIMEOUT;
        return 0;
    }
    if (old != radio.old_was_last) { /* UHD keeps this packet for the next call */
        radio.old_was_last = old;
        metadata.error_code = rx_metadata_t::ERROR_CODE_OVERFLOW;
        metadata.out_of_sequence = true;
        return 0;
    }
    if (old)
        return receive_old(buffer, room, metadata);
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
    const size_t left = radio.length - radio.offset, count = room < left ? room : left;
    if (carrier.there) {
        const auto due = radio.begun + std::chrono::duration<double>(static_cast<double>(radio.next) / its_rate);
        if (radio.runs && due > std::chrono::steady_clock::now() + std::chrono::milliseconds(2))    /* not for each packet */
            std::this_thread::sleep_until(due);
    }
    receive_samples(static_cast<int16_t *>(buffer), radio.offset, count);
    if (radio.deaf)
        std::memset(buffer, 0, 4 * count);
    const auto rate = static_cast<uint64_t>(its_rate);
    const uint64_t time = radio.next + radio.second * rate + rate / 4;
    metadata.has_time_spec = !radio.no_time;
    metadata.time_spec = time_spec_t(static_cast<int64_t>(time / rate), static_cast<double>(time % rate) / its_rate);
    if (radio.corrected) { /* Two of them for each sample of the bands, and UHD divides by what it takes for the rate of the radio */
        const long double seconds = static_cast<long double>(radio.corrected + 2 * radio.next) / (2 * static_cast<long double>(its_rate));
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
    if (channel)
        return static_cast<void>(std::puts("stand-in for UHD: RF B has no registers"));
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
    if (channel) {
        std::puts("stand-in for UHD: RF B has no registers");
        return 0;
    }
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
    if (number == 105)
        return bands_follow() ? uint64_t{0x43484142} << 32 | 1 << 16 : 0;
    if ((gps.there || has_clock) && number < 48)
        return gps_register(number);
    const uint64_t value = clock_block.read(number);
    if (number == 98 || number == 100 || number == 102)
        std::printf("stand-in for UHD: register %" PRIu32 " is %012" PRIx64 "\n", number, value);
    return value;
}

namespace usrp {

multi_usrp::sptr multi_usrp::make(const device_addr_t &arguments) {
    const std::string text = arguments.to_string();
    const size_t clock = text.find("master_clock_rate=");
    std::printf("stand-in for UHD: %s\n", text.c_str());
    answer("make");
    if (radio.open)
        throw uhd::exception("the radio is in use");
    radio.open = true;
    radio.deaf = radio.runs = false;
    radio.on_their_way = radio.old = 0;
    radio.old_offset = 0;
    char late[8] = "";
    std::sscanf(environment("STAND_IN_OLD_PACKETS"), "%d %lf %7s", &radio.old, &radio.old_time, late);
    radio.old_is_late = !std::strcmp(late, "late");
    radio.clock = clock == std::string::npos ? 32e6 : std::strtod(text.c_str() + clock + std::strlen("master_clock_rate="), nullptr);
    radio.there = std::strcmp(environment("STAND_IN_SIDES"), "1") ? 2 : 1;
    for (side &each : sides) {
        each.rate = 1e5;    /* that nobody wants */
        each.gain = 0;
        each.takes_tx_rx = false;
        each.bandwidth = 0;
        each.automatic_gain = each.shifts = true;
    }
    {
        const std::lock_guard<std::mutex> lock(counting);
        calls_since_open.clear();
    }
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

size_t multi_usrp::get_rx_num_channels() {
    answer("get_rx_num_channels");
    return radio.there;
}

void multi_usrp::set_rx_rate(double rate, size_t channel) {
    must_not_run("another rate");
    side &chosen = side_of(channel);
    chosen.rate = rate + change("rate ");
    clock_block.raw_rate = 2 * chosen.rate; /* if that is the rate of the bands */
    answer("set_rx_rate", channel);
}

double multi_usrp::get_rx_rate(size_t channel) {
    const side &chosen = side_of(channel);
    answer("get_rx_rate", channel);
    return chosen.rate;
}

tune_result_t multi_usrp::set_rx_freq(const tune_request_t &request, size_t channel) {
    side_of(channel).shifts = request.dsp_freq_policy != tune_request_t::POLICY_MANUAL || std::fabs(request.dsp_freq) > 0;
    if (request.dsp_freq_policy == tune_request_t::POLICY_MANUAL)
        std::printf("stand-in for UHD: oscillator in the FPGA at %.1f Hz\n", request.dsp_freq);
    must_not_run("another frequency");
    radio.frequency = request.target_freq + change("freq ");
    const bool was_deaf = radio.deaf;
    radio.deaf = true;
    answer("set_rx_freq", channel);
    radio.deaf = was_deaf;
    return {radio.frequency, 0};
}

double multi_usrp::get_rx_freq(size_t channel) {
    side_of(channel);
    answer("get_rx_freq", channel);
    return radio.frequency;
}

meta_range_t multi_usrp::get_fe_rx_freq_range(size_t channel) {
    side_of(channel);
    answer("get_fe_rx_freq_range", channel);
    return {50e6, 6e9};
}

std::vector<std::string> multi_usrp::get_rx_antennas(size_t channel) {
    side_of(channel);
    answer("get_rx_antennas", channel);
    return {"TX/RX", "RX2"};
}

void multi_usrp::set_rx_antenna(const std::string &antenna, size_t channel) {
    must_not_run("another antenna");
    side &chosen = side_of(channel);
    if (antenna != "RX2" && antenna != "TX/RX")
        throw uhd::exception("there is no antenna " + antenna);
    answer("set_rx_antenna", channel);
    chosen.takes_tx_rx = antenna == "TX/RX";
}

void multi_usrp::set_rx_bandwidth(double bandwidth, size_t channel) {
    side_of(channel).bandwidth = bandwidth;
    answer("set_rx_bandwidth", channel);
}

void multi_usrp::set_rx_agc(bool on, size_t channel) {
    side_of(channel).automatic_gain = on;
    answer("set_rx_agc", channel);
}

void multi_usrp::set_rx_gain(double gain, size_t channel) {
    side &chosen = side_of(channel);
    answer("set_rx_gain", channel);
    chosen.gain = std::round(std::clamp(gain, 0.0, 76.0));
}

double multi_usrp::get_rx_gain(size_t channel) {
    const side &chosen = side_of(channel);
    answer("get_rx_gain", channel);
    return chosen.gain;
}

meta_range_t multi_usrp::get_rx_gain_range(size_t channel) {
    side_of(channel);
    answer("get_rx_gain_range", channel);
    return {0, 76, 1};
}

std::vector<std::string> multi_usrp::get_rx_sensor_names(size_t channel) {
    side_of(channel);
    answer("get_rx_sensor_names", channel);
    return blocks.has_temperature() ? std::vector<std::string>{"temp", "rssi", "lo_locked"} : std::vector<std::string>{"rssi"};
}

sensor_value_t multi_usrp::get_rx_sensor(const std::string &name, size_t channel) {
    side_of(channel);
    must_be_set("a sensor");
    {
        const std::lock_guard<std::mutex> lock(in_use);
        if (radio.runs && radio.thread == std::this_thread::get_id())
            std::puts("stand-in for UHD: the samples wait for a sensor");
    }
    answer("get_rx_sensor", channel);
    if (name != "temp" || !blocks.has_temperature())
        throw uhd::exception("there is no sensor " + name);
    return {name, blocks.temperature(), "C"};
}

rx_streamer::sptr multi_usrp::get_rx_stream(const stream_args_t &arguments) {
    const std::string text = arguments.args.to_string();
    const size_t size = text.find("spp="), channel = arguments.channels.empty() ? 0 : arguments.channels[0];
    std::printf("stand-in for UHD: %s to %s, %s\n", arguments.otw_format.c_str(), arguments.cpu_format.c_str(), text.c_str());
    if (radio.streamers || arguments.channels.size() > 1) { /* UHD would allow it, and take half of the clock for both of them */
        std::puts("stand-in for UHD: another streamer too early");
        throw uhd::exception("two streams at the same time");
    }
    side_of(channel);
    must_have_settings(channel, carrier.channelizes);
    radio.side = channel;
    radio.old_was_last = false;     /* The numbers of its packets begin at 0 */
    carrier.smallest = arguments.otw_format == "sc8" ? 256 : arguments.otw_format == "sc12" ? 16 : 1;
    radio.packet = size == std::string::npos ? 4090 : std::strtoul(text.c_str() + size + 4, nullptr, 10);
    answer("get_rx_stream", channel);
    {
        const std::lock_guard<std::mutex> lock(in_use);
        clock_block.stream_opens();
    }
    radio.opened = std::chrono::steady_clock::now();
    return std::make_shared<rx_streamer>();
}

wb_iface::sptr multi_usrp::get_user_settings_iface(size_t channel) {
    side_of(channel);
    answer("get_user_settings_iface", channel);
    return std::make_shared<wb_iface>(channel);
}

}  // namespace usrp

}  // namespace uhd
