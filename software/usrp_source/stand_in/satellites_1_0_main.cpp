/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * satellites_1_0.cpp alone, for a test of it: the bytes of a GPS receiver come from the standard input, and the sentences about its satellites go to the
 * standard output
 */
#include <cstdio>

#include "../satellites_1_0.hpp"

int main() {
    satellite_watch sky([](uint32_t) { return uint64_t{0}; }, [](uint32_t, uint32_t) {});
    for (int next; (next = std::getchar()) != EOF;)
        std::fputs(sky.take(static_cast<uint8_t>(next)).c_str(), stdout);
    return 0;
}
