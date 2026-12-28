# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# A PC with a radio, for tests without the KR260: UHD, what compiles usrp_source, and Python for what looks at the samples. See README.md.
# The images for the radios come from Ettus Research when this is built.
FROM ubuntu:24.04
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates g++ gcc libboost-dev libuhd-dev make pkg-config procps python3 python3-numpy python3-requests python3-scipy uhd-host usbutils \
    && rm -rf /var/lib/apt/lists/* \
    && uhd_images_downloader -t b2xx
ENV PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1
WORKDIR /work
CMD ["sleep", "infinity"]
