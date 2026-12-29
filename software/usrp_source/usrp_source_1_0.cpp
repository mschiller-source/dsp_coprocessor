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
#include <getopt.h>
#include <pthread.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cinttypes>
#include <cmath>
#include <condition_variable>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#include <uhd/exception.hpp>
#include <uhd/usrp/multi_usrp.hpp>
#include <uhd/utils/thread.hpp>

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
               "  --antenna NAME     RX2 if not given, or TX/RX\n"
               "  --clock SOURCE     internal if not given, or external for 10 MHz at the input REF\n"
               "  --device ARGS      for UHD, type=b200,num_recv_frames=1000,recv_frame_size=16360 if not given. fpga=FILE is the image of the FPGA\n"
               "  --stream ARGS      for UHD, spp=4090 for sc8 and nothing for the others if not given. Not with --channelizer\n"
               "  --gps FILE         puts what the GPS receiver on the board of the radio says behind the end of this file: where it is, the time, and by how\n"
               "                     much the oscillator of the radio is wrong. Only with an FPGA that has registers for it. It changes no samples\n"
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

double number(const char *value, const char *option) {
    char *end;
    const double result = std::strtod(value, &end);
    if (end == value || *end || !std::isfinite(result) || result < 0) {
        std::fprintf(stderr, "usrp_source: %s is no number for --%s\n", value, option);
        std::exit(2);
    }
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
    double center;    /* if the radio is at the usual one */
    uint32_t decimation;
    double at(double wanted_center) const { return center - usual_center + wanted_center; }
};
constexpr band bands[] = {{1575.42e6, 4}, {1561.098e6, 12}, {1601.71875e6, 6}};
constexpr size_t number_of_bands = sizeof bands / sizeof bands[0];
constexpr double rate = 61.44e6;                     /* that its filters are made for */
constexpr uint32_t period = 7680, samples = 3840;    /* in a block: of the wide stream, and of all bands */
constexpr uint32_t name = 0x4348414E, major = 1;     /* "CHAN" */
enum : uint32_t { ON = 96, SATURATED = 97, STEPS = 98, SIZE = 104 };
}  // namespace channelizer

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

struct settings {
    double rate = 61.44e6, center = channelizer::usual_center, gain = 50, seconds = INFINITY, report = 10, repeat = 65536, bytes = 0;
    std::string format = "sc8", antenna = "RX2", clock = "internal", stream, memory, ring, gps;
    std::string device = "type=b200,num_recv_frames=1000,recv_frame_size=16360";
    uint32_t bits = 8;
    bool cached = false, channelizer = false, has_stream = false;
};

class radio {
public:
    double rate, center;     /* of the wide stream. The rate is the one that UHD counts the time with. The rings get the one that was asked for */
    size_t most;             /* samples in a packet */
    uhd::rx_streamer::sptr streamer;

    explicit radio(const settings &wanted) {
        /* Then a sample is one period of its clock, and nothing in the radio changes the rate */
        const std::string arguments = wanted.device + (wanted.device.empty() ? "" : ",") + text("master_clock_rate=%.0f", wanted.rate) +
                                      (wanted.channelizer || !wanted.gps.empty() ? ",enable_user_regs=1" : "");
        const double stream_rate = wanted.channelizer ? wanted.rate * channelizer::samples / channelizer::period : wanted.rate;
        usrp = doing("open the radio", [&] { return uhd::usrp::multi_usrp::make(uhd::device_addr_t(arguments)); });
        doing("set the clock", [&] { usrp->set_clock_source(wanted.clock, 0); });
        doing("set the rate", [&] { usrp->set_rx_rate(stream_rate, 0); });
        rate = doing("read the rate", [&] { return usrp->get_rx_rate(0); }) * (wanted.rate / stream_rate);
        uhd::tune_request_t tune(wanted.center);
        if (wanted.channelizer) { /* It takes the samples in front of UHD's oscillator, so all of the frequency has to come from the analog part */
            tune.dsp_freq_policy = uhd::tune_request_t::POLICY_MANUAL;
            tune.dsp_freq = 0;
        }
        doing("set the frequency", [&] { usrp->set_rx_freq(tune, 0); });
        center = doing("read the frequency", [&] { return usrp->get_rx_freq(0); });
        doing("choose the antenna", [&] { usrp->set_rx_antenna(wanted.antenna, 0); });
        doing("set the bandwidth", [&] { usrp->set_rx_bandwidth(std::min(wanted.rate, 56e6), 0); });
        doing("switch the automatic gain off", [&] { usrp->set_rx_agc(false, 0); });
        doing("set the gain", [&] { usrp->set_rx_gain(wanted.gain, 0); });
        const double gain = doing("read the gain", [&] { return usrp->get_rx_gain(0); });
        /* The PLL of the AD9361 makes its clock in steps of 1.2 Hz: 61.44 MHz are 61440000.048 Hz. UHD counts the time with that.
         * For the readers of the rings it is as if the oscillator was wrong by 0.0008 ppm more, and they get a whole number of samples in a millisecond */
        if (std::fabs(rate - wanted.rate) > 1 || std::fabs(center - wanted.center) > 100)
            throw failure(text("the radio has a rate of %.3f Hz and a frequency of %.3f Hz, and not what was asked for", rate, center));
        if (wanted.channelizer || !wanted.gps.empty()) {
            registers = doing("get to the registers of the radio", [&] { return usrp->get_user_settings_iface(0); });
            if (!registers)
                throw failure("this version of UHD has no way to the registers of the radio");
        }
        if (!wanted.gps.empty()) {
            const uint64_t found = read(gps::NAME);
            if (found >> 32 != gps::name || (found >> 16 & 0xFFFF) != gps::major || (found & 0xFFFF) < gps::least_minor)
                throw failure("the FPGA of this radio has no registers for a GPS receiver. The image of the FPGA is fpga= in --device");
        }
        if (wanted.channelizer)
            switch_channelizer_on(wanted.center);
        uhd::stream_args_t stream("sc16", wanted.format);
        stream.args = uhd::device_addr_t(wanted.stream);
        stream.channels = {0};
        streamer = doing("open the stream", [&] { return usrp->get_rx_stream(stream); });
        most = streamer->get_max_num_samps();
        if (wanted.channelizer && most != channelizer::samples)
            throw failure(text("UHD makes packets of %zu samples, and a block has %u", most, channelizer::samples));
        std::printf("%.6f MSPS around %.6f MHz%s, %s over USB, gain %.1f dB, %zu samples in a packet\n", rate / 1e6, center / 1e6,
                    wanted.channelizer ? ", three bands of it" : "", wanted.format.c_str(), gain, most);
        std::fflush(stdout);
        if (!uhd::set_thread_priority_safe(0.5f, true))
            std::fputs("usrp_source: no real-time priority, so samples may get lost. See README.md\n", stderr);
    }

    void start() {
        uhd::stream_cmd_t command(uhd::stream_cmd_t::STREAM_MODE_START_CONTINUOUS);
        command.stream_now = true;
        doing("start the stream", [&] { streamer->issue_stream_cmd(command); });
        started = true;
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

    /* Bit n: samples of band n were too large since the last time */
    uint32_t saturated() {
        const uint64_t state = read(channelizer::SATURATED);
        write(channelizer::SATURATED, 0);
        return static_cast<uint32_t>(state >> 8);
    }

    ~radio() {
        if (!started)
            return;
        try {
            uhd::stream_cmd_t command(uhd::stream_cmd_t::STREAM_MODE_STOP_CONTINUOUS);
            command.stream_now = true;
            streamer->issue_stream_cmd(command);
        } catch (const std::exception &problem) {
            std::fprintf(stderr, "usrp_source: cannot stop the stream: %s\n", problem.what());
        }
    }
    radio(const radio &) = delete;
    radio &operator=(const radio &) = delete;

private:
    uhd::usrp::multi_usrp::sptr usrp;
    uhd::wb_iface::sptr registers;
    std::mutex registers_in_use;
    bool started = false;

    void switch_channelizer_on(double wanted_center) {
        using namespace channelizer;
        const uint64_t found = read(ON);
        if (found >> 32 != name || (found >> 16 & 0xFFFF) != major)
            throw failure("the FPGA of this radio has no channelizer of version 1. The image of the FPGA is fpga= in --device");
        if (read(SIZE) != (static_cast<uint64_t>(period) << 32 | samples))
            throw failure("the channelizer of this radio has blocks of another size");
        for (uint32_t n = 0; n < number_of_bands; n++) {
            /* From where the radio really is. 48 bits are a full turn */
            const auto step = static_cast<uint64_t>(std::llround((center - bands[n].at(wanted_center)) / rate * 0x1p48)) & 0xFFFFFFFFFFFF;
            write(STEPS + 2 * n, static_cast<uint32_t>(step));
            write(STEPS + 2 * n + 1, static_cast<uint32_t>(step >> 32));
            if (read(STEPS + 2 * n) != step)
                throw failure("a register of the radio does not keep what was written");
        }
        /* The clock has its rate now, and the channelizer begins cleanly */
        write(ON, 1);
    }
};

/* What the GPS receiver on the board says, for a file, in a thread of its own. The file has its sentences, and for the clock of the radio one like them:
 *
 *     $PDSPC,123519.00,-0.6640,10*6D       at 12:35:19 UTC the oscillator was 0.664 ppm too slow, over 10 seconds
 *
 * It must never disturb the samples. So its problems do not end the program, and it waits for the disk alone. */
class gps_log {
public:
    gps_log(radio &with, const std::string &path) : usrp(with), file(std::fopen(path.c_str(), "a")) {
        if (!file)
            throw failure(text("cannot write %s: %s", path.c_str(), std::strerror(errno)));
        have = static_cast<uint32_t>(usrp.read(gps::RECEIVED));
        clock = usrp.read(gps::CLOCK);
        thread = std::thread([this] { work(); });
    }

    ~gps_log() {
        {
            const std::lock_guard<std::mutex> lock(mutex);
            ends = true;
        }
        wake.notify_all();
        thread.join();
        std::fclose(file);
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

private:
    radio &usrp;
    std::FILE *file;
    uint32_t have;          /* bytes that were taken, modulo 2^32 */
    uint64_t clock;         /* the register when the clock was written down */
    std::string sentence, moment;
    std::chrono::steady_clock::time_point synced;
    std::thread thread;
    mutable std::mutex mutex;   /* for all below */
    std::condition_variable wake;
    bool ends = false;
    std::chrono::steady_clock::time_point heard;
    int satellites = 0;     /* 0 without a position */
    std::string ppm, problem;

    void work() {
        const sched_param ordinary = {};    /* It would have the priority of the samples */
        pthread_setschedparam(pthread_self(), SCHED_OTHER, &ordinary);
        try {
            for (std::unique_lock<std::mutex> lock(mutex); !wake.wait_for(lock, gps::pause, [this] { return ends; });) {
                lock.unlock();
                take_bytes();
                lock.lock();
            }
        } catch (const std::exception &what) {
            std::fprintf(stderr, "usrp_source: nothing more from the GPS receiver: %s\n", what.what());
            const std::lock_guard<std::mutex> lock(mutex);
            problem = what.what();
        }
    }

    void take_bytes() {
        const auto received = static_cast<uint32_t>(usrp.read(gps::RECEIVED));
        if (received - have > gps::kept) {  /* Some were written over */
            have = received - gps::kept;
            sentence.clear();
        }
        bool written = false;
        while (have != received) {
            const uint64_t eight = usrp.read(gps::BYTES + have % gps::kept / 8);
            do {
                written |= take(static_cast<char>(eight >> have % 8 * 8));
                have++;
            } while (have != received && have % 8);
        }
        if (!written)
            return;
        bool good = !std::fflush(file);
        const auto now = std::chrono::steady_clock::now();
        if (good && now - synced > std::chrono::seconds(1)) {
            synced = now;
            good = !fdatasync(fileno(file)) || errno == EINVAL; /* That is a file which is not on a disk */
        }
        if (!good)
            throw failure(text("cannot write its file: %s", std::strerror(errno)));
    }

    /* Whether something was written */
    bool take(char next) {
        if (next == '$')
            sentence.clear();
        if (next != '\r' && next != '\n') {
            if (sentence.size() < gps::longest)
                sentence += next;
            return false;
        }
        const bool good = is_right(sentence);
        if (good) {
            std::fprintf(file, "%s\n", sentence.c_str());
            understand();
        }
        sentence.clear();
        return good;
    }

    static unsigned sum(const std::string &characters) {
        unsigned result = 0;
        for (const char character : characters)
            result ^= static_cast<unsigned char>(character);
        return result;
    }

    static bool is_right(const std::string &line) {
        const size_t star = line.size() - 3;
        return line.size() > 8 && line[0] == '$' && line[star] == '*' && line.substr(star + 1) == text("%02X", sum(line.substr(1, star - 1)));
    }

    /* The satellites of GGA, and the time of RMC for the next line about the clock */
    void understand() {
        std::vector<std::string> fields(1);
        for (const char character : sentence.substr(0, sentence.size() - 3)) {
            if (character == ',')
                fields.emplace_back();
            else
                fields.back() += character;
        }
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
        const auto seconds = static_cast<uint16_t>((now >> 48) - (clock >> 48));
        if (seconds < gps::seconds_for_clock)
            return;
        const uint64_t periods = (now - clock) & 0xFFFFFFFFFFFF;
        clock = now;
        const double error = (static_cast<double>(periods) / (seconds * gps::clock_rate) - 1) * 1e6;
        const std::string line = text("PDSPC,%s,%.4f,%u", moment.c_str(), error, static_cast<unsigned>(seconds));
        std::fprintf(file, "$%s*%02X\n", line.c_str(), sum(line));
        const std::lock_guard<std::mutex> lock(mutex);
        ppm = text(", oscillator %+.3f ppm", error);
    }
};

/* The time of the first sample that came, and what has gone wrong */
struct progress {
    bool known = false;
    uhd::time_spec_t first{0.0};
    uint64_t overflows = 0, bad = 0;
};

struct ring_closer {
    void operator()(sample_ring *ring) const { sample_ring_close(ring); }
};
using ring_pointer = std::unique_ptr<sample_ring, ring_closer>;

/* One packet or a part of it. 0 samples if there are none, but it can go on */
size_t receive(radio &usrp, void *place, size_t room, uhd::rx_metadata_t &metadata, progress &state) {
    const size_t count = doing("receive samples", [&] { return usrp.streamer->recv(place, room, metadata, 1.0, true); });
    switch (metadata.error_code) {
    case uhd::rx_metadata_t::ERROR_CODE_NONE:
        return count;
    case uhd::rx_metadata_t::ERROR_CODE_OVERFLOW: /* UHD starts the stream again. The time of the next packet says how many are missing */
        state.overflows++;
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
    virtual std::string levels(radio &usrp) const = 0;
    virtual sample_ring *one() const = 0;                    /* that knows about all gaps */
    virtual void end(sample_ring_state state) = 0;
};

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
        : ring(make_ring(wanted.ring, memory.ring, {wanted.rate, usrp.center, static_cast<uint32_t>(wanted.repeat), wanted.bits, 0})), spare(2 * usrp.most) {}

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
    std::string levels(radio &) const override { return text("level %.1f dB", level(ring.get())); }
    sample_ring *one() const override { return ring.get(); }
    void end(sample_ring_state state) override { sample_ring_end(ring.get(), state); }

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
            rings.push_back(make_ring(wanted.ring + "-" + std::to_string(n), place, {band_rate, band.at(wanted.center), repeat, wanted.bits, 0}));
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
    std::string levels(radio &usrp) const override {
        std::string result = "levels";
        const uint32_t saturated = usrp.saturated();
        for (size_t n = 0; n < rings.size(); n++)
            result += text(" %.1f dB%s", level(rings[n].get()), saturated >> n & 1 ? " (too large!)" : "");
        return result;
    }
    sample_ring *one() const override { return rings[0].get(); }
    void end(sample_ring_state state) override {
        for (const auto &ring : rings)
            sample_ring_end(ring.get(), state);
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

void report(const output &samples, const progress &state, radio &usrp, const gps_log *gps) {
    uint64_t missing;
    const sample_ring *ring = samples.one();
    const uint64_t gaps = sample_ring_gaps(ring, &missing), written = sample_ring_written(ring);
    std::printf("%.1f s: %" PRIu64 " gaps with %" PRIu64 " samples, %.2g of all; %" PRIu64 " overflows, %" PRIu64 " bad packets; %s%s\n", samples.seconds(), gaps,
                missing, written ? static_cast<double>(missing) / static_cast<double>(written) : 0, state.overflows, state.bad, samples.levels(usrp).c_str(),
                gps ? ("; " + gps->state()).c_str() : "");
    std::fflush(stdout);
}

settings read_options(int argc, char **argv) {
    static const option options[] = {{"memory", 1, nullptr, 'm'}, {"bytes", 1, nullptr, 'b'},  {"cached", 0, nullptr, 'c'},  {"ring", 1, nullptr, 'r'},
                                     {"repeat", 1, nullptr, 'p'}, {"rate", 1, nullptr, 'R'},   {"center", 1, nullptr, 'C'},  {"gain", 1, nullptr, 'g'},
                                     {"format", 1, nullptr, 'f'}, {"antenna", 1, nullptr, 'a'}, {"clock", 1, nullptr, 'k'},  {"device", 1, nullptr, 'd'},
                                     {"stream", 1, nullptr, 's'}, {"seconds", 1, nullptr, 'S'}, {"report", 1, nullptr, 'e'}, {"channelizer", 0, nullptr, 'n'},
                                     {"gps", 1, nullptr, 'G'},    {"help", 0, nullptr, 'h'},    {nullptr, 0, nullptr, 0}};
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
        case 'a': wanted.antenna = optarg; break;
        case 'k': wanted.clock = optarg; break;
        case 'd': wanted.device = optarg; break;
        case 's': wanted.stream = optarg; wanted.has_stream = true; break;
        case 'S': wanted.seconds = number(optarg, "seconds"); break;
        case 'e': wanted.report = number(optarg, "report"); break;
        case 'G': wanted.gps = optarg; break;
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
    if (wanted.ring.empty())
        wanted.ring = wanted.channelizer ? "/dev/shm/dsp-coproc-radio" : "/dev/shm/dsp-coproc-samples";
    if (wanted.channelizer) /* A packet is a block */
        wanted.stream = text("spp=%u", channelizer::samples);
    else if (!wanted.has_stream && wanted.bits == 8) /* With the 4092 samples that UHD takes for 8 bits, the buffer in the radio overflows at the full rate */
        wanted.stream = "spp=4090";
    return wanted;
}

struct memory_closer {
    void operator()(sample_memory *memory) const { sample_memory_close(memory); }
};

/* Until it is stopped, or the radio fails */
void run(const settings &wanted, const sample_memory &memory) {
    radio usrp(wanted);
    /* So that Linux does not have to get each page when a sample waits for it. Not earlier: if the radio is in use, this may be the memory of the program
     * that has it */
    std::memset(memory.ring.data, 0, memory.ring.bytes);
    std::unique_ptr<output> samples;
    if (wanted.channelizer)
        samples = std::make_unique<band_streams>(usrp, wanted, memory);
    else
        samples = std::make_unique<wide_stream>(usrp, wanted, memory);
    std::unique_ptr<gps_log> gps;
    if (!wanted.gps.empty())
        gps = std::make_unique<gps_log>(usrp, wanted.gps);
    progress state;
    try {
        usrp.start();
        for (double next = wanted.report; !stop && samples->seconds() < wanted.seconds;) {
            samples->take(usrp, state);
            if (samples->seconds() >= next) {
                report(*samples, state, usrp, gps.get());
                next = samples->seconds() + wanted.report;
            }
        }
        report(*samples, state, usrp, gps.get());
    } catch (...) {
        samples->end(SAMPLE_RING_FAILED);
        throw;
    }
    samples->end(SAMPLE_RING_ENDED);
}

}  // namespace

int main(int argc, char **argv) {
    const settings wanted = read_options(argc, argv);
    sample_memory memory;
    if (sample_memory_open(&memory, wanted.memory.c_str(), static_cast<size_t>(wanted.bytes), wanted.cached) < 0) {
        std::fprintf(stderr, "usrp_source: %s: %s\n", wanted.memory.c_str(), std::strerror(errno));
        return 1;
    }
    const std::unique_ptr<sample_memory, memory_closer> closer(&memory);
    struct sigaction action = {};
    action.sa_handler = on_signal;
    sigaction(SIGINT, &action, nullptr);
    sigaction(SIGTERM, &action, nullptr);
    try {
        run(wanted, memory);
    } catch (const std::exception &problem) {
        std::fprintf(stderr, "usrp_source: %s\n", problem.what());
        return 1;
    }
    return 0;
}
