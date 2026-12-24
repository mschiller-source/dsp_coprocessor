<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# dsp_coproc

The coprocessor: the DMA, the router and all processing blocks. Software sends packets from memory, each one goes through
the blocks that its header lists, and the result comes back to memory.

## Block diagram

```mermaid
flowchart LR
  mem(["m_axi<br/>memory"]) <--> dma["axi_sgdma<br/>DMA"]
  dma <--> router["pkt_router"]
  router <--> coeff["8: pkt_coeff_memory"]
  router <--> mult["9: pkt_complex_mult"]
  router <--> fft0["10: pkt_fft"]
  router <--> fft1["11: pkt_fft"]
  router <--> nco["12: pkt_nco"]
  router <--> fir["13: pkt_fir"]
  router <--> cfar["14: pkt_cfar"]
  router <--> resampler["15: pkt_resampler"]
  router <--> mult1["16: pkt_complex_mult"]
  axil(["s_axil<br/>registers"]) --> decoder["axil_decoder"]
  decoder --> dma
  decoder --> coeff
  decoder --> fir
  dma --> irq(["o_irq"])
```

The numbers are those that packet headers use. The router connects them to a chain for each packet. The correlator:

```mermaid
flowchart LR
  a["DMA"] --> b["10: FFT"] --> c["8: coefficient<br/>memory"]
  c -- "samples" --> d["16: multiplier"]
  c -- "coefficients" --> d
  d --> e["11: inverse FFT"] --> f["0: DMA"]
```

The down converter:

```mermaid
flowchart LR
  a["DMA"] --> b["12: NCO"]
  b -- "samples" --> c["9: multiplier"]
  b -- "oscillator" --> c
  c --> d["13: FIR"] --> e["0: DMA"]
```

For a sample rate that is not a whole fraction of the one at the input, the resampler goes between the FIR and the DMA.

The CFAR detector can be the last block of any route. Then a list of detections comes back instead of samples.

The Python drivers of the down converter and the correlator use different multipliers. So both can be on one route, one behind the
other, or run at the same time on two routes. For that, each needs a DMA channel to software of its own, so
`g_num_to_software` has to be at least 2:

```mermaid
flowchart LR
  a["DMA"] --> b["down converter<br/>12, 9, 13, 15"] --> c["correlator<br/>10, 8, 16, 11"] --> d["14: CFAR"] --> e["0: DMA"]
```

## Blocks and registers

Both stay the same when a DMA channel or a block is added.

| Block number | Block | Registers |
| --- | --- | --- |
| 0 to 7 | [DMA](../../axi_sgdma/docs/axi_sgdma_1_0.md) channels to software, as many as there are | from 0x0000 |
| 8 | [Coefficient memory](../../pkt_coeff_memory/docs/pkt_coeff_memory_1_0.md) | from 0x1000 |
| 9 | [Complex multiplier](../../pkt_complex_mult/docs/pkt_complex_mult_1_0.md) | none |
| 10, 11 | [FFT](../../pkt_fft/docs/pkt_fft_1_0.md), each of them forward or inverse | none |
| 12 | [NCO](../../pkt_nco/docs/pkt_nco_1_0.md) | none |
| 13 | [FIR](../../pkt_fir/docs/pkt_fir_1_0.md) | from 0x2000 |
| 14 | [CFAR detector](../../pkt_cfar/docs/pkt_cfar_1_0.md) | none |
| 15 | [Resampler](../../pkt_resampler/docs/pkt_resampler_1_0.md) | none |
| 16 | A second [complex multiplier](../../pkt_complex_mult/docs/pkt_complex_mult_1_0.md) | none |

## Adding a block

1. Write its core and put a [pkt_shell](../../pkt_shell/docs/pkt_shell_1_0.md) around it.
2. Give it the next block number, and its router ports in `f_blocks`.
3. Give it a window of the decoder if it has registers.
4. Add it to `blocks_1_0.py`, and its arithmetic to `model_1_0.py`.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_num_from_software` | `positive range 1 to 8` | `2` | DMA channels from software |
| `g_num_to_software` | `positive range 1 to 8` | `1` | DMA channels to software |
| `g_coeff_sets` | `positive` | `4` | Sets in the coefficient memory |
| `g_coeff_set_log2` | `positive` | `13` | A set has 2\*\*g_coeff_set_log2 coefficients |
| `g_fft_max_log2` | `positive` | `13` | The largest FFT has 2\*\*g_fft_max_log2 points |
| `g_fir_num_dsps` | `positive` | `32` | DSPs of the FIR for I, and as many for Q. It has 2 \* g_fir_num_dsps taps for each step of decimation |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | The one clock of the design, 250 MHz. Both AXI ports use it |
| `i_reset` | in | `std_logic` | Synchronous reset, active high. See the known issues |
| `o_irq` | out | `std_logic` | Interrupt, active high, as long as an enabled event is pending |
| `s_axil_*` | bus | | Registers, AXI4-Lite slave with 16 bit addresses and 32 bit data |
| `m_axi_aw*` | bus | | Memory, AXI4 master, write address: 40 bits, INCR bursts of up to 16 beats |
| `m_axi_w*` | bus | | Memory, write data: 128 bits |
| `m_axi_b*` | bus | | Memory, write response |
| `m_axi_ar*` | bus | | Memory, read address |
| `m_axi_r*` | bus | | Memory, read data: 128 bits |

## Known issues

- **It has not run on a board yet**, only in simulation.
- **Software cannot reset it.** If a route hangs, see [pkt_router](../../pkt_router/docs/pkt_router_1_0.md#known-issues), only `i_reset`
  helps. The board design has to give software a way to set it.
- **Reset only while the memory port is idle**, see [axi_sgdma](../../axi_sgdma/docs/axi_sgdma_1_0.md#known-issues).
- There is one NCO, one coefficient memory, one FIR, one resampler and one CFAR detector. So only one correlator and one down converter can run at a time. For both at once, `g_num_to_software` has to be at least 2.
- The AXI master has no ID, lock, QoS or region signals. The board design has to give the port constant values.

The documents of the blocks have their own lists.

## Size

Routed for the KR260 part at 250 MHz, without the processor block, with 2 channels from software and 1 to software: 38,557 LUTs (33 %),
48,803 registers (21 %), 37 of 144 block RAMs, 22 of 64 UltraRAMs and 225 of 1,248 DSPs, with 0.21 ns to spare.
The tightest paths are in the FIR, from the counter of its phase through the delay lines to the DSPs.

## Test

`python run.py "*dsp_coproc_1_0*"`: packets from memory to memory, bit for bit as in the Python model. The tests `lfm_*` run the
[correlator at full size](../../../docs/requirements.md#9-the-correlator), `detected_echoes` the same with the CFAR detector
behind it, `down_converter` the
[down converter](../../../docs/requirements.md#10-the-down-converter), and `down_converter_new_rate` the same with the resampler behind it.
The tests `gps_*` find the codes of [GPS satellites](../../../docs/requirements.md#down-converter-and-correlator-on-one-route-gps-satellites) in a
recording, with all blocks on one route.
