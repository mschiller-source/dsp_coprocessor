/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See satellites_1_0.hpp
 */
#include "satellites_1_0.hpp"

#include <algorithm>
#include <cstdio>
#include <exception>
#include <iterator>
#include <numeric>

namespace {

/* Registers of the FPGA */
enum : uint32_t { CONTROL = 0, SEND = 2 };                                              /* to write */
enum : uint32_t { EDGES = 5, CONTROL_NOW = 6, LEVELS = 7, CONFIGURED = 10 };            /* to read */
/* CONTROL: the receiver is at pin A14 and not B14; send on the other one; what is written to SEND, and not what UHD would send */
enum : uint32_t { RECEIVES_AT_A = 1, DRIVE = 2, OURS = 4 };
/* CONFIGURED: the receiver has answered the FPGA, with yes or no */
enum : uint32_t { YES = 4, NO = 8 };
constexpr uint32_t full = 0xFFFFFFFF;                   /* of EDGES, for each pin: it stays there */
constexpr uint32_t least_bytes = 50;                    /* in the pause, of a receiver that sends its sentences. There are hundreds */
constexpr auto pause = std::chrono::seconds(2);

/* UBX: two bytes to begin with, class, ID, length, payload, and a checksum of 2 bytes over all but the first two */
constexpr uint8_t first = 0xB5, second = 0x62, navigation = 0x01, satellites = 0x35;
constexpr size_t header = 6, frame_bytes = 8;
constexpr size_t head = 8, entry = 12;                  /* bytes in the payload: before the satellites, and for each one */
constexpr size_t longest = head + 255 * entry;

struct satellite {
    int number;
    int elevation, azimuth;     /* degrees. unknown if the elevation is */
    int strength;               /* dB-Hz, 0 if it is not tracked */
    bool used;
};
constexpr int unknown = -100;

/* The systems in the order of the sentences.
 *
 * Talkers, numbers, and the IDs of systems and signals are those of NMEA 0183 version 4.11, as "NMEA Revealed" of the project gpsd has them
 * (https://gpsd.gitlab.io/gpsd/NMEA.html) and the interface description of u-blox M10 SPG 5.10 (UBX-21035062, "Satellite identifiers", "Signal identifiers"
 * and UBX-NAV-SAT): GPS 1 to 32, SBAS 33 to 64 (its PRN - 87) with the talker of GPS, GLONASS 65 to 96 (its slot + 64), Galileo 1 to 36, BeiDou 1 to 63,
 * QZSS 1 to 10. Satellites without such a number are left out, as GLONASS ones whose slot is not known yet (255).
 *
 * The receiver has only L1. UBX-NAV-SAT does not say if a BeiDou satellite was heard with B1I (1) or B1C (3), so it is 0 there: all signals */
struct satellite_system {
    const char *talker;
    char signal, id;
    struct {
        int system, first, last, shift;     /* of UBX: its number of the system, and of the satellites. shift: from there to the one of NMEA */
    } parts[2];
};
constexpr satellite_system systems[] = {
    {"GP", '1', '1', {{0, 1, 32, 0}, {1, 120, 151, -87}}},
    {"GL", '1', '2', {{6, 1, 32, 64}, {-1, 0, 0, 0}}},
    {"GA", '7', '3', {{2, 1, 36, 0}, {-1, 0, 0, 0}}},
    {"GB", '0', '4', {{3, 1, 63, 0}, {-1, 0, 0, 0}}},
    {"GQ", '1', '5', {{5, 1, 10, 0}, {-1, 0, 0, 0}}},
};

/* The two bytes at the end of an UBX message: over all that is between the first two bytes and them */
uint16_t checksum(const uint8_t *bytes, size_t count) {
    uint8_t a = 0, b = 0;
    for (size_t n = 0; n < count; n++) {
        a = static_cast<uint8_t>(a + bytes[n]);
        b = static_cast<uint8_t>(b + a);
    }
    return static_cast<uint16_t>(a | b << 8);
}

template <typename... Values>
std::string text(const char *format, Values... values) {
    char result[128];
    std::snprintf(result, sizeof result, format, values...);
    return result;
}

std::string sentence(const std::string &content) {
    const int sum = std::accumulate(content.begin(), content.end(), 0, [](int before, char next) { return before ^ static_cast<unsigned char>(next); });
    return "$" + content + text("*%02X\n", static_cast<unsigned>(sum));
}

/* Those that the receiver tracks, and those that are above the horizon, by their numbers */
std::vector<satellite> satellites_of(const satellite_system &system, const std::vector<uint8_t> &payload) {
    std::vector<satellite> result;
    for (size_t at = head; at + entry <= payload.size(); at += entry) {
        const uint8_t *from = &payload[at];
        for (const auto &part : system.parts) {
            if (from[0] != part.system || from[1] < part.first || from[1] > part.last)
                continue;
            const int elevation = static_cast<int8_t>(from[3]), azimuth = static_cast<int16_t>(from[4] | from[5] << 8);
            const bool known = elevation >= -90 && elevation <= 90;     /* That is how it says that it does not know it */
            if (from[2] || (known && elevation >= 0))
                result.push_back({from[1] + part.shift, known ? std::max(elevation, 0) : unknown, (azimuth % 360 + 360) % 360, std::min<int>(from[2], 99),
                                  (from[8] & 8) != 0});
        }
    }
    std::sort(result.begin(), result.end(), [](const satellite &a, const satellite &b) { return a.number < b.number; });
    return result;
}

}  // namespace

std::string satellite_sentences(const std::vector<uint8_t> &payload) {
    constexpr size_t in_view = 4, in_use = 12;      /* satellites in a sentence */
    std::string view, use;
    std::vector<int> numbers[std::size(systems)];
    size_t used = 0;
    for (size_t n = 0; n < std::size(systems); n++) {
        const satellite_system &system = systems[n];
        const std::vector<satellite> all = satellites_of(system, payload);
        const size_t sentences = (all.size() + in_view - 1) / in_view;
        for (size_t number = 0; number < sentences; number++) {
            std::string line = system.talker + text("GSV,%zu,%zu,%02zu", sentences, number + 1, all.size());
            for (size_t k = number * in_view; k < std::min(all.size(), (number + 1) * in_view); k++) {
                line += text(",%02d,", all[k].number) + (all[k].elevation == unknown ? "," : text("%02d,%03d", all[k].elevation, all[k].azimuth)) + ",";
                line += all[k].strength ? text("%02d", all[k].strength) : "";
            }
            view += sentence(line + "," + system.signal);
        }
        for (const satellite &one : all)
            if (one.used)
                numbers[n].push_back(one.number);
        used += numbers[n].size();
        if (all.empty())
            continue;
        numbers[n].resize(std::max<size_t>((numbers[n].size() + in_use - 1) / in_use, 1) * in_use); /* 0 is an empty place */
    }
    /* 1 is no position, 2 one without the height, and 3 one with it. The message does not say it, but how many are used does */
    const char mode = used > 3 ? '3' : used ? '2' : '1';
    for (size_t n = 0; n < std::size(systems); n++) {
        for (size_t k = 0; k < numbers[n].size(); k += in_use) {
            std::string line = std::string("GNGSA,A,") + mode;
            for (size_t place = k; place < k + in_use; place++)
                line += numbers[n][place] ? text(",%02d", numbers[n][place]) : ",";
            use += sentence(line + ",,,," + systems[n].id);
        }
    }
    return view.empty() ? sentence("GPGSV,1,1,00,1") : view + use;
}

std::string satellite_watch::take(uint8_t next_byte) {
    std::string result;
    frame.push_back(next_byte);
    /* Mostly these are sentences, which begin with none of this. After a wrong checksum the next message may begin inside of what was taken for one */
    const auto drop = [this](size_t count) { frame.erase(frame.begin(), frame.begin() + static_cast<ptrdiff_t>(count)); };
    while (!frame.empty()) {
        if (frame[0] != first || (frame.size() > 1 && frame[1] != second)) {
            drop(1);
            continue;
        }
        if (frame.size() < header)
            break;
        const size_t length = static_cast<size_t>(frame[4] | frame[5] << 8);
        if (length > longest) {
            drop(1);
            continue;
        }
        if (frame.size() < length + frame_bytes)
            break;
        if (checksum(&frame[2], length + 4) != (frame[length + 6] | frame[length + 7] << 8)) {
            drop(1);
            continue;
        }
        if (frame[2] == navigation && frame[3] == satellites && length >= head)
            result += satellite_sentences({frame.begin() + header, frame.begin() + header + static_cast<ptrdiff_t>(length)});
        drop(length + frame_bytes);
    }
    return result;
}

/* On the pin that we would send on */
uint32_t satellite_watch::count_edges() const {
    const uint64_t both = read(EDGES);      /* A14 in the upper half */
    return static_cast<uint32_t>(control & RECEIVES_AT_A ? both : both >> 32);
}

/* If two drive the same pin, one of them may break. So the FPGA only sends on it if it has already reached the receiver there, if the receiver sends on the
 * other pin, and if nothing has moved on this one since the last time and it is high, as an input is that nobody drives. The receiver has only one pin to
 * send on. Its edges there would be no proof for long: after some weeks their counter is full.
 * As long as the FPGA is not ready with its own message to the receiver, which it sends after a start, both would be on the wire at the same time */
bool satellite_watch::is_safe(uint32_t edges, uint32_t received) const {
    const uint64_t high = control & RECEIVES_AT_A ? 2 : 1;
    return (read(CONFIGURED) & (YES | NO)) && edges == edges_before && edges != full && received - received_before >= least_bytes && (read(LEVELS) & high);
}

void satellite_watch::look_after(std::chrono::steady_clock::time_point now, uint32_t received) {
    if (sends) {        /* The 8 bytes needed 2 ms, and the last time was longer ago */
        write(CONTROL, control);
        sends = false;
        edges_before = count_edges();
        return;
    }
    if (begun && now < next)
        return;
    next = now + pause;
    control = static_cast<uint32_t>(read(CONTROL_NOW)) & ~(DRIVE | OURS);
    const uint32_t edges = count_edges();
    const bool safe = begun && is_safe(edges, received);
    edges_before = edges;
    received_before = received;
    begun = true;
    if (!safe)
        return;
    const uint8_t question[] = {navigation, satellites, 0, 0};
    const uint16_t sum = checksum(question, sizeof question);
    sends = true;       /* also if the register gets it and the answer gets lost */
    write(CONTROL, control | DRIVE | OURS);
    for (const uint8_t next_byte : {first, second, question[0], question[1], question[2], question[3], static_cast<uint8_t>(sum),
                                    static_cast<uint8_t>(sum >> 8)})
        write(SEND, next_byte);
}

void satellite_watch::release() noexcept {
    if (!sends)
        return;
    sends = false;
    try {
        write(CONTROL, control);
    } catch (const std::exception &) { /* The radio does not answer any more. UHD resets the registers when the next program opens it */
    }
}
