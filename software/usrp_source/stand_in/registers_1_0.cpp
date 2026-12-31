/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * The registers of clock_correction_1_0.cpp alone, for a test of them: "write 112 1" writes one, "read 113" prints one, and "run 1" begins a stream.
 * The program gets what STAND_IN_CLOCK would say as its argument, and what STAND_IN_FPGA would say as a second one: "first" or "wasteful".
 */
#include <cinttypes>
#include <cstdio>
#include <cstring>

#include "clock_correction_1_0.hpp"

int main(int argc, char **argv) {
    clock_registers registers;
    if (argc < 2 || !registers.set(argv[1]))
        return 2;
    registers.minor = argc < 3 || std::strcmp(argv[2], "first");
    registers.can_save_power = argc < 3 || std::strcmp(argv[2], "wasteful");
    char what[8];
    uint32_t number, value = 0;
    while (std::scanf("%7s %" SCNu32, what, &number) == 2) {
        if (!std::strcmp(what, "read")) {
            std::printf("%" PRIu64 "\n", registers.read(number));
            std::fflush(stdout); /* Somebody may wait for it before he goes on */
        } else if (!std::strcmp(what, "run")) {
            registers.run(number);
        } else if (std::scanf("%" SCNu32, &value) == 1) {
            registers.write(number, value);
        }
    }
    return 0;
}
