#!/bin/sh
# Build a DPM-capable AHUB UF2 with the upstream Snapmaker MCU protocol.
set -eu

if [ "$#" -ne 2 ]; then
    echo "Usage: $0 /path/to/u1-klipper /absolute/new/build-directory" >&2
    exit 2
fi
project=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
upstream=$(CDPATH= cd -- "$1" && pwd)
destination=$2
case "$destination" in
    /*) ;;
    *) echo 'Use an absolute build-directory path' >&2; exit 2 ;;
esac

revision=bc271fb351f8c3ad84300e652e46fd93c53b9de1
git -C "$upstream" cat-file -e "$revision^{commit}"
destination_parent=$(dirname -- "$destination")
mkdir -p "$destination_parent"
mkdir -- "$destination"
destination=$(CDPATH= cd -- "$destination" && pwd)
git init -q "$destination/source"
git -C "$destination/source" fetch -q --depth=1 "$upstream" "$revision"
git -C "$destination/source" checkout -q --detach FETCH_HEAD
cd "$destination/source"
git apply "$project/mcu/ahub/source/u1x8-ahub-presence-v2.patch"
cp "$project/mcu/ahub/dpm/u1x12_dpm.c" src/rp2040/
printf '\nsrc-$(CONFIG_AHUB_STARTUP) += rp2040/u1x12_dpm.c\n' >> src/rp2040/Makefile
cp "$project/mcu/ahub/firmware/build.config" .config
make olddefconfig
make -j "${DPM_BUILD_JOBS:-4}"
test -s out/klipper.uf2
test -s out/klipper.dict
cp out/klipper.uf2 "$destination/U1X12_AHUB_DPM.uf2"
cp out/klipper.dict "$destination/U1X12_AHUB_DPM.dict"
cd "$destination"
sha256sum U1X12_AHUB_DPM.uf2 U1X12_AHUB_DPM.dict
