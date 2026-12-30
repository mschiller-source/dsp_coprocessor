<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# fpga_sensors

For the FPGA of a radio: temperature and voltages of a 7 series FPGA, on the bus that the FPGA images of USRPs have for additions. The FPGA measures them itself, with
its XADC ([UG480](https://docs.amd.com/r/en-US/ug480_7Series_XADC)).

## Block diagram

```mermaid
flowchart LR
  xadc["XADC<br/>outside"] -- "i_data, i_ready" --> round
  round -- "o_enable, o_address" --> xadc
  subgraph block["fpga_sensors"]
    subgraph always["i_clk"]
      round["Reads 12 registers<br/>every 10 ms"] --> values["Values<br/>of one round"]
    end
    subgraph radio["i_radio_clk"]
      arrived["Values"] --> registers["Registers"]
      count["Count"] --> registers
    end
    values -- "sync_handshake" --> arrived
  end
  registers --> out(["o_read_data"])
```

The primitive `XADC` is not in this block, so every simulator can run it.

## Registers

64 bits to read. With UHD: `peek64(address * 8)`. A write does nothing.

| Address | Read |
| --- | --- |
| `g_base` | "SENS", major version 1, minor version 0 |
| `g_base` + 1 | Now |
| `g_base` + 2 | The highest since the XADC was reset |
| `g_base` + 3 | The lowest |
| `g_base` + 4 | Bits 31 to 0: how often there were new values, modulo 2^32. 0: none yet, and the others mean nothing |

Those of now, the highest and the lowest have the same places, each as the XADC has it: 16 bits, of which the upper 12 count.

| Bits | Value | DRP address: now, highest, lowest | Unit |
| --- | --- | --- | --- |
| 15 to 0 | Temperature | 0x00, 0x20, 0x24 | °C = value / 65536 \* 503.975 - 273.15 |
| 31 to 16 | VCCINT | 0x01, 0x21, 0x25 | V = value / 65536 \* 3 |
| 47 to 32 | VCCAUX | 0x02, 0x22, 0x26 | The same |
| 63 to 48 | VCCBRAM | 0x06, 0x23, 0x27 | The same |

The addresses are from table 3-1 and the section "Maximum and Minimum Status Registers" of UG480, and the units from its equations 2-6 and 2-7. One step of the 12 bits
is 0.12 °C or 0.73 mV.

**All 12 values change in the same clock, and are from the same round.** But software reads one register after the other. To get values that belong together: read
`g_base` + 4, the others, and `g_base` + 4 again. If it is the same as before, they do.

## How it works

- **A round every `g_period`:** it reads the 12 registers one after the other, at the end of the period they go to the clock of the radio as one word, and the next
  round begins. The first values are there after three periods, 30 ms, and what software reads is normally at most two periods old.
- **Those of now are read first,** so a round never has one that is above its highest value, or below its lowest.
- **An answer of the XADC does not say which register it belongs to.** So if one is missing, or if there is one that nobody has asked for, the values could be in wrong
  places. A round only counts if all was right in it and in the one before it.
- **If the XADC does not answer,** the count stands still, and the values stay as they are. UG480 allows no other access before the answer. It can come late, if
  somebody uses the XADC with JTAG at the same time. But if the XADC was reset it never comes, so in the 8th period of waiting a new round begins.
- **After a reset the XADC has 0x0000 as the highest values and 0xFFFF as the lowest,** until it has measured. A round with a value like this, in the upper 12 bits,
  does not count.
- **If the clock of the radio stops,** rounds are dropped until it is back, and the registers stay as they are.

## What the XADC needs

- `DCLK` is `i_clk`, `DEN` is `o_enable`, `DADDR` is `o_address`, `DO` is `i_data` and `DRDY` is `i_ready`. `DWE` is 0.
- **It has to measure all four:** temperature, VCCINT, VCCAUX and VCCBRAM, again and again. If one is missing in its sequence, its lowest value stays 0xFFFF, and there
  are never any values.
- **It measures from power up on,** also while the FPGA is loaded. The highest and lowest values begin again with a pulse on its `RESET`.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_base` | `natural` | `136` | The first of the 5 addresses |
| `g_period` | `positive` | `1_000_000` | Clocks of `i_clk` from one round to the next: 10 ms with 100 MHz. At least 200 |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock of the DRP. It has to run always |
| `o_enable` | out | `std_logic` | One clock: read the register at `o_address` |
| `o_address` | out | `std_logic_vector(6 downto 0)` | It stays until the answer |
| `i_data` | in | `std_logic_vector(15 downto 0)` | The register, together with `i_ready` |
| `i_ready` | in | `std_logic` | One clock: the answer |
| `i_radio_clk` | in | `std_logic` | Clock of the radio. It can stop |
| `i_radio_reset` | in | `std_logic` | Synchronous reset, active high. The count begins at 0 again, and a round that is on its way is dropped |
| `i_read_address` | in | `std_logic_vector(7 downto 0)` | Address to read |
| `o_read_data` | out | `std_logic_vector(63 downto 0)` | Its value, a clock later. 0 for the addresses of others |

The first five belong to `i_clk`, and the others to `i_radio_clk`. `i_clk` has no reset: nothing hangs there, whatever the XADC does. If the clock is wild until its
MMCM is locked, that can make the first round wrong, but no later one.

## Constraints

**Vivado needs the .xdc files of the crossing,** for every instance (`read_xdc -ref`), behind the file that makes the clocks: `sync_bits_1_0.xdc` and
[sync_handshake](../../sync_handshake/docs/sync_handshake_1_0.md#constraints)`_1_0.xdc`. There is none for this block.

## Known issues

- **When the clock of the radio comes back after a stop,** the first values can be those of a round before the stop. The next ones come one or two periods later.
- **A pulse of `i_radio_clk` that is too short** can take only a part of a word that arrives just then. It is right again with the next word, a period later.
- **The count can go up by one a clock after the values have changed.** The way to read that is above works all the same.
- If somebody locks the XADC with JTAG (JTAGLOCKED), there are no new values until it is free again.

## Size

Alone in an XC7K325T-2, placed and routed with Vivado 2026.1, with the constraints of the crossing: 720 registers and 150 LUTs, no RAM. Each value has three registers:
where the round is collected, and one on each side of the crossing.

| | Setup slack | Hold slack |
| --- | --- | --- |
| `i_clk`, 10.0 ns | 2.706 ns | 0.088 ns |
| `i_radio_clk`, 16.276 ns | 4.678 ns | 0.094 ns |

The ways to the ports are not in these numbers. `report_cdc` has 195 endpoints, all safe and with a limit.

## Test

`python run.py "*fpga_sensors*"` has a model of the DRP that gives a random value for each read. So each word that software reads shows which round it is from, and that
every value is in its place. The model checks that there is no request before the answer to the one before it.

- Clocks of any relation, with the one of the radio from 20 times slower to 4 times faster, with reads in every clock, so also in the one in which the values change.
- Answers that are late, by some clocks or by many periods, also when the block has asked again in the meantime.
- Requests that are never answered, answers to no request, and an XADC that is reset and has not measured yet.
- A clock of the radio that stops at any time and comes back, and resets of the radio, also at the same time.
- An XADC that measures: the lowest value is never above the one of now, and the highest never below.
- Once with the full period of 10 ms.
