/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See fpga_blocks_1_0.hpp
 */
#include "fpga_blocks_1_0.hpp"

#include <cmath>
#include <cstdio>
#include <fstream>
#include <sstream>

void fpga_blocks::set(const char *sensors, const char *versions) {
    char what[16] = "";
    numbers = std::sscanf(sensors, "%lf %lf", &chip, &fpga);
    if (numbers == 2 && std::sscanf(sensors, "%*f %*f %15s %u", what, &most) > 0)
        kind = what;
    std::istringstream all(versions);
    std::string file, next;
    for (unsigned n = 0; n <= opened && std::getline(all, next, ';'); n++)
        file = next;
    opened++;
    answers = !file.compare(0, 5, "late ") ? "late" : !file.compare(0, 5, "deaf ") ? "deaf" : "";
    std::ifstream contents(answers.empty() ? file : file.substr(5));
    words.clear();
    for (uint32_t word; contents >> std::hex >> word;)
        words.push_back(word);
}

/* The number of the word is kept, as in the FPGA. asked: the RAM has not answered yet */
void fpga_blocks::write(uint32_t number, uint32_t value) {
    if (number == 128 && !words.empty()) {
        wanted = value % 512;
        asked = answers == "late";
    }
}

/* As the XADC has them, in the upper 12 of 16 bits */
uint64_t fpga_blocks::values(double degrees, double volts) const {
    if (kind == "zeros" || kind == "ones")
        return kind == "ones" ? ~uint64_t{0} : 0;
    const auto bits = [](double part) { return static_cast<uint64_t>(std::lround(part * 4096)) << 4; };
    return bits((1.0 + volts) / 3) << 48 | bits((1.8 + volts) / 3) << 32 | bits((1.0 + volts) / 3) << 16 | bits((fpga + degrees + 273.15) / 503.975);
}

uint64_t fpga_blocks::read(uint32_t number) {
    if (number == 128 && !words.empty())
        return uint64_t{0x46504756} << 32 | 1 << 16;
    if (number == 129 && !words.empty()) {
        const bool there = !asked && answers != "deaf";
        asked = false;
        return uint64_t{there} << 63 | uint64_t{wanted} << 32 | (there ? words[wanted % words.size()] : 0);
    }
    if (number < 136 || numbers < 2)
        return 0;
    switch (number) {
    case 136: return uint64_t{0x53454E53} << 32 | 1 << 16;
    case 137: return values(0, 0);
    case 138: return values(5, 0.01);
    case 139: return values(-12, -0.01);
    default:
        questions++;
        count += kind == "early" || (kind == "still" && questions > most) ? 0 : 500;
        return count;
    }
}
