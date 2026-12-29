/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * The other direction of the GPS receiver on the board, for uhd_1_0.cpp: the registers 0, 2, 5, 6, 7 and 10 of the FPGA, over which a program can send
 * something to it, and what the receiver answers. Its sentences are not in here. The edges on its pin are nearly at the end of what the FPGA can count, as
 * after some weeks, and stay there.
 *
 *     STAND_IN_SATELLITES  a file with the payload of UBX-NAV-SAT. When the program asks for it, the answer comes as soon as a sentence has ended. Without the
 *                          file the receiver does not answer. "damaged FILE": every other answer has a wrong byte, from the first one on. "short FILE": the
 *                          first answer ends in the middle, and the sentences go on
 *     STAND_IN_PIN         who else is on the pin that the FPGA would send on. unknown: the FPGA has not reached the receiver there. moves: somebody else
 *                          drives it. low: it is low, as if somebody did. full: its counter is at its end, so nobody can know. If nothing is given, only the
 *                          input of the receiver is there
 *
 * It says "a wrong pin" if the program sends on the pin although it should not, "a question" for each one that it has understood, and "a wrong question" for
 * anything else that it gets.
 */
#ifndef STAND_IN_GPS_MODULE_HPP
#define STAND_IN_GPS_MODULE_HPP

#include <cstdint>
#include <deque>
#include <string>
#include <vector>

class gps_module {
public:
    void set(const std::string &satellites, const std::string &pin);
    void write(uint32_t number, uint32_t value);
    uint64_t read(uint32_t number);
    /* There are bytes of an answer that come next. Not in the middle of a sentence */
    bool has_answer() const { return !in_sentence && !answer.empty(); }
    unsigned char next();
    /* A byte of the sentences */
    unsigned char passes(unsigned char byte);

private:
    std::string who;
    std::vector<unsigned char> payload, question;
    std::deque<unsigned char> answer;
    bool answers = false, damages = false, cuts = false, in_sentence = false;
    unsigned asked = 0;
    uint32_t control = 2604u << 16 | 1u << 5;   /* The rate, and something about filters that nobody may change */
    uint32_t moved = 7, sent = 0xFFFFF000;      /* edges on the pin to the receiver, and on the one from it */

    static void count(uint32_t &edges, uint32_t more);
};

#endif
