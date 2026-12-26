# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# Pins and clocks of the top level for the KRIA KR260, ip/kr260

# Of the processor system. All others come from the clock manager, which Vivado knows.
create_clock -name pl_clk -period 10.000 [get_pins ps/PLCLK[0]]
create_generated_clock -name clk [get_pins clocks/mmcm/CLKOUT0]
create_generated_clock -name clk_flow [get_pins clocks/mmcm/CLKOUT1]

# The fan, fan_en_b of the board, active low
set_property PACKAGE_PIN A12 [get_ports o_fan_n]
set_property IOSTANDARD LVCMOS33 [get_ports o_fan_n]
set_property SLEW SLOW [get_ports o_fan_n]
set_property DRIVE 4 [get_ports o_fan_n]

# The LEDs UF1 and UF2, active high
set_property PACKAGE_PIN F8 [get_ports {o_leds[0]}]
set_property PACKAGE_PIN E8 [get_ports {o_leds[1]}]
set_property IOSTANDARD LVCMOS18 [get_ports {o_leds[*]}]

# Nobody looks at these with a clock
set_false_path -to [get_ports {o_fan_n o_leds[*]}]

# LOCKED of the clock manager needs nothing: it belongs to no clock, so no path from it has a time.

# A pin that is in no constraint is pulled low. The fan runs then, and nothing on the board is in danger.
set_property BITSTREAM.CONFIG.UNUSEDPIN PULLDOWN [current_design]
set_property BITSTREAM.GENERAL.COMPRESS TRUE [current_design]
