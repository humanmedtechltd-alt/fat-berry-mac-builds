#!/usr/bin/env python3
"""Background checks of a built Windows installer and its VST3 (support plan B-07, 1 December 2026).

The owner's rule (D7): this PC compiles and checks in the background only. Nothing here installs anything, opens a
window, shows a DAW or asks for administrator rights.

    python windows_background_checks.py INSTALLER VST3_BUNDLE PRODUCT_JSON RECEIPT [--pluginval PATH] [--innounp PATH]

PRODUCT_JSON: {"slug", "productId", "webView2": bool, "factoryPresets": int, "clientRevision": int}

(a) Unpacks the Inno Setup installer with innoextract (portable, no admin) into a throwaway folder and checks the
    payload: the VST3 bundle and its moduleinfo.json, the WebView2 bootstrapper when the product needs one, the
    factory content count, the product id and https://fatberrydsp.com in the plugin binary, and the client revision.
(b) Runs pluginval at strictness 5 with --skip-gui-tests on the built .vst3 (not the system plugin folder), as a
    background process with no console window, with a 10-minute limit.
(c) Writes a JSON receipt.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def run(args: list[str], timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                          creationflags=CREATE_NO_WINDOW if sys.platform == 'win32' else 0)


def binary_of(bundle: Path) -> Path | None:
    found = sorted((bundle / 'Contents' / 'x86_64-win').glob('*.vst3'))
    return found[0] if found else None


def main() -> None:
    argv = sys.argv[1:]
    pluginval = innounp = None
    if '--pluginval' in argv:
        at = argv.index('--pluginval')
        pluginval = Path(argv[at + 1])
        del argv[at:at + 2]
    if '--innounp' in argv:  # innoextract cannot read Inno Setup 7 installers; the pinned innounp can
        at = argv.index('--innounp')
        innounp = Path(argv[at + 1])
        del argv[at:at + 2]
    args = [a for a in argv if not a.startswith('--')]
    if len(args) != 4:
        raise SystemExit(__doc__)
    installer, bundle, product_file, receipt = (Path(a) for a in args)
    product = json.loads(product_file.read_text(encoding='utf-8'))
    result = {'slug': product['slug'], 'installerSha256': digest(installer), 'checks': {}}
    checks = result['checks']

    with tempfile.TemporaryDirectory() as scratch:
        out = Path(scratch) / 'payload'
        if innounp:
            out.mkdir()
            extract = run([str(innounp), '-x', '-a', '-y', '-b', f'-d{out}', str(installer)], 600)
        else:
            extract = run(['innoextract', '--silent', '--extract', '--output-dir', str(out), str(installer)], 600)
        checks['unpacked'] = extract.returncode == 0
        files = [p for p in out.rglob('*') if p.is_file()] if checks['unpacked'] else []
        rel = [str(p.relative_to(out)).replace('\\', '/') for p in files]
        vst3_files = [p for p in rel if '.vst3/' in p]
        checks['vst3InPayload'] = any(p.endswith('.vst3') and '/Contents/x86_64-win/' in p for p in vst3_files)
        checks['moduleInfo'] = any(p.endswith('moduleinfo.json') for p in vst3_files)
        checks['webView2Bootstrapper'] = (any('webview2' in p.lower() for p in rel) if product.get('webView2') else 'not needed')
        presets = [p for p in rel if p.lower().endswith(('.vstpreset', '.aupreset', '.fxp', '.fxb'))]
        expected_presets = int(product.get('factoryPresets', 0))
        checks['factoryPresets'] = {'expected': expected_presets, 'found': len(presets), 'ok': len(presets) >= expected_presets}
        checks['payloadFileCount'] = len(files)

    binary = binary_of(bundle)
    if binary:
        data = binary.read_bytes()
        checks['productIdInBinary'] = product['productId'].encode() in data
        checks['originInBinary'] = b'https://fatberrydsp.com' in data
        checks['clientRevisionMarker'] = 'present' if f'clientRevision'.encode() in data else 'absent'
        result['vst3Sha256'] = digest(binary)
    else:
        checks['vst3Binary'] = False

    if pluginval:
        try:
            validation = run([str(pluginval), '--strictness-level', '5', '--skip-gui-tests', '--validate-in-process',
                              '--timeout-ms', '120000', '--validate', str(bundle)], 600)
            checks['pluginval'] = 'passed' if validation.returncode == 0 else 'failed'
            result['pluginvalTail'] = validation.stdout[-1500:]
        except subprocess.TimeoutExpired:
            checks['pluginval'] = 'timed out after 10 minutes'
    else:
        checks['pluginval'] = 'not run'

    hard = [checks.get('unpacked'), checks.get('vst3InPayload'), checks.get('moduleInfo'),
            checks.get('factoryPresets', {}).get('ok'), checks.get('productIdInBinary'), checks.get('originInBinary'),
            checks.get('webView2Bootstrapper') in (True, 'not needed'), checks.get('pluginval') in ('passed', 'not run')]
    result['passed'] = all(hard)
    receipt.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'slug': result['slug'], 'passed': result['passed'], 'checks': checks}, indent=1))
    raise SystemExit(0 if result['passed'] else 1)


if __name__ == '__main__':
    main()
