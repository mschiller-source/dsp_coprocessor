/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * The registers 96 to 127 of a radio with ip/clock_correction in its FPGA, for uhd_1_0.cpp: as the document of the block describes them, with all
 * that it refuses. The numbers of samples and of clocks are right to the last bit. Samples are not in it.
 *
 *     STAND_IN_CLOCK    "-0.0213 0.25 40 shift 30,60 lost 0": the oscillator is 0.0213 ppm too slow, and 0.25 seconds pass each time that the program
 *                       asks for the state, which is register 113. While the correction is off, nobody does that, and then they pass each time that
 *                       it asks how long the seconds of GPS were. So a test does not take as long as with a radio. With 0 instead, the time goes
 *                       on as on the clock of the computer. Behind it is what happens after how many of these seconds, in this order:
 *                       error: from now on the oscillator is wrong by so many ppm
 *                       shift: the next pulse of the GPS receiver comes so many us too late
 *                       lost, found: there are no pulses any more, and there are some again
 *                       slow: the next APPLY needs so many questions
 *                       refuse, busy: the next APPLY is refused, as if its step was not allowed, or as if another one was still waiting
 *                       ignore: the next APPLY does not get to the radio
 *                       unsure: the radio gets the next APPLY, but the program gets no answer. A line says which step that was
 *                       start, apply: somebody else starts the path again, or changes the step to so many ppm
 *                       fifo, saturated: this bit of the state gets set. After the first one there are no samples any more
 *                       hang: the next access to a register takes so many ms
 *                       gone: the next so many accesses to a register get no answer
 */
#ifndef STAND_IN_CLOCK_CORRECTION_HPP
#define STAND_IN_CLOCK_CORRECTION_HPP

#include <chrono>
#include <cstdint>
#include <string>
#include <utility>

__extension__ typedef __int128 wide_number;

class clock_registers {
public:
    bool there = true;          /* the correction. The channelizer always is */
    uint32_t minor = 1;         /* its version is 1.this. 1.0 knows nothing of power saving, */
    bool can_save_power = true; /* and a later one can be made without it. Then it says so, and refuses it */
    double raw_rate = 61.44e6;  /* of the radio, by its own clock */

    /* What STAND_IN_CLOCK says. Whether it says anything */
    bool set(const char *text);
    /* As a program leaves it that was killed: with power saving, and corrected or not */
    void leave_on(bool corrected);
    void write(uint32_t number, uint32_t value);
    uint64_t read(uint32_t number);
    /* The register of the oscillator monitor: good seconds, and periods of 100 MHz in them */
    uint64_t measured();
    /* The radio chip goes off and on, and comes back with samples of full scale, as the real one does */
    void stream_opens() { saturated |= correction_on; }
    /* Somebody takes samples. The number of the first one, if the correction is on: each stream begins a block later than the one before */
    uint64_t run(bool on);
    bool corrects() const { return correction_on; }
    bool has_stopped() const { return overflown; }
    uint32_t number_of_starts() const { return starts; }
    /* Before each access. ms that it takes, or -1 if there is no answer */
    int delay();
    /* After it: whether the answer gets lost */
    bool loses_answer() { return std::exchange(no_answer, false); }

private:
    static constexpr uint64_t one = uint64_t{1} << 56, period = 7680, before = 17;

    bool channelizer_on = false, correction_on = false, saves_power = false, runs = false;
    uint32_t lower[3] = {};
    uint64_t oscillators[3] = {}, waiting = 0;
    bool pending = false, refused_step = false, overflown = false, saturated = false, refused_switch = false, snapshot_waits = false, refused_apply = false;
    uint16_t starts = 65534;
    uint32_t changes = 0, streams = 0;
    int questions = 0;                      /* until the APPLY happens */
    uint64_t asked = one, step = one, first = 0;
    uint64_t in_force = one;                /* for the next start: the step of the last APPLY, or when it was switched on */
    wide_number position = 0;                      /* of the corrected sample `first`, times 2^56 */
    uint64_t snapshot[3] = {};              /* S, N, T */
    uint64_t pulse_raw = 0, pulse_clock = 0;
    uint32_t pulses = 4294967290u;

    /* Seconds, and periods of the oscillator of 40 MHz since the FPGA was loaded */
    long double now = 0.6L, cycles = 123456789.3L, start_cycles = 0, next_pulse = 1, shift = 0;
    double ppm = 0, pace = 0;
    std::chrono::steady_clock::time_point asked_at;
    bool has_pulses = true, seen = false;
    uint64_t last_pulse = 0;                /* in periods of 100 MHz */
    uint16_t good_seconds = 0xFFF8;
    uint64_t periods = 0xFFFF00000000;

    std::string events;
    int slow = 0, hang = 0, gone = 0;
    bool refuse = false, busy = false, ignore = false, unsure = false, no_answer = false;

    static bool allowed(uint64_t value);
    static uint64_t step_for(double error);
    uint64_t raw_sample(long double at) const;
    uint64_t corrected_sample() const;
    uint64_t state() const;
    void start();
    void begin();
    void change(uint64_t to);
    void apply();
    void pass();
    void pulse(long double at);
    void happen();
};

#endif
