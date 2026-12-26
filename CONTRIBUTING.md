<!-- Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause -->
# Contributing

- Contributions are accepted under the licence of the project, the [2-Clause BSD License](LICENSE).
- Start every new file with a copyright line and `SPDX-License-Identifier: BSD-2-Clause`. If the copyright is yours, add your name to
  `OWNERS` in `scripts/check_licences.py`.
- Do not add code under any other licence without asking first. Code under another BSD licence keeps its
  own notice, and its licence text goes in `licenses/`.
- FPGA code is VHDL-2008, without vendor IP.
- Every block comes with a testbench and a document, see "Documenting a block" in the [README](README.md). Before opening a merge request, run what CI runs:

```
ruff check .
python -m unittest discover -s dsp_coproc_python -t . -p "test_*.py"
python scripts/check_testbenches.py
python scripts/check_docs.py
python scripts/check_licences.py
python scripts/generate_vhdl_ls.py --check
python scripts/generate_registers.py --check
python scripts/generate_timing.py --check
python scripts/ci_image.py
VUNIT_SIMULATOR=ghdl python run.py --compile
VUNIT_SIMULATOR=nvc python run.py --num-threads $(nproc)
```

What the design has to do is in [docs/requirements.md](docs/requirements.md).
