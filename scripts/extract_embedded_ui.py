#!/usr/bin/env python3
"""Take a plugin's embedded web interface out of its live binary (support plan, 1 December 2026).

    python extract_embedded_ui.py BINARY OUT_DIR [--expect-files N]     prints one JSON object

Band Practice keeps its interface as a zip inside the plugin binary (JUCE BinaryData `BpUi.zip`, made by
cmake/EmbedUi.cmake from ui/dist). ui/dist is ignored by Git and built with npm and Emscripten, so a rebuild takes the
interface customers already have: the zip holding index.html is found by its end-of-central-directory record,
checked, and unpacked into OUT_DIR. A universal Mac binary holds one copy per architecture; every copy must hold the
same files, or the run stops. The JSON lists every file with its size and sha256, so a rebuilt binary's interface can
be compared file for file (the zip bytes themselves differ by tool and order, the files must not).
"""
import argparse
import hashlib
import io
import json
import re
import shutil
import zipfile
from pathlib import Path


def embedded_zips(data: bytes) -> list[zipfile.ZipFile]:
    found = []
    for match in re.finditer(rb'PK\x05\x06', data):
        eocd = match.start()
        cd_size = int.from_bytes(data[eocd + 12:eocd + 16], 'little')
        cd_offset = int.from_bytes(data[eocd + 16:eocd + 20], 'little')
        start = eocd - cd_size - cd_offset
        if start < 0:
            continue
        end = eocd + 22 + int.from_bytes(data[eocd + 20:eocd + 22], 'little')
        try:
            archive = zipfile.ZipFile(io.BytesIO(data[start:end]))
            if archive.testzip() is not None:
                continue
        except Exception:
            continue
        if any(n.rstrip('/').endswith('index.html') for n in archive.namelist()):
            found.append(archive)
    return found


def listing(archive: zipfile.ZipFile) -> dict:
    return {i.filename: {'bytes': i.file_size, 'sha256': hashlib.sha256(archive.read(i)).hexdigest()}
            for i in archive.infolist() if not i.is_dir()}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('binary', type=Path)
    ap.add_argument('out', type=Path)
    ap.add_argument('--expect-files', type=int)
    a = ap.parse_args()
    zips = embedded_zips(a.binary.read_bytes())
    if not zips:
        raise SystemExit('no embedded zip with index.html in ' + str(a.binary))
    files = listing(zips[0])
    for other in zips[1:]:
        if listing(other) != files:
            raise SystemExit('the binary holds embedded interfaces that differ; stop')
    if a.expect_files is not None and len(files) != a.expect_files:
        raise SystemExit(f'expected {a.expect_files} files, found {len(files)}')
    if a.out.exists():
        shutil.rmtree(a.out)
    a.out.mkdir(parents=True)
    for name in files:
        target = (a.out / name).resolve()
        if not target.is_relative_to(a.out.resolve()):
            raise SystemExit('unsafe path in the embedded zip: ' + name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(zips[0].read(name))
    print(json.dumps({'binary': str(a.binary), 'copies': len(zips), 'files': files}, indent=1))


if __name__ == '__main__':
    main()
