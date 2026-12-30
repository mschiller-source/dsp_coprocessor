/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * The temperature of the radio chip, the temperature and the voltages of the FPGA of the radio, and which version of its image that is. This is about the
 * registers of ip/fpga_sensors and ip/fpga_version_registers, which are only in newer images. What a radio does not have is not asked for again.
 *
 * All of it is read in a thread of its own, about every 5 s, because nobody should wait for USB. Nothing here knows UHD.
 */
#ifndef SENSORS_1_0_HPP
#define SENSORS_1_0_HPP

#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <thread>

/* What was found, for other threads at any time. None of these waits for the radio. It can live longer than the sensor_watch */
class sensor_findings {
public:
    /* The answers of the control socket to `sensors` and `version`: README.md describes them */
    std::string sensors() const;
    std::string version() const;
    /* For the line about the state. Nothing if none is known */
    std::string temperatures() const;

private:
    friend class sensor_watch;
    using clock = std::chrono::steady_clock;

    struct measured {
        double now = NAN, lowest = NAN, highest = NAN;      /* NAN: not known */
    };
    struct fpga_values {
        measured temperature, vccint, vccaux, vccbram;      /* degrees Celsius, and V */
    };
    struct version_words {
        uint32_t registers[5];      /* date, time, release, options and commit of ip/axil_fpga_version */
        std::string text;
    };
    template <typename Value>
    struct source {
        std::optional<bool> there;      /* Whether this radio has it. Nothing as long as nobody knows */
        std::optional<Value> value;     /* if it is known */
        clock::time_point at;
        double age() const { return std::chrono::duration<double>(clock::now() - at).count(); }
        bool is_fresh() const { return value && age() < 30; }
    };

    mutable std::mutex mutex;           /* for all below. Nobody has it while something takes time */
    source<double> chip;                /* degrees Celsius */
    source<fpga_values> fpga;
    source<version_words> image;
    uint64_t opened = 1;                /* how often the radio was opened */
};

class sensor_watch {
public:
    /* The radio. All of these are only called by the thread of this class, and can throw */
    struct access_to_radio {
        std::function<bool()> has_temperature, has_registers;
        std::function<double()> temperature;                                /* of the radio chip, in degrees Celsius */
        std::function<uint64_t(uint32_t)> read;                             /* a register */
        std::function<uint64_t(uint32_t, uint32_t, uint32_t)> ask;          /* writes to a register, and reads another one before anybody else uses them */
    };
    /* say and complain: for a line on the screen, and for one about a problem. They must not wait for anybody who reads it, or the end of the program would too */
    using listener = std::function<void(const std::string &)>;
    sensor_watch(access_to_radio with, listener say, listener complain, std::shared_ptr<sensor_findings> into);
    /* Waits for the end of one access at most, as pause() */
    ~sensor_watch();
    sensor_watch(const sensor_watch &) = delete;
    sensor_watch &operator=(const sensor_watch &) = delete;

    /* When this returns, nothing here uses the radio until go_on(). That has to be so while the radio gets other settings: its clock stops then and can have
     * short pulses, and those can change what is in a block RAM that is enabled (UG473 of AMD). The one with the version is, when somebody asks for a word.
     * And while the radio is opened again, there is none. If that fails, go_on() must not be called */
    void pause();
    /* opened_again: there can be another image in the FPGA now */
    void go_on(bool opened_again);

private:
    struct given_up {};                 /* The program ends, or the radio was opened again: what was read before does not count */

    const access_to_radio radio;
    const listener tell, tell_problem;
    const std::shared_ptr<sensor_findings> found;
    std::thread thread;

    std::mutex mutex;                   /* for these. Nobody has it while the radio takes its time */
    std::condition_variable wake;
    bool ends = false, paused = false, busy = false, anew = false;

    /* Only for the thread */
    uint32_t count = 0;                 /* of the measurements in the FPGA, when it was read the last time, */
    std::chrono::steady_clock::time_point counted;      /* and when that was */
    bool chip_fails = false, fpga_fails = false, image_fails = false;
    std::string said;                   /* about the version */

    void work();
    void look_at_all();
    void rest(std::chrono::milliseconds time);
    template <typename Function>
    auto use(Function function);
    template <typename Value, typename Function>
    void look(sensor_findings::source<Value> &at, bool &fails, const char *what, Function function);
    template <typename Value>
    bool is_there(sensor_findings::source<Value> &at, const std::function<bool()> &find);
    bool has_block(uint32_t base, uint32_t name);
    uint32_t word(uint32_t number);
    double read_chip();
    uint32_t read_count();
    sensor_findings::fpga_values read_fpga();
    sensor_findings::version_words read_image();
};

#endif
