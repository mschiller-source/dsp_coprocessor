<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# dsp_coproc_loopback

The DMA and the router without any signal processing: packets from software come back to software. It is meant as the first design
for the board, to test the way to and from memory alone.

## Block diagram

```mermaid
flowchart LR
  mem(["m_axi<br/>memory"]) <--> dma["axi_sgdma"]
  dma -- "packets from software" --> router["pkt_router"]
  router -- "block n: DMA channel n<br/>to software" --> dma
  axil(["s_axil<br/>registers"]) --> dma
  dma --> irq(["o_irq"])
```

Block n is DMA channel n to software. The registers are those of the [DMA](../../axi_sgdma/docs/axi_sgdma_1_0.md#registers), from address 0.

## Generics

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `g_num_from_software` | `positive range 1 to 8` | `2` | DMA channels from software |
| `g_num_to_software` | `positive range 1 to 8` | `1` | DMA channels to software |

## Inputs and outputs

The same as those of [dsp_coproc](../../dsp_coproc/docs/dsp_coproc_1_0.md), but with one clock for everything.

| Name | Direction | Type | Description |
| --- | --- | --- | --- |
| `i_clk` | in | `std_logic` | The one clock of the design, 300 MHz. Both AXI ports use it |
| `i_reset` | in | `std_logic` | Synchronous reset, active high. See the known issues |
| `o_irq` | out | `std_logic` | Interrupt, active high, as long as an enabled event is pending |
| `s_axil_*` | bus | | Registers, AXI4-Lite slave with 16 bit addresses and 32 bit data |
| `m_axi_aw*` | bus | | Memory, AXI4 master, write address: 40 bits, INCR bursts of up to 16 beats |
| `m_axi_w*` | bus | | Memory, write data: 128 bits |
| `m_axi_b*` | bus | | Memory, write response |
| `m_axi_ar*` | bus | | Memory, read address |
| `m_axi_r*` | bus | | Memory, read data: 128 bits |

## Known issues

- It has not run on a board yet, only in simulation.
- With a clock that is not 300 MHz the driver has to know it: `Sgdma(hardware, clock_hz=250e6)`.
- Those of the [DMA](../../axi_sgdma/docs/axi_sgdma_1_0.md#known-issues) and the [router](../../pkt_router/docs/pkt_router_1_0.md#known-issues).

## Size

Routed at 300 MHz (`python scripts/build_ooc.py dsp_coproc_loopback_1_0 -c i_clk=300`): 4,525 LUTs and 6 block RAMs with 2 + 1 channels, 24,789 LUTs and 32 block RAMs with 8 + 8.

## Test

`python run.py "*dsp_coproc_loopback*"`: random packets on all channels with a slow memory, stopping in the middle of packets, bus
errors and bad descriptors.
