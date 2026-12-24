<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# pkt_complex_mult

Processing block that multiplies two streams, sample by sample. The first input is used with 27 bits, the second one with 18, such
as coefficients or the output of the NCO.

## Block diagram

```mermaid
flowchart LR
  in1(["i_in_1"]) --> shell1["pkt_shell<br/>header, input shifts"]
  in2(["i_in_2"]) --> shell1
  shell1 -- "27+27 bits" --> mult["complex_mult<br/>4 DSPs"]
  shell1 -- "18+18 bits" --> mult
  mult -- "46+46 bits" --> round["2 x shift_round"]
  round -- "27+27 bits" --> shell2["pkt_shell<br/>output gain and shift"]
  shell2 --> out(["o_out"])
```

`complex_mult` makes (a + jb)(c + jd) = (ac - bd) + j(ad + bc) with one DSP for each product, and keeps all bits.

## Settings

Only the [gain word](../../pkt_shell/docs/pkt_shell_1_0.md#the-gain-word).

- Full scale times full scale is full scale.
- I and Q of the product are each a sum of two, so they can be up to twice full scale. The block has one more bit for this
  inside. An output shift of 1 brings such a result back without saturation.

## Timing

One sample per clock, 22 clocks of latency: 14 of the shell, 4 of the multiplier and 4 of the rounding. A sample is taken only when
both inputs have one.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_block_id` | `natural range 0 to 255` |  | Number of the block in the packet header |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock |
| `i_reset` | in | `std_logic` | Synchronous reset, active high |
| `i_in_1` | in | `t_stream` | First input. Its header has the settings and goes to the output |
| `o_in_1_ready` | out | `std_logic` | Its ready |
| `i_in_2` | in | `t_stream` | Second input, rounded to 18 bits |
| `o_in_2_ready` | out | `std_logic` | Its ready |
| `o_out` | out | `t_stream` | The products |
| `i_out_ready` | in | `std_logic` | Its ready |

## Known issues

- **It cannot multiply by the conjugate.** For a correlation software loads conjugated coefficients, and to shift down it gives the NCO a
  negative frequency. For two streams of samples there is no way to do it.
- The second input has 18 bits. The product of two streams of samples is only as exact as that.
- If one input is shorter, the result ends there, with the error flag.

## Size

As part of the routed [dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md#size):
1,183 LUTs, 1,715 registers and 6 DSPs. Most of the LUTs are the variable shifts.

## Test

`python run.py "*pkt_complex_mult*"` compares it with the Python model, bit for bit, with random gains, stalls and lengths.
