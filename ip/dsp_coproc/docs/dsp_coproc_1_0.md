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
  router <--> tracker["17: pkt_tracker"]
  axil(["s_axil<br/>registers"]) --> decoder["axil_decoder"]
  decoder --> dma
  decoder --> version["axil_fpga_version"]
  decoder --> async["axil_async<br/>axil_decoder"]
  async --> coeff
  async --> fir
  async --> tracker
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

## Two clocks

| Clock | MHz | What works with it |
| --- | --- | --- |
| `i_clk` | 327.27 | Both AXI ports, the DMA with its registers and the interrupt, and `axil_fpga_version` |
| `i_clk_flow` | 450 | The router and all processing blocks: one sample per clock on each route |

The two can have any ratio and phase, and can also be the same clock. Data crosses in the DMA, as [beats of 128 bits](../../axi_sgdma/docs/axi_sgdma_1_0.md#two-clocks).
The registers of the processing blocks are behind an [axil_async](../../axil_async/docs/axil_async_1_0.md). A write to them still has its response only when the block has the
value.

**Each clock has its own reset, and either one resets the whole design.** [sync_reset](../../sync_bits/docs/sync_bits_1_0.md#resets) keeps both sides in reset together for long enough, whichever ends first,
and lets the side of the registers out last. Until then the design accepts no access to a register, so software has to wait. Both clocks have to run for this.

**Software can reset the router and the blocks** with a [register of the DMA](../../axi_sgdma/docs/axi_sgdma_1_0.md#reset-by-software). That ends all packets, also on a route that
hangs. Coefficients and registers keep their values, and the memory port goes on.

| Reset | From | What it clears |
| --- | --- | --- |
| `reset_mem` | hardware | The DMA and its registers, with `i_clk` |
| `reset_flow` | hardware | What crosses between the clocks, on the side of `i_clk_flow` |
| `reset_axil` | hardware | The registers of the blocks, and which sets of the FIR are loaded |
| `reset_router`, `reset_block` | hardware and software | The packets: the router, and the state and FIFOs of each block |

**One MMCM can make both clocks:** from 100 MHz, times 13.5 to a VCO of 1350 MHz, then divided by 4.125 to 327.27 MHz and by 3 to 450 MHz. The VCO
has to be between 800 and 1600 MHz in this speed grade, and only the output `CLKOUT0` can divide by a fraction, so that one is for `i_clk`. It cannot be
much faster: the AXI ports of the processor take no more than 333 MHz.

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
| 17 | [Correlators for navigation satellites](../../pkt_tracker/docs/pkt_tracker_1_0.md) | from 0x3000 |
| | [Which bitstream this is](../../axil_fpga_version/docs/axil_fpga_version_1_0.md) | from 0xF000 |

## Adding a block

1. Write its core and put a [pkt_shell](../../pkt_shell/docs/pkt_shell_1_0.md) around it.
2. Give it the next block number, and its router ports in `f_blocks`. It gets `i_clk_flow` and its own bit of `reset_block`.
3. If it has registers, give it a window of `decoder_flow`, the decoder behind the `axil_async`. They need a bit of `reset_axil`: an access must get its
   answer also while software resets the block.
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
| `g_tracker_channels` | `positive range 1 to 4` | `4` | Satellites that the [tracking block](../../pkt_tracker/docs/pkt_tracker_1_0.md) follows in one packet |
| `g_tracker_code_log2` | `positive range 9 to 16` | `14` | Its code memory has 2\*\*g_tracker_code_log2 words of 64 chips |
| `g_version_file` | `string` | `""` | The file that says [which bitstream this is](../../axil_fpga_version/docs/axil_fpga_version_1_0.md). Without one the registers from 0xF000 on are 0 |

## Inputs and outputs

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | Clock of both AXI ports, the DMA and the interrupt, 327.27 MHz |
| `i_reset` | in | `std_logic` | Synchronous reset, active high. See the known issues |
| `i_clk_flow` | in | `std_logic` | Clock of the router and the processing blocks, 450 MHz |
| `i_reset_flow` | in | `std_logic` | Synchronous reset, active high |
| `o_irq` | out | `std_logic` | Interrupt, active high, as long as an enabled event is pending |
| `s_axil_*` | bus | | Registers, AXI4-Lite slave with 16 bit addresses and 32 bit data |
| `m_axi_aw*` | bus | | Memory, AXI4 master, write address: 40 bits, INCR bursts of up to 16 beats |
| `m_axi_w*` | bus | | Memory, write data: 128 bits |
| `m_axi_b*` | bus | | Memory, write response |
| `m_axi_ar*` | bus | | Memory, read address |
| `m_axi_r*` | bus | | Memory, read data: 128 bits |

## Known issues

- **It has not run on a board yet**, only in simulation.
- **The reset by software ends the packets of all routes,** not only of the one that hangs.
- **Set `i_reset` only while the memory port is idle**, see [axi_sgdma](../../axi_sgdma/docs/axi_sgdma_1_0.md#known-issues).
- **After a reset by hardware load all coefficients again.** The memories keep their content, but a write can be repeated just before the reset gets to them.
- **`i_reset_flow` alone takes some clocks to get to `i_clk`.** An access to a register that begins within 10 clocks after it can stay without an answer. `i_reset` works at once.
- There is one NCO, one coefficient memory, one FIR, one resampler, one CFAR detector and one tracking block. So only one correlator and one down converter can run at a time. For both at once, `g_num_to_software` has to be at least 2.
- The AXI master has no ID, lock, QoS or region signals. The board design has to give the port constant values.

The documents of the blocks have their own lists.

## Size

Routed for the KR260 part with 327 and 450 MHz, without the processor block, with 2 channels from software and 1 to software: 42,671 LUTs (36 %),
71,332 registers (30 %), 39.5 of 144 block RAMs, 28 of 64 UltraRAMs and 317 of 1,248 DSPs. The timing is met with 0.001 to 0.02 ns to spare in the builds so far: Vivado stops when all paths fit. The
tightest ones are in nearly all blocks, and most of them are only long wires. So whoever adds something has to look at the timing again.

## Test

`python run.py "*dsp_coproc_1_0*"`: packets from memory to memory, bit for bit as in the Python model, with 327 and 450 MHz. The tests `*_any_clocks` use random
clocks from 1:3 to 3:1. The tests `lfm_*` run the
[correlator at full size](../../../docs/requirements.md#9-the-correlator), `detected_echoes` the same with the CFAR detector
behind it, `down_converter` the
[down converter](../../../docs/requirements.md#10-the-down-converter), and `down_converter_new_rate` the same with the resampler behind it.
`corrected_clock` makes up for an oscillator of the radio that is too fast or too slow, with the resampler, the NCO and the multiplier.
The tests `tracker*` send samples to the tracking block, from memory and from the down converter on the same route. The tests `gps_*` find the codes of [GPS satellites](../../../docs/requirements.md#down-converter-and-correlator-on-one-route-gps-satellites) in a
recording, with all blocks on one route. `gps_followed` closes the loops of the [GNSS receiver](../../../docs/gnss_receiver.md#with-the-tracking-block)
around the tracking block, with four of these satellites. The tests `live_front_end*` take [live samples](../../../docs/live_samples.md#through-the-front-end) out of their
ring, and put the bands of the receiver into theirs.
