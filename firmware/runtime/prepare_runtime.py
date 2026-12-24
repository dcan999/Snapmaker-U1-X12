"""Stage the native touchscreen runtime in a new workstation directory."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen
import zipfile

HERE = Path(__file__).resolve().parent
LOCK = json.loads((HERE / 'runtime.lock.json').read_text())
KIT = '3ff3613039f1759cf8595d55a2ff76d253854277b498ae1c49bc72781e6850a6'
SCHEMA = 'share/glib-2.0/schemas/gschemas.compiled'
SYSTEM = {'libc.so.6', 'libm.so.6', 'libdl.so.2', 'libpthread.so.0',
          'librt.so.1', 'libresolv.so.2', 'libutil.so.1', 'ld-linux-aarch64.so.1'}


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def check(path, expected):
    if path.is_symlink() or not path.is_file() or digest(path) != expected:
        raise ValueError(f'Missing or incorrect SHA-256: {path}')


def records():
    entries = [LOCK['chrome'], *LOCK['cage_sources'], *LOCK['packages'].values()]
    for group in LOCK['build'].values():
        entries.extend(group)
    for url, sha in entries:
        yield ('https://deb.debian.org/debian/' + url if url.startswith('pool/') else url, sha)


def fetch(cache, online):
    cache.mkdir(parents=True, exist_ok=True)
    def one(record):
        url, sha = record
        target = cache / Path(url).name
        if not target.exists() and online:
            with tempfile.TemporaryDirectory(dir=cache) as t:
                tmp = Path(t) / target.name
                with urlopen(url, timeout=120) as src, tmp.open('xb') as dst:
                    shutil.copyfileobj(src, dst)
                check(tmp, sha)
                tmp.rename(target)
        check(target, sha)
    items = list(records())
    if len({Path(u).name for u, _ in items}) != len(items):
        raise ValueError('Duplicate cache name')
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(one, items))
    print(f'Verified {len(items)} source archives and packages.')


def write_file(out, name, stream):
    path = out / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as dst:
        shutil.copyfileobj(stream, dst)


def from_kit(archive, out):
    check(archive, KIT)
    with tarfile.open(archive, 'r|gz') as tar:
        for entry in tar:
            name = entry.name.removeprefix('u1x8-kiosk-v0.1.0/')
            if entry.isfile() and (name in LOCK['files'] or
                                   re.fullmatch(r'licenses/debian/[\w.+-]+\.copyright', name)):
                with tar.extractfile(entry) as src:
                    write_file(out, name, src)


def run(*cmd, cwd=None):
    subprocess.run(cmd, check=True, cwd=cwd)


def build_cage(cache, work, out):
    for arch, group in LOCK['build'].items():
        dest = work / ('toolchain' if arch == 'amd64' else 'sysroot')
        for filename, _ in group:
            run('dpkg-deb', '-x', cache / Path(filename).name, dest)
    src = work / 'source'
    src.mkdir()
    for url, _ in LOCK['cage_sources']:
        run('tar', '--no-same-owner', '-xf', cache / Path(url).name, '-C', src)
    patches = src / 'debian/patches'
    cage = src / 'cage-0.1.4'
    for patch in (patches / 'series').read_text().splitlines():
        if patch.strip() and not patch.startswith('#'):
            run('patch', '--batch', '--fuzz=0', '-p1', '-i', patches / patch, cwd=cage)
    shutil.copyfile(HERE / 'build_cage.py', work / 'build_cage.py')
    run(sys.executable, work / 'build_cage.py', '--runtime', out)
    shutil.copyfile(work / 'out/cage', out / 'bin/cage')
    shutil.copyfile(cage / 'LICENSE', out / 'licenses/cage-LICENSE')


def from_cache(cache, work, out):
    # Match package members by content so SONAME aliases and Debian paths
    # cannot change which ARM64 libraries enter the runtime.
    wanted = {}
    for name, sha in LOCK['files'].items():
        if not name.startswith('browser/') and name not in ('bin/cage', SCHEMA):
            wanted.setdefault(sha, []).append(name)
    notices = out / 'licenses/debian'
    notices.mkdir(parents=True)
    for package, (filename, _) in LOCK['packages'].items():
        root = work / 'packages' / package
        run('dpkg-deb', '-x', cache / Path(filename).name, root)
        notice = root / 'usr/share/doc' / package / 'copyright'
        if notice.is_file() and notice.resolve().is_relative_to(root):
            shutil.copyfile(notice, notices / (package + '.copyright'))
        for path in root.rglob('*'):
            if path.is_symlink() or not path.is_file():
                continue
            for name in wanted.pop(digest(path), []):
                with path.open('rb') as stream:
                    write_file(out, name, stream)
    if wanted:
        raise ValueError('Missing package contents: ' + str(list(wanted.values())[:8]))
    run('glib-compile-schemas', '--strict', (out / SCHEMA).parent)
    with zipfile.ZipFile(cache / Path(LOCK['chrome'][0]).name) as z:
        for name in LOCK['files']:
            if name.startswith('browser/'):
                with z.open('chrome-linux-arm64/' + name[8:]) as stream:
                    write_file(out, name, stream)
    link_files(out)
    build_cage(cache, work, out)


def link_files(out):
    (out / 'share/gio-modules').mkdir(exist_ok=True, parents=True)
    for name, target in LOCK['links'].items():
        path = out / name
        if Path(target).name != target or target in ("", ".", ".."):
            raise ValueError('Unresolved runtime link: ' + name)
        path.symlink_to(target)


def verify(out, rebuilt=False):
    names = {Path(n).name for n in (*LOCK['files'], *LOCK['links'])
             if Path(n).parent.as_posix() in ('lib', 'browser')}
    count = 0
    hashes = []
    for name, expected in LOCK['files'].items():
        path = out / name
        if not path.resolve().is_relative_to(out.resolve()):
            raise ValueError('External path: ' + name)
        if name in LOCK['executables'] and not os.access(path, os.X_OK):
            raise ValueError('Expected executable: ' + name)
        if rebuilt and name in ('bin/cage', SCHEMA):
            if not path.is_file() or not path.stat().st_size:
                raise ValueError('Missing generated output: ' + name)
            print(name, 'generated SHA-256', digest(path))
        else:
            check(path, expected)
        hashes.append(digest(path) + '  ' + name)
        with path.open('rb') as src:
            header = src.read(20)
        if header[:4] != b'\x7fELF':
            continue
        if header[4:6] != b'\x02\x01' or header[18:20] != b'\xb7\x00':
            raise ValueError('Expected ARM64 ELF: ' + name)
        dyn = subprocess.check_output(['readelf', '-dW', path], text=True)
        missing = set(re.findall(r'\(NEEDED\).*?\[(.*?)\]', dyn)) - names - SYSTEM
        if missing:
            raise ValueError(f'{name} missing libraries: {sorted(missing)}')
        count += 1
    for name, target in LOCK['links'].items():
        path = out / name
        if (not path.is_symlink() or os.readlink(path) != target or not path.is_file()
                or not path.resolve().is_relative_to(out.resolve())):
            raise ValueError('Invalid link: ' + name)
    syms = subprocess.check_output(['readelf', '-Ws', out / 'bin/cage'], text=True)
    if 'wlr_xwayland' in syms:
        raise ValueError('Expected Wayland-only Cage')
    print(f'Checked {len(hashes)} files, {len(LOCK["links"])} links and {count} ARM64 ELF objects.')
    return hashes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--kit', type=Path, help='Existing original native kiosk .tar.gz')
    group.add_argument('--cache', type=Path, help='Directory of pinned upstream inputs')
    group.add_argument('--check', type=Path, help='Compare a local runtime with the archived reference')
    group.add_argument('--list', action='store_true', help='Print SHA-256 and upstream URL')
    parser.add_argument('--download', action='store_true', help='Fetch missing cache inputs')
    parser.add_argument('--output', type=Path, help='New private directory outside the checkout')
    args = parser.parse_args()
    if args.download and not args.cache:
        parser.error('--download requires --cache')
    if args.check:
        if args.output:
            parser.error('--check reads only. Omit --output')
        verify(args.check.resolve())
        return
    if args.list:
        for url, sha in records():
            print(sha, url)
        return
    if not args.output or not args.output.parent.is_dir() or os.path.lexists(args.output):
        parser.error('Supply a new --output under an existing directory')
    target = args.output.resolve()
    if target.is_relative_to(HERE.parents[1]):
        parser.error('Keep output outside the checkout')
    os.umask(0o077)
    if args.cache:
        cache = args.cache.resolve()
        if cache.is_relative_to(HERE.parents[1]) or cache.is_relative_to(target):
            parser.error('Keep cache outside the checkout and output')
        fetch(cache, args.download)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        work = Path(tmp)
        out = work / 'runtime'
        out.mkdir()
        if args.kit:
            from_kit(args.kit, out)
            link_files(out)
        else:
            from_cache(cache, work, out)
        for name in LOCK['executables']:
            (out / name).chmod(0o755)
        hashes = verify(out, rebuilt=bool(args.cache))
        (out / 'SHA256SUMS').write_text('\n'.join(hashes) + '\n')
        if os.path.lexists(target):
            raise ValueError('Output appeared during preparation')
        out.rename(target)
    print('Private workstation staging only:', target)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f'Preparation failed: {exc}')
