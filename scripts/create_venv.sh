#!/bin/bash
# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# Creates .venv_vcst with the packages the testbenches need, for machines without the dev container.
# Takes the Python to use as an optional argument: scripts/create_venv.sh /usr/bin/python3.12
set -e
cd "$(dirname "$0")/.."
"${1:-python3}" -m venv .venv_vcst
.venv_vcst/bin/pip install --upgrade pip
.venv_vcst/bin/pip install -r requirements_vcst.txt -e .
echo "Done. Activate it with: . .venv_vcst/bin/activate"
