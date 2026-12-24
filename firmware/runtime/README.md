# U1-X12 native touchscreen runtime

The v1.0.0 kiosk needs a native ARM64 display stack in addition to the React app and Python launcher. This companion prepares the native files in a separate directory on a Linux workstation. It never connects to a printer, edits firmware, installs system packages or enables services.

**Status** — The original kiosk archive passed offline staging and static checks. The upstream rebuild is experimental. It has not been tested end to end from an empty cache or on a clean U1. The repository contains source, download locations and SHA-256 values. It does not ship the browser or other runtime binaries.

## What the prototype used

| Component | Reference |
| --- | --- |
| Browser | Chrome for Testing 156.0.8078.80 for Linux ARM64, English resources |
| Compositor | Cage 0.1.4 with Debian 0.1.4-4 patches and XWayland disabled |
| Display and input | wlroots 0.15.1-6, seatd and libseat 0.7.0-6, libdrm 2.4.114-1+b1 |
| Data | DejaVu Sans, XKB, DMZ-White, GTK settings, libwacom data |
| Target | ARM64 Linux with the system loader and glibc. The archived dependency report lists GLIBC_2.36 as the highest required symbol version. |

The [lock file](runtime.lock.json) records the browser ZIP, Cage source and patches, 133 Debian runtime and data packages, 33 build packages and the expected runtime layout. Stock Debian Cage has a different build configuration. The [cross-build script](build_cage.py) disables XWayland.

## Build from upstream inputs

Use a non-root account on an x86-64 Debian Bookworm workstation or compatible WSL environment. Use a Linux filesystem with executable files and symlinks. Allow several GB of free space. Install Python 3.10+, binutils, dpkg, GNU tar, gzip, xz-utils, patch, ca-certificates and libglib2.0-bin. Check that `glib-compile-schemas` and `readelf` are on PATH.

From the repository root, review the list first. Only `--download` requests network access. It fetches pinned archives from Debian and Google into a persistent cache. Review the upstream terms before downloading.

```sh
cd firmware/runtime
python3 -B prepare_runtime.py --list
umask 077
mkdir -p "$HOME/x12-local"
python3 -B prepare_runtime.py --cache "$HOME/x12-local/cache" --download \
  --output "$HOME/x12-local/native"
```

For an offline build, populate the cache with the exact filenames listed by `--list` and omit `--download`. If a package has rotated off the mirror, locate the matching version in the [Debian archive](https://snapshot.debian.org/) and check its SHA-256 against the lock. A missing or different archive stops the build. Keep the original hashes.

The builder extracts packages without invoking their installation scripts, compiles the GTK schema cache and cross-compiles Cage. For these two generated files the reported hashes may vary by build path and compiler. It checks all other selected files against the archived hashes. The browser selection excludes Widevine and the sandbox helper. The prototype launcher already uses a restricted local app window with Chromium sandboxing disabled. Keep it isolated from remote pages and untrusted content.

## Existing kit owners

The original `U1X8_Native_Kiosk_v0.1.0.tar.gz` is optional. This path uses Python 3.10+ and binutils. It verifies the entire archive, extracts selected runtime files and Debian notices, and rebuilds relative links. The old Python launcher, installation scripts and trial data are excluded. Use a new output directory.

```sh
python3 -B prepare_runtime.py --kit "$HOME/Downloads/U1X8_Native_Kiosk_v0.1.0.tar.gz" \
  --output "$HOME/x12-native-reference"
(cd "$HOME/x12-native-reference" && sha256sum -c --quiet SHA256SUMS)
python3 -B prepare_runtime.py --check "$HOME/x12-native-reference"
```

Use `--check` on a local copy of an existing kiosk directory for a strict comparison with the original runtime. Extra files are ignored. Rebuilt Cage or GTK caches can differ from this exact reference. The reference check covers 1,037 files, 165 symbolic links and 183 ARM64 ELF objects. The static dependency check compares direct library names against the staged files and expected system libraries. It does not execute ARM64 programs or confirm the target loader, graphics or touch input.

## Integration boundary

Keep the [signed kiosk source](../src/kiosk/) and the prepared native tree separate during review. The launcher resolves `browser/`, `bin/`, `lib/`, `share/` and `fonts/` relative to its own directory, historically `/userdata/u1x8-kiosk-v0.1.0/`. The React app and `u1x8-app.json` belong together under `/userdata/u1x8-apps/current/`. Use the X12 launcher and app, never the old kit's scripts.

The output is private workstation staging. Its permissions are unsuitable for direct deployment. The target needs the existing non-root `lava` account, appropriate read and execute permissions, DRM, framebuffer and input devices, and local qualification of UI recovery. The launcher's `check` action tests target dependencies separately. A successful host build does not qualify a cold boot. Preserve boot integrity checks and machine-specific qualification records. Keep generated files, downloads and local state out of Git.
