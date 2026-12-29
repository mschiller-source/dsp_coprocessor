/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Which satellites the GPS receiver on the board of the radio hears, and which it uses. It is a u-blox M10, and the FPGA has told it to send only its
 * position and the time (GGA and RMC). So this asks for the satellites every 2 s, with the message UBX-NAV-SAT of u-blox, and makes the usual sentences
 * of NMEA out of the answer: GSV with all satellites, and GSA with those that are used.
 *
 * The registers for that are described in docs/registers.md of the project with that FPGA. The rules for the numbers are at satellite_sentences().
 */
#ifndef SATELLITES_1_0_HPP
#define SATELLITES_1_0_HPP

#include <chrono>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <string>
#include <utility>
#include <vector>

/* The payload of UBX-NAV-SAT as sentences of NMEA 0183, version 4.11, with "\n" behind each:
 *
 *     $GPGSV,1,1,03,05,67,120,45,13,30,045,38,14,05,310,,1*58     how many sentences, which one this is, and the satellites of the system. Then for each
 *                                                                one its number, elevation, azimuth and C/N0 (nothing if it is not tracked), and at
 *                                                                the end the ID of the signal
 *     $GNGSA,A,3,05,13,,,,,,,,,,,,,,1*18                         the numbers of the satellites that are used, no DOPs, and the ID of the system
 *
 * GSA is there for each system that is in GSV, also if none of its satellites are used. If the receiver knows no satellite at all, there is only
 * $GPGSV,1,1,00,1, so that a reader does not take the old ones for new. */
std::string satellite_sentences(const std::vector<uint8_t> &payload);

class satellite_watch {
public:
    using reader = std::function<uint64_t(uint32_t)>;           /* of a register of the radio */
    using writer = std::function<void(uint32_t, uint32_t)>;
    satellite_watch(reader read_register, writer write_register) : read(std::move(read_register)), write(std::move(write_register)) {}

    /* The next byte from the receiver. When it was the last one of an answer: the sentences for it */
    std::string take(uint8_t next);
    /* Asks when it is time, and if that is safe. To call all the time, in the thread that takes the bytes. received: how many there were, modulo 2^32 */
    void look_after(std::chrono::steady_clock::time_point now, uint32_t received);
    /* The FPGA does not send to the receiver any more. For the end */
    void release() noexcept;

private:
    const reader read;
    const writer write;
    std::vector<uint8_t> frame;     /* what may be the beginning of an answer */
    bool begun = false, sends = false;
    uint32_t control = 0;           /* the register as it was */
    uint32_t edges_before = 0, received_before = 0;
    std::chrono::steady_clock::time_point next;

    uint32_t count_edges() const;
    bool is_safe(uint32_t edges, uint32_t received) const;
};

#endif
