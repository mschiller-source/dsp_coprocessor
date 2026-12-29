/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See gps_module_1_0.hpp
 */
#include "gps_module_1_0.hpp"

#include <algorithm>
#include <cstdio>
#include <fstream>
#include <iterator>

void gps_module::count(uint32_t &edges, uint32_t more) {
    edges += std::min(more, 0xFFFFFFFF - edges);
}

void gps_module::set(const std::string &satellites, const std::string &pin) {
    who = pin;
    moved = who == "full" ? 0xFFFFFFFF : moved;
    damages = !satellites.compare(0, 8, "damaged ");
    cuts = !satellites.compare(0, 6, "short ");
    std::ifstream file(satellites.substr(damages ? 8 : cuts ? 6 : 0), std::ios::binary);
    answers = file.good();
    payload.assign(std::istreambuf_iterator<char>(file), std::istreambuf_iterator<char>());
}

void gps_module::write(uint32_t number, uint32_t value) {
    if (number == 0) {
        if ((value | 6) != (control | 6))
            std::puts("stand-in for UHD: the GPS receiver has other settings now");
        control = value;
        if (control & 2 && !who.empty())
            std::puts("stand-in for UHD: a wrong pin");
        return;
    }
    if (number != 2)
        return;
    if ((control & 6) != 6) {
        std::puts("stand-in for UHD: a wrong question");
        return;
    }
    count(moved, 4);
    question.push_back(static_cast<unsigned char>(value));
    if (question.size() < 8)
        return;
    const bool good = question == std::vector<unsigned char>{0xB5, 0x62, 0x01, 0x35, 0, 0, 0x36, 0xA3};
    std::printf("stand-in for UHD: a%s question\n", good ? "" : " wrong");
    std::fflush(stdout);
    question.clear();
    if (!good || !answers)
        return;
    std::vector<unsigned char> message = {0xB5, 0x62, 0x01, 0x35, static_cast<unsigned char>(payload.size()), static_cast<unsigned char>(payload.size() >> 8)};
    message.insert(message.end(), payload.begin(), payload.end());
    unsigned char a = 0, b = 0;
    for (size_t n = 2; n < message.size(); n++) {
        a = static_cast<unsigned char>(a + message[n]);
        b = static_cast<unsigned char>(b + a);
    }
    message.push_back(a);
    message.push_back(b);
    if (damages && asked % 2 == 0)
        message[message.size() / 2] ^= 0x10;
    if (cuts && !asked)
        message.resize(message.size() / 2);
    asked++;
    answer.insert(answer.end(), message.begin(), message.end());
}

uint64_t gps_module::read(uint32_t number) {
    switch (number) {
    case 5:
        count(moved, who == "moves");
        return uint64_t{moved} << 32 | sent;
    case 6:
        return control;
    case 7:
        return who == "low" ? 2 : 3;
    default:
        return who == "unknown" ? 2 : 6;
    }
}

unsigned char gps_module::next() {
    const unsigned char result = answer.front();
    answer.pop_front();
    count(sent, 5);
    return result;
}

unsigned char gps_module::passes(unsigned char byte) {
    in_sentence = byte != '\n';
    count(sent, 5);
    return byte;
}
