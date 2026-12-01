#!/usr/bin/env python3
"""Rebuild a live Windows installer around a freshly compiled VST3 bundle (support plan P-03, 1 December 2026).

    python repack_windows.py --live INSTALLER --bundle NEW_BUNDLE_DIR --version X.Y.Z --tools TOOLS --tooling RT
                             --work WORK [--product-iss ISS] [--minimum-windows 10.0.17763]

The October Windows indexes (product setup lines, file entries and installer code) were not kept, so the contract
is rebuilt from the two things that made it: the live installer itself (innounp's decompiled [Setup], [Files] and the
other sections, and its payload) and the product's own installer source ([Code] of its .iss). The installer is then
written by the unchanged installer_script.write_script and compiled with the pinned Inno Setup from TOOLS, as
build_windows.py did. Everything else in the payload stays byte for byte; only the plugin bundle is replaced.

TOOLS holds innounp.exe, inno/ISCC.exe and VC_redist.x64.exe (windows-tools-<sha>.zip). RT is the private release
tooling snapshot (windows-release-tooling-<sha>.tar.gz), which holds the installer design kit, the runtime includes
and the Microsoft WebView2 bootstrapper. Nothing is installed and no window opens (D7).

Writes WORK/release/installer-win.exe and WORK/release/repack.json (hashes, the payload inventory and the checks).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from installer_script import write_script  # noqa: E402

DROPPED_SETUP_KEYS = {'outputbasefilename', 'compression', 'solidcompression', 'wizardstyle', 'wizardimagefile',
                      'wizardsmallimagefile', 'wizardresizable', 'wizardbackcolor', 'privilegesrequired', 'minversion',
                      'outputdir', 'showlanguagedialog'}
VERSIONED_SETUP_KEYS = {'appversion', 'appvername', 'uninstalldisplayname'}
KEPT_SECTIONS = {'[installdelete]', '[uninstalldelete]', '[registry]', '[dirs]', '[run]', '[uninstallrun]', '[icons]',
                 '[ini]'}
RUNTIME = 'FatBerry-VC_redist.x64.exe'
WEBVIEW = 'FatBerry-WebView2Setup.exe'


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def run(*args: str, log: Path) -> None:
    with log.open('a', encoding='utf-8') as out:
        out.write('\n$ ' + ' '.join(args) + '\n')
        out.flush()
        result = subprocess.run(args, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=1800)
    if result.returncode:
        raise SystemExit(f'failed ({result.returncode}): {args[0]}; see {log}')


def sections(script: str) -> list[tuple[str, list[str]]]:
    found, name, lines = [], None, []
    for line in script.splitlines():
        stripped = line.strip()
        if re.fullmatch(r'\[[A-Za-z]+\]', stripped):
            if name:
                found.append((name, lines))
            name, lines = stripped, []
        elif name and stripped and not stripped.startswith(';'):
            lines.append(line.rstrip())
    if name:
        found.append((name, lines))
    return found


def source_of(entry: str) -> str:
    match = re.match(r'\s*Source:\s*"([^"]+)"', entry, re.I)
    if not match:
        raise ValueError('Unreadable [Files] entry: ' + entry)
    return match.group(1)


def extract(tools: Path, installer: Path, destination: Path, log: Path) -> None:
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    run(str(tools / 'innounp.exe'), '-t', '-b', '-q', str(installer), log=log)
    run(str(tools / 'innounp.exe'), '-x', '-a', '-m', '-y', '-b', f'-d{destination}', str(installer), log=log)


def product_code(iss: Path | None) -> str:
    """The product's own [Code], without the runtime include (write_script adds the pinned runtime itself)."""
    if not iss:
        return ''
    text = iss.read_text(encoding='utf-8-sig')
    start = re.search(r'^\[Code\]\s*$', text, re.M)
    if not start:
        return ''
    code = text[start.start():]
    code = re.sub(r'^#ifdef VcRedistPath\s*\n\s*#include[^\n]*\n#endif\s*$', '', code, flags=re.M)
    if re.search(r'^#include', code, re.M):
        raise ValueError('Unexpected #include in the product [Code]: review ' + str(iss))
    return code.rstrip() + '\n'


def inventory(root: Path, top: Path) -> list[dict]:
    return [{'path': p.relative_to(root).as_posix(), 'bytes': p.stat().st_size, 'sha256': digest(p)}
            for p in sorted(top.rglob('*')) if p.is_file()]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('--live', type=Path, required=True)
    ap.add_argument('--bundle', type=Path, required=True)
    ap.add_argument('--version', required=True)
    ap.add_argument('--tools', type=Path, required=True)
    ap.add_argument('--tooling', type=Path, required=True)
    ap.add_argument('--work', type=Path, required=True)
    ap.add_argument('--product-iss', type=Path)
    ap.add_argument('--minimum-windows', default='10.0')
    ap.add_argument('--webview2-minimum-major', type=int, default=140)
    ap.add_argument('--slug', help='OutputSlug; defaults to the last folder of UninstallFilesDir')
    a = ap.parse_args()
    if not re.fullmatch(r'\d+\.\d+\.\d+', a.version):
        raise SystemExit('version must be X.Y.Z')
    work = a.work.resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    log = work / 'repack.log'
    tools, tooling, bundle = a.tools.resolve(), a.tooling.resolve(), a.bundle.resolve()
    if not (bundle / 'Contents').is_dir():
        raise SystemExit('not a VST3 bundle: ' + str(bundle))

    original = work / 'original'
    extract(tools, a.live.resolve(), original, log)
    script = (original / 'install_script.iss').read_text(encoding='utf-8-sig')
    parsed = sections(script)
    setup = next(lines for name, lines in parsed if name.lower() == '[setup]')
    files = next(lines for name, lines in parsed if name.lower() == '[files]')
    values = {line.split('=', 1)[0].strip().lower(): line.split('=', 1)[1] for line in setup if '=' in line}
    old_version = values['appversion'].strip()
    name = values['appname'].strip()

    tmp_sources = {Path(source_of(e)).name for e in files if source_of(e).lower().startswith('{tmp}\\')}
    runtime_imports = RUNTIME in tmp_sources
    webview = WEBVIEW in tmp_sources
    product_entries = [e for e in files if not source_of(e).lower().startswith('{tmp}\\')]
    bundle_name = bundle.name
    marker = '\\' + bundle_name.lower() + '\\'
    in_bundle = [e for e in product_entries if marker in source_of(e).lower()]
    others = [e for e in product_entries if e not in in_bundle]
    if not in_bundle:
        raise SystemExit(f'the live installer has no {bundle_name}')
    first = source_of(in_bundle[0])
    root = first[:first.lower().index(marker)]  # {app}, or {commoncf64}\VST3 where a product installs there directly
    if any(not source_of(e).startswith(root + '\\' + bundle_name + '\\') for e in in_bundle):
        raise SystemExit('the bundle is installed under more than one root')
    root_rel = root.replace('\\', '/')

    payload = work / 'payload'
    shutil.copytree(original, payload, ignore=shutil.ignore_patterns('embedded', 'install_script.iss'))
    old_bundle = payload / root_rel / bundle_name
    old_files = inventory(payload, old_bundle)
    shutil.rmtree(old_bundle)
    shutil.copytree(bundle, old_bundle)
    built = {f['path'] for f in inventory(payload, old_bundle)}
    # Resources the release added beside the build (the licensing font notices of the October contract's
    # additionalPayloadFiles) are carried over unchanged; the plugin binaries always come from the new build.
    carried = []
    for item in old_files:
        if item['path'] in built or '/Contents/x86_64-win/' in item['path'] or '/Contents/Resources/' not in item['path']:
            continue
        source = original / item['path']
        target = payload / item['path']
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        carried.append(item['path'])
    new_files = inventory(payload, old_bundle)
    lost = sorted({f['path'] for f in old_files} - {f['path'] for f in new_files})
    if lost:
        raise SystemExit('the new bundle lacks files the live one had: ' + ', '.join(lost))

    def entry_for(relative: str) -> str:
        windows = relative.replace('/', '\\')
        return (f'Source: "@PAYLOAD@\\{windows}"; DestDir: "{str(Path(windows).parent)}"; Flags: ignoreversion')

    file_entries = [entry_for(f['path']) for f in new_files]
    for entry in others:
        source = source_of(entry)
        file_entries.append(entry.replace(f'"{source}"', f'"@PAYLOAD@\\{source}"', 1))
    other_files = [f for f in inventory(payload, payload) if not f['path'].startswith(root_rel + '/' + bundle_name + '/')
                   and not f['path'].startswith('{tmp}/')]

    setup_lines = []
    for line in setup:
        key = line.split('=', 1)[0].strip().lower()
        if key in DROPPED_SETUP_KEYS:
            continue
        if key in VERSIONED_SETUP_KEYS:
            line = line.replace(old_version, a.version)
        setup_lines.append(line)
    additional = ['\n'.join([section, *lines]) for section, lines in parsed if section.lower() in KEPT_SECTIONS]

    redist = tools / 'VC_redist.x64.exe'
    runtime = {'sha256': digest(redist), 'version': subprocess.run(
        ['pwsh', '-NoProfile', '-Command', f"(Get-Item -LiteralPath '{redist}').VersionInfo.FileVersion"],
        capture_output=True, text=True, check=True).stdout.strip()}
    product = {'name': name, 'version': a.version, 'vst3Bundle': bundle_name, 'slug': a.slug or values['uninstallfilesdir'].strip().rsplit('\\', 1)[-1],
               'setup': setup_lines, 'minimumWindows': a.minimum_windows, 'fileEntries': file_entries,
               'additionalSections': additional, 'installerCode': product_code(a.product_iss),
               'runtimeImports': ['vcruntime140.dll'] if runtime_imports else []}
    if webview:
        bootstrapper = tooling / 'release-assets/runtimes/MicrosoftEdgeWebView2Setup.exe'
        live_bootstrapper = original / '{tmp}' / WEBVIEW
        if digest(bootstrapper) != digest(live_bootstrapper):
            raise SystemExit('the WebView2 bootstrapper in the tooling differs from the live installer\'s')
        product['webView2Runtime'] = {'toolingPath': 'release-assets/runtimes/MicrosoftEdgeWebView2Setup.exe',
                                      'bytes': bootstrapper.stat().st_size, 'sha256': digest(bootstrapper),
                                      'minimumMajor': a.webview2_minimum_major}
    if runtime_imports and digest(redist) != digest(original / '{tmp}' / RUNTIME):
        raise SystemExit('the pinned VC runtime differs from the live installer\'s')

    design = work / 'design'
    disk_mb = sum(f['bytes'] for f in new_files + other_files) / 1024 ** 2
    run('pwsh', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
        str(tooling / 'packaging/windows/installer-design/Render-InstallerDesign.ps1'),
        '-ProductName', name, '-ProductVersion', a.version, '-BundleName', bundle_name,
        '-DiskSpaceMb', f'{disk_mb:.1f}', '-OutputDirectory', str(design), log=log)
    final = work / 'release' / 'installer-win.exe'
    final.parent.mkdir()
    iss = work / 'installer.iss'
    write_script(product, runtime, tooling, design, payload, redist, final, iss)
    run(str(tools / 'inno' / 'ISCC.exe'), '/Q', str(iss), log=log)

    verify = work / 'verified'
    extract(tools, final, verify, log)
    expected = new_files + other_files
    for item in expected:
        actual = verify / item['path']
        if not actual.is_file() or actual.stat().st_size != item['bytes'] or digest(actual) != item['sha256']:
            raise SystemExit('final payload differs: ' + item['path'])
    extra = [f['path'] for f in inventory(verify, verify / root_rel)
             if f['path'] not in {e['path'] for e in expected}] if (verify / root_rel).exists() else []
    if extra:
        raise SystemExit('final installer has unexpected files: ' + ', '.join(extra))
    if runtime_imports and digest(verify / '{tmp}' / RUNTIME) != runtime['sha256']:
        raise SystemExit('final installer lacks the verified VC runtime')
    if webview and digest(verify / '{tmp}' / WEBVIEW) != product['webView2Runtime']['sha256']:
        raise SystemExit('final installer lacks the verified WebView2 bootstrapper')
    new_script = (verify / 'install_script.iss').read_text(encoding='utf-8-sig')
    new_setup = dict(l.split('=', 1) for l in next(ls for n, ls in sections(new_script) if n.lower() == '[setup]') if '=' in l)
    old_setup = dict(l.split('=', 1) for l in setup if '=' in l)
    setup_changes = {k: [old_setup.get(k), new_setup.get(k)] for k in sorted(set(old_setup) | set(new_setup))
                     if (old_setup.get(k) or '').replace(old_version, a.version) != (new_setup.get(k) or '')}
    tmp_old = sorted(p.name for p in (original / '{tmp}').iterdir())
    tmp_new = sorted(p.name for p in (verify / '{tmp}').iterdir())
    record = {'installer': {'sha256': digest(final), 'bytes': final.stat().st_size},
              'live': {'sha256': digest(a.live), 'bytes': a.live.stat().st_size, 'version': old_version},
              'version': a.version, 'bundle': bundle_name, 'vst3Sha256': digest(old_bundle / 'Contents/x86_64-win' / bundle_name),
              'replacedBundle': {'old': old_files, 'new': new_files, 'carriedOver': carried}, 'otherPayload': other_files,
              'runtimeIncluded': runtime_imports, 'webView2Included': webview,
              'productCode': str(a.product_iss) if a.product_iss else None,
              'checks': {'archiveIntegrity': 'passed', 'payloadHashes': 'passed', 'noExtraFiles': 'passed',
                         'setupDifferences': setup_changes, 'tmpFilesSame': tmp_old == tmp_new}}
    (final.parent / 'repack.json').write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'installer': record['installer'], 'vst3Sha256': record['vst3Sha256'],
                      'setupDifferences': setup_changes, 'tmpFilesSame': tmp_old == tmp_new}, indent=1))


if __name__ == '__main__':
    main()
