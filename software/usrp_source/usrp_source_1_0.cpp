/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Live samples of a USRP, such as a B210, for a ring of samples, or for one ring for each band. See usage(), sample_ring_1_0.h and README.md
 *
 * This source is ours. But it links to UHD of Ettus Research, which is under the GPL, version 3 or later. So the compiled program can only be
 * passed on under the terms of the GPL. Nothing else in this repository needs this folder: see README.md for how to remove it.
 *
 * It is C++, unlike the rest, because the C interface of UHD has no way to the registers of additions to the FPGA of a B210.
 */
#include <fcntl.h>
#include <getopt.h>
#include <pthread.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <cinttypes>
#include <cmath>
#include <condition_variable>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <deque>
#include <filesystem>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>
#include <system_error>
#include <thread>
#include <utility>
#include <vector>

#include <uhd/exception.hpp>
#include <uhd/usrp/multi_usrp.hpp>
#include <uhd/utils/thread.hpp>

#include "control_1_0.hpp"
#include "satellites_1_0.hpp"
#include "sensors_1_0.hpp"

extern "C" {
#include "../sample_ring/sample_memory_1_0.h"
}

namespace {

volatile std::sig_atomic_t stop;

void on_signal(int) {
    stop = 1;
}

[[noreturn]] void usage(int code) {
    std::fputs("usrp_source --memory PATH [options]\n"
               "\n"
               "  --memory PATH      for the samples: a device of u-dma-buf such as /dev/dsp-coproc-samples, or a file for tests\n"
               "  --bytes N          size of that file. A device has a size already\n"
               "  --cached           use the cache of the processor for a device\n"
               "  --channelizer      three narrow bands from the FPGA of the radio in place of the wide stream. Each has a ring, FILE-0 to FILE-2\n"
               "  --ring FILE        for the readers, /dev/shm/dsp-coproc-samples if not given, and /dev/shm/dsp-coproc-radio with --channelizer\n"
               "  --repeat N         the longest piece that a reader reads, in samples: 65536 if not given. Not with --channelizer: there it is 20 ms\n"
               "  --rate HZ          of the wide stream, 61.44e6 if not given\n"
               "  --center HZ        1582.5e6 if not given: L1 of GPS, Galileo, BeiDou and GLONASS. The bands of the channelizer move with it\n"
               "  --gain DB          50 if not given. The level should be about -30 dB, so that also 8 bits are enough and there is room for disturbances\n"
               "  --format sc8       over USB: sc8, sc12 or sc16, the bits for I and for Q each. sc8 if not given\n"
               "  --antenna NAME     the connector of the radio: A-TXRX, A-RX2, B-RX2 or B-TXRX, as RF A and RF B are on its front. RX2 and TX/RX are those of\n"
               "                     RF A. RX2 if not given\n"
               "  --connected CONNECTOR=NAME[:GAIN]   once for each antenna: its name, such as 900_MHz, and if wanted the gain in dB that it needs. This program\n"
               "                     does nothing with it, but says it to those who ask at --control. The name has up to 20 letters, digits, '.', '-' and '_'\n"
               "  --clock SOURCE     internal if not given, or external for 10 MHz at the input REF\n"
               "  --device ARGS      for UHD, type=b200 if not given. fpga=FILE is the image of the FPGA. For a b200, num_recv_frames=1000 is added if it is\n"
               "                     not there, and recv_frame_size=8176 for sc8 or 16360 for the others\n"
               "  --stream ARGS      for UHD, spp=4080 for sc8 (what fits into such a frame) and nothing for the others if not given. Not with --channelizer\n"
               "  --gps FILE         puts what the GPS receiver on the board of the radio says behind the end of this file: where it is, the time, and by how\n"
               "                     much the oscillator of the radio is wrong. Only with an FPGA that has registers for it. It changes no samples\n"
               "  --correct gps|gps:PPM|PPM   only with --channelizer: the FPGA makes the samples that a radio with a right oscillator would have. PPM is\n"
               "                     how wrong it is, such as -0.73 if it is too slow. With gps the radio measures that with its GPS receiver, all the time.\n"
               "                     With gps:PPM it begins with this value\n"
               "  --correction-memory FILE   only with --correct gps or --control: keeps there what GPS has measured, and begins with it the next time. One\n"
               "                     for each radio\n"
               "  --correction-log FILE   puts behind the end of this file what --correct does, and when the pulses of the GPS receiver came. From it\n"
               "                     clock_log_1_0.py calculates which sample of the radio each one was, and its time. Also only with --control\n"
               "  --power-saving on|off   with on, parts of the FPGA stand still while they have nothing to do. off if not given: with less load the core voltage\n"
               "                     of the B210 with a Kintex-7 goes up, so off is safer for it. on is for when its FPGA gets too warm. It can make weak lines\n"
               "                     in the spectrum\n"
               "  --control PATH     makes a Unix socket there, over which other programs of the same user can ask for the settings and change them while\n"
               "                     samples come: the center, that of each band, the gain, the connector, wide or --channelizer, and what --correct and\n"
               "                     --power-saving say. Not with --cached. See README.md\n"
               "  --seconds X        stop after so much time. Without it, it runs until SIGINT or SIGTERM\n"
               "  --report X         seconds between two lines about losses and level: 10 if not given\n",
               code ? stderr : stdout);
    std::exit(code);
}

/* The program ends with this message */
struct failure : std::runtime_error {
    using std::runtime_error::runtime_error;
};

template <typename... Values>
std::string text(const char *format, Values... values) {
    char result[1024];
    std::snprintf(result, sizeof result, format, values...);
    return result;
}

/* The other threads would have the priority of the samples */
void take_ordinary_priority() {
    const sched_param ordinary = {};
    pthread_setschedparam(pthread_self(), SCHED_OTHER, &ordinary);
}

/* What the program says while it works, line by line. A thread of its own writes it, because a terminal can stand still, for example when ssh has
 * lost the network, and then the samples would wait for it, too. If too many lines wait, the oldest ones are left out */
class spoken_lines {
public:
    explicit spoken_lines(int output) {
        std::thread([own = own, output] { work(*own, output); }).detach(); /* Nothing can end it while it waits for the terminal */
    }

    void add(const std::string &line) {
        const std::lock_guard<std::mutex> lock(own->mutex);
        if (own->lines.size() == most) {
            own->lines.pop_front();
            own->left_out++;
        }
        own->lines.push_back(line + "\n");
        own->wake.notify_all();
    }

    /* Before the program ends: until all is said, but no longer than a second for one line */
    void finish() {
        std::unique_lock<std::mutex> lock(own->mutex);
        for (uint64_t before = own->said; !own->lines.empty() || own->writes; before = own->said)
            if (!own->wake.wait_for(lock, std::chrono::seconds(1), [&] { return own->said != before; }))
                return;
    }

private:
    static constexpr size_t most = 100;
    struct shared {
        std::mutex mutex;   /* for all below */
        std::condition_variable wake;
        std::deque<std::string> lines;
        uint64_t left_out = 0, said = 0;
        bool writes = false;
    };
    const std::shared_ptr<shared> own = std::make_shared<shared>();

    static void work(shared &own, int output) {
        take_ordinary_priority();
        for (std::unique_lock<std::mutex> lock(own.mutex);;) {
            own.wake.wait(lock, [&] { return !own.lines.empty(); });
            std::string line = own.lines.front();
            own.lines.pop_front();
            if (own.left_out)
                line = text("%" PRIu64 " lines are left out here, because nobody has taken them\n", own.left_out) + line;
            own.left_out = 0;
            own.writes = true;
            lock.unlock();
            for (size_t done = 0; done < line.size();) {
                const ssize_t count = write(output, line.data() + done, line.size() - done);
                if (count < 0 && errno == EINTR)
                    continue;
                if (count <= 0)
                    break;
                done += static_cast<size_t>(count);
            }
            lock.lock();
            own.writes = false;
            own.said++;
            own.wake.notify_all();
        }
    }
};

spoken_lines &spoken() {
    static spoken_lines lines(STDOUT_FILENO);
    return lines;
}

/* On stderr: for a thread whose problems must not hold up anything */
spoken_lines &complaints() {
    static spoken_lines lines(STDERR_FILENO);
    return lines;
}

template <typename... Values>
void say(const char *format, Values... values) {
    spoken().add(text(format, values...));
}

/* All of the text has to be a number. NAN if it is not */
double number_in(const std::string &all) {
    char *end;
    const double result = std::strtod(all.c_str(), &end);
    return all.empty() || *end ? NAN : result;
}

double number(const char *value, const char *option) {
    const double result = number_in(value);
    if (!std::isfinite(result) || result < 0) {
        std::fprintf(stderr, "usrp_source: %s is no number for --%s\n", value, option);
        std::exit(2);
    }
    return result;
}

/* As short as it can be, and the same number when somebody reads it */
std::string shortest(double value) {
    if (value == std::floor(value) && std::fabs(value) < 1e15)
        return text("%.0f", value);
    std::string result;
    for (int digits = 1; digits <= 17 && (result.empty() || std::strtod(result.c_str(), nullptr) != value); digits++)
        result = text("%.*g", digits, value);
    return result;
}

/* What UHD does, with a word about what it was if it fails */
template <typename Function>
auto doing(const char *what, Function function) {
    try {
        return function();
    } catch (const std::exception &problem) {
        throw failure(text("cannot %s: %s", what, problem.what()));
    }
}

/* The channelizer in the FPGA of the radio: ip/channelizer/docs/channelizer_1_0.md. All bands of a block begin at the same time */
namespace channelizer {
constexpr double usual_center = 1582.5e6;
struct band {
    double center;    /* if the radio is at the usual one, and nobody has moved the band */
    uint32_t decimation;
};
constexpr band bands[] = {{1575.42e6, 4}, {1561.098e6, 12}, {1601.71875e6, 6}};
constexpr size_t number_of_bands = sizeof bands / sizeof bands[0];
constexpr double rate = 61.44e6;                     /* that its filters are made for */
constexpr uint32_t period = 7680, samples = 3840;    /* in a block: of the wide stream, and of all bands */
constexpr uint32_t name = 0x4348414E, major = 1;     /* "CHAN" */
constexpr uint32_t name_of_sides = 0x43484142, major_of_sides = 1;     /* "CHAB" */
enum : uint32_t { ON = 96, SATURATED = 97, STEPS = 98, SIZE = 104, SIDES = 105 };
}  // namespace channelizer

/* Where UHD has the connectors, in the order of their numbers in sample_ring_connector_name() */
struct place_in_uhd {
    size_t channel;     /* 0 is RF A, and 1 RF B */
    const char *port;
};
constexpr place_in_uhd places[] = {{0, "TX/RX"}, {0, "RX2"}, {1, "RX2"}, {1, "TX/RX"}};

const place_in_uhd &place_of(uint32_t connector) {
    return places[connector - 1];
}

/* So many samples of the radio are left out after each start and each overflow with a connector TX/RX, because the first ones can come from RX2 of the same side: the
 * switch between these two is at TX/RX only while a stream runs. The channelizer works before that too, so its first block can begin up to 8124 samples earlier. In
 * a simulation all of this block and a part of the next one were from RX2. And with each connector, when a stream begins with packets of another program */
constexpr uint64_t samples_to_leave_out = 2 * channelizer::period;

constexpr int most_old_packets = 10000;     /* of another program. There is room for 1000 in the buffers of UHD, and for some in the radio */

/* The additions to the FPGA of the radio for its GPS receiver, a u-blox M10: docs/registers.md of the project with that FPGA. The receiver sends NMEA
 * sentences, and the FPGA keeps the last bytes of them. So this needs nothing of UHD, which only looks for a GPS receiver when it begins */
namespace gps {
constexpr uint32_t name = 0x4B374F50, major = 1, least_minor = 6;   /* "K7OP". The clock is measured from 1.6 on */
enum : uint32_t { NAME = 0, RECEIVED = 9, CLOCK = 12, BYTES = 16 };
constexpr uint32_t kept = 256;                      /* bytes */
constexpr double clock_rate = 100e6;                /* that is counted from one pulse to the next */
constexpr auto pause = std::chrono::milliseconds(30);   /* The bytes would be written over after 67 ms, at 38400 baud without a break */
constexpr uint32_t seconds_for_clock = 10;          /* That makes 0.001 ppm of the steps of 10 ns */
constexpr auto silence = std::chrono::seconds(3);
constexpr size_t longest = 120;                     /* characters in a sentence. The standard says 82 */
}  // namespace gps

/* The correction of the clock in the FPGA of the radio: ip/clock_correction/docs/clock_correction_1_0.md. S is the number of a corrected sample, and
 * N that of a sample as the radio has taken it, both from the moment on when the correction was switched on */
namespace correction {
constexpr uint32_t name = 0x434C4B43, major = 1;    /* "CLKC" */
enum : uint32_t { ON = 112, STEP = 113, APPLY = 115, CLEAR = 117 };                                         /* to write */
enum : uint32_t { NAME = 112, STATE = 113, STEP_IN_USE = 114, FIRST = 115, WHOLE = 116, FRACTION = 117,     /* to read */
                  PULSE_SAMPLE = 121, PULSE_CLOCK = 122, PULSE = 123 };
constexpr uint32_t CORRECT = 1, SAVE_POWER = 2;     /* to write to ON. Whoever writes it says both */
enum : uint64_t { IS_ON = 1, PENDING = 2, STEP_REFUSED = 4, OVERFLOWN = 8, SATURATED = 16, SWITCH_REFUSED = 32, APPLY_REFUSED = 128,
                  SAVES_POWER = 256, CAN_SAVE_POWER = 512 };    /* Both are 0 with an image from before there was power saving */
constexpr double limit = 50;                        /* ppm. The FPGA takes no more */
constexpr uint64_t one = uint64_t{1} << 56;         /* the step of an oscillator that is right */
constexpr uint64_t first_position = 17;             /* Corrected sample 0 is this one of the radio: the filters need those before it */
constexpr auto pause = std::chrono::milliseconds(100);
constexpr auto patience = std::chrono::seconds(1);  /* for something that takes 0.25 ms */
/* When the radio does not answer or refuses a step, the next try comes after the first time, and from the fifth one on after the second time */
constexpr int many = 5;
constexpr std::chrono::milliseconds soon(500), later(5000);
/* With GPS there are two gears. The slow one is for a value that is nearly right: it takes the mean of many seconds. The fast one is for a value that nobody
 * knows, or that is wrong. Receivers of satellites have to follow each change: 0.001 ppm are 1.6 Hz at L1, and ten of them in a second are as when a car
 * speeds up with 3 m/s^2. Twice as much is the most that the loops of our own receiver follow. With 0.003 it gives BeiDou B1C up, whose loop is the slowest */
constexpr double largest_change = 0.001;            /* ppm in each pause */
constexpr double fast_change = 0.002;               /* the same in the fast gear */
constexpr double smallest_change = 0.0005;          /* Less is not worth it */
constexpr double far = 0.05;                        /* ppm. If the newest seconds are so far away from the value, it is wrong. Noise of 30 ns never does that */
constexpr int64_t short_seconds = 10;               /* that are enough for the fast gear, and to see if a value is wrong that somebody has said */
constexpr double wild = 0.2;                        /* ppm away from the median: such a second does not count, */
constexpr double wild_deviations = 9;               /* if this is also so many times as far as half of the others are */
/* For the slow gear. When it has measured a value, only so many seconds as the first number say that it is wrong. An oscillator changes slowly, so after 10 of
 * them it would nearly always be the time of GPS that is wrong for a while, such as when the receiver loses its satellites and finds them again */
constexpr int64_t least_seconds = 30, most_seconds = 120, seconds_between = 10;
constexpr auto too_old = std::chrono::seconds(60);
/* The file for the next start gets the first good value at once, and then a new one each minute: in a car the power just goes off */
constexpr int measurements_between = 6;             /* There is one each 10 s */
constexpr double most_remembered = 49;              /* ppm. With 50 the FPGA could refuse it, and what is in a file must not keep the program from beginning */
}  // namespace correction

/* Whole numbers, so that the steps are the same to the last bit on every processor, and in dsp_coproc_python/clock_log_1_0.py. With doubles they are
 * not: a step has 57 bits, and some processors do not round between a multiplication and an addition */
__extension__ typedef unsigned __int128 wide;

/* numerator * 2^exponent / divisor. Halves go to the even number, as with round() in Python */
int64_t quotient(wide numerator, int exponent, wide divisor) {
    if (exponent < -80) /* With the numbers here that is less than a half, and the divisor would not fit any more */
        return 0;
    if (exponent < 0)
        divisor <<= -exponent;
    else
        numerator <<= exponent;
    const wide result = numerator / divisor, rest = 2 * (numerator % divisor);
    return static_cast<int64_t>(result + (rest > divisor || (rest == divisor && result % 2)));
}

/* A number that is not negative, exactly */
struct parts {
    uint64_t mantissa;      /* times 2^exponent */
    int exponent;
};

parts split(double value) {
    int exponent;
    const double mantissa = std::frexp(value, &exponent);
    return {static_cast<uint64_t>(std::ldexp(mantissa, 53)), exponent - 53};
}

/* value / divisor * 2^56 */
int64_t part_of_one(double value, uint32_t divisor) {
    const parts size = split(std::fabs(value));
    const int64_t result = quotient(size.mantissa, size.exponent + 56, divisor);
    return value < 0 ? -result : result;
}

/* By how much an oscillator of the channelizer has to be faster, in steps of 2^-48 turns for each sample: the radio listens at center * (1 + ppm / 10^6) */
int64_t turns_of_error(double center, double ppm) {
    const parts frequency = split(center), size = split(std::fabs(ppm));
    const int64_t result = quotient(static_cast<wide>(frequency.mantissa) * size.mantissa, frequency.exponent + size.exponent + 48,
                                    static_cast<wide>(channelizer::rate) * 1000000);
    return ppm < 0 ? -result : result;
}

/* The value of a key in arguments for UHD, such as type=b200,fpga=FILE. Nothing if it is not there */
std::string argument(const std::string &arguments, const std::string &key) {
    const std::string all = "," + arguments + ",";
    const size_t place = all.find("," + key + "=");
    if (place == std::string::npos)
        return "";
    const size_t begin = place + key.size() + 2;
    return all.substr(begin, all.find(',', begin) - begin);
}

/* By how many ppm the oscillator is wrong, and how many seconds of GPS say so. 0 seconds: somebody has only said it */
struct error_of_clock {
    double ppm = NAN;       /* NAN: nobody knows */
    int64_t seconds = 0;
    bool is_known() const { return !std::isnan(ppm); }
};

struct settings {
    double rate = 61.44e6, center = channelizer::usual_center, gain = 50, seconds = INFINITY, report = 10, repeat = 65536, bytes = 0;
    std::string format = "sc8", clock = "internal", stream, memory, ring, gps, control, correction_log, correction_memory;
    std::string device = "type=b200";
    uint32_t bits = 8;
    uint32_t connector = connector_called("A-RX2");
    std::map<uint32_t, std::string> connected;  /* the antennas at the connectors: NAME or NAME:GAIN */
    bool cached = false, channelizer = false, has_stream = false;
    bool correct = false, correct_with_gps = false;     /* for the bands. The wide stream is as the radio takes it */
    bool power_saving = false;  /* in the FPGA. For the wide stream too */
    double ppm = 0;     /* to begin with */
    int64_t ppm_seconds = 0;    /* of GPS that this comes from */
    bool knows_ppm = false;     /* that is what somebody has said or measured, and not only a beginning */
    double away[channelizer::number_of_bands];   /* Hz: the centers of the bands from that of the radio */

    settings() {
        for (size_t n = 0; n < channelizer::number_of_bands; n++)
            away[n] = channelizer::bands[n].center - channelizer::usual_center;
    }

    double band(size_t n) const { return center + away[n]; }

    /* Else UHD has no way to the registers that somebody added to the FPGA */
    bool can_use_registers() const { return channelizer || power_saving || !gps.empty() || !control.empty(); }

    std::string ring_file() const { return !ring.empty() ? ring : channelizer ? "/dev/shm/dsp-coproc-radio" : "/dev/shm/dsp-coproc-samples"; }

    /* The USB chip of a Raspberry Pi 4 loses most of the samples if a frame is larger than 8 kB. So only packets that need it get larger ones */
    void complete_device() {
        if (argument(device, "type") != "b200")
            return;
        if (argument(device, "num_recv_frames").empty())
            device += ",num_recv_frames=1000";
        if (argument(device, "recv_frame_size").empty())
            device += bits == 8 ? ",recv_frame_size=8176" : ",recv_frame_size=16360";
    }

    /* Samples that fit into a frame, or 0 if nobody knows. UHD has a header of 16 bytes in it, and I and Q of a sample need so many bits each */
    uint32_t most_in_a_frame() const {
        const unsigned long frame = std::strtoul(argument(device, "recv_frame_size").c_str(), nullptr, 10);
        return frame > 16 && frame <= UINT32_MAX ? static_cast<uint32_t>((frame - 16) * 4 / bits) : 0;
    }

    std::string stream_arguments() const {
        if (channelizer) /* A packet is a block */
            return text("spp=%u", channelizer::samples);
        if (has_stream || bits != 8)
            return stream;
        /* With the 4092 samples that UHD takes for 8 bits if there is room, the buffer in the radio overflows at the full rate */
        return text("spp=%u", std::min(most_in_a_frame() ? most_in_a_frame() : 4090, 4090u));
    }
};

class radio {
public:
    double rate, center;     /* of the wide stream. The rate is the one that UHD counts the time with. The rings get the one that was asked for */
    double gain;
    size_t most;             /* samples in a packet */
    std::vector<int16_t> nowhere;   /* room for a packet that nobody gets */
    uhd::rx_streamer::sptr streamer;

    explicit radio(const settings &wanted) {
        open(wanted);
        set(wanted);
        if (!uhd::set_thread_priority_safe(0.5f, true))
            std::fputs("usrp_source: no real-time priority, so samples may get lost. See README.md\n", stderr);
    }

    /* set() has to follow. Also for a radio that is open, if nobody else uses it: that takes some seconds, but UHD begins with all of its chips anew */
    void open(const settings &wanted) {
        close();
        correction_there = power_saving_there = bands_on_b_there = unknown;     /* There can be another image in the FPGA */
        /* Then a sample is one period of its clock, and nothing in the radio changes the rate */
        const std::string arguments = wanted.device + (wanted.device.empty() ? "" : ",") + text("master_clock_rate=%.0f", wanted.rate) +
                                      (wanted.can_use_registers() ? ",enable_user_regs=1" : "");
        usrp = doing("open the radio", [&] { return uhd::usrp::multi_usrp::make(uhd::device_addr_t(arguments)); });
        doing("set the clock", [&] { usrp->set_clock_source(wanted.clock, 0); });
        find_connectors();
    }

    /* Everything but the clock, and a new stream, which does not run yet. For a radio that has just been opened, and after end_stream().
     * With the new stream UHD switches to its side of the radio chip. The old stream has to be gone then: with two of them UHD would halve the clock */
    void set(const settings &wanted) {
        if (std::find(connectors.begin(), connectors.end(), wanted.connector) == connectors.end())
            throw failure(no_connector(wanted.connector, connectors));
        channel = place_of(wanted.connector).channel;
        is_tx_rx = std::strcmp(place_of(wanted.connector).port, "RX2") != 0;
        raw = wanted.channelizer ? channelizer::period / channelizer::samples : 1;
        const double stream_rate = wanted.channelizer ? wanted.rate * channelizer::samples / channelizer::period : wanted.rate;
        corrects = wanted.channelizer && wanted.correct;
        for (size_t n = 0; n < channelizer::number_of_bands; n++)
            band_centers[n] = wanted.band(n);
        if (wanted.channelizer && wanted.most_in_a_frame() && wanted.most_in_a_frame() < channelizer::samples)
            throw failure(text("a block of the bands has %u samples, and only %u fit into recv_frame_size of --device", channelizer::samples,
                               wanted.most_in_a_frame()));
        doing("set the rate", [&] { usrp->set_rx_rate(stream_rate, channel); });
        rate = doing("read the rate", [&] { return usrp->get_rx_rate(channel); }) * (wanted.rate / stream_rate);
        uhd::tune_request_t tune(wanted.center);
        if (wanted.channelizer) { /* It takes the samples in front of UHD's oscillator, so all of the frequency has to come from the analog part */
            tune.dsp_freq_policy = uhd::tune_request_t::POLICY_MANUAL;
            tune.dsp_freq = 0;
        }
        doing("set the frequency", [&] { usrp->set_rx_freq(tune, channel); });
        center = doing("read the frequency", [&] { return usrp->get_rx_freq(channel); });
        doing("choose the antenna", [&] { usrp->set_rx_antenna(place_of(wanted.connector).port, channel); });
        doing("set the bandwidth", [&] { usrp->set_rx_bandwidth(std::min(wanted.rate, 56e6), channel); });
        doing("switch the automatic gain off", [&] { usrp->set_rx_agc(false, channel); });
        doing("set the gain", [&] { usrp->set_rx_gain(wanted.gain, channel); });
        gain = doing("read the gain", [&] { return usrp->get_rx_gain(channel); });
        /* The PLL of the AD9361 makes its clock in steps of 1.2 Hz: 61.44 MHz are 61440000.048 Hz. UHD counts the time with that.
         * For the readers of the rings it is as if the oscillator was wrong by 0.0008 ppm more, and they get a whole number of samples in a millisecond */
        if (std::fabs(rate - wanted.rate) > 1 || std::fabs(center - wanted.center) > 100)
            throw failure(text("the radio has a rate of %.3f Hz and a frequency of %.3f Hz, and not what was asked for", rate, center));
        if (!registers && wanted.can_use_registers()) { /* Later another thread may use them */
            const bool needed = wanted.channelizer || wanted.power_saving || !wanted.gps.empty();   /* and not only for the version and the sensors of the FPGA */
            try { /* Side B has none */
                registers = doing("get to the registers of the radio", [&] { return usrp->get_user_settings_iface(0); });
            } catch (const failure &) {
                if (needed)
                    throw;
            }
            if (!registers && needed)
                throw failure("this version of UHD has no way to the registers of the radio");
        }
        if ((!wanted.gps.empty() || (corrects && wanted.correct_with_gps)) && !has_receiver())
            throw failure(no_receiver);
        if (wanted.channelizer)
            switch_channelizer_on(wanted);
        else if (wanted.power_saving)
            save_power();
        else if (registers && power_saving_there == unknown) {
            /* Nobody has asked for anything of it, so a radio that does not answer is no reason to end. Then the next one who wants something looks */
            try {
                find_abilities();
            } catch (const failure &) {
            }
        }
        uhd::stream_args_t stream("sc16", wanted.format);
        stream.args = uhd::device_addr_t(wanted.stream_arguments());
        stream.channels = {channel};
        streamer = doing("open the stream", [&] { return usrp->get_rx_stream(stream); });
        /* For that the radio chip goes off and on, and comes back with a few samples of full scale. The last one is through after 0.3 ms */
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
        if (corrects) /* They are no reason to say that something is too large */
            write(correction::CLEAR, 1);
        most = streamer->get_max_num_samps();
        if (wanted.channelizer && most != channelizer::samples)
            throw failure(text("UHD makes packets of %zu samples, and a block has %u", most, channelizer::samples));
        nowhere.resize(2 * most);
        forget_old_packets();
        say("%.6f MSPS around %.6f MHz from %s%s, %s over USB, gain %.1f dB, %zu samples in a packet", rate / 1e6, center / 1e6,
                    sample_ring_connector_name(wanted.connector), wanted.channelizer ? ", three bands of it" : "", wanted.format.c_str(), gain, most);
    }

    void start() {
        uhd::stream_cmd_t command(uhd::stream_cmd_t::STREAM_MODE_START_CONTINUOUS);
        command.stream_now = true;
        started = true; /* Also if that fails, because nobody knows then */
        to_leave_out = 0;
        begins();
        doing("start the stream", [&] { streamer->issue_stream_cmd(command); });
    }

    /* The stream does, also when UHD has started it again after an overflow */
    void begins() {
        if (is_tx_rx)
            leave_out();
    }

    /* The next samples. If an overflow always comes before that is done, no sample would ever count, and nobody would know why */
    void leave_out() {
        const auto now = std::chrono::steady_clock::now();
        if (!to_leave_out)
            leaves_out_since = now;
        else if (now - leaves_out_since > std::chrono::seconds(1))
            throw failure(text("the radio loses samples all the time: for a second there were never %" PRIu64 " without a gap", samples_to_leave_out));
        to_leave_out = samples_to_leave_out;
    }

    /* The next packet goes nowhere */
    bool leaves_out() const { return to_leave_out; }

    /* So many samples went there */
    void left_out(size_t samples) { to_leave_out -= std::min<uint64_t>(to_leave_out, samples * raw); }

    /* Before set(). When this returns, nothing of the stream is on its way any more: up to 0.13 s of samples are in the buffers of UHD, and they would be
     * the first ones of the next stream. The channelizer and the correction of the clock are off then. Their next "on" is a reset, so they begin with a new
     * block, without old samples, and count from 0 */
    void end_stream() {
        if (started) {
            uhd::stream_cmd_t command(uhd::stream_cmd_t::STREAM_MODE_STOP_CONTINUOUS);
            command.stream_now = true;
            doing("stop the stream", [&] { streamer->issue_stream_cmd(command); });
            started = false;
            uhd::rx_metadata_t metadata;
            const auto end = std::chrono::steady_clock::now() + std::chrono::seconds(2);
            do {
                if (std::chrono::steady_clock::now() > end)
                    throw failure("the radio does not stop its stream");
                doing("receive the last samples", [&] { return streamer->recv(nowhere.data(), most, metadata, 0.1, true); });
            } while (metadata.error_code != uhd::rx_metadata_t::ERROR_CODE_TIMEOUT);
        }
        streamer.reset();
        if (channelizes)
            write(channelizer::ON, 0);
        channelizes = false;
        if (correction_off.needed)
            switch_correction(false, false);
        correction_off.needed = false;
    }

    /* While samples come, from another thread than theirs: UHD allows that. The gain that the radio has made of it */
    double set_gain(double wanted) {
        doing("set the gain", [&] { usrp->set_rx_gain(wanted, channel); });
        const double result = doing("read the gain", [&] { return usrp->get_rx_gain(channel); });
        say("gain %.1f dB", result);
        return result;
    }

    /* For other programs. number: how often there were rings */
    radio_state state(const settings &now, uint64_t number) const {
        radio_state result;
        const auto gains = doing("read the range of the gain", [&] { return usrp->get_rx_gain_range(channel); });
        const auto centers = doing("read the range of the frequency", [&] { return usrp->get_fe_rx_freq_range(channel); });
        result.bands = now.channelizer;
        result.center = now.center;
        result.gain = gain;
        result.rate = now.rate;
        result.least_gain = gains.start();
        result.most_gain = gains.stop();
        result.least_center = centers.start();
        result.most_center = centers.stop();
        for (size_t n = 0; n < channelizer::number_of_bands; n++) {
            result.band[n] = now.band(n);
            result.most_away[n] = channelizer::rate / 2 - channelizer::rate / channelizer::bands[n].decimation / 2;
        }
        result.bits = now.bits;
        result.connector = now.connector;
        result.antenna = place_of(now.connector).port;
        result.connectors = connectors;
        for (const auto &[connector, antenna] : now.connected)
            result.connected += std::string(result.connected.empty() ? "" : ",") + sample_ring_connector_name(connector) + ":" + antenna;
        result.correct = !now.correct ? correction_mode::off : now.correct_with_gps ? correction_mode::gps : correction_mode::fixed;
        result.most_ppm = correction::limit;
        result.correct_there = can_correct(now);
        result.power_saving = now.power_saving;
        result.power_saving_there = if_known(power_saving_there);
        result.bands_on_b_there = if_known(bands_on_b_there);
        result.no_bands = now.rate == channelizer::rate ? "" : "the mode bands is only for --rate 61.44e6";
        result.number = number;
        return result;
    }

    /* For somebody who wants to switch the correction of the clock or power saving on, or wants the bands from side B: whether that is possible, before the samples stop
     * for it. From any thread, but not from that of the samples, as it can take some time. If the radio did not answer when it was set, nobody has looked before */
    image_abilities look_at_image(const settings &now, const radio_settings &wish) {
        if (wish.correct != correction_mode::off && now.rate != channelizer::rate)
            return {false, if_known(power_saving_there), if_known(bands_on_b_there),
                    "the correction of the clock is only for the bands, and those are only for --rate 61.44e6"};
        std::string why_not;
        try {
            if (!registers)
                return {false, false, false, "this version of UHD has no way to the registers of the radio"};
            if (correction_there == unknown)
                find_abilities();
            if (wish.bands && place_of(wish.connector).channel && !bands_on_b_there)
                why_not = no_bands_on_b;
            else if (wish.correct != correction_mode::off && !correction_there)
                why_not = no_correction;
            else if (wish.power_saving && !power_saving_there)
                why_not = no_power_saving;
            else if (wish.correct == correction_mode::gps && !has_receiver())
                why_not = no_receiver;
        } catch (const failure &problem) {
            why_not = problem.what();
        }
        return {can_correct(now), if_known(power_saving_there), if_known(bands_on_b_there), why_not};
    }

    /* A register that somebody added to the FPGA. From any thread */
    uint64_t read(uint32_t number) {
        const std::lock_guard<std::mutex> lock(registers_in_use);
        return doing("read a register of the radio", [&] { return registers->peek64(number * 8); });
    }

    void write(uint32_t number, uint32_t value) {
        const std::lock_guard<std::mutex> lock(registers_in_use);
        doing("write a register of the radio", [&] { registers->poke32(number * 4, value); });
    }

    /* Writes to one register and reads another one, which has the answer to that. Nobody else can come in between */
    uint64_t ask(uint32_t number, uint32_t value, uint32_t answer) {
        const std::lock_guard<std::mutex> lock(registers_in_use);
        doing("write a register of the radio", [&] { registers->poke32(number * 4, value); });
        return doing("read a register of the radio", [&] { return registers->peek64(answer * 8); });
    }

    bool has_registers() const { return registers != nullptr; }

    /* The sensor of the AD9361, which has one for both sides. From any thread, as set_gain(), while nobody opens the radio or sets it */
    bool has_temperature() const {
        const std::vector<std::string> names = doing("ask for the sensors of the radio", [&] { return usrp->get_rx_sensor_names(0); });
        return std::find(names.begin(), names.end(), "temp") != names.end();
    }

    /* Degrees Celsius. That takes 3 to 8 ms */
    double temperature() const {
        return doing("read the temperature of the radio chip", [&] { return usrp->get_rx_sensor("temp", 0).to_real(); });
    }

    /* Bit n: samples of band n were too large since the last time */
    uint32_t saturated() {
        const std::lock_guard<std::mutex> lock(registers_in_use);
        return take_saturated();
    }

    /* The same for the thread of the samples. If another thread waits for an answer of the radio for too long, this gives up. Then the next time says it */
    uint32_t saturated_if_free() {
        std::unique_lock<std::mutex> lock(registers_in_use, std::defer_lock);
        for (int tries = 0; !lock.try_lock(); tries++) {
            if (tries == 10)
                return 0;
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        return take_saturated();
    }

    /* The steps for an oscillator that is wrong by so many ppm. Without the correction the bands have the rate of the radio, and with it the right one.
     * The rate of the radio can also be a bit off by itself, see above */
    uint64_t resampler_step(double ppm) const {
        return correction::one + static_cast<uint64_t>(part_of_one(ppm, 1000000) + part_of_one(rate - channelizer::rate, static_cast<uint32_t>(channelizer::rate)));
    }

    uint64_t oscillator_step(size_t band, double ppm) const {
        /* From where the radio really is. 48 bits are a full turn */
        const int64_t step = std::llround((center - band_centers[band]) / (corrects ? channelizer::rate : rate) * 0x1p48);
        return static_cast<uint64_t>(step + turns_of_error(center, ppm)) & 0xFFFFFFFFFFFF;
    }

    /* They wait for APPLY, or for the correction to be switched on */
    void write_steps(double ppm) {
        write_resampler_step(resampler_step(ppm));
        for (uint32_t n = 0; n < channelizer::number_of_bands; n++)
            write_oscillator_step(n, oscillator_step(n, ppm));
    }

    ~radio() { close(); }
    radio(const radio &) = delete;
    radio &operator=(const radio &) = delete;

private:
    /* The correction does not stay on when the radio is closed, however that happens: a program that does not know about it would get other bands than it
     * wants. Neither does power saving, as the board is safer without it */
    struct off_switch {
        radio &usrp;
        bool needed = false;
        void now() noexcept {
            for (int tries = 3; needed && tries; tries--) {
                try {
                    usrp.write(channelizer::ON, 0);
                    usrp.switch_correction(false, false);
                    needed = false;
                } catch (const std::exception &problem) {
                    if (tries == 1)
                        std::fprintf(stderr, "usrp_source: the correction of the clock, or power saving, is still on: %s\n", problem.what());
                }
            }
            needed = false;
        }
        ~off_switch() { now(); }
    };

    static constexpr const char *no_receiver = "the FPGA of this radio has no registers for a GPS receiver. The image of the FPGA is fpga= in --device";
    static constexpr const char *no_correction =
        "the FPGA of this radio has no correction of the clock of version 1, so --correct is not possible. The image of the FPGA is fpga= in --device";
    static constexpr const char *no_power_saving =
        "the FPGA of this radio has no power saving, so --power-saving on is not possible. The image of the FPGA is fpga= in --device";
    static constexpr const char *no_bands_on_b = "the FPGA of this radio makes the bands only from RF A. The wide stream works with this connector too, and the bands with "
                                                 "another image: fpga= in --device";

    /* A register with the name of a block, the version that we know, and its minor version. Others have 0 there */
    bool has_block(uint32_t number, uint32_t name, uint32_t major) {
        const uint64_t found = read(number);
        return found >> 32 == name && (found >> 16 & 0xFFFF) == major;
    }

    bool has_channelizer() { return has_block(channelizer::ON, channelizer::name, channelizer::major); }

    /* What the image can do. Whether it can save power is not only in the version of the correction: an image can be made without it */
    void find_abilities() {
        const bool bands = has_channelizer(), corrects_clock = bands && has_block(correction::NAME, correction::name, correction::major);
        const bool saves_power = corrects_clock && (read(correction::STATE) & correction::CAN_SAVE_POWER);
        const bool both_sides = has_block(channelizer::SIDES, channelizer::name_of_sides, channelizer::major_of_sides);
        correction_there = corrects_clock;
        power_saving_there = saves_power;
        bands_on_b_there = both_sides;
    }

    /* Those that UHD says the radio has. A B200 or a B205mini has only side A */
    void find_connectors() {
        connectors.clear();
        const size_t channels = doing("ask for the sides of the radio", [&] { return usrp->get_rx_num_channels(); });
        for (const uint32_t connector : all_connectors()) {
            const place_in_uhd &place = place_of(connector);
            if (place.channel >= channels)
                continue;
            const std::vector<std::string> ports = doing("ask for the connectors of the radio", [&] { return usrp->get_rx_antennas(place.channel); });
            if (std::find(ports.begin(), ports.end(), place.port) != ports.end())
                connectors.push_back(connector);
        }
    }

    /* When a radio is opened right after another program had used it, there may still be packets of the old stream on the way. Their time has nothing to do with ours,
     * and the program would end because it goes back. A radio has done that once, and this is the likely cause. Our own stream sends nothing before its start.
     * Those that only come with our stream are for receive() */
    void forget_old_packets() {
        uhd::rx_metadata_t metadata;
        for (int packets = 0; packets < most_old_packets; packets++) {
            doing("receive old samples", [&] { return streamer->recv(nowhere.data(), most, metadata, 0, true); });
            if (metadata.error_code == uhd::rx_metadata_t::ERROR_CODE_TIMEOUT)
                return;
        }
        throw failure("the radio sends samples although no stream has begun");
    }

    bool has_receiver() {
        const uint64_t found = read(gps::NAME);
        return found >> 32 == gps::name && (found >> 16 & 0xFFFF) == gps::major && (found & 0xFFFF) >= gps::least_minor;
    }

    /* Nothing as long as nobody knows what the image can do, and the same for the next one */
    std::optional<bool> can_correct(const settings &now) const {
        return now.rate != channelizer::rate ? std::optional<bool>(false) : if_known(correction_there);
    }

    static std::optional<bool> if_known(int there) { return there == unknown ? std::nullopt : std::optional<bool>(there); }

    /* With registers_in_use */
    uint32_t take_saturated() {
        const auto bands = static_cast<uint32_t>(doing("read a register of the radio", [&] { return registers->peek64(channelizer::SATURATED * 8); }) >> 8);
        if (bands)
            doing("write a register of the radio", [&] { registers->poke32(channelizer::SATURATED * 4, 0); });
        return bands;
    }

    uhd::usrp::multi_usrp::sptr usrp;
    uhd::wb_iface::sptr registers;
    std::mutex registers_in_use;
    bool started = false, channelizes = false, corrects = false;
    std::vector<uint32_t> connectors;       /* that are there */
    size_t channel = 0;                     /* of UHD: the side that receives */
    bool is_tx_rx = false;                  /* its connector */
    uint32_t raw = 1;                       /* samples of the radio for one that comes over USB */
    uint64_t to_leave_out = 0;              /* of the next samples of the radio */
    std::chrono::steady_clock::time_point leaves_out_since;     /* without a sample that has counted */
    static constexpr int unknown = -1;
    std::atomic<int> correction_there{unknown}, power_saving_there{unknown}, bands_on_b_there{unknown};     /* in the FPGA, or 0 */
    double band_centers[channelizer::number_of_bands] = {};
    off_switch correction_off{*this};   /* the last one, as it needs the others */

    void close() noexcept {
        try {
            uhd::stream_cmd_t command(uhd::stream_cmd_t::STREAM_MODE_STOP_CONTINUOUS);
            command.stream_now = true;
            if (started)
                streamer->issue_stream_cmd(command);
        } catch (const std::exception &problem) {
            std::fprintf(stderr, "usrp_source: cannot stop the stream: %s\n", problem.what());
        }
        correction_off.now();
        started = channelizes = false;
        streamer.reset();
        registers.reset();
        usrp.reset();
    }

    void write_resampler_step(uint64_t step) {
        write(correction::STEP, static_cast<uint32_t>(step));
        write(correction::STEP + 1, static_cast<uint32_t>(step >> 32));
    }

    void write_oscillator_step(uint32_t band, uint64_t step) {
        write(channelizer::STEPS + 2 * band, static_cast<uint32_t>(step));
        write(channelizer::STEPS + 2 * band + 1, static_cast<uint32_t>(step >> 32));
    }

    /* Both are in one register */
    void switch_correction(bool on, bool power_saving) {
        using namespace correction;
        for (int tries = 0; tries < 20; tries++) {
            write(CLEAR, 1);
            write(ON, (on ? CORRECT : 0) | (power_saving ? SAVE_POWER : 0));
            const uint64_t state = read(STATE);
            if (((state & IS_ON) != 0) == on && ((state & SAVES_POWER) != 0) == power_saving)
                return;
            if (state & STEP_REFUSED)
                throw failure(text("the FPGA of the radio takes no step that is more than %.0f ppm away from 1", limit));
            std::this_thread::sleep_for(std::chrono::milliseconds(10)); /* A stream has to end first */
        }
        throw failure(text("the FPGA of the radio does not take the new settings: correction of the clock %s, power saving %s", on ? "on" : "off",
                           power_saving ? "on" : "off"));
    }

    /* For the wide stream. With the bands it is switched on together with them */
    void save_power() {
        find_abilities();
        if (!power_saving_there)
            throw failure(no_power_saving);
        correction_off.needed = true;
        switch_correction(false, true);
        spoken().add("power saving: on");
    }

    /* It begins with corrected sample 0, and the steps are those that were written */
    void wait_for_correction(uint64_t before, double ppm) {
        using namespace correction;
        const auto end = std::chrono::steady_clock::now() + patience;
        for (;;) {
            const uint64_t state = read(STATE), step = read(STEP_IN_USE), first = read(FIRST), whole = read(WHOLE), fraction = read(FRACTION);
            const bool good = state >> 16 == ((before >> 16) + 1) % 0x10000 && (state & (IS_ON | PENDING | OVERFLOWN)) == IS_ON;
            if (good && step == resampler_step(ppm) && first == 0 && whole == first_position && fraction == 0)
                return;
            if (std::chrono::steady_clock::now() > end)
                throw failure(text("the correction of the clock does not begin as it should. Registers 113 to 117: %" PRIx64 " %" PRIx64 " %" PRIx64 " %" PRIx64
                                   " %" PRIx64, state, step, first, whole, fraction));
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
    }

    void switch_channelizer_on(const settings &wanted) {
        using namespace channelizer;
        if (!has_channelizer())
            throw failure("the FPGA of this radio has no channelizer of version 1. The image of the FPGA is fpga= in --device");
        if (read(SIZE) != (static_cast<uint64_t>(period) << 32 | samples))
            throw failure("the channelizer of this radio has blocks of another size");
        find_abilities();
        if (channel && !bands_on_b_there) /* Otherwise the wide stream would come in packets of the same size, and nothing would say so */
            throw failure(no_bands_on_b);
        if (wanted.correct && !correction_there)
            throw failure(no_correction);
        if (wanted.power_saving && !power_saving_there)
            throw failure(no_power_saving);
        const double ppm = wanted.correct ? wanted.ppm : 0; /* Without the correction the bands are where the radio takes them to be */
        /* Or a program that was killed has left something on */
        if (wanted.correct || wanted.power_saving || (correction_there && (read(correction::STATE) & (correction::IS_ON | correction::SAVES_POWER)))) {
            correction_off.needed = wanted.correct || wanted.power_saving;
            write(ON, 0);
            write_resampler_step(wanted.correct ? resampler_step(ppm) : correction::one);
            switch_correction(false, wanted.power_saving); /* While it is off, the oscillators take their steps without APPLY */
        }
        for (uint32_t n = 0; n < number_of_bands; n++) {
            const uint64_t step = oscillator_step(n, ppm);
            write_oscillator_step(n, step);
            if (read(STEPS + 2 * n) != step)
                throw failure("a register of the radio does not keep what was written");
        }
        uint64_t before = 0;
        if (wanted.correct) {
            switch_correction(true, wanted.power_saving);
            before = read(correction::STATE);
        }
        /* The clock has its rate now, and the channelizer begins cleanly */
        channelizes = true;
        write(ON, 1);
        if (wanted.correct) {
            wait_for_correction(before & 0xFFFFFFFF, ppm);
            say("correction of the clock: on, %+.4f ppm%s", ppm, wanted.correct_with_gps ? " until the GPS receiver knows more" : "");
        }
        if (wanted.power_saving)
            spoken().add("power saving: on");
    }
};

/* As in the sentences of NMEA 0183: all characters between $ and * */
unsigned checksum(const std::string &characters) {
    unsigned result = 0;
    for (const char character : characters)
        result ^= static_cast<unsigned char>(character);
    return result;
}

/* A line with $ and a right checksum */
bool is_right(const std::string &line) {
    const size_t star = line.size() - 3;
    return line.size() > 8 && line[0] == '$' && line[star] == '*' && line.substr(star + 1) == text("%02X", checksum(line.substr(1, star - 1)));
}

/* Of such a line, with the $ and without the checksum */
std::vector<std::string> fields_of(const std::string &line) {
    std::vector<std::string> fields(1);
    for (const char character : line.substr(0, line.size() - 3)) {
        if (character == ',')
            fields.emplace_back();
        else
            fields.back() += character;
    }
    return fields;
}

std::string computer_time() {
    timespec now;
    std::tm parts_of_it;
    clock_gettime(CLOCK_REALTIME, &now);
    gmtime_r(&now.tv_sec, &parts_of_it);
    char result[32];
    std::strftime(result, sizeof result, "%Y-%m-%dT%H:%M:%S", &parts_of_it);
    return result + text(".%03dZ", static_cast<int>(now.tv_nsec / 1000000));
}

/* On the disk every second, so not more gets lost when the power goes off. Whether that worked: if not, errno says why */
bool save(std::FILE *file, std::chrono::steady_clock::time_point &synced) {
    if (std::fflush(file))
        return false;
    const auto now = std::chrono::steady_clock::now();
    if (now - synced <= std::chrono::seconds(1))
        return true;
    synced = now;
    return !fdatasync(fileno(file)) || errno == EINVAL; /* That is a file which is not on a disk */
}

/* How wrong the oscillator is, from the seconds of the GPS receiver on the board. The radio has counted how long they were.
 *
 * It has two gears, see namespace correction. It begins in the fast one, or in the slow one if somebody knows the value. It is slow as soon as there are 30 s
 * and the value is in use, and only fast again if the newest seconds are far away from it: 10 of them for a value that somebody has said, and 30 for one that
 * GPS has measured. The numbers come from a simulation with noise on the pulses */
class clock_average {
public:
    /* The register of gps::CLOCK now, when it was read, and the ppm that are in use. Whether there is a new value */
    bool take(uint64_t reading, std::chrono::steady_clock::time_point now, double in_use) {
        const auto count = static_cast<uint16_t>((reading >> 48) - (last >> 48));
        const uint64_t periods = (reading - last) & 0xFFFFFFFFFFFF;
        if (known && !count)
            return false;
        last = reading;
        if (now - heard > correction::too_old) { /* Something may have changed since then */
            seconds.clear();
            known = false;
        }
        heard = now;
        if (!known) {
            known = true;
            return false;
        }
        const measured next{count, static_cast<int64_t>(periods) - count * static_cast<int64_t>(gps::clock_rate)};
        if (std::fabs(next.ppm()) > correction::limit)
            return false;
        seconds.push_back(next);
        since += count;
        keep(correction::most_seconds);
        if (length() < correction::short_seconds)
            return false;
        if (has_value && is_far(fast || given ? correction::short_seconds : correction::least_seconds)) {
            keep(correction::short_seconds);    /* What was before does not count any more */
            fast = true;
            given = false;
            behind = 0;
        } else if (fast && has_value && length() >= correction::least_seconds && std::fabs(value - in_use) <= correction::largest_change) {
            fast = false;
        }
        if (!fast && (length() < correction::least_seconds || since < correction::seconds_between))
            return false;
        since = 0;
        return calculate();
    }

    /* Somebody knows the value. GPS goes on from there */
    void begins_with(const error_of_clock &what) {
        value = what.ppm;
        behind = what.seconds;
        has_value = given = true;
        fast = false;
    }

    /* Nobody knows the value any more. What was measured still counts */
    void forgets_value() {
        value = 0;
        behind = 0;
        has_value = given = false;
        fast = true;
    }

    bool is_fast() const { return fast; }
    /* GPS has not measured it yet */
    bool is_given() const { return given; }
    /* Nor at any time before, but somebody has said it */
    bool is_only_said() const { return given && !behind; }
    /* Seconds of GPS that the value comes from */
    int64_t seconds_of_value() const { return behind; }
    /* The value, if it has been measured and that is not long ago */
    error_of_clock measured_lately(std::chrono::steady_clock::time_point now) const {
        return behind && !given && now - heard <= correction::too_old ? error_of_clock{value, behind} : error_of_clock{};
    }

    /* Seconds in the last mean of the slow gear, once for each one, and otherwise 0. So the value has been measured, and is not only what somebody has said */
    int64_t take_measured() { return std::exchange(measured_seconds, 0); }

    /* The radio was opened again, so the register has begun anew. The seconds from before still count */
    void register_begins_anew() { known = false; }

    double ppm(double without_a_value) const { return has_value ? value : without_a_value; }
    int64_t length() const {
        int64_t result = 0;
        for (const measured &one : seconds)
            result += one.count;
        return result;
    }
    /* So many that they say something */
    bool is_enough() const { return length() >= least(); }
    /* There are pulses */
    bool alive(std::chrono::steady_clock::time_point now) const { return known && now - heard < gps::silence; }

private:
    struct measured {
        int64_t count, excess;  /* seconds, and periods of the clock that there were too many in them */
        double ppm() const { return static_cast<double>(excess) / static_cast<double>(count) / gps::clock_rate * 1e6; }
    };
    std::deque<measured> seconds;
    uint64_t last = 0;
    int64_t since = 0;          /* seconds since the value */
    int64_t measured_seconds = 0;
    int64_t behind = 0;         /* seconds that the value comes from */
    bool known = false, has_value = false, given = false, fast = true;
    double value = 0;
    std::chrono::steady_clock::time_point heard;

    int64_t least() const { return fast ? correction::short_seconds : correction::least_seconds; }

    /* The newest ones, as few as make so many seconds */
    void keep(int64_t wanted) {
        while (length() - seconds.front().count >= wanted)
            seconds.pop_front();
    }

    /* Both halves of the newest seconds are far away from the value, on the same side. One pulse that is wrong changes only one half, or both in opposite
     * directions, and so do all pulses if they are later from one on */
    bool is_far(int64_t wanted) const {
        measured halves[2] = {};
        int64_t taken = 0;
        for (auto one = seconds.rbegin(); one != seconds.rend() && taken < wanted; ++one) {
            measured &half = halves[taken < wanted / 2 ? 0 : 1];
            half.count += one->count;
            half.excess += one->excess;
            taken += one->count;
        }
        /* There are not so many yet. Or the newest one is very long, because the program was busy or there was no correction for a while */
        if (taken < wanted || !halves[1].count)
            return false;
        const double a = halves[0].ppm() - value, b = halves[1].ppm() - value;
        return std::min(a, b) > correction::far || std::max(a, b) < -correction::far;
    }

    static double median(std::vector<double> values) {
        const auto place = values.begin() + static_cast<ptrdiff_t>(values.size() / 2);
        std::nth_element(values.begin(), place, values.end());
        return *place;
    }

    /* The noise of a pulse makes one second too long and the next one too short. So a mean over all of them only has the noise of the first and the last
     * pulse, and a median would be worse. But one that is far away from the median is left out */
    bool calculate() {
        std::vector<double> values;
        for (const measured &one : seconds)
            values.push_back(one.ppm());
        const double middle = median(values);
        for (double &one : values)
            one = std::fabs(one - middle);
        const double most = std::max(correction::wild, correction::wild_deviations * median(values));
        measured sum{0, 0};
        for (const measured &one : seconds) {
            if (std::fabs(one.ppm() - middle) <= most) {
                sum.count += one.count;
                sum.excess += one.excess;
            }
        }
        if (2 * sum.count < least())
            return false;
        behind = sum.count;
        if (!fast && sum.count >= correction::least_seconds) { /* also if that changes nothing, because the value was right */
            measured_seconds = sum.count;
            given = false;
        }
        if (has_value && std::fabs(sum.ppm() - value) <= correction::smallest_change)
            return false;
        value = std::round(sum.ppm() * 1e6) / 1e6;
        has_value = true;
        return true;
    }
};

/* The file of --correction-log. A thread of its own writes it: the disk can take long, and then neither the samples nor other settings wait for it.
 *
 * When the file fails, nothing more gets into it until the next `run`, as changes would not fit each other if one was missing. Then it is tried again */
class correction_log {
public:
    explicit correction_log(const std::string &where) : path(where), file(std::fopen(path.c_str(), "a")) {
        if (!file)
            throw failure(text("cannot write %s: %s", path.c_str(), std::strerror(errno)));
        thread = std::thread([this] { work(); });
    }

    ~correction_log() {
        {
            const std::lock_guard<std::mutex> lock(mutex);
            ends = true;
        }
        wake.notify_all();
        thread.join();
        if (file)
            std::fclose(file);
    }
    correction_log(const correction_log &) = delete;
    correction_log &operator=(const correction_log &) = delete;

    void add(const std::string &line) {
        const std::lock_guard<std::mutex> lock(mutex);
        lines.push_back(line);
        wake.notify_all();
    }

    /* For the line about the state */
    std::string state() const {
        const std::lock_guard<std::mutex> lock(mutex);
        return problem.empty() ? "" : "; its file has ended: " + problem;
    }

private:
    const std::string path;
    std::FILE *file;
    std::chrono::steady_clock::time_point synced;
    std::thread thread;
    mutable std::mutex mutex;   /* for all below */
    std::condition_variable wake;
    bool ends = false;
    std::deque<std::string> lines;
    std::string problem;

    void work() {
        take_ordinary_priority();
        for (std::unique_lock<std::mutex> lock(mutex);;) {
            wake.wait(lock, [this] { return ends || !lines.empty(); });
            if (lines.empty())
                return;
            const std::string line = lines.front();
            lines.pop_front();
            if (!file && line.compare(0, 4, "run,") != 0)
                continue;
            lock.unlock();
            const std::string reason = write(line);
            if (!reason.empty() && reason != problem)
                std::fprintf(stderr, "usrp_source: nothing more about the correction of the clock in its file: %s\n", reason.c_str());
            lock.lock();
            problem = reason;
        }
    }

    /* Why that did not work, or nothing */
    std::string write(const std::string &line) {
        if (!file)
            file = std::fopen(path.c_str(), "a");
        if (file && !line.compare(0, 4, "run,"))
            std::fputs("# The correction of the clock of the radio, for dsp_coproc_python/clock_log_1_0.py. Sample n of band b in the rings, counted from 0,\n"
                       "# is corrected sample S = first + n * decimation of b - 1/2. The decimations are 4, 12 and 6\n", file);
        if (file && std::fprintf(file, "$%s*%02X\n", line.c_str(), checksum(line)) > 0 && save(file, synced))
            return "";
        const std::string reason = std::strerror(errno);
        if (file)
            std::fclose(file);
        file = nullptr;
        return reason;
    }
};

/* The file of --correction-memory: what GPS has measured, for the next start. It has one line, like those of the log:
 *
 *     $ppm,-0.729963,120,2026-12-29T10:03:11.250Z*5A      the oscillator was 0.729963 ppm too slow, a mean of 120 seconds, and the time of this computer
 *
 * A thread of its own writes it, as with the log. It is always a new file that takes the place of the old one, so one of them is there, and whole, whenever the
 * power goes off */
class correction_memory {
public:
    /* Another file would take the place of what is there. So it must not be /dev/null, or a log that somebody still needs */
    explicit correction_memory(const std::string &where) : path(where) {
        struct stat info;
        const bool there = !stat(path.c_str(), &info);
        if (there && !S_ISREG(info.st_mode))
            throw failure(text("cannot keep the correction of the clock in %s: it is no ordinary file", path.c_str()));
        if (there && info.st_size > most_bytes)
            throw failure(text("cannot keep the correction of the clock in %s: there is something else in this file", path.c_str()));
        thread = std::thread([this] { work(); });
    }

    /* The last value is in the file then */
    ~correction_memory() {
        {
            const std::lock_guard<std::mutex> lock(mutex);
            ends = true;
        }
        wake.notify_all();
        thread.join();
    }
    correction_memory(const correction_memory &) = delete;
    correction_memory &operator=(const correction_memory &) = delete;

    /* What was measured the last time. If nobody knows, a line says why */
    error_of_clock read() const {
        std::FILE *file = std::fopen(path.c_str(), "r");
        if (!file && errno == ENOENT) {
            say("correction of the clock: there is no value in %s yet", path.c_str());
            return {};
        }
        std::string reason = file ? "it is damaged" : std::strerror(errno);
        if (file) {
            char bytes[most_bytes];
            const std::string all(bytes, std::fread(bytes, 1, sizeof bytes, file)), first = all.substr(0, all.find('\n'));
            std::fclose(file);
            const std::vector<std::string> fields = is_right(first) ? fields_of(first) : std::vector<std::string>();
            const bool whole = fields.size() == 4 && fields[0] == "$ppm" && number_in(fields[2]) >= 1 && number_in(fields[2]) <= UINT16_MAX;
            const double result = whole ? number_in(fields[1]) : NAN;
            if (std::fabs(result) <= correction::most_remembered) {
                say("correction of the clock: %+.4f ppm from %s, a mean of %s s until %s", result, path.c_str(), fields[2].c_str(),
                            fields[3].c_str());
                return {result, static_cast<int64_t>(number_in(fields[2]))};
            }
            if (!std::isnan(result))
                reason = "no oscillator is wrong by " + fields[1] + " ppm";
        }
        std::fprintf(stderr, "usrp_source: the correction of the clock begins without %s: %s\n", path.c_str(), reason.c_str());
        return {};
    }

    /* Another measurement, which comes each 10 s. Never waits for the disk */
    void keep(double ppm, int64_t seconds) {
        const std::lock_guard<std::mutex> lock(mutex);
        line = text("ppm,%.6f,%" PRId64 ",%s", ppm, seconds, computer_time().c_str());
        if (!(measurements++ % correction::measurements_between)) {
            due = true;
            wake.notify_all();
        }
    }

private:
    static constexpr int most_bytes = 200;      /* more than the line has */
    const std::string path;
    std::thread thread;
    std::mutex mutex;           /* for all below */
    std::condition_variable wake;
    bool ends = false, due = false;
    uint64_t measurements = 0;
    std::string line;           /* that is not in the file yet */

    void work() {
        take_ordinary_priority();
        std::string problem;
        const auto say = [&](const std::string &reason) {
            if (!reason.empty() && reason != problem)
                std::fprintf(stderr, "usrp_source: the correction of the clock is not kept for the next start in %s: %s\n", path.c_str(), reason.c_str());
            problem = reason;
        };
        /* Whoever has made a mistake in the name wants to know it now, and not when there is something to write. The folder may still come */
        say(access((path.substr(0, path.rfind('/') + 1) + ".").c_str(), W_OK | X_OK) ? std::strerror(errno) : "");
        for (std::unique_lock<std::mutex> lock(mutex);;) {
            wake.wait(lock, [this] { return ends || due; });
            due = false;
            const std::string next = std::exchange(line, "");
            if (next.empty()) /* It ends, and all is written */
                return;
            lock.unlock();
            say(write(text("$%s*%02X\n", next.c_str(), checksum(next))));
            lock.lock();
        }
    }

    /* Why that did not work, or nothing. It is tried again with the next value */
    std::string write(const std::string &all) const {
        const std::string other = path + ".new";
        std::FILE *file = std::fopen(other.c_str(), "w");
        if (!file)
            return std::strerror(errno);
        std::chrono::steady_clock::time_point never;
        std::string reason;
        if (std::fputs(all.c_str(), file) < 0 || !save(file, never))
            reason = std::strerror(errno);
        std::fclose(file);
        if (reason.empty() && std::rename(other.c_str(), path.c_str()))
            reason = std::strerror(errno);
        if (!reason.empty())
            (void)std::remove(other.c_str());
        return reason;
    }
};

/* What the correction is now, and what GPS has said about the oscillator, for other threads that want to know it at any time. Two threads can measure the
 * oscillator: that of the correction, while it is on, and that of --gps, which does it all the time. Nobody has the mutex while something takes time */
class clock_in_use {
public:
    /* measures: the correction does that from now on. follows: it is chosen, but there are no bands. So it will begin with what --gps finds out until then */
    void begin(const error_of_clock &with, bool fast, bool measures, bool follows) {
        const std::lock_guard<std::mutex> lock(mutex);
        use(with, fast);
        by_correction = measures;
        by_log = follows;
        followed = false;
    }

    /* The correction has changed itself */
    void go_on(const error_of_clock &now, bool fast) {
        const std::lock_guard<std::mutex> lock(mutex);
        use(now, fast);
    }

    /* What GPS says, from the correction or from the file of an earlier start. If --gps has measured it too, that counts more: it has all of the seconds */
    void learn(const error_of_clock &what) {
        const std::lock_guard<std::mutex> lock(mutex);
        if (std::chrono::steady_clock::now() - logged > gps::silence)
            found = what;
    }

    /* The same from --gps */
    void learn_from_log(const error_of_clock &what, bool fast) {
        const std::lock_guard<std::mutex> lock(mutex);
        logged = std::chrono::steady_clock::now();
        found = what;
        if (by_log)
            use(what, fast);
        followed = by_log;
    }

    error_of_clock known() const {
        const std::lock_guard<std::mutex> lock(mutex);
        return found;
    }

    /* --gps has changed what the correction will begin with */
    bool has_followed() const {
        const std::lock_guard<std::mutex> lock(mutex);
        return followed;
    }

    bool is_measured_by_correction() const {
        const std::lock_guard<std::mutex> lock(mutex);
        return by_correction;
    }

    clock_state state() const {
        const std::lock_guard<std::mutex> lock(mutex);
        return {value.ppm, value.seconds, is_fast, found.ppm, found.seconds};
    }

private:
    mutable std::mutex mutex;
    error_of_clock value, found;
    bool is_fast = false, by_correction = false, by_log = false, followed = false;
    std::chrono::steady_clock::time_point logged;

    void use(const error_of_clock &now, bool fast) {
        value = now;
        is_fast = fast;
    }
};

/* What the GPS receiver on the board says, for a file, in a thread of its own. The file has its sentences, and for the clock of the radio one like them:
 *
 *     $PDSPC,123519.00,-0.6640,10*6D       at 12:35:19 UTC the oscillator was 0.664 ppm too slow, over 10 seconds
 *
 * Every 2 s there are also the satellites that it hears, see satellites_1_0.hpp.
 *
 * From the same register it always knows how wrong the oscillator is, whether that is corrected or not. So the correction can begin with the right value when somebody
 * switches it on. While it is off, the value also gets into the file for the next start.
 *
 * It must never disturb the samples. So its problems do not end the program, and it waits for the disk alone. What the disk does not take is lost, but not what
 * comes later. */
class gps_log {
public:
    /* now: what others can read. next_start: nullptr if there is none */
    gps_log(radio &with, int into, clock_in_use &now, correction_memory *next_start)
        : usrp(with), file(into), shown(now), memory(next_start),
          sky([this](uint32_t number) { return usrp.read(number); }, [this](uint32_t number, uint32_t value) { usrp.write(number, value); }) {
        have = static_cast<uint32_t>(usrp.read(gps::RECEIVED));
        clock = usrp.read(gps::CLOCK);
        if (const error_of_clock before = shown.known(); before.is_known())
            average.begins_with(before);
        thread = std::thread([this] { work(); });
    }

    ~gps_log() {
        {
            const std::lock_guard<std::mutex> lock(mutex);
            ends = true;
        }
        wake.notify_all();
        thread.join();
    }
    gps_log(const gps_log &) = delete;
    gps_log &operator=(const gps_log &) = delete;

    /* For a line on the screen, which must not say where that is */
    std::string state() const {
        const std::lock_guard<std::mutex> lock(mutex);
        if (!problem.empty())
            return "GPS: " + problem;
        if (std::chrono::steady_clock::now() - heard > gps::silence)
            return "GPS: silent";
        return (satellites ? text("GPS: %d satellites", satellites) : std::string("GPS: no position")) + ppm;
    }

    /* The seconds that were measured, for a correction that goes on from there */
    clock_average measured() const {
        const std::lock_guard<std::mutex> lock(mutex);
        return average;
    }

private:
    radio &usrp;
    const int file;
    clock_in_use &shown;
    correction_memory *const memory;
    satellite_watch sky;
    uint32_t have;          /* bytes that were taken, modulo 2^32 */
    uint64_t clock;         /* the register when the clock was written down */
    std::string sentence, moment;
    std::string lines;      /* that are not in the file yet */
    std::chrono::steady_clock::time_point synced;
    std::thread thread;
    mutable std::mutex mutex;   /* for all below */
    std::condition_variable wake;
    bool ends = false;
    std::chrono::steady_clock::time_point heard;
    int satellites = 0;     /* 0 without a position */
    std::string ppm, problem;
    clock_average average;

    void work() {
        take_ordinary_priority();
        try {
            for (std::unique_lock<std::mutex> lock(mutex); !wake.wait_for(lock, gps::pause, [this] { return ends; });) {
                lock.unlock();
                take_bytes();
                sky.look_after(std::chrono::steady_clock::now(), have);
                lock.lock();
            }
        } catch (const std::exception &what) {
            std::fprintf(stderr, "usrp_source: nothing more from the GPS receiver: %s\n", what.what());
            const std::lock_guard<std::mutex> lock(mutex);
            problem = what.what();
        }
        sky.release();
    }

    void take_bytes() {
        const auto received = static_cast<uint32_t>(usrp.read(gps::RECEIVED));
        if (received - have > gps::kept) {  /* Some were written over */
            have = received - gps::kept;
            sentence.clear();
        }
        while (have != received) {
            const uint64_t eight = usrp.read(gps::BYTES + have % gps::kept / 8);
            do {
                const auto next = static_cast<uint8_t>(eight >> have % 8 * 8);
                take(static_cast<char>(next));
                lines += sky.take(next);    /* They are between two sentences, as only whole ones are written */
                have++;
            } while (have != received && have % 8);
        }
        if (!lines.empty())
            save();
    }

    /* In one go, so that whoever reads the file finds all satellites of an answer together */
    void save() {
        size_t done = 0;
        for (ssize_t part; done < lines.size() && (part = write(file, lines.data() + done, lines.size() - done)) > 0;)
            done += static_cast<size_t>(part);
        bool good = done == lines.size();
        lines.clear();
        const auto now = std::chrono::steady_clock::now();
        if (good && now - synced > std::chrono::seconds(1)) {
            synced = now;
            good = !fdatasync(file) || errno == EINVAL; /* That is a file which is not on a disk */
        }
        const std::string found = good ? "" : text("cannot write its file: %s", std::strerror(errno));
        const std::lock_guard<std::mutex> lock(mutex);
        if (!good && found != problem)
            std::fprintf(stderr, "usrp_source: GPS: %s\n", found.c_str());
        problem = found;
    }

    void take(char next) {
        if (next == '$')
            sentence.clear();
        if (next != '\r' && next != '\n') {
            if (sentence.size() < gps::longest)
                sentence += next;
            return;
        }
        if (is_right(sentence)) {
            lines += sentence + "\n";
            understand();
        }
        sentence.clear();
    }

    /* The satellites of GGA, and the time of RMC for the next line about the clock */
    void understand() {
        const std::vector<std::string> fields = fields_of(sentence);
        const std::string kind = fields[0].size() == 6 ? fields[0].substr(3) : "";
        {
            const std::lock_guard<std::mutex> lock(mutex);
            heard = std::chrono::steady_clock::now();
            if (kind == "GGA" && fields.size() > 7)
                satellites = fields[6].empty() || fields[6] == "0" ? 0 : std::max(1, std::atoi(fields[7].c_str()));
        }
        if (kind == "RMC" && fields.size() > 1 && !fields[1].empty()) {
            moment = fields[1];
            measure_clock();
        }
    }

    /* The register counts the good seconds in its upper 16 bits, and the periods of the clock in them in the others. Both begin again at 0 */
    void measure_clock() {
        const uint64_t now = usrp.read(gps::CLOCK);
        take_seconds(now, std::chrono::steady_clock::now());
        const auto seconds = static_cast<uint16_t>((now >> 48) - (clock >> 48));
        if (seconds < gps::seconds_for_clock)
            return;
        const uint64_t periods = (now - clock) & 0xFFFFFFFFFFFF;
        clock = now;
        const double error = (static_cast<double>(periods) / (seconds * gps::clock_rate) - 1) * 1e6;
        const std::string line = text("PDSPC,%s,%.4f,%u", moment.c_str(), error, static_cast<unsigned>(seconds));
        lines += text("$%s*%02X\n", line.c_str(), checksum(line));
        const std::lock_guard<std::mutex> lock(mutex);
        ppm = text(", oscillator %+.3f ppm", error);
    }

    /* A mean of more seconds than for the file */
    void take_seconds(uint64_t reading, std::chrono::steady_clock::time_point now) {
        const std::lock_guard<std::mutex> lock(mutex);
        average.take(reading, now, average.ppm(0));
        const error_of_clock found = average.measured_lately(now);
        if (found.is_known() && average.alive(now))
            shown.learn_from_log(found, average.is_fast());
        const int64_t seconds = average.take_measured();
        if (seconds && memory && !shown.is_measured_by_correction())
            memory->keep(found.ppm, seconds);
    }
};

/* What --correct has to do while samples come, in a thread of its own, because an answer of the radio can take long and the samples do not wait. It belongs to
 * one "on" of the channelizer: it has to end before the radio gets other settings.
 *
 * With GPS it changes the steps. It writes a log for clock_log_1_0.py, with sentences like those of NMEA 0183:
 *
 *     $run,7,61440000,1582500000,1575420000,1561098000,1601718750,2026-12-28T12:35:18.904Z*68    number of the start, rate and center of the
 *                                                       radio, the centers of the bands in Hz, and what the clock of this computer says
 *     $change,7,0,17,0,72057541435884288,-0.73*33       start, S0, P0 as whole samples and as 2^-56 of one, step in 2^-56, ppm. From corrected sample
 *                                                       S0 on: corrected sample S is sample P0 + (S - S0) * step of the radio
 *     $first,7,122880*4C                                S of the first samples in the rings
 *     $pps,311,12287991,3385424,2,2026-12-28T12:35:19.123Z*7C    a pulse: its number, N, T in periods of 40 MHz, and part of one in steps of 5 ns
 *     $end,7,stopped*31                                 or why there is nothing more in it, although samples may still come
 *
 * If the registers do not answer, the radio goes on with what it has, and so do the samples. But the program ends if somebody else has changed something:
 * then nobody knows any more which time the samples have. */
class clock_correction {
public:
    /* seconds: what was measured before, and what gets measured. now: what others can read. The two files are nullptr if there is none */
    clock_correction(radio &with, const settings &wanted, clock_average &seconds, clock_in_use &now, correction_log *file, correction_memory *next_start)
        : usrp(with), has_gps(wanted.correct_with_gps), log(file), memory(next_start), average(seconds), shown(now), current(wanted.ppm),
          target(has_gps ? seconds.ppm(wanted.ppm) : wanted.ppm) {   /* Without GPS a value that was measured before does not count */
        using namespace correction;
        const uint64_t state = usrp.read(STATE);
        start = state >> 16 & 0xFFFF;
        in_use = {usrp.read(STEP_IN_USE), usrp.read(FIRST), usrp.read(WHOLE), usrp.read(FRACTION)};
        if (log) {
            pulse = static_cast<uint32_t>(usrp.read(PULSE)); /* This one may be from before the start */
            std::string bands;
            for (size_t n = 0; n < channelizer::number_of_bands; n++)
                bands += "," + shortest(wanted.band(n));
            add("run," + std::to_string(start) + "," + shortest(usrp.rate) + "," + shortest(usrp.center) + bands + "," + computer_time());
            add_change();
        }
        thread = std::thread([this] { work(); });
    }

    ~clock_correction() { finish(); }
    clock_correction(const clock_correction &) = delete;
    clock_correction &operator=(const clock_correction &) = delete;

    /* When this returns, nothing here uses the registers any more. The radio goes on with what it has, and that is ppm() */
    void finish() {
        {
            const std::lock_guard<std::mutex> lock(mutex);
            ends = true;
        }
        wake.notify_all();
        if (thread.joinable())
            thread.join();
    }

    /* Ends the program if the samples have no meaning any more */
    void check() const {
        const std::lock_guard<std::mutex> lock(mutex);
        if (!fatal.empty())
            throw failure(fatal);
    }

    /* The samples have failed. If the registers know why, that is the better message. They get a second for that */
    void explain() {
        {
            std::unique_lock<std::mutex> lock(mutex);
            const uint64_t enough = rounds + 2;
            round_done.wait_for(lock, correction::patience, [&] { return !fatal.empty() || rounds >= enough; });
        }
        check();
    }

    /* The first samples in the rings are this corrected sample */
    void begins_with(uint64_t sample) {
        const std::lock_guard<std::mutex> lock(mutex);
        first = sample;
        has_first = true;
    }

    /* Bit n: samples of band n were too large since the last time */
    uint32_t saturated() {
        const std::lock_guard<std::mutex> lock(mutex);
        return std::exchange(too_large, 0);
    }

    /* What it is now */
    double ppm() const {
        const std::lock_guard<std::mutex> lock(mutex);
        return current;
    }

    std::string state() {
        const std::lock_guard<std::mutex> lock(mutex);
        return text("correction %+.4f ppm%s", current, std::exchange(resampler_too_large, false) ? " (too large!)" : "") + source + silent + refusing +
               (log ? log->state() : "");
    }

private:
    /* This one ends the program, and others do not */
    struct fault : failure {
        using failure::failure;
    };
    struct position {
        uint64_t step, first, whole, fraction;      /* S0, and P0 */
    };

    radio &usrp;
    const bool has_gps;
    correction_log *const log;
    correction_memory *const memory;
    uint64_t start;             /* the number of it */
    uint32_t changes = 0, pulse = 0;
    position in_use{};
    clock_average &average;
    clock_in_use &shown;
    double current, target;     /* ppm. The first one is only changed with the mutex */
    /* An APPLY that has not happened yet */
    bool asked = false, said = false;
    double asked_ppm = 0;
    std::chrono::steady_clock::time_point asked_at, not_before;
    int refused = 0;            /* one after the other */
    std::thread thread;

    mutable std::mutex mutex;   /* for all below. Nobody has it while a register takes its time */
    std::condition_variable wake, round_done;
    bool ends = false, has_first = false, resampler_too_large = false;
    uint64_t rounds = 0, first = 0;
    uint32_t too_large = 0;
    std::string fatal, source, silent, refusing;   /* The last three are parts of the line about the state */

    void work() {
        take_ordinary_priority();
        std::string reason = "stopped";
        int failures = 0;
        auto pause = correction::pause;
        for (std::unique_lock<std::mutex> lock(mutex); !wake.wait_for(lock, pause, [this] { return ends; });) {
            lock.unlock();
            try {
                one_round();
                if (failures >= correction::many) {
                    std::fputs("usrp_source: the radio answers again about the correction of the clock\n", stderr);
                    lock.lock();
                    silent.clear();
                    lock.unlock();
                }
                failures = 0;
                pause = correction::pause;
                reason = "stopped";
            } catch (const fault &what) {
                reason = what.what();
                lock.lock();
                fatal = reason;
                break;
            } catch (const std::exception &what) {
                pause = ++failures < correction::many ? correction::soon : correction::later;
                if (failures >= correction::many)
                    reason = what.what();
                if (failures == correction::many)
                    std::fprintf(stderr, "usrp_source: the correction of the clock stays as it is until the radio answers: %s\n", what.what());
            }
            lock.lock();
            if (failures >= correction::many)
                silent = "; it stays as it is: " + reason;
            rounds++;
            round_done.notify_all();
        }
        round_done.notify_all();
        try { /* The radio may have taken the last step, and its answer got lost */
            if (fatal.empty())
                look_for_change();
        } catch (const std::exception &what) {
            reason = what.what();
        }
        for (char &character : reason)
            character = character == '$' || character == '*' || character == '\n' ? ' ' : character;
        add_first(); /* The samples may only just have come */
        add("end," + std::to_string(start) + "," + reason);
    }

    void one_round() {
        look();
        if (const uint32_t bands = usrp.saturated()) {
            const std::lock_guard<std::mutex> lock(mutex);
            too_large |= bands;
        }
        add_first();
        if (log)
            add_pulse();
        if (has_gps) {
            const uint64_t reading = usrp.read(gps::CLOCK);
            const auto now = std::chrono::steady_clock::now();
            const bool given = average.is_given();
            const double before = average.ppm(target);
            if (average.take(reading, now, current)) {
                target = average.ppm(target);
                if (given && average.is_fast())
                    std::fprintf(stderr, "usrp_source: the correction of the clock was wrong: %+.4f ppm, and GPS says %+.4f%s\n", before, target,
                                 std::fabs(before + target) < correction::far ? ". Is its sign right?" : "");
            }
            show();
            if (const error_of_clock known = average.measured_lately(now); known.is_known())
                shown.learn(known);
            const int64_t measured = average.take_measured();
            if (measured && memory)
                memory->keep(average.ppm(target), measured);
            const std::string gear = average.is_fast() ? ", fast" : ", slow";
            const std::string from = !average.alive(now)    ? ", no pulses from GPS"
                                     : !average.is_enough() ? gear + ", waits for GPS"
                                                            : gear + text(", from %d s of GPS", static_cast<int>(average.length()));
            const std::lock_guard<std::mutex> lock(mutex);
            source = from;
        }
        change();
    }

    /* The state of the correction: what has gone wrong, and if there is a new step */
    void look() {
        using namespace correction;
        const uint64_t state = usrp.read(STATE);
        if ((state >> 16 & 0xFFFF) != start || !(state & IS_ON))
            throw fault("somebody else has switched the correction of the clock or the channelizer, and its count of samples has begun again");
        if (state & OVERFLOWN)
            throw fault("the radio has stopped its channelizer, because a FIFO in the FPGA was full");
        const auto count = static_cast<uint32_t>(state >> 32);
        if (count != changes) {
            if (!asked || count != changes + 1)
                throw fault("somebody else has changed the correction of the clock");
            const position now{usrp.read(STEP_IN_USE), usrp.read(FIRST), usrp.read(WHOLE), usrp.read(FRACTION)};
            /* 128 bits are enough, whatever drops out above them */
            const wide expected = (static_cast<wide>(in_use.whole) << 56) + in_use.fraction + static_cast<wide>(now.first - in_use.first) * in_use.step;
            if (usrp.read(STATE) >> 32 != count || now.step != usrp.resampler_step(asked_ppm))
                throw fault("somebody else has changed the correction of the clock");
            if (now.first <= in_use.first || now.first % channelizer::period || now.fraction >= one ||
                (static_cast<wide>(now.whole) << 56) + now.fraction != expected)
                throw fault("the registers of the correction of the clock do not fit each other");
            changes = count;
            in_use = now;
            asked = said = false;
            refused = 0;
            {
                const std::lock_guard<std::mutex> lock(mutex);
                current = asked_ppm;
                refusing.clear();
            }
            show();
            add_change();
        } else if (asked && state & (STEP_REFUSED | APPLY_REFUSED)) {
            asked = said = false;
            not_before = std::chrono::steady_clock::now() + (++refused < many ? soon : later);
            if (refused <= many)
                std::fprintf(stderr, "usrp_source: the radio has refused a correction of %+.4f ppm: %s\n", asked_ppm,
                             state & STEP_REFUSED ? "it is too large" : "another one was still waiting");
            if (refused == many) {
                const std::lock_guard<std::mutex> lock(mutex);
                refusing = "; it stays as it is: the radio refuses to change it";
            }
        } else if (asked && std::chrono::steady_clock::now() - asked_at > patience) {
            if (!(state & PENDING)) {
                asked = said = false; /* The radio did not get it, so it can be asked again */
            } else if (!said) {
                said = true;
                std::fputs("usrp_source: the radio takes very long for a change of the correction of the clock\n", stderr);
            }
        }
        if (state & (STEP_REFUSED | APPLY_REFUSED | SWITCH_REFUSED | SATURATED)) {
            usrp.write(CLEAR, 1);
            const std::lock_guard<std::mutex> lock(mutex);
            resampler_too_large |= (state & SATURATED) != 0;
        }
    }

    /* A small step towards the target */
    void change() {
        using namespace correction;
        if (asked || current == target || std::chrono::steady_clock::now() < not_before)
            return;
        const double most = average.is_fast() ? fast_change : largest_change, next = std::clamp(target, current - most, current + most);
        asked_ppm = std::round(next * 1e6) / 1e6;
        usrp.write_steps(asked_ppm);
        asked = true; /* also if the radio gets it and its answer gets lost */
        asked_at = std::chrono::steady_clock::now();
        usrp.write(APPLY, 1);
        look_for_change();
    }

    /* It comes with the next block, so nearly always it is there at once. Otherwise the next round finds it */
    void look_for_change() {
        for (int tries = 0; asked && tries < 5; tries++) {
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
            look();
        }
    }

    /* For others. A fixed value does not change */
    void show() {
        if (has_gps)
            shown.go_on({current, average.seconds_of_value()}, average.is_fast());
    }

    void add(const std::string &line) {
        if (log)
            log->add(line);
    }

    void add_change() {
        add(text("change,%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%s", start, in_use.first, in_use.whole, in_use.fraction, in_use.step,
                 shortest(current).c_str()));
    }

    void add_first() {
        uint64_t sample;
        {
            const std::lock_guard<std::mutex> lock(mutex);
            if (!has_first)
                return;
            has_first = false;
            sample = first;
        }
        add(text("first,%" PRIu64 ",%" PRIu64, start, sample));
    }

    void add_pulse() {
        using namespace correction;
        uint64_t number = usrp.read(PULSE);
        /* They belong together if there is no new pulse while they are read. That can happen once, but not if they come once in a second */
        for (int tries = 0; static_cast<uint32_t>(number) != pulse && tries < 3; tries++) {
            const uint64_t sample = usrp.read(PULSE_SAMPLE), clock = usrp.read(PULSE_CLOCK), again = usrp.read(PULSE);
            if (again == number) {
                pulse = static_cast<uint32_t>(number);
                add(text("pps,%" PRIu32 ",%" PRIu64 ",%" PRIu64 ",%u,%s", pulse, sample, clock, static_cast<unsigned>(number >> 32 & 7), computer_time().c_str()));
            }
            number = again;
        }
    }
};

/* The time of the first sample that came into these rings, and what has gone wrong */
struct progress {
    double before = 0;       /* seconds of samples in rings that have ended */
    bool known = false, said = false;    /* said: to the correction of the clock */
    uhd::time_spec_t first{0.0};
    uint64_t overflows = 0, bad = 0;
    int jumps = 0;           /* in the numbers of the packets, before the first sample */
};

struct ring_closer {
    void operator()(sample_ring *ring) const { sample_ring_close(ring); }
};
using ring_pointer = std::unique_ptr<sample_ring, ring_closer>;

/* One packet or a part of it. 0 samples if there are none that count, but it can go on. A start or an overflow is never in the middle of a packet, so those that are
 * left out are whole. After an overflow they count as missing, because the next packet has a later time.
 * UHD counts the packets, and calls it an overflow too if one is not there. Then the radio has not stopped. But our stream begins with number 0: if that is not
 * the first one, there may be some of another program, and after the last one of them it says it a second time. So nothing before that gets into a ring */
size_t receive(radio &usrp, void *place, size_t room, uhd::rx_metadata_t &metadata, progress &state) {
    const bool leaves_out = usrp.leaves_out();
    const size_t count = doing("receive samples", [&] {
        return usrp.streamer->recv(leaves_out ? usrp.nowhere.data() : place, leaves_out ? usrp.most : room, metadata, 1.0, true);
    });
    switch (metadata.error_code) {
    case uhd::rx_metadata_t::ERROR_CODE_NONE:
        if (!leaves_out)
            return count;
        usrp.left_out(count);
        return 0;
    case uhd::rx_metadata_t::ERROR_CODE_OVERFLOW: /* The time of the next packet says how many samples are missing. Before the first one that counts there are none */
        state.overflows += state.known;
        if (!metadata.out_of_sequence)
            usrp.begins();      /* because UHD starts the stream again */
        else if (!state.known && state.jumps++ < 2)
            usrp.leave_out();
        return 0;
    case uhd::rx_metadata_t::ERROR_CODE_BAD_PACKET:
        state.bad++;
        return 0;
    default:
        if (stop)
            return 0;
        throw failure(text("%s (code %d of UHD)",
                           metadata.error_code == uhd::rx_metadata_t::ERROR_CODE_TIMEOUT ? "the radio sends nothing any more" : "the stream has ended",
                           static_cast<int>(metadata.error_code)));
    }
}

/* Seconds from the first sample of all to that of this packet */
double seconds_of(const uhd::rx_metadata_t &metadata, progress &state) {
    if (!metadata.has_time_spec)
        throw failure("the samples have no time, so nobody can know if some are missing");
    if (!state.known) {
        state.known = true;
        state.first = metadata.time_spec;
    }
    /* Good for years: 53 bits, and the time comes in whole seconds and a rest */
    return static_cast<double>(metadata.time_spec.get_full_secs() - state.first.get_full_secs()) +
           (metadata.time_spec.get_frac_secs() - state.first.get_frac_secs());
}

/* The number of a sample, from its time: what UHD has made the time from */
uint64_t number_of(const uhd::time_spec_t &time, double rate) {
    const double whole = std::floor(rate);
    const auto seconds = static_cast<int64_t>(time.get_full_secs());
    return static_cast<uint64_t>(seconds * static_cast<int64_t>(whole) + std::llround(static_cast<double>(seconds) * (rate - whole) + time.get_frac_secs() * rate));
}

/* Puts samples into the ring that are not there yet */
void put(sample_ring *ring, const int16_t *samples, size_t count) {
    for (uint32_t room; count; count -= room, samples += 2 * room) {
        void *place = sample_ring_room(ring, static_cast<uint32_t>(count), &room);
        std::memcpy(place, samples, size_t{room} * SAMPLE_BYTES);
        sample_ring_done(ring, room);
    }
}

/* Where samples go, and what a line about them says */
class output {
public:
    virtual ~output() = default;
    virtual void take(radio &usrp, progress &state) = 0;    /* up to one packet */
    virtual double seconds() const = 0;                      /* that are there */
    virtual std::string levels(uint32_t saturated) const = 0;    /* bit n: samples of band n were too large */
    virtual sample_ring *one() const = 0;                    /* that knows about all gaps */
    virtual void end(sample_ring_state state) = 0;
    virtual void give_up_memory() = 0;                       /* for other rings: whoever still reads in these finds out that it is too late */
};

/* Not for memory in the cache */
void give_up(sample_ring *ring) {
    (void)sample_ring_reserve(ring, sample_ring_capacity(ring));
}

/* dB of full scale, of the last samples */
double level(const sample_ring *ring) {
    constexpr uint32_t most = 4096;
    const uint64_t written = sample_ring_written(ring);
    const auto count = static_cast<uint32_t>(std::min<uint64_t>(written, most));
    if (!count || count > sample_ring_settings(ring).repeat)
        return -INFINITY;
    const auto *samples = static_cast<const int16_t *>(sample_ring_samples(ring, written - count));
    double sum = 0;
    for (uint32_t n = 0; n < 2 * count; n++)
        sum += static_cast<double>(samples[n]) * samples[n];
    return 10 * std::log10(sum / (2.0 * count) / (32768.0 * 32768.0));
}

ring_pointer make_ring(const std::string &file, const sample_ring_memory &memory, const sample_ring_config &config) {
    ring_pointer ring(sample_ring_create(file.c_str(), &memory, &config));
    if (!ring)
        throw failure(text("cannot make the ring %s: %s", file.c_str(), std::strerror(errno)));
    return ring;
}

/* All of it, as the radio has it */
class wide_stream : public output {
public:
    wide_stream(const radio &usrp, const settings &wanted, const sample_memory &memory)
        : ring(make_ring(wanted.ring_file(), memory.ring, {wanted.rate, usrp.center, static_cast<uint32_t>(wanted.repeat), wanted.bits, 0, wanted.connector})),
          spare(2 * usrp.most) {}

    void take(radio &usrp, progress &state) override {
        uint32_t room;
        auto *place = static_cast<int16_t *>(sample_ring_room(ring.get(), static_cast<uint32_t>(usrp.most), &room));
        /* One packet each time, because only the first sample has its time in the metadata */
        const size_t count = receive(usrp, place, room, metadata, state);
        if (!count)
            return;
        /* The rest of a packet that did not fit into one piece of the ring comes right after its first part, and there is no loss in between */
        if (!metadata.fragment_offset) {
            const int64_t missing = std::llround(seconds_of(metadata, state) * usrp.rate) - static_cast<int64_t>(sample_ring_written(ring.get()));
            if (missing < 0)
                throw failure(text("the time of the radio went back by %" PRId64 " samples", -missing));
            if (missing) {
                /* They are in the place of those that are missing */
                std::memcpy(spare.data(), place, count * SAMPLE_BYTES);
                sample_ring_lost(ring.get(), static_cast<uint64_t>(missing));
                put(ring.get(), spare.data(), count);
                return;
            }
        }
        sample_ring_done(ring.get(), static_cast<uint32_t>(count));
    }

    double seconds() const override { return static_cast<double>(sample_ring_written(ring.get())) / sample_ring_settings(ring.get()).rate; }
    std::string levels(uint32_t) const override { return text("level %.1f dB", level(ring.get())); }
    sample_ring *one() const override { return ring.get(); }
    void end(sample_ring_state state) override { sample_ring_end(ring.get(), state); }
    void give_up_memory() override { give_up(ring.get()); }

private:
    ring_pointer ring;
    std::vector<int16_t> spare;
    uhd::rx_metadata_t metadata;
};

/* The bands of the channelizer. A packet is one block: first all samples of band 0, then of band 1, and so on */
class band_streams : public output {
public:
    band_streams(const radio &usrp, const settings &wanted, const sample_memory &memory) : rate(usrp.rate), spare(2 * usrp.most) {
        /* Each gets the part of the memory that its rate needs, so that all reach back equally far. As make_rings() of live_front_end_1_0.py */
        constexpr uint64_t unit = 256;
        uint64_t offset = 0;
        for (size_t n = 0; n < channelizer::number_of_bands; n++) {
            const auto &band = channelizer::bands[n];
            const uint32_t count = channelizer::period / band.decimation;
            const uint64_t part = memory.ring.bytes * count / channelizer::samples / unit * unit;
            const double band_rate = wanted.rate / band.decimation;
            const auto repeat = static_cast<uint32_t>(std::ceil(band_rate * 0.020 / 64) * 64);
            const sample_ring_memory place = {static_cast<char *>(memory.ring.data) + offset, part, memory.ring.address + offset, nullptr, nullptr};
            rings.push_back(make_ring(wanted.ring_file() + "-" + std::to_string(n), place, {band_rate, wanted.band(n), repeat, wanted.bits, 0, wanted.connector}));
            counts.push_back(count);
            offset += part;
        }
    }

    void take(radio &usrp, progress &state) override {
        size_t taken = 0;       /* samples of this block */
        bool more = true;       /* of this packet are still to come */
        for (size_t n = 0; n < rings.size(); n++) {
            sample_ring *ring = rings[n].get();
            for (size_t left = counts[n]; left;) {
                if (!more) { /* The radio has ended the packet early, as it does when its memory is full */
                    sample_ring_lost(ring, left);
                    break;
                }
                uint32_t room;
                auto *place = static_cast<int16_t *>(sample_ring_room(ring, static_cast<uint32_t>(left), &room));
                const size_t count = receive(usrp, place, room, metadata, state);
                if (!count) {
                    if (!taken)
                        return;
                    more = false;
                    continue;
                }
                if (metadata.fragment_offset != taken)
                    throw failure("the parts of a packet do not come one after the other");
                if (!taken && find_gap(state)) {
                    /* They are in the place of those that are missing */
                    std::memcpy(spare.data(), place, count * SAMPLE_BYTES);
                    for (size_t band = 0; band < rings.size(); band++)
                        sample_ring_lost(rings[band].get(), missing * counts[band]);
                    put(ring, spare.data(), count);
                } else {
                    sample_ring_done(ring, static_cast<uint32_t>(count));
                }
                taken += count;
                left -= count;
                more = metadata.more_fragments;
            }
        }
        if (more)
            throw failure("a packet has more samples than a block");
        blocks++;
    }

    double seconds() const override { return static_cast<double>(blocks) * channelizer::period / rate; }
    std::string levels(uint32_t saturated) const override {
        std::string result = "levels";
        for (size_t n = 0; n < rings.size(); n++)
            result += text(" %.1f dB%s", level(rings[n].get()), saturated >> n & 1 ? " (too large!)" : "");
        return result;
    }
    sample_ring *one() const override { return rings[0].get(); }
    void end(sample_ring_state state) override {
        for (const auto &ring : rings)
            sample_ring_end(ring.get(), state);
    }
    void give_up_memory() override {
        for (const auto &ring : rings)
            give_up(ring.get());
    }

private:
    double rate;
    std::vector<ring_pointer> rings;
    std::vector<uint32_t> counts;    /* samples in a block */
    std::vector<int16_t> spare;
    uhd::rx_metadata_t metadata;
    uint64_t blocks = 0, missing = 0;

    /* Whether blocks are missing before this one */
    bool find_gap(progress &state) {
        const double samples = seconds_of(metadata, state) * rate, block = std::round(samples / channelizer::period);
        if (std::fabs(samples - block * channelizer::period) > 0.5)
            throw failure("a packet does not begin with a block");
        if (block < static_cast<double>(blocks))
            throw failure(text("the time of the radio went back by %.0f blocks", static_cast<double>(blocks) - block));
        missing = static_cast<uint64_t>(block) - blocks;
        blocks += missing;
        return missing;
    }
};

/* It is only opened when the program begins, and not again with the radio: the folder may have gone since then */
struct file_to_write {
    const int number;

    explicit file_to_write(const std::string &path) : number(open(path.c_str(), O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0666)) {
        if (number < 0)
            throw failure(text("cannot write %s: %s", path.c_str(), std::strerror(errno)));
    }
    ~file_to_write() { close(number); }
    file_to_write(const file_to_write &) = delete;
    file_to_write &operator=(const file_to_write &) = delete;
};

/* What goes on while samples come */
struct reception {
    std::unique_ptr<output> samples;
    std::shared_ptr<clock_in_use> clock = std::make_shared<clock_in_use>();     /* The control socket has it too, and may live longer */
    correction_memory *memory = nullptr;    /* if there is one */
    std::unique_ptr<file_to_write> gps_file;
    std::unique_ptr<gps_log> gps;           /* uses the three above */
    std::unique_ptr<correction_log> log;
    clock_average average;  /* of the oscillator, which does not change with the settings. For the correction, also after it was off for a while */
    std::unique_ptr<clock_correction> correction;   /* if there is one: not for the wide stream. It uses the last two, the clock and the memory */
    std::shared_ptr<sensor_findings> found = std::make_shared<sensor_findings>();   /* as with the clock */
    std::unique_ptr<sensor_watch> sensors;
    progress state;
    uint64_t number = 1;    /* how often there were rings */

    double seconds() const { return state.before + samples->seconds(); }

    /* Up to one packet. Ends the program if the correction of the clock says that the samples have no meaning any more */
    void take(radio &usrp) {
        samples->take(usrp, state);
        if (!correction)
            return;
        correction->check();
        if (state.known && !state.said) {
            const uint64_t first = number_of(state.first, usrp.rate);
            if (first % channelizer::period)
                throw failure("the packets do not have the numbers of the corrected samples");
            correction->begins_with(first);
            state.said = true;
        }
    }
};

void report(const reception &now, radio &usrp, bool has_bands) {
    const uint32_t saturated = now.correction ? now.correction->saturated() : has_bands ? usrp.saturated_if_free() : 0;
    uint64_t missing;
    const sample_ring *ring = now.samples->one();
    const uint64_t gaps = sample_ring_gaps(ring, &missing), written = sample_ring_written(ring);
    const std::string temperatures = now.found->temperatures();
    say("%.1f s: %" PRIu64 " gaps with %" PRIu64 " samples, %.2g of all; %" PRIu64 " overflows, %" PRIu64 " bad packets; %s%s%s%s", now.seconds(), gaps,
        missing, written ? static_cast<double>(missing) / static_cast<double>(written) : 0, now.state.overflows, now.state.bad,
        now.samples->levels(saturated).c_str(), now.gps ? ("; " + now.gps->state()).c_str() : "", now.correction ? ("; " + now.correction->state()).c_str() : "",
        temperatures.empty() ? "" : ("; " + temperatures).c_str());
}

/* --correct: gps, gps:PPM or PPM, which is negative for an oscillator that is too slow */
void read_correction(const char *value, settings &wanted) {
    wanted.correct = true;
    wanted.correct_with_gps = !std::strncmp(value, "gps", 3);
    wanted.knows_ppm = std::strcmp(value, "gps") != 0;
    wanted.ppm = 0;
    if (!wanted.knows_ppm)
        return;
    wanted.ppm = number_in(!std::strncmp(value, "gps:", 4) ? value + 4 : value);
    if (!(std::fabs(wanted.ppm) <= correction::limit)) {
        std::fprintf(stderr, "usrp_source: --correct %s is not gps, gps:PPM or PPM, with a number from %.0f to %.0f\n", value, -correction::limit,
                     correction::limit);
        std::exit(2);
    }
}

/* --power-saving */
bool read_power_saving(const char *value) {
    if (std::strcmp(value, "on") && std::strcmp(value, "off")) {
        std::fprintf(stderr, "usrp_source: --power-saving is on or off, and not %s\n", value);
        std::exit(2);
    }
    return !std::strcmp(value, "on");
}

/* --antenna. The names of UHD alone mean side A */
uint32_t read_connector(const char *value) {
    if (const uint32_t connector = connector_called(value))
        return connector;
    for (const uint32_t connector : all_connectors())
        if (!place_of(connector).channel && !std::strcmp(place_of(connector).port, value))
            return connector;
    std::fprintf(stderr, "usrp_source: --antenna is one of %s, or RX2 or TX/RX for side A, and not %s\n", names_of(all_connectors()).c_str(), value);
    std::exit(2);
}

/* --connected: CONNECTOR=NAME or CONNECTOR=NAME:GAIN. In names there is nothing that has a meaning in the answers on the control socket, or in a file */
void read_antenna(const std::string &value, std::map<uint32_t, std::string> &connected) {
    constexpr size_t longest = 20;
    const size_t equal = std::min(value.find('='), value.size()), begin = std::min(equal + 1, value.size()), colon = std::min(value.find(':', begin), value.size());
    const std::string name = value.substr(begin, colon - begin);
    const double gain = colon < value.size() ? number_in(value.substr(colon + 1)) : 0;
    const uint32_t connector = connector_called(value.substr(0, equal));
    if (!connector || name.empty() || name.size() > longest || !std::isfinite(gain) || gain < 0 ||
        name.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789.-_") != std::string::npos ||
        !connected.emplace(connector, name + (colon < value.size() ? ":" + shortest(gain) : "")).second) {
        std::fprintf(stderr, "usrp_source: --connected %s is not CONNECTOR=NAME or CONNECTOR=NAME:GAIN, once for each of %s. A name has up to %zu letters, digits, "
                     "'.', '-' and '_'\n", value.c_str(), names_of(all_connectors()).c_str(), longest);
        std::exit(2);
    }
}

/* Whether both are names of one file, which may not be there yet */
bool same_file(const std::string &a, const std::string &b) {
    if (a.empty() || b.empty())
        return false;
    std::error_code error;
    const auto place = [&](const std::string &name) { return std::filesystem::weakly_canonical(std::filesystem::absolute(name, error), error); };
    const std::filesystem::path first = place(a);
    return !first.empty() && first == place(b);
}

settings read_options(int argc, char **argv) {
    static const option options[] = {{"memory", 1, nullptr, 'm'}, {"bytes", 1, nullptr, 'b'},  {"cached", 0, nullptr, 'c'},  {"ring", 1, nullptr, 'r'},
                                     {"repeat", 1, nullptr, 'p'}, {"rate", 1, nullptr, 'R'},   {"center", 1, nullptr, 'C'},  {"gain", 1, nullptr, 'g'},
                                     {"format", 1, nullptr, 'f'}, {"antenna", 1, nullptr, 'a'}, {"clock", 1, nullptr, 'k'},  {"device", 1, nullptr, 'd'},
                                     {"stream", 1, nullptr, 's'}, {"seconds", 1, nullptr, 'S'}, {"report", 1, nullptr, 'e'}, {"channelizer", 0, nullptr, 'n'},
                                     {"gps", 1, nullptr, 'G'},    {"help", 0, nullptr, 'h'},    {"control", 1, nullptr, 'O'}, {"correct", 1, nullptr, 'o'},
                                     {"correction-log", 1, nullptr, 'l'}, {"correction-memory", 1, nullptr, 'M'}, {"power-saving", 1, nullptr, 'P'},
                                     {"connected", 1, nullptr, 'N'}, {nullptr, 0, nullptr, 0}};
    settings wanted;
    bool has_repeat = false;
    for (int found; (found = getopt_long(argc, argv, "", options, nullptr)) != -1;) {
        switch (found) {
        case 'm': wanted.memory = optarg; break;
        case 'b': wanted.bytes = number(optarg, "bytes"); break;
        case 'c': wanted.cached = true; break;
        case 'n': wanted.channelizer = true; break;
        case 'r': wanted.ring = optarg; break;
        case 'p': wanted.repeat = number(optarg, "repeat"); has_repeat = true; break;
        case 'R': wanted.rate = number(optarg, "rate"); break;
        case 'C': wanted.center = number(optarg, "center"); break;
        case 'g': wanted.gain = number(optarg, "gain"); break;
        case 'f': wanted.format = optarg; break;
        case 'a': wanted.connector = read_connector(optarg); break;
        case 'k': wanted.clock = optarg; break;
        case 'd': wanted.device = optarg; break;
        case 's': wanted.stream = optarg; wanted.has_stream = true; break;
        case 'S': wanted.seconds = number(optarg, "seconds"); break;
        case 'e': wanted.report = number(optarg, "report"); break;
        case 'G': wanted.gps = optarg; break;
        case 'O': wanted.control = optarg; break;
        case 'o': read_correction(optarg, wanted); break;
        case 'l': wanted.correction_log = optarg; break;
        case 'M': wanted.correction_memory = optarg; break;
        case 'P': wanted.power_saving = read_power_saving(optarg); break;
        case 'N': read_antenna(optarg, wanted.connected); break;
        case 'h': usage(0);
        default: usage(2);
        }
    }
    wanted.bits = wanted.format == "sc8" ? 8 : wanted.format == "sc12" ? 12 : wanted.format == "sc16" ? 16 : 0;
    if (optind != argc || wanted.memory.empty() || !wanted.bits || !(wanted.rate > 0) || std::floor(wanted.rate) != wanted.rate || wanted.repeat < 1 ||
        wanted.repeat > UINT32_MAX || !(wanted.report > 0))
        usage(2);
    if (wanted.channelizer && (has_repeat || wanted.has_stream || wanted.cached || wanted.rate != channelizer::rate)) {
        std::fputs("usrp_source: --channelizer is for 61.44e6, and not together with --repeat, --stream or --cached\n", stderr);
        std::exit(2);
    }
    const bool can_change = !wanted.control.empty() && wanted.rate == channelizer::rate;    /* Then somebody may switch the correction on later */
    if ((wanted.correct && !wanted.channelizer) || (!wanted.correction_log.empty() && !wanted.correct && !can_change)) {
        std::fputs("usrp_source: --correct is only for --channelizer, and --correction-log only for --correct, or for --control with 61.44e6\n", stderr);
        std::exit(2);
    }
    if (!wanted.correction_memory.empty() && ((!wanted.correct_with_gps && !can_change) || same_file(wanted.correction_memory, wanted.correction_log) ||
                                              same_file(wanted.correction_memory, wanted.gps))) {
        std::fputs("usrp_source: --correction-memory is only for --correct gps, or for --control with 61.44e6, and needs a file of its own\n", stderr);
        std::exit(2);
    }
    if (!wanted.control.empty() && wanted.cached) { /* The channelizer cannot do that, and the rings could not tell their readers that they are over */
        std::fputs("usrp_source: --control does not go together with --cached\n", stderr);
        std::exit(2);
    }
    wanted.complete_device();
    return wanted;
}

struct memory_closer {
    void operator()(sample_memory *memory) const { sample_memory_close(memory); }
};

std::unique_ptr<output> make_output(const radio &usrp, const settings &wanted, const sample_memory &memory) {
    if (wanted.channelizer)
        return std::make_unique<band_streams>(usrp, wanted, memory);
    return std::make_unique<wide_stream>(usrp, wanted, memory);
}

settings with(settings result, const radio_settings &wish) {
    result.channelizer = wish.bands;
    result.center = wish.center;
    result.gain = wish.gain;
    result.connector = wish.connector;
    for (size_t n = 0; n < channelizer::number_of_bands; n++)
        result.away[n] = wish.band[n] - wish.center;
    result.correct = wish.correct != correction_mode::off;
    result.correct_with_gps = wish.correct == correction_mode::gps;
    result.power_saving = wish.power_saving;
    return result;
}

/* For others: what these settings mean for the clock */
void show_clock(const settings &now, reception &running) {
    const bool with_gps = now.correct && now.correct_with_gps;
    running.clock->begin({now.ppm, with_gps ? running.average.seconds_of_value() : now.ppm_seconds}, running.average.is_fast(), with_gps && now.channelizer,
                         with_gps && !now.channelizer && !running.average.is_only_said());
}

/* Begins what reads registers in threads of its own, for settings that the radio has already. Before the samples come, because it begins with some registers
 * itself. The file of the GPS receiver and the sensors go on when they are there. For the correction there is a new one each time, as the radio counts from its
 * "on" on. Only when the program begins it is a failure if a file cannot be opened */
void read_registers(radio &usrp, const settings &wanted, reception &running) {
    if (!running.gps_file && !wanted.gps.empty())
        running.gps_file = std::make_unique<file_to_write>(wanted.gps);
    if (!running.gps && running.gps_file)
        running.gps = std::make_unique<gps_log>(usrp, running.gps_file->number, *running.clock, running.memory);
    if (!running.log && !wanted.correction_log.empty())
        running.log = std::make_unique<correction_log>(wanted.correction_log);
    if (!running.sensors) {
        const auto print = [](const std::string &line) { spoken().add(line); };
        const auto complain = [](const std::string &problem) { complaints().add("usrp_source: " + problem); };
        running.sensors = std::make_unique<sensor_watch>(
            sensor_watch::access_to_radio{[&] { return usrp.has_temperature(); }, [&] { return usrp.has_registers(); }, [&] { return usrp.temperature(); },
                                          [&](uint32_t number) { return usrp.read(number); },
                                          [&](uint32_t number, uint32_t value, uint32_t answer) { return usrp.ask(number, value, answer); }},
            print, complain, running.found);
    }
    show_clock(wanted, running);
    if (wanted.channelizer && wanted.correct)
        running.correction = std::make_unique<clock_correction>(usrp, wanted, running.average, *running.clock, running.log.get(), running.memory);
}

/* GPS begins with what it has said the last time, or with something else if it has never said anything. The seconds that were measured go on in all cases, so it soon
 * knows if the value is right */
void begin_with_gps(reception &running, const error_of_clock &otherwise) {
    clock_average &average = running.average;
    if (running.gps)
        average = running.gps->measured();
    if (average.measured_lately(std::chrono::steady_clock::now()).is_known())
        return;
    const error_of_clock known = running.clock->known(), &first = known.is_known() ? known : otherwise;
    if (first.is_known())
        average.begins_with(first);
    else
        average.forgets_value();
}

/* What the correction of the clock begins with in the new settings. What somebody says now counts more than what GPS has said */
void prepare_correction(settings &wanted, const settings &before, const change_of_radio &wish, reception &running) {
    const bool with_gps = wanted.correct && wanted.correct_with_gps, says = !std::isnan(wish.ppm);
    if (with_gps && !(before.correct && before.correct_with_gps)) {
        begin_with_gps(running, before.correct ? error_of_clock{before.ppm, before.ppm_seconds} : error_of_clock{});
        wanted.ppm = running.average.ppm(0);
    }
    if (says) {
        wanted.ppm = wish.ppm;
        wanted.ppm_seconds = wish.seconds;
    }
    if (says && with_gps)
        running.average.begins_with({wish.ppm, wish.seconds});
    if (!wanted.correct) {
        wanted.ppm = 0;
        wanted.ppm_seconds = 0;
    }
}

/* When nothing is corrected now. Otherwise the radio has said it */
void say_correction(const settings &now) {
    spoken().add("correction of the clock: " + (now.correct ? text("%+.4f ppm, when the bands are switched on", now.ppm) : std::string("off")));
}

/* Other settings while samples come: the rings end, and there are new ones, which begin at sample 0. When this returns, samples come into them. The radio
 * stays open for that, so it takes some tenths of a second. If it refuses the new settings, or sends nothing with them, it gets the old ones again.
 * Returns why, or nothing. If the old ones do not work either, that is a failure.
 *
 * For the old ones the radio is opened again. If its PLL does not lock, for example, UHD leaves the AD9361 without a signal path, and also when it is tuned
 * to another frequency after that: samples would come, but nothing would be in them. The log is for the radio as it was, whose counters begin anew then.
 *
 * The correction of the clock begins anew in both cases, but with the error of the oscillator that it had, and what was measured: that does not change with
 * the settings. If somebody knows the error, it begins with that, and what was measured still says if it is right. In the wide stream nothing is corrected, so
 * there the samples go on when only the correction changes, and that is for the bands when they come back. For power saving they stop there too: the FPGA only
 * switches it while there is no stream */
std::string change(radio &usrp, const change_of_radio &wish, settings &now, const sample_memory &memory, reception &running) {
    if (running.correction) {
        running.correction->finish();   /* because its thread uses what changes now */
        now.ppm = running.correction->ppm();
    } else if (running.clock->has_followed()) { /* Without the bands, only --gps has gone on measuring */
        begin_with_gps(running, {});
        now.ppm = running.average.ppm(0);
    }
    const settings before = with(now, wish.from);
    settings wanted = with(now, wish.to);
    if (!before.channelizer && !wanted.channelizer && before.center == wanted.center && before.connector == wanted.connector &&
        before.power_saving == wanted.power_saving) {
        usrp.gain = before.gain;    /* The control socket may have changed it */
        try {
            if (wanted.gain != before.gain)
                usrp.gain = usrp.set_gain(wanted.gain);
        } catch (const failure &what) {
            return what.what();
        }
        prepare_correction(wanted, before, wish, running);
        now = wanted;
        show_clock(now, running);
        say_correction(now);
        return "";
    }
    running.sensors->pause();
    const clock_average measured = running.average;
    prepare_correction(wanted, before, wish, running);
    std::string problem;
    const auto begin = [&](const settings &next) {
        running.correction.reset();
        usrp.end_stream();
        running.samples->end(SAMPLE_RING_ENDED); /* What is in them can still be read while the radio is set */
        usrp.set(next);
        running.samples->give_up_memory();
        auto rings = make_output(usrp, next, memory);
        running.state = {running.seconds()};
        running.samples = std::move(rings);
        running.number++;
        now = next;
        read_registers(usrp, next, running);
        usrp.start();
        while (!stop && !(running.samples->seconds() > 0))
            running.take(usrp);
    };
    try {
        begin(wanted);
    } catch (const failure &what) {
        problem = what.what();
        std::fprintf(stderr, "usrp_source: the old settings again: %s\n", what.what());
        running.correction.reset();
        running.gps.reset();
        usrp.open(before);
        running.average = measured;
        running.average.register_begins_anew();
        begin(before);
    }
    running.sensors->go_on(!problem.empty());
    if (before.correct != now.correct && !(now.correct && now.channelizer))
        say_correction(now);
    if (before.power_saving && !now.power_saving)
        spoken().add("power saving: off");
    say("new settings%s, rings number %" PRIu64 ": the bands are at %.6f, %.6f and %.6f MHz%s", problem.empty() ? "" : " refused", running.number,
                now.band(0) / 1e6, now.band(1) / 1e6, now.band(2) / 1e6, now.channelizer ? "" : ", when they are switched on");
    return problem;
}

/* Until it is stopped, or the radio fails */
void run(settings wanted, const sample_memory &memory) {
    std::unique_ptr<correction_memory> remembered;
    error_of_clock known;
    if (!wanted.correction_memory.empty()) {
        remembered = std::make_unique<correction_memory>(wanted.correction_memory);
        if (!wanted.control.empty() || !wanted.knows_ppm)
            known = remembered->read();
        if (wanted.correct_with_gps && !wanted.knows_ppm && known.is_known()) { /* Otherwise it is for later: what somebody has said counts more */
            wanted.ppm = known.ppm;
            wanted.ppm_seconds = known.seconds;
            wanted.knows_ppm = true;
        }
    }
    radio usrp(wanted);
    std::unique_ptr<control_socket> control; /* It ends before the radio, because it uses it */
    if (!wanted.control.empty())
        control = std::make_unique<control_socket>(wanted.control);
    /* So that Linux does not have to get each page when a sample waits for it. Not earlier: if the radio is in use, this may be the memory of the program
     * that has it */
    std::memset(memory.ring.data, 0, memory.ring.bytes);
    reception running;
    running.samples = make_output(usrp, wanted, memory);
    running.memory = remembered.get();
    if (known.is_known())
        running.clock->learn(known);
    if (wanted.knows_ppm)
        running.average.begins_with({wanted.ppm, wanted.ppm_seconds});
    read_registers(usrp, wanted, running);
    try {
        usrp.start();
        if (control) {
            control->begin(usrp.state(wanted, running.number), [&](double gain) { return usrp.set_gain(gain); }, [now = running.clock] { return now->state(); },
                           [&](const radio_settings &wish) { return usrp.look_at_image(wanted, wish); },
                           {{"sensors", [found = running.found] { return found->sensors(); }}, {"version", [found = running.found] { return found->version(); }}});
        }
        for (double next = wanted.report; !stop && running.seconds() < wanted.seconds;) {
            if (control && control->wants()) {
                report(running, usrp, wanted.channelizer);
                const std::string problem = change(usrp, control->take(), wanted, memory, running);
                if (stop) /* Then the program ends, and that is the answer */
                    break;
                if (problem.empty())
                    control->done(usrp.state(wanted, running.number));
                else
                    control->refused(usrp.state(wanted, running.number), problem);
                next = running.seconds() + wanted.report;
            }
            running.take(usrp);
            if (running.seconds() >= next) {
                report(running, usrp, wanted.channelizer);
                next = running.seconds() + wanted.report;
            }
        }
        report(running, usrp, wanted.channelizer);
        spoken().finish();
    } catch (...) {
        running.samples->end(SAMPLE_RING_FAILED);
        if (running.correction)
            running.correction->explain();
        throw;
    }
    running.samples->end(SAMPLE_RING_ENDED);
}

/* A file gets all of its room now. Otherwise Linux would kill the program without a word when a sample finds none. 0, or what went wrong */
int reserve(const std::string &path, uint64_t bytes) {
    struct stat info;
    if (stat(path.c_str(), &info) < 0)
        return errno;
    if (!S_ISREG(info.st_mode))
        return 0;
    /* Not left to posix_fallocate: that takes all there is before it gives up, and for this time other programs have nothing */
    struct statvfs room;
    if (statvfs(path.c_str(), &room) == 0 && bytes > uint64_t{512} * static_cast<uint64_t>(info.st_blocks) + uint64_t{room.f_bavail} * room.f_frsize)
        return ENOSPC;
    const int file = open(path.c_str(), O_RDWR | O_CLOEXEC);
    if (file < 0)
        return errno;
    const int problem = posix_fallocate(file, 0, static_cast<off_t>(bytes));
    close(file);
    return problem;
}

}  // namespace

int main(int argc, char **argv) {
    const settings wanted = read_options(argc, argv);
    const bool is_new = access(wanted.memory.c_str(), F_OK) < 0;
    sample_memory memory;
    if (sample_memory_open(&memory, wanted.memory.c_str(), static_cast<size_t>(wanted.bytes), wanted.cached) < 0) {
        std::fprintf(stderr, "usrp_source: %s: %s\n", wanted.memory.c_str(), std::strerror(errno));
        return 1;
    }
    const std::unique_ptr<sample_memory, memory_closer> closer(&memory);
    if (const int problem = reserve(wanted.memory, memory.ring.bytes)) {
        std::fprintf(stderr, "usrp_source: %s with %.0f MB: %s\n", wanted.memory.c_str(), static_cast<double>(memory.ring.bytes) / 1e6,
                     std::strerror(problem));
        if (is_new)
            unlink(wanted.memory.c_str());
        return 1;
    }
    struct sigaction action = {};
    action.sa_handler = on_signal;
    sigaction(SIGINT, &action, nullptr);
    sigaction(SIGTERM, &action, nullptr);
    int result = 0;
    try {
        run(wanted, memory);
    } catch (const std::exception &problem) {
        std::fprintf(stderr, "usrp_source: %s\n", problem.what());
        result = 1;
    }
    spoken().finish();
    complaints().finish();
    return result;
}
