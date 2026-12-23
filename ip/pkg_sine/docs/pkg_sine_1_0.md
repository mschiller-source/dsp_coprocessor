<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# pkg_sine

A package with a sine and a cosine for the tables of the FFT and the NCO. Those of `ieee.math_real` are not equally
exact in all tools: a table then has a few values that differ in the last bit between NVC, GHDL and Vivado. These use
nothing but `+`, `-`, `*` and `/`, which all tools round in the same way.

## Block diagram

```mermaid
flowchart LR
  sine["pkg_sine<br/>Taylor series, 12 terms"] --> twiddle["fft_twiddle<br/>tables of twiddle factors"]
  sine --> nco["nco_sincos<br/>quarter sine table"]
```

It makes no hardware. The tools calculate the tables when they build the design.

## Inputs and outputs

| Function | Parameter | Result |
| --- | --- | --- |
| `f_sine` | `angle : real`, 0 to pi / 2 in radians | `real`, the sine |
| `f_cosine` | `angle : real`, 0 to pi / 2 in radians | `real`, the cosine |

## Known issues

- The angle is not checked. Above pi / 2 the series becomes less exact, and far above it is wrong.
- Only for constants: the type `real` cannot become hardware.

## Test

The tests of [pkt_fft](../../pkt_fft/docs/pkt_fft_1_0.md) and [pkt_nco](../../pkt_nco/docs/pkt_nco_1_0.md) compare all
results of the tables with a Python model, bit for bit.
