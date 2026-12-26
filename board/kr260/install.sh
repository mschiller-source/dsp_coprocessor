#!/bin/bash
# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
#
# Installs the coprocessor on a KRIA KR260 with Ubuntu 24.04, from the archive of scripts/build_board.py:
#
#   tar xf dsp-coproc-kr260.tar.gz && sudo dsp-coproc-kr260/install.sh [user who may use it]
#
# It loads nothing: that is "sudo dsp-coproc load". Running it again installs a newer version.
set -euo pipefail

NAME=dsp-coproc
FIRMWARE=/lib/firmware/xilinx/$NAME
PROGRAM=/opt/$NAME
# The memory driver, BSD 2-Clause or GPL
DRIVER=u-dma-buf
DRIVER_VERSION=5.9.0
DRIVER_COMMIT=0c45271c2331a002baedb9253dcfda9155802dad
DRIVER_URL=https://github.com/ikwzm/udmabuf

cd "$(dirname "$(readlink -f "$0")")"
[ "$(id -u)" = 0 ] || { echo "ERROR: run it as root: sudo $0" >&2; exit 1; }
model=$(tr -d '\0' < /proc/device-tree/model 2>/dev/null || true)
case "$model" in
  *KR260*) ;;
  *) echo "ERROR: this is no KR260 but '$model'. The bitstream drives pins of the KR260." >&2; exit 1 ;;
esac
if [ -n "${1:-}" ]; then id "$1" > /dev/null; fi
if grep -qs "^$NAME" /sys/firmware/devicetree/base/fpga-region/firmware-name; then
  echo "ERROR: the coprocessor is loaded: sudo dsp-coproc unload" >&2; exit 1
fi

echo "== Packages"
apt-get update  # the lists in the image are old, and name versions that are gone
apt-get install -y dkms git device-tree-compiler python3-numpy "linux-headers-$(uname -r)"

echo "== Memory driver $DRIVER $DRIVER_VERSION"
if ! dkms status "$DRIVER/$DRIVER_VERSION" -k "$(uname -r)" | grep -q installed; then
  source=/usr/src/$DRIVER-$DRIVER_VERSION
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  git clone -q --depth 1 --branch "v$DRIVER_VERSION" "$DRIVER_URL" "$work/driver"
  found=$(git -C "$work/driver" rev-parse HEAD)
  [ "$found" = "$DRIVER_COMMIT" ] || { echo "ERROR: version $DRIVER_VERSION is now $found, not $DRIVER_COMMIT" >&2; exit 1; }
  install -d "$source"
  install -m 644 "$work"/driver/{u-dma-buf.c,u-dma-buf-ioctl.h,Makefile,Kconfig,LICENSE} dkms.conf "$source"
  dkms install "$DRIVER/$DRIVER_VERSION"
fi

echo "== Bitstream and overlay"
install -d "$FIRMWARE"
dtc -@ -I dts -O dtb -o "$FIRMWARE/$NAME.dtbo" $NAME.dtso
install -m 644 $NAME.bit.bin shell.json "$FIRMWARE"

echo "== Python"
rm -rf "$PROGRAM"
install -d "$PROGRAM"
cp -r dsp_coproc_python LICENSE "$PROGRAM"
cat > /usr/local/bin/$NAME <<END
#!/bin/sh
PYTHONPATH=$PROGRAM exec python3 -P -m dsp_coproc_python.kr260_1_0 "\$@"
END
chmod 755 /usr/local/bin/$NAME

echo "== Rights"
getent group $NAME > /dev/null || groupadd --system $NAME
install -m 644 99-$NAME.rules /etc/udev/rules.d
udevadm control --reload
if [ -n "${1:-}" ]; then
  usermod -aG $NAME "$1"
  echo "$1 belongs to the group $NAME, from the next login on"
fi

echo
echo "Installed. Next: sudo dsp-coproc load, and then: dsp-coproc test"
