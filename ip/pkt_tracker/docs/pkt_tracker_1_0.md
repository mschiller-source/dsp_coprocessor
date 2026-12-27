<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# pkt_tracker

Processing block that follows up to 4 navigation satellites at once in one stream of samples. For each of them it takes the carrier off the
samples, multiplies them with 8 replicas of the satellite's code, and adds them up. Only these sums go back to software, which has
the loops and makes the settings of the next packet from them. The [receiver in Python](../../../docs/gnss_receiver.md) does that, with the
bit-exact model of this block.

- Each satellite has a carrier, a code phase and a code rate of its own, and up to two codes of the same length, such as data and pilot.
- The codes come from a memory that software loads: up to 16,383 chips, so the block does not know any system.
- Each of the 8 correlators can be up to 2 chips early or late, in steps of 1/512, and has one of 8 shapes of the subcarrier.
- One sample per clock for all 4 satellites together.

## Block diagram

```mermaid
flowchart LR
  axil(["i_axil"]) --> mem["Code memory<br/>UltraRAM<br/>64 chips in a word"]
  in(["i_in"]) --> shell["pkt_shell<br/>input shift"]
  shell -- "18+18 bits" --> mix
  subgraph channel ["Channel, 4 times"]
    nco["Carrier<br/>48 bits, nco_sincos"] --> mix["Multiplier<br/>turns back"]
    code["Code phase<br/>14 + 34 bits"] --> window["Window<br/>5 chips of A and B"]
    code --> replica
    window --> replica["8 replicas"]
    mix --> sums["8 sums<br/>48+48 bits"]
    replica --> sums
    sums --> wait["FIFO<br/>4 records"]
  end
  mem --> window
  wait --> words["Records<br/>shift_round"] -- "64 bits" --> shell
  shell --> out(["o_out"])
```

## What a channel does

For sample n of a packet, with n = 0 for the first one:

1. **Carrier phase** p = start + n \* step + n \* (n - 1) / 2 \* growth, modulo 2^48, as in the [NCO](../../pkt_nco/docs/pkt_nco_1_0.md)
   without its dither. The cosine c and the sine s come from the same `nco_sincos`, with 18 bits.
2. **The sample** x + jy has 18 bits each behind the input shift. Turned back by p it is
   (x \* c + y \* s) / 2^18 and (y \* c - x \* s) / 2^18, rounded to the nearest, and up from the middle. That is half as large as it was, so it
   always fits into 18 bits.
3. **Code phase** in chips = start + n \* step. The upper 14 bits are the chip, and it goes on with chip 0 behind the last one of the code. The
   lower 34 are the fraction, of which the replicas use the upper 20.
4. **Each correlator** looks at code phase - `late` / 512. That is chip m of the code, and a fraction f of it. The sample is multiplied with
   - +1 if the chip is 0, and -1 if it is 1
   - the sign of BOC(1,1) if the shape has it: +1 for f < 1/2, and -1 behind that
   - one of the four weights of the shape. Which one depends on whether chip m is in the pattern, and on whether BOC(6,1), whose sign changes at
     each twelfth of a chip, has the same sign as BOC(1,1)
5. **The sums** have 48 bits, so they are exact.
6. **A record ends** with the last sample of a chip: first when `first_chips` chips are over, counting that of sample 0 as a whole
   one, and then each time after `record_chips`. The sums begin at 0 again.
7. **At the end of the packet** each channel sends the rest since its last record, even if there is none.

| Shape | same | other | in the pattern: same | other | BOC(1,1) | For |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | 800 | 800 | 800 | 800 | no | GPS C/A, BeiDou B1I, GLONASS L1OF |
| 1, BOC(1,1) | 800 | 800 | 800 | 800 | yes | BeiDou B1C, and Galileo E1 if the samples have only some MHz |
| 2, CBOC+ | 1004 | 522 | 1004 | 522 | yes | Galileo E1-B |
| 3, CBOC- | 522 | 1004 | 522 | 1004 | yes | Galileo E1-C |
| 4, TMBOC | 800 | 800 | 800 | -800 | yes | The pilot of GPS L1C, with chips 0, 4, 6 and 29 of each 33 in the pattern |
| 5, BOC(6,1) | 800 | -800 | 800 | -800 | yes | The part of the pilot of BeiDou B1C that is a quarter turn away |

These are the usual ones, from `tracker_1_0.py`. They come with each packet, so software can use others. A pattern of 2 chips, of
which one has weights of 0, separates two signals that take turns from chip to chip.

## Settings

42 words: 10, and 8 more for each satellite that `g_channels` has room for. `tracker_hop` in `tracker_1_0.py` makes them, and refuses values that the block cannot work with.

| Word | Bits | Field |
| --- | --- | --- |
| 0 | | [Gain word](../../pkt_shell/docs/pkt_shell_1_0.md#the-gain-word). Only the input shift has an effect |
| 1 | 7:0 | Which channels have a satellite, channel 0 in bit 0. At least one |
| | 12:8 | `sum_shift`, 0 to 16: the sums are sent times 2^-shift |
| | 21:16 | Length of the pattern, 1 to 33 chips |
| | 56:24 | Pattern: bit k is for the chips m with m modulo length = k |
| 2 to 9 | | Shapes 0 to 7, one in each word |
| | 10:0 | Weight if both subcarriers have the same sign, -1024 to 1023 |
| | 22:12 | Weight if they do not |
| | 34:24, 46:36 | The same two for the chips of the pattern |
| | 48 | With BOC(1,1) |
| 10 to 17 | | Channel 0 |
| 18 to 25 | | Channel 1 |
| 26 to 33 | | Channel 2 |
| 34 to 41 | | Channel 3 |

The 8 words of a channel. Those of one without a satellite are 0:

| Word | Bits | Field |
| --- | --- | --- |
| 0 | 47:0 | Carrier: phase step for each sample, 2^48 is a full turn. Can be negative |
| 1 | 47:0 | Its phase at the first sample |
| 2 | 47:0 | What the step grows by with each sample. Can be negative |
| 3 | 33:0 | Code phase at the first sample: the fraction of the chip, times 2^34 |
| | 47:34 | Its chip, 0 to length - 1 |
| | 53:48 | This chip modulo the length of the pattern |
| 4 | 33:0 | Chips for each sample, times 2^34. Always less than one chip |
| | 47:34 | Length of the codes in chips |
| 5 | 15:0 | `first_chips`, at least 1 |
| | 31:16 | `record_chips`, at least 64 |
| | 47:32 | Where code A is in the memory: number of its first word |
| | 63:48 | The same for code B. A satellite with one code has the same one twice |
| 6 | 15:0, 31:16, ... | Correlators 0 to 3 |
| 7 | 15:0, 31:16, ... | Correlators 4 to 7 |

A correlator has 16 bits. All 8 always work: one that is not needed can have 0, then it is one without delay on code A with shape 0, and its
sums count for "saturated" as well.

| Bits | Field |
| --- | --- |
| 10:0 | `late`: by how many 1/512 chips its replica is late, -1024 to 1023. Negative is early |
| 12 | 0 for code A, 1 for code B |
| 15:13 | Shape |

All bits that are not in these tables are 0.

**Limits** that software has to keep, because the block does not notice:

| Limit | Why |
| --- | --- |
| The last word of a code has at least 48 chips | The next word has to come from the memory until they are over. The codes of all systems have 54 to 63 there |
| The length of a code is a multiple of that of the pattern | The pattern goes on over the end of the code |
| A record has at least 64 chips | Up to 40 samples are on their way when the block stops the input because records wait. Only one record may end with them |
| A record has at most 2^20 samples | Or the sums could be too large for 48 bits. With 15.36 MSPS that is 68 ms |

**Which `sum_shift`:** `Tracker.shift_for(samples)` gives the smallest one with which a record of so many samples always fits into 32 bits. It is
12 for 10 ms at 5.12 MSPS. With samples of 16 bits whose noise is 2048 the sums of 1 ms then have a noise of about 40,000 each in I and Q,
and those of 10 ms one of 128,000. So the rounding loses nothing.

## What comes out

The header as it came in, then records of 72 bytes. They go to memory as they are, whatever the format of samples in the header is.

| Word | Bits | Field |
| --- | --- | --- |
| 0 | 31:0 | Samples of the packet up to the end of this record. So this is the first sample of the next one |
| | 39:32 | Channel |
| | 40 | One of the sums was too large and is at its limit |
| | 63:56 | 3: a record is complete. 4: the rest at the end of the packet |
| 1 to 8 | 31:0 | Correlators 0 to 7: I of the sum, times 2^-`sum_shift`, rounded to the nearest, or the even one |
| | 63:32 | Q |

- **In C** it is `struct { uint32_t end; uint8_t channel, flags, reserved, kind; int32_t sums[8][2]; }`, little endian.
- **In Python** `read_records` in `tracker_1_0.py` sorts them by channel, and checks that none is missing.
- **Order:** the records of one channel are in the order of the samples, and its rest is the last one. Those of different channels are mixed in
  an order that can change from run to run. A packet is complete with the rest of all its channels.
- **A period of the code that lies in two packets** comes as the rest of the first one and the first record of the second one. Software
  turns the second one by the difference of the two carrier phases, and adds them: `Part.joined` in `gnss/packets_1_0.py`.
- The rest can be empty, with sums of 0. Then a record has ended with the last sample.

A packet with another number of settings, without a satellite, with one that the block does not have, or with a `sum_shift` over 16, is refused as in all blocks: the header, and
then one empty word with the error flag.

## Loading the codes

A word has 64 chips, the first one in bit 0, as zeros and ones. Each code starts with a new word, and what is behind its end does not matter.
`code_words` makes the words, and `CodeMemory.load` in `tracker_1_0.py` writes them through the [registers](pkt_tracker_regs_1_0.md):

1. Write `address`: the number of the first word.
2. For each word write `data_low`, then `data_high`. The second one stores both and moves the address on.
3. Words outside of the memory are not written, but counted in `refused`.

With 16,384 words, 4 UltraRAMs, there is room for the codes of 128 satellites of Galileo with data and pilot, or of 51 of GPS L1C. All codes of all
satellites of the four systems together need 40,000 words.

## Timing

- **Start of a packet:** the block first loads the weights into the tables of the correlators, and gets the first two words of each code. The
  samples wait for that, 88 clocks. From the last sample of a packet to the first one of the next it is 292 clocks with 4 satellites: the
  records of the rest have to go out, and the next header has to come in. That is 1% of a packet of 5 ms at 5.12 MSPS.
- **Code memory:** each code of each satellite has a turn every 8 clocks, 2 for each satellite. A new word is there some 20 clocks after the
  last one was used up, and is needed 48 clocks after it or later.
- **Records:** correlator k is k clocks behind the first one, so the 8 sums of a record come one after the other, over one path. Sending a record
  takes 26 clocks: 9 to get the sums, 7 to round them, and 9 words.
- **Waiting:** as soon as two records of a satellite wait, no more samples go in until one of them is sent. With records of 1 ms that does
  not happen: they have more than 1,000 samples, and those of 4 satellites are sent in 104 clocks.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_block_id` | `natural range 0 to 255` |  | Number of the block in the packet header |
| `g_channels` | `positive range 1 to 4` | `4` | Satellites in a packet |
| `g_code_words_log2` | `positive range 9 to 16` | `14` | The code memory has 2\*\*g_code_words_log2 words of 64 chips |
| `g_ram_style` | `string` | `"ultra"` | Kind of RAM for it |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock |
| `i_reset` | in | `std_logic` | Synchronous reset, active high, of the packets. Does not clear the codes |
| `i_reset_axil` | in | `std_logic` | The same for the registers. Only together with `i_reset`, which can also come alone |
| `i_axil` | in | `t_axil_to_slave` | Registers, AXI4-Lite: from the master |
| `o_axil` | out | `t_axil_from_slave` | Registers: to the master |
| `i_in` | in | `t_stream` | Input stream |
| `o_in_ready` | out | `std_logic` | Its ready |
| `o_out` | out | `t_stream` | The header, then the records |
| `i_out_ready` | in | `std_logic` | Its ready |

## Known issues

- **It is not in [dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md) yet**, so software cannot use it.
- **Nothing protects a code that is in use.** If software writes over it the sums are wrong until the packet ends. Load the codes of a new
  satellite into a place that no waiting packet uses.
- The codes cannot be read back. They are 0 after the FPGA is configured, and stay through a reset.
- Both codes of a satellite have the same length. A satellite of GPS with C/A and both parts of L1C needs two channels.

## Size

Synthesized, placed and routed alone with `python scripts/build_ooc.py pkt_tracker_1_0 -g g_block_id=17`, at 450 MHz:

| Satellites | LUTs | Registers | DSPs | Block RAM | UltraRAM | Slack |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 2,617 | 4,816 | 23 | 0.5 | 4 | 0.097 ns |
| 4 | 6,773 (5.8 %) | 11,519 (4.9 %) | 92 (7.4 %) | 2 (1.4 %) | 4 (6.2 %) | 0.047 ns |

Of the 23 DSPs of a satellite 16 are for the sums, 4 for turning the samples back, and 3 for the sine and cosine.

## Test

`python run.py "*pkt_tracker*"` compares it with the Python model, bit for bit: with random settings and packets one behind the other, with those
of a receiver for each system, while the output stops, and with settings that it has to refuse. Both with 1 and with 4 satellites.

`python -m unittest dsp_coproc_python.test_tracker_1_0` compares the model with a second one that goes from sample to sample with
the counters of the hardware, and the shapes with the formulas of the interface documents.
