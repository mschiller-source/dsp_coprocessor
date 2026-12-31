/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See clock_correction_1_0.hpp
 */
#include "clock_correction_1_0.hpp"

#include <cinttypes>
#include <cmath>
#include <cstdio>
#include <cstring>

namespace {
constexpr long double oscillator = 40e6L;
constexpr long double good = 200e-6L;       /* A second that is wrong by more does not count for the oscillator monitor */
}

bool clock_registers::set(const char *text) {
    int length = 0;
    if (std::sscanf(text, "%lf %lf %n", &ppm, &pace, &length) != 2)
        return false;
    events = text + length;
    asked_at = std::chrono::steady_clock::now();
    return true;
}

void clock_registers::leave_on(bool corrected) {
    waiting = step_for(-0.5);
    in_force = corrected ? waiting : one;
    correction_on = corrected;
    saves_power = channelizer_on = true;
    start();
}

/* |value - 2^56| <= floor(2^56 * 50e-6) */
bool clock_registers::allowed(uint64_t value) {
    const wide_number difference = static_cast<wide_number>(value) - static_cast<wide_number>(one);
    return (difference < 0 ? -difference : difference) <= static_cast<wide_number>(one) * 50 / 1000000;
}

uint64_t clock_registers::step_for(double error) {
    return one + static_cast<uint64_t>(std::llroundl(static_cast<long double>(error) * 1e-6L * 0x1p56L));
}

uint64_t clock_registers::raw_sample(long double at) const {
    return channelizer_on ? static_cast<uint64_t>((at - start_cycles) * static_cast<long double>(raw_rate) / oscillator) : 0;
}

uint64_t clock_registers::corrected_sample() const {
    const wide_number raw = static_cast<wide_number>(raw_sample(cycles)) << 56;
    return raw < position ? first : first + static_cast<uint64_t>((raw - position) / static_cast<wide_number>(step));
}

void clock_registers::start() {
    starts++;
    start_cycles = cycles;
    pending = overflown = false;
    begin();
}

/* What the registers show from a start on, or already before it */
void clock_registers::begin() {
    changes = 0;
    first = 0;
    step = in_force;
    position = correction_on ? static_cast<wide_number>(before) << 56 : 0;
}

/* At the last multiple of 7680 samples */
void clock_registers::change(uint64_t to) {
    uint64_t at = corrected_sample() / period * period;
    if (at <= first)
        at = first + period;
    position += static_cast<wide_number>(at - first) * static_cast<wide_number>(step);
    first = at;
    step = in_force = to;
    changes++;
}

void clock_registers::apply() {
    if (!correction_on)
        return;
    if (!channelizer_on) { /* At once, for the next start */
        refused_step |= !allowed(waiting);
        if (allowed(waiting)) {
            in_force = waiting;
            begin();
        }
        return;
    }
    no_answer = std::exchange(unsure, false);
    if (ignore) {
        ignore = false;
    } else if (pending || busy) {
        refused_apply = true;
        busy = false;
    } else if (!allowed(waiting) || refuse) {
        refused_step = true;
        refuse = false;
    } else {
        pending = true;
        asked = in_force = waiting;
        if (no_answer) {
            std::printf("stand-in for UHD: step %014" PRIx64 " without an answer\n", waiting);
            std::fflush(stdout);
        }
        questions = slow ? slow : 1;
        slow = 0;
    }
}

uint64_t clock_registers::state() const {
    return uint64_t{changes} << 32 | uint64_t{starts} << 16 | uint64_t{minor && can_save_power} << 9 | uint64_t{saves_power} << 8 | uint64_t{refused_apply} << 7 |
           uint64_t{snapshot_waits} << 6 | uint64_t{refused_switch} << 5 | uint64_t{saturated} << 4 | uint64_t{overflown} << 3 | uint64_t{refused_step} << 2 |
           uint64_t{pending} << 1 | uint64_t{correction_on};
}

void clock_registers::write(uint32_t number, uint32_t value) {
    switch (number) {
    case 96: {
        const bool begins = (value & 1) && !channelizer_on;
        channelizer_on = value & 1;
        pending &= channelizer_on;
        if (begins)
            start();
        break;
    }
    case 98: case 100: case 102:
        lower[(number - 98) / 2] = value;
        break;
    case 99: case 101: case 103:
        oscillators[(number - 99) / 2] = uint64_t{value & 0xFFFF} << 32 | lower[(number - 99) / 2];
        break;
    default:
        break;
    }
    if (!there)
        return;
    switch (number) {
    case 112: { /* Both together, or none */
        const bool corrects = value & 1, saves = minor && (value & 2);
        const bool good = !corrects || allowed(waiting), possible = can_save_power || !saves; /* It can always be switched off */
        if (corrects == correction_on && saves == saves_power)
            break;
        refused_switch |= runs || !possible;
        refused_step |= !good;
        if (runs || !good || !possible)
            break;
        if (corrects != correction_on)
            std::printf("stand-in for UHD: correction %s\n", corrects ? "on" : "off");
        if (saves != saves_power)
            std::printf("stand-in for UHD: power saving %s\n", saves ? "on" : "off");
        correction_on = corrects;
        saves_power = saves;
        in_force = correction_on ? waiting : one;
        if (channelizer_on)
            start();
        else
            begin();
        break;
    }
    case 113:
        waiting = (waiting & 0xFFFFFFFF00000000) | value;
        break;
    case 114:
        waiting = (waiting & 0xFFFFFFFF) | uint64_t{value} << 32;
        break;
    case 115:
        apply();
        break;
    case 116:
        snapshot[0] = correction_on ? corrected_sample() : raw_sample(cycles);
        snapshot[1] = raw_sample(cycles);
        snapshot[2] = static_cast<uint64_t>(cycles);
        snapshot_waits = true;
        break;
    case 117:
        refused_step = saturated = refused_switch = refused_apply = false;
        break;
    default:
        break;
    }
}

uint64_t clock_registers::read(uint32_t number) {
    switch (number) {
    case 96: return uint64_t{0x4348414E} << 32 | 1 << 16 | there;
    case 97: return uint64_t{channelizer_on} | 2 << 8; /* band 1 is always too large */
    case 98: case 100: case 102: return oscillators[(number - 98) / 2];
    case 104: return uint64_t{7680} << 32 | 3840;
    default: break;
    }
    if (!there)
        return 0;
    switch (number) {
    case 112: return uint64_t{0x434C4B43} << 32 | 1 << 16 | minor;
    case 113: {
        const uint64_t result = state();
        pass();
        return result;
    }
    case 114: return step;
    case 115: return first;
    case 116: return static_cast<uint64_t>(position >> 56);
    case 117: return static_cast<uint64_t>(position) & (one - 1);
    case 118: case 119: case 120: return snapshot[number - 118];
    case 121: return pulse_raw;
    case 122: return pulse_clock / 5;
    case 123: return pulse_clock % 5 << 32 | pulses;
    default: return 0;
    }
}

uint64_t clock_registers::measured() {
    if (!correction_on)
        pass();
    return uint64_t{good_seconds} << 48 | (periods & 0xFFFFFFFFFFFF);
}

uint64_t clock_registers::run(bool on) {
    runs = on;
    streams += on;
    return (corrected_sample() / period + streams) * period;
}

int clock_registers::delay() {
    if (gone) {
        gone--;
        return -1;
    }
    const int result = hang;
    hang = 0;
    return result;
}

/* Some time, between two questions for the state */
void clock_registers::pass() {
    const auto before_this = std::exchange(asked_at, std::chrono::steady_clock::now());
    const long double passed = pace > 0 ? static_cast<long double>(pace) : std::chrono::duration<long double>(asked_at - before_this).count();
    const long double end = now + passed, rate = oscillator * (1 + static_cast<long double>(ppm) * 1e-6L);
    for (; next_pulse + shift <= end; next_pulse++) {
        if (has_pulses)
            pulse(cycles + (next_pulse + shift - now) * rate);
        shift = 0;
    }
    cycles += (end - now) * rate;
    now = end;
    snapshot_waits = false;
    if (pending && --questions <= 0) {
        pending = false;
        change(asked);
    }
    happen();
}

void clock_registers::pulse(long double at) {
    pulses++;
    pulse_clock = static_cast<uint64_t>(at * 5);
    pulse_raw = raw_sample(at);
    const auto counted = static_cast<uint64_t>(at * 2.5L);
    const uint64_t second = counted - last_pulse;
    if (seen && std::fabs(static_cast<long double>(second) / 100e6L - 1) <= good) {
        good_seconds++;
        periods += second;
    }
    last_pulse = counted;
    seen = true;
}

void clock_registers::happen() {
    char kind[16];
    double second, value;
    int length = 0;
    while (std::sscanf(events.c_str(), "%lf %15[a-z] %lf%n", &second, kind, &value, &length) == 3 && now >= static_cast<long double>(second)) {
        const auto is = [&](const char *name) { return !std::strcmp(kind, name); };
        const int number = static_cast<int>(value);
        if (is("error"))
            ppm = value;
        else if (is("shift"))
            shift = static_cast<long double>(value) * 1e-6L;
        else if (is("lost") || is("found"))
            has_pulses = is("found");
        else if (is("slow"))
            slow = number;
        else if (is("start"))
            start();
        else if (is("apply"))
            change(step_for(value));
        else if (is("hang"))
            hang = number;
        else if (is("gone"))
            gone = number;
        refuse |= is("refuse");
        busy |= is("busy");
        ignore |= is("ignore");
        unsure |= is("unsure");
        overflown |= is("fifo");
        saturated |= is("saturated");
        std::printf("stand-in for UHD: %s at %.1f s\n", kind, static_cast<double>(now));
        std::fflush(stdout);
        events.erase(0, static_cast<size_t>(length) + (events[static_cast<size_t>(length)] == ','));
    }
}
