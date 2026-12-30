/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * The registers 128 to 140 of a radio with ip/fpga_version_registers and ip/fpga_sensors in its FPGA, for uhd_1_0.cpp: as their documents describe them. And
 * the temperature of the radio chip.
 *
 *     STAND_IN_SENSORS  "38.5 47.25": the temperatures of the radio chip and of the FPGA, in degrees Celsius. The lowest one of the FPGA was 12 degrees less, and
 *                       the highest one 5 more. Without the second number, the FPGA has no block for it, and without any, the radio chip has no sensor either.
 *                       The voltages are 1.0, 1.8 and 1.0 V, and were 0.01 V less and more. Behind the numbers can be
 *                       early: the block has no values yet
 *                       still N: after N questions how many values there were, there are no new ones
 *                       zeros, ones: the block is there, but all bits of its values are so
 *     STAND_IN_VERSION  the file with the contents of the RAM, as vivado/fpga_version.tcl writes it. Without it, the FPGA has no such block. "late FILE": the word is
 *                       only there when it is asked for the second time. "deaf FILE": the RAM gives no words at all. Behind a ; is what is in the FPGA after the
 *                       radio was opened again
 */
#ifndef STAND_IN_FPGA_BLOCKS_HPP
#define STAND_IN_FPGA_BLOCKS_HPP

#include <cstdint>
#include <string>
#include <vector>

class fpga_blocks {
public:
    /* Each time that the radio is opened */
    void set(const char *sensors, const char *versions);
    bool has_temperature() const { return numbers > 0; }
    double temperature() const { return chip; }
    static bool has(uint32_t number) { return number >= 128 && number <= 140; }
    void write(uint32_t number, uint32_t value);
    uint64_t read(uint32_t number);

private:
    int numbers = 0;                /* in STAND_IN_SENSORS */
    double chip = 0, fpga = 0;
    std::string kind;
    unsigned most = 0, questions = 0;
    uint32_t count = 0;

    std::vector<uint32_t> words;    /* none: there is no such block */
    std::string answers;            /* late or deaf */
    unsigned opened = 0, wanted = 0;
    bool asked = false;

    uint64_t values(double degrees, double volts) const;
};

#endif
