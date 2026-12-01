#!/usr/bin/env python3
"""Check every live Windows installer without installing it (support plan audit, 1 December 2026).

    py -I audit_live_windows.py MANIFEST LOCATORS WORK RESULTS --pluginval EXE --innounp EXE [--reuse DIR] [--only a,b]

MANIFEST is the live `windows-x64.json`; LOCATORS is {slug: storage locator} (store parts). Products are taken
smallest first. One thread downloads (one file at a time, `gh api`, parts in order); the main thread checks.
Runs at idle priority with no console window: nothing is installed, no window opens, no administrator rights.

Per product, one JSON line in RESULTS:
- the installer's bytes and sha256 against the manifest;
- innounp unpack (the pinned build reads Inno Setup 6 and 7); the [Setup] values that matter;
- every VST3 bundle in the payload; the main binary's sha256 against the manifest's vst3Sha256; moduleinfo.json;
- the binary's imports: the Microsoft C++ runtime DLLs need vc_redist in {tmp} (or the DLLs beside the binary),
  WebView2Loader.dll must be beside the binary; a binary that uses WebView2 needs the WebView2 installer in {tmp};
- markers in the binary: the Keygen product id, https://fatberrydsp.com, and "clientRevision" (licensing client
  revision 6 sends it; d0185f0 does not);
- factory preset files in the payload;
- pluginval 1.0.4 at strictness 5 with --skip-gui-tests on each bundle (copied to a plain folder), 15-minute limit.
The unpacked payload is deleted after each product; the installer is kept under WORK/dl.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pefile

CREATE_NO_WINDOW = 0x08000000
IDLE_PRIORITY_CLASS = 0x00000040
CRT = re.compile(r'^(msvcp140.*|vcruntime140.*|concrt140|vccorlib140)\.dll$', re.I)
SYSTEM_OK = re.compile(r'^(kernel32|user32|gdi32|advapi32|shell32|ole32|oleaut32|comdlg32|comctl32|shlwapi|ws2_32|'
                       r'winmm|version|crypt32|bcrypt|ncrypt|secur32|wininet|winhttp|dwmapi|uxtheme|imm32|setupapi|'
                       r'dxgi|d3d11|d3d9|d2d1|dwrite|opengl32|glu32|userenv|rpcrt4|psapi|iphlpapi|dbghelp|shcore|'
                       r'wintrust|netapi32|mpr|powrprof|avrt|dsound|mfplat|mf|mfreadwrite|mfuuid|propsys|'
                       r'windowscodecs|msimg32|usp10|dbgeng|normaliz|ntdll|hid|cfgmgr32|winspool\.drv|'
                       r'api-ms-win-.*|ext-ms-.*|ucrtbase)(\.dll)?$', re.I)


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def run(args, timeout, log: Path | None = None):
    result = subprocess.run([str(a) for a in args], capture_output=True, text=True, errors='replace', timeout=timeout,
                            stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
    if log:
        log.write_text(result.stdout + '\n--- stderr ---\n' + result.stderr, encoding='utf-8')
    return result


def fetch(slug: str, locator: dict, size: int, sha: str, target: Path, reuse: Path | None) -> str:
    if target.exists() and target.stat().st_size == size and digest(target) == sha:
        return 'cached'
    if reuse:
        old = reuse / slug / 'installer-win.exe'
        if old.exists() and old.stat().st_size == size and digest(old) == sha:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(old, target)
            return 'reused'
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix('.part')
    with partial.open('wb') as out:
        for part in locator['parts']:
            for attempt in range(4):
                start = out.tell()
                got = subprocess.run(['gh', 'api', '-H', 'Accept: application/octet-stream',
                                      f"repos/{locator['repository']}/releases/assets/{part['assetId']}"],
                                     stdout=out, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                     creationflags=CREATE_NO_WINDOW, timeout=3600)
                if got.returncode == 0 and out.tell() - start == part['bytes']:
                    break
                out.seek(start)
                out.truncate()
                time.sleep(10)
            else:
                raise RuntimeError(f"part {part['assetId']} failed: {got.stderr[-300:]!r}")
    partial.replace(target)
    return 'downloaded'


def setup_values(script: Path) -> dict:
    text = script.read_text(encoding='utf-8-sig', errors='replace')
    block = re.search(r'^\[Setup\]\s*$(.*?)(?=^\[)', text, re.M | re.S)
    values = dict(l.strip().split('=', 1) for l in (block.group(1) if block else '').splitlines()
                  if '=' in l and not l.strip().startswith(';'))
    keep = ('AppName', 'AppVersion', 'AppId', 'DefaultDirName', 'PrivilegesRequired', 'ArchitecturesInstallIn64BitMode',
            'ArchitecturesAllowed', 'MinVersion', 'UninstallFilesDir', 'OutputBaseFilename')
    return {k: values[k] for k in keep if k in values}


def imports(binary: Path) -> dict:
    pe = pefile.PE(str(binary), fast_load=True)
    pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_IMPORT'],
                                           pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT']])
    normal = sorted({e.dll.decode(errors='replace') for e in getattr(pe, 'DIRECTORY_ENTRY_IMPORT', [])})
    delayed = sorted({e.dll.decode(errors='replace') for e in getattr(pe, 'DIRECTORY_ENTRY_DELAY_IMPORT', [])})
    machine = hex(pe.FILE_HEADER.Machine)
    pe.close()
    return {'machine': machine, 'imports': normal, 'delayImports': delayed}


def check(slug: str, rec: dict, installer: Path, work: Path, tools: argparse.Namespace) -> dict:
    out: dict = {'slug': slug, 'version': rec['version'], 'pluginVersion': rec.get('pluginVersion'),
                 'manifestClient': rec.get('licensingClientCommit'), 'problems': [], 'notes': []}
    problems, notes = out['problems'], out['notes']
    out['installerBytes'] = installer.stat().st_size
    out['installerSha256OK'] = digest(installer) == rec['sha256'] and installer.stat().st_size == rec['sizeBytes']
    if not out['installerSha256OK']:
        problems.append('installer bytes differ from the manifest')
    x = work / 'x' / slug
    shutil.rmtree(x, ignore_errors=True)
    x.mkdir(parents=True)
    logs = work / 'logs'
    unpack = run([tools.innounp, '-x', '-a', '-m', '-y', '-b', f'-d{x}', installer], 1800, logs / f'{slug}.innounp.txt')
    out['unpacked'] = unpack.returncode == 0
    if not out['unpacked']:
        problems.append(f'innounp failed ({unpack.returncode})')
        return out
    iss = x / 'install_script.iss'
    out['setup'] = setup_values(iss) if iss.exists() else {}
    script_text = iss.read_text(encoding='utf-8-sig', errors='replace') if iss.exists() else ''
    tmp = sorted(p.name for p in (x / '{tmp}').iterdir()) if (x / '{tmp}').exists() else []
    out['tmpInstallers'] = [n for n in tmp if n.lower().endswith('.exe')]
    out['vcRedistInTmp'] = any('vc_redist' in n.lower() or 'vcredist' in n.lower() for n in tmp)
    out['webView2InTmp'] = any('webview2' in n.lower() for n in tmp)
    out['scriptRunsVcRedist'] = 'vc_redist' in script_text.lower() or 'vcredist' in script_text.lower()
    out['scriptRunsWebView2'] = 'webview2' in script_text.lower()
    bundles = sorted({p.parent.parent.parent for p in x.rglob('*.vst3') if p.is_file()
                      and p.parent.name == 'x86_64-win' and p.parent.parent.name == 'Contents'})
    out['bundles'] = [str(b.relative_to(x)).replace('\\', '/') for b in bundles]
    if not bundles:
        problems.append('no VST3 bundle in the payload')
        return out
    presets = [p for p in x.rglob('*') if p.suffix.lower() in ('.vstpreset', '.fxp', '.fxb')]
    out['factoryPresets'] = len(presets)
    out['payloadFiles'] = sum(1 for p in x.rglob('*') if p.is_file() and p.parts[len(x.parts)] not in ('{tmp}', 'embedded'))
    out['bundleChecks'] = []
    for bundle in bundles:
        binary = next((bundle / 'Contents' / 'x86_64-win').glob('*.vst3'))
        data = binary.read_bytes()
        b = {'bundle': bundle.name, 'binarySha256': digest(binary), 'binaryBytes': len(data)}
        b['matchesManifest'] = b['binarySha256'] == rec.get('vst3Sha256')
        b['moduleInfo'] = (bundle / 'Contents' / 'Resources' / 'moduleinfo.json').exists() or \
            (bundle / 'Contents' / 'moduleinfo.json').exists()
        b['keygenProductIdInBinary'] = rec.get('keygenProductId', '').encode() in data
        b['originInBinary'] = b'https://fatberrydsp.com' in data
        b['clientRevisionMarker'] = b'clientRevision' in data
        b['usesWebView2'] = b'CreateCoreWebView2EnvironmentWithOptions' in data or b'WebView2Loader' in data
        try:
            b.update(imports(binary))
        except Exception as error:  # a broken PE is itself a finding
            b['peError'] = str(error)
        dlls = [d.lower() for d in b.get('imports', []) + b.get('delayImports', [])]
        beside = {p.name.lower() for p in binary.parent.iterdir()}
        crt = [d for d in dlls if CRT.match(d)]
        b['needsVcRuntime'] = crt
        if crt and not out['vcRedistInTmp'] and not all(d in beside for d in crt):
            problems.append(f'{bundle.name}: imports {", ".join(crt)} but the installer carries no VC++ runtime')
        if 'webview2loader.dll' in dlls and 'webview2loader.dll' not in beside:
            problems.append(f'{bundle.name}: imports WebView2Loader.dll, which is not beside the binary')
        if b['usesWebView2'] and not out['webView2InTmp']:
            problems.append(f'{bundle.name}: uses WebView2 but the installer carries no WebView2 installer')
        other = [d for d in dlls if not CRT.match(d) and not SYSTEM_OK.match(d) and d not in beside and d != 'webview2loader.dll']
        if other:
            notes.append(f'{bundle.name}: other imports {other}')
        if b.get('machine') not in ('0x8664',):
            problems.append(f'{bundle.name}: machine {b.get("machine")} is not x64')
        if not b['moduleInfo']:
            notes.append(f'{bundle.name}: no moduleinfo.json')
        if not b['keygenProductIdInBinary']:
            notes.append(f'{bundle.name}: Keygen product id not found in the binary')
        if bundle == bundles[0] and not b['matchesManifest']:
            if any(digest(next((bb / 'Contents' / 'x86_64-win').glob('*.vst3'))) == rec.get('vst3Sha256') for bb in bundles):
                notes.append('manifest vst3Sha256 matches another bundle in the payload')
            else:
                problems.append('no payload binary matches the manifest vst3Sha256')
        # pluginval on a copy in a plain folder (braces in innounp's folder names upset some hosts)
        pv = work / 'pv' / slug / bundle.name
        shutil.rmtree(pv.parent, ignore_errors=True)
        shutil.copytree(bundle, pv)
        started = time.time()
        try:
            res = run([tools.pluginval, '--strictness-level', '5', '--skip-gui-tests', '--validate-in-process',
                       '--timeout-ms', '120000', '--validate', pv], 900, logs / f'{slug}.{bundle.stem}.pluginval.txt')
            b['pluginval'] = 'passed' if res.returncode == 0 else f'failed ({res.returncode})'
            fails = [l.strip() for l in res.stdout.splitlines() if '!!!' in l or 'FAILED' in l.upper()]
            b['pluginvalFailures'] = fails[:12]
        except subprocess.TimeoutExpired:
            b['pluginval'] = 'timed out (15 min)'
        b['pluginvalSeconds'] = round(time.time() - started)
        if b['pluginval'] != 'passed':
            problems.append(f'{bundle.name}: pluginval {b["pluginval"]}')
        shutil.rmtree(pv.parent, ignore_errors=True)
        out['bundleChecks'].append(b)
    shutil.rmtree(x, ignore_errors=True)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('manifest', type=Path)
    ap.add_argument('locators', type=Path)
    ap.add_argument('work', type=Path)
    ap.add_argument('results', type=Path)
    ap.add_argument('--pluginval', type=Path, required=True)
    ap.add_argument('--innounp', type=Path, required=True)
    ap.add_argument('--reuse', type=Path)
    ap.add_argument('--only', default='')
    tools = ap.parse_args()
    if sys.platform == 'win32':
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), IDLE_PRIORITY_CLASS)
    releases = json.loads(tools.manifest.read_text(encoding='utf-8'))['releases']
    locators = json.loads(tools.locators.read_text(encoding='utf-8'))
    only = {s for s in tools.only.split(',') if s}
    done = set()
    if tools.results.exists():
        done = {json.loads(l)['slug'] for l in tools.results.read_text(encoding='utf-8').splitlines() if l.strip()}
    todo = sorted((r for r in releases if (not only or r['slug'] in only) and r['slug'] not in done),
                  key=lambda r: r['sizeBytes'])
    (tools.work / 'logs').mkdir(parents=True, exist_ok=True)
    ready: queue.Queue = queue.Queue(maxsize=3)

    def downloader():
        for rec in todo:
            target = tools.work / 'dl' / rec['slug'] / 'installer-win.exe'
            loc = locators.get(rec['slug'])
            try:
                if not loc or loc.get('plainFile'):
                    raise RuntimeError('no store locator')
                how = fetch(rec['slug'], loc, rec['sizeBytes'], rec['sha256'], target, tools.reuse)
                ready.put((rec, target, how, None))
            except Exception as error:
                ready.put((rec, target, 'failed', str(error)))
        ready.put(None)

    threading.Thread(target=downloader, daemon=True).start()
    while True:
        item = ready.get()
        if item is None:
            break
        rec, target, how, error = item
        started = time.time()
        if error:
            result = {'slug': rec['slug'], 'problems': [f'download failed: {error}'], 'notes': []}
        else:
            try:
                result = check(rec['slug'], rec, target, tools.work, tools)
            except Exception as exc:
                result = {'slug': rec['slug'], 'problems': [f'audit error: {exc!r}'], 'notes': []}
        result['fetch'] = how
        result['seconds'] = round(time.time() - started)
        with tools.results.open('a', encoding='utf-8') as out:
            out.write(json.dumps(result) + '\n')
        print(rec['slug'], 'problems' if result['problems'] else 'ok', result['problems'][:3], flush=True)


if __name__ == '__main__':
    main()
