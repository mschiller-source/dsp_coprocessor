<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# shift_round

Multiplies a signed number by a power of two and makes it narrower:

`o_data = i_data * 2**(-(g_base_shift + i_shift))`

The result is rounded to the nearest number, to the even one when it is exactly in the middle, and saturated. So it
adds no offset to a signal.

## Block diagram

```mermaid
flowchart LR
  data(["i_data"]) --> coarse["Shift by<br/>multiples of 8"]
  coarse --> fine["Shift by<br/>0 to 7"]
  fine --> prepare["Up or not?<br/>Does it fit?"]
  prepare --> round["Round<br/>to even"]
  round --> sat["Saturate"]
  sat --> out(["o_data, o_saturated"])
  shift(["i_shift"]) --> add["+ g_base_shift"]
  add --> coarse
  add --> fine
```

Each box in the upper row is one clock. A bit remembers if a 1 was shifted out, for the rounding.

## Timing

![Timing of the shift](shift_round_timing.svg)

- **Five clocks of latency**, and a new number in every clock. There is no valid signal: whoever uses it delays
  one of its own.
- **`i_shift` goes first.** It has a register of its own, so it must be there one clock before the first number that
  uses it.
- **Rounding to even:** 11 / 2 = 5.5 and 13 / 2 = 6.5 both become 6.
- **Saturation:** 100 \* 2 does not fit in 8 bits. The result is 127, and `o_saturated` is high with it.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_in_width` | `positive` | `32` | Bits of `i_data` |
| `g_out_width` | `positive` | `27` | Bits of `o_data` |
| `g_base_shift` | `integer` | `5` | The fixed part of the right shift. Negative: left |
| `g_variable` | `boolean` | `true` | `false` leaves out what `i_shift` needs, and `i_shift` has no effect |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock |
| `i_shift` | in | `signed(4 downto 0)` | The variable part of the right shift, -16 to 15. Negative: left |
| `i_data` | in | `signed(g_in_width-1 downto 0)` | The number |
| `o_data` | out | `signed(g_out_width-1 downto 0)` | The result, 5 clocks later |
| `o_saturated` | out | `std_logic` | The result did not fit. High together with `o_data` |

## Known issues

- `i_shift` must not change while numbers are in the pipeline: some of them would be shifted by a mix of the old
  and the new value. The blocks change it only between packets.
- It is large with `g_variable`: some 80 to 250 LUTs each, depending on the widths. A block shell has 2 to 6 of them.

## Test

`python run.py "*shift_round*"` compares it with exact fractions for every shift, in all widths that the blocks use.
