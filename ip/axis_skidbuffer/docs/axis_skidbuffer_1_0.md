<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# axis_skidbuffer

Registers every signal of an AXI stream, `tready` included, and still passes one beat per clock. It cuts long paths
between blocks and in the router.

## Block diagram

```mermaid
flowchart LR
  in(["s_axis"]) --> skid["Skid register<br/>the beat that comes<br/>while the output is stalled"]
  in --> mux{{"oldest first"}}
  skid --> mux
  mux --> reg["Output register"]
  reg --> out(["m_axis"])
  out -. "m_axis_tready" .-> ctl["Control"]
  ctl -. "s_axis_tready<br/>registered" .-> in
```

## Timing

![Timing of a stall](axis_skidbuffer_timing.svg)

- **One clock of latency:** D0 goes in during clock 1 and is on the output in clock 2.
- **`s_axis_tready` follows one clock late.** The output stalls in clock 4, but `s_axis_tready` is still high there, so
  D3 comes in. That beat waits in the skid register.
- **No beat is lost and none is late:** when the output goes on in clock 7, D2, D3 and D4 follow without a gap.
- `s_axis_tready` is low in the first clock after a reset.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_data_width` | `positive` | `64` | Bits of `tdata` |
| `g_user_width` | `positive` | `3` | Bits of `tuser` |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock |
| `i_reset` | in | `std_logic` | Synchronous reset, active high. Beats inside are lost |
| `s_axis_tdata` | in | `std_logic_vector(g_data_width-1 downto 0)` | Input stream: data |
| `s_axis_tuser` | in | `std_logic_vector(g_user_width-1 downto 0)` | Input stream: flags, see [pkg_dsp_coproc](../../pkg_dsp_coproc/docs/pkg_dsp_coproc_1_0.md) |
| `s_axis_tlast` | in | `std_logic` | Input stream: last beat of a packet |
| `s_axis_tvalid` | in | `std_logic` | Input stream: there is a beat |
| `s_axis_tready` | out | `std_logic` | Input stream: the beat is taken |
| `m_axis_tdata` | out | `std_logic_vector(g_data_width-1 downto 0)` | Output stream: data |
| `m_axis_tuser` | out | `std_logic_vector(g_user_width-1 downto 0)` | Output stream: flags |
| `m_axis_tlast` | out | `std_logic` | Output stream: last beat of a packet |
| `m_axis_tvalid` | out | `std_logic` | Output stream: there is a beat |
| `m_axis_tready` | in | `std_logic` | Output stream: the beat is taken |

## Known issues

None.

## Test

`python run.py "*axis_skidbuffer*"`: random stalls on both sides, full rate, and reset.
