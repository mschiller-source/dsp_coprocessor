/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See sensors_1_0.hpp
 */
#include "sensors_1_0.hpp"

#include <pthread.h>

#include <algorithm>
#include <cinttypes>
#include <cstddef>
#include <cstdio>
#include <exception>
#include <iterator>
#include <stdexcept>
#include <utility>

namespace {

using std::chrono::milliseconds;
using std::chrono::steady_clock;

constexpr milliseconds period(5000);

/* ip/fpga_version_registers. What is written to WORD is the number of the word that WORD + 1 has then */
namespace version {
constexpr uint32_t name = 0x46504756, base = 128, WORD = base, ANSWER = base + 1;   /* "FPGV" */
constexpr uint32_t text = 256, words = 512;         /* The text begins at this one of them. In the first five are the registers */
constexpr milliseconds pause(1);                    /* after each word. Whoever waits for the registers has a turn then: the bytes of the GPS receiver cannot wait */
}  // namespace version

/* ip/fpga_sensors */
namespace sensors {
constexpr uint32_t name = 0x53454E53, base = 136, NOW = base + 1, HIGHEST = base + 2, LOWEST = base + 3, COUNT = base + 4;  /* "SENS" */
constexpr milliseconds enough(100);                 /* The FPGA measures all 10 ms. So the count is another one after this time */
}  // namespace sensors

constexpr uint32_t major = 1;                       /* of both */
constexpr double coldest = -60, hottest = 150;      /* degrees Celsius. What is outside is no temperature of a chip that works */

std::string text(const char *format, double value) {
    char result[64];
    std::snprintf(result, sizeof result, format, value);
    return result;
}

/* As in an address of the web: no spaces and no ends of lines are left */
std::string in_one_word(const std::string &all) {
    std::string result;
    for (const char character : all) {
        const auto byte = static_cast<unsigned char>(character);
        char code[4];
        std::snprintf(code, sizeof code, "%%%02X", static_cast<unsigned>(byte));
        result += byte <= ' ' || byte == '%' || byte >= 0x7F ? std::string(code) : std::string(1, character);
    }
    return result;
}

/* One of the four values of 16 bits in a register, as the ADC has it. NAN for its two ends: all bits are 0 or 1, as when nothing answers */
double part(uint64_t all, unsigned number) {
    const auto code = static_cast<uint32_t>(all >> 16 * number & 0xFFFF);
    return code < 0x10 || code >= 0xFFF0 ? NAN : code / 65536.0;
}

bool is_temperature(double value) {
    return value > coldest && value < hottest;
}

}  // namespace

/* ------------------------------------------------------------ what was found ------------------------------------------------------------ */

std::string sensor_findings::sensors() const {
    const std::lock_guard<std::mutex> lock(mutex);
    std::string result = "ok opened=" + std::to_string(opened);
    const auto add = [&](const std::string &name, const char *format, double value) {
        if (!std::isnan(value))
            result += " " + name + "=" + text(format, value);
    };
    if (chip.there)
        result += *chip.there ? " radio_there=1" : " radio_there=0";
    if (chip.is_fresh()) {
        add("radio", "%.2f", *chip.value);
        add("radio_age", "%.1f", chip.age());
    }
    if (fpga.there)
        result += *fpga.there ? " fpga_there=1" : " fpga_there=0";
    if (fpga.is_fresh()) {
        const auto add_all = [&](const std::string &name, const char *format, const measured &value) {
            add(name, format, value.now);
            add(name + "_lowest", format, value.lowest);
            add(name + "_highest", format, value.highest);
        };
        add_all("fpga", "%.2f", fpga.value->temperature);
        add_all("vccint", "%.4f", fpga.value->vccint);
        add_all("vccaux", "%.4f", fpga.value->vccaux);
        add_all("vccbram", "%.4f", fpga.value->vccbram);
        add("fpga_age", "%.1f", fpga.age());
    }
    return result;
}

std::string sensor_findings::version() const {
    const std::lock_guard<std::mutex> lock(mutex);
    if (!image.there)
        return "ok";
    if (!*image.there)
        return "ok there=0";
    if (!image.value)
        return "ok there=1";
    char registers[128];
    const auto &all = image.value->registers;
    std::snprintf(registers, sizeof registers, "ok there=1 date=%08" PRIx32 " time=%08" PRIx32 " release=%08" PRIx32 " options=%08" PRIx32 " commit=%08" PRIx32, all[0],
                  all[1], all[2], all[3], all[4]);
    return registers + (" text=" + in_one_word(image.value->text));
}

std::string sensor_findings::temperatures() const {
    const std::lock_guard<std::mutex> lock(mutex);
    std::string result = chip.is_fresh() ? "radio chip " + text("%.1f C", *chip.value) : "";
    if (fpga.is_fresh())
        result += (result.empty() ? "FPGA " : ", FPGA ") + text("%.1f C", fpga.value->temperature.now);
    return result;
}

/* ------------------------------------------------------------ the thread ------------------------------------------------------------ */

sensor_watch::sensor_watch(access_to_radio with, listener say, listener complain, std::shared_ptr<sensor_findings> into)
    : radio(std::move(with)), tell(std::move(say)), tell_problem(std::move(complain)), found(std::move(into)) {
    thread = std::thread([this] { work(); });
}

sensor_watch::~sensor_watch() {
    {
        const std::lock_guard<std::mutex> lock(mutex);
        ends = true;
    }
    wake.notify_all();
    thread.join();
}

void sensor_watch::pause() {
    std::unique_lock<std::mutex> lock(mutex);
    paused = true;
    wake.wait(lock, [this] { return !busy; });
}

void sensor_watch::go_on(bool opened_again) {
    {
        const std::lock_guard<std::mutex> lock(mutex);
        paused = false;
        anew |= opened_again;
    }
    wake.notify_all();
}

/* For so long, but not after the end */
void sensor_watch::rest(milliseconds time) {
    std::unique_lock<std::mutex> lock(mutex);
    if (wake.wait_for(lock, time, [this] { return ends || anew; }))
        throw given_up();
}

/* One access to the radio, when that is allowed */
template <typename Function>
auto sensor_watch::use(Function function) {
    struct user {
        sensor_watch &own;
        explicit user(sensor_watch &watch) : own(watch) {
            std::unique_lock<std::mutex> lock(own.mutex);
            own.wake.wait(lock, [this] { return own.ends || !own.paused; });
            if (own.ends || own.anew)
                throw given_up();
            own.busy = true;
        }
        ~user() {
            {
                const std::lock_guard<std::mutex> lock(own.mutex);
                own.busy = false;
            }
            own.wake.notify_all();
        }
    } const now(*this);
    return function();
}

/* One of the three things to know. function returns the new value, or nothing if there is none to read. An error is no reason to end: then the value is not
 * known, and the next round tries it again. It is said once, and not each 5 s */
template <typename Value, typename Function>
void sensor_watch::look(sensor_findings::source<Value> &at, bool &fails, const char *what, Function function) {
    try {
        if (std::optional<Value> value = function()) {
            const std::lock_guard<std::mutex> lock(found->mutex);
            at.value = std::move(value);
            at.at = steady_clock::now();
        }
        fails = false;
    } catch (const std::exception &problem) {
        {
            const std::lock_guard<std::mutex> lock(found->mutex);
            at.value.reset();
        }
        if (!std::exchange(fails, true))
            tell_problem(std::string("it is not known now ") + what + ": " + problem.what());
    }
}

/* Looks for it once. Only this thread writes, so it can read without the mutex */
template <typename Value>
bool sensor_watch::is_there(sensor_findings::source<Value> &at, const std::function<bool()> &find) {
    if (!at.there) {
        const bool result = find();
        const std::lock_guard<std::mutex> lock(found->mutex);
        at.there = result;
    }
    return *at.there;
}

/* An FPGA without the block answers with 0 there */
bool sensor_watch::has_block(uint32_t base, uint32_t name) {
    const uint64_t first = use([&] { return radio.has_registers() ? radio.read(base) : 0; });
    return first >> 32 == name && (first >> 16 & 0xFFFF) == major;
}

double sensor_watch::read_chip() {
    const double result = use(radio.temperature);
    if (!is_temperature(result))
        throw std::runtime_error("it says " + text("%.1f C", result));
    return result;
}

uint32_t sensor_watch::read_count() {
    counted = steady_clock::now();
    return static_cast<uint32_t>(use([this] { return radio.read(sensors::COUNT); }));
}

sensor_findings::fpga_values sensor_watch::read_fpga() {
    const auto passed = std::chrono::duration_cast<milliseconds>(steady_clock::now() - counted);
    if (passed < sensors::enough)
        rest(sensors::enough - passed);
    const uint32_t before = std::exchange(count, read_count());
    if (!count || count == before) /* 0: there was none yet */
        throw std::runtime_error("they have measured nothing new");
    /* In this order, so that the first one is never beyond the others */
    const uint64_t now = use([this] { return radio.read(sensors::NOW); }), highest = use([this] { return radio.read(sensors::HIGHEST); }),
                   lowest = use([this] { return radio.read(sensors::LOWEST); });
    const auto degrees = [](uint64_t all) {
        const double result = part(all, 0) * 503.975 - 273.15;
        return is_temperature(result) ? result : NAN;
    };
    const auto volts = [&](unsigned number) {
        return sensor_findings::measured{3 * part(now, number), 3 * part(lowest, number), 3 * part(highest, number)};
    };
    const sensor_findings::fpga_values result{{degrees(now), degrees(lowest), degrees(highest)}, volts(1), volts(2), volts(3)};
    if (std::isnan(result.temperature.now)) { /* One ADC measures all of it, so the voltages are not right either */
        char what[64];
        std::snprintf(what, sizeof what, "%016" PRIx64 " is no measurement", now);
        throw std::runtime_error(what);
    }
    return result;
}

uint32_t sensor_watch::word(uint32_t number) {
    bool asked = false;     /* and only the answer is missing: to ask again would not make it faster */
    for (int tries = 0; tries < 5; tries++) {
        rest(version::pause);
        const uint64_t answer = use([&] { return asked ? radio.read(version::ANSWER) : radio.ask(version::WORD, number, version::ANSWER); });
        asked = (answer >> 32 & (version::words - 1)) == number;
        if (asked && answer >> 63)
            return static_cast<uint32_t>(answer);
    }
    throw std::runtime_error("it does not give word " + std::to_string(number));
}

sensor_findings::version_words sensor_watch::read_image() {
    sensor_findings::version_words result{};
    for (uint32_t n = 0; n < std::size(result.registers); n++)
        result.registers[n] = word(n);
    for (uint32_t n = version::text; n < version::words && result.text.find('\0') == std::string::npos; n++)
        for (uint32_t four = word(n), k = 0; k < 4; k++)
            result.text += static_cast<char>(four >> 8 * k);
    result.text.erase(std::min(result.text.find('\0'), result.text.size()));

    /* The first line, for the screen */
    std::string line = result.text.substr(0, std::min<size_t>(result.text.find('\n'), 200));
    std::replace_if(line.begin(), line.end(), [](unsigned char byte) { return byte < ' ' || byte >= 0x7F; }, '?');
    const uint32_t date = result.registers[0], time = result.registers[1], month = date & 0xF, day = date >> 8 & 0x1F;
    if (line.empty()) {
        line = "it does not say which version it is";
    } else if (month >= 1 && month <= 12 && day) {
        char made[64];
        std::snprintf(made, sizeof made, ", made %04u-%02u-%02u %02u:%02u UTC", date >> 16, month, day, time >> 16 & 0x1F, time >> 8 & 0x3F);
        line += made;
    }
    if (line != said) /* The radio can have been opened again */
        tell("image of the FPGA: " + line);
    said = line;
    return result;
}

void sensor_watch::look_at_all() {
    look(found->image, image_fails, "which version of its image the FPGA of the radio has", [this]() -> std::optional<sensor_findings::version_words> {
        if (found->image.value || !is_there(found->image, [this] { return has_block(version::base, version::name); }))
            return std::nullopt;
        return read_image();
    });
    look(found->chip, chip_fails, "how warm the radio chip is", [this]() -> std::optional<double> {
        if (!is_there(found->chip, [this] { return use(radio.has_temperature); }))
            return std::nullopt;
        return read_chip();
    });
    look(found->fpga, fpga_fails, "what the sensors in the FPGA of the radio say", [this]() -> std::optional<sensor_findings::fpga_values> {
        const auto find = [this] {
            if (!has_block(sensors::base, sensors::name))
                return false;
            count = read_count();
            return true;
        };
        if (!is_there(found->fpga, find))
            return std::nullopt;
        return read_fpga();
    });
}

void sensor_watch::work() {
    const sched_param ordinary = {};    /* It would have the priority of the samples */
    pthread_setschedparam(pthread_self(), SCHED_OTHER, &ordinary);
    for (auto next = steady_clock::now();; next += period) {
        {
            std::unique_lock<std::mutex> lock(mutex);
            wake.wait_until(lock, next, [this] { return ends || anew; });
            if (ends)
                return;
            if (std::exchange(anew, false)) {
                const std::lock_guard<std::mutex> also(found->mutex);
                found->chip = {};
                found->fpga = {};
                found->image = {};
                found->opened++;
            }
        }
        next = steady_clock::now();
        try {
            look_at_all();
        } catch (const given_up &) { /* The loop finds out why */
        }
    }
}
