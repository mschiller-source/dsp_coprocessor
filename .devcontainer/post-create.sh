#!/bin/bash
# Run once when the dev container is created (postCreateCommand in devcontainer.json).
# Installs what the testbenches need on top of the image. Safe to run again by hand, e.g. after
# pulling new submodule commits or a change to requirements_ci.txt.
cd "$(dirname "$0")/.." || exit 1

# Third-party code in external_ip/; does nothing while there are no submodules. Needs the host's
# SSH agent or Git credentials, which VS Code passes into the container.
if ! git submodule update --init --recursive; then
    echo "Could not fetch the submodules; fix Git access and run .devcontainer/post-create.sh again" >&2
fi

# Pictures and other binary files are in Git LFS, see .gitattributes
if ! command -v git-lfs > /dev/null; then
    sudo apt-get update -qq && sudo apt-get install -y -qq git-lfs
fi
if ! { git lfs install && git lfs pull; }; then
    echo "Could not get the files in Git LFS; run .devcontainer/post-create.sh again" >&2
fi

# Only installs what the image does not already have in these versions
if ! pip install --quiet --upgrade -r requirements_ci.txt; then
    echo "Could not install requirements_ci.txt; run .devcontainer/post-create.sh again" >&2
fi

# The project's own Python package (dsp_coproc_python), as soon as there is one to install
if [ -f setup.py ] || [ -f pyproject.toml ]; then
    pip install --quiet -e .
fi

# The claude command, for sessions in tmux that go on when VS Code loses its connection:
# https://github.com/mschiller-source/fpga_docker#claude-code-without-vs-code
if ! install-claude; then
    echo "Could not install Claude Code; run .devcontainer/post-create.sh again" >&2
fi

fpga-env-check || true
