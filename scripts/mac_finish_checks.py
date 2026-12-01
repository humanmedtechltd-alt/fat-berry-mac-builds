#!/usr/bin/env python3
"""T1, T2, T3, T4 and T5 of the free plugin finish plan for one Mac installer, on the session Mac.

    python3 mac_finish_checks.py SLUG LIVE.dmg NEW.dmg RESULT.json --probe audio_probe.py --pluginval PV
                                 [--view-probe au_view_probe] [--keychain-wrapper with_keychain.sh]

Run inside the desktop session with an unlocked default keychain. The session Mac has never held a licence.
T4 Same installer: both DMGs mounted and their PKGs expanded (pkgutil --expand-full); the same component packages, the
   same file list in each, every file byte-equal except Mach-O binaries and Info.plist/moduleinfo.json (whose fields
   must match apart from versions); each new bundle universal (arm64 and x86_64) and passing codesign --verify
   --strict --deep; the minimum macOS of every binary unchanged.
T1 Same plugin: AU AudioComponents (type, subtype, manufacturer) equal; VST3 classes in moduleinfo.json equal;
   parameter names in order equal (pedalboard on the installed live and new VST3).
T3 Sound with no licence: the live installer is installed and played (control), then the new one (audio_probe.py on
   the installed VST3 and AU).
T2 auval on every AU component and pluginval (strictness 5, GUI tests skipped) on the new VST3.
T5 The new AU's editor opened as Logic opens it (au_view_probe): the tail of its report is kept.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import plistlib
import re
import shutil
import subprocess
import time
from pathlib import Path


def sh(args, timeout=900, log: Path | None = None):
    try:
        r = subprocess.run([str(a) for a in args], capture_output=True, text=True, errors='replace', timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        r = subprocess.CompletedProcess(args, 124, '', 'TIMEOUT')
    if log:
        log.write_text((r.stdout or '') + '\n--- stderr ---\n' + (r.stderr or ''))
    return r


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def is_macho(path: Path) -> bool:
    with path.open('rb') as stream:
        head = stream.read(4)
    return head in (b'\xcf\xfa\xed\xfe', b'\xce\xfa\xed\xfe', b'\xca\xfe\xba\xbe', b'\xbe\xba\xfe\xca')


def without_versions(value):
    if isinstance(value, dict):
        return {k: without_versions(v) for k, v in value.items()
                if k.lower() not in ('version', 'cfbundleversion', 'cfbundleshortversionstring')}
    if isinstance(value, list):
        return [without_versions(v) for v in value]
    return value


def expand(dmg: Path, work: Path) -> Path:
    mnt = work / 'mnt'
    sh(['hdiutil', 'detach', mnt, '-force', '-quiet'], 60)
    mnt.mkdir(parents=True, exist_ok=True)
    r = sh(['hdiutil', 'attach', dmg, '-nobrowse', '-readonly', '-mountpoint', mnt], 300)
    if r.returncode:
        raise SystemExit(f'attach failed: {r.stderr[-200:]}')
    pkg = sorted(mnt.glob('*.pkg'))[0]
    local = work / pkg.name
    shutil.copyfile(pkg, local)
    sh(['hdiutil', 'detach', mnt, '-quiet'], 120)
    out = work / 'x'
    shutil.rmtree(out, ignore_errors=True)
    r = sh(['pkgutil', '--expand-full', local, out], 1800)
    if r.returncode:
        raise SystemExit(f'pkgutil --expand-full failed: {r.stderr[-200:]}')
    return local, out


def payload_files(x: Path) -> dict:
    files = {}
    for comp in sorted(p for p in x.iterdir() if p.suffix == '.pkg' and p.is_dir()):
        root = comp / 'Payload'
        for p in root.rglob('*'):
            if p.is_file() and not p.is_symlink():
                files[f'{comp.name}/{p.relative_to(root).as_posix()}'] = p
    return files


def plist_or_json(path: Path):
    data = path.read_bytes()
    if path.name == 'Info.plist':
        return plistlib.loads(data)
    return json.loads(re.sub(rb',(\s*[}\]])', rb'\1', data))


def t4(live_x: Path, new_x: Path) -> dict:
    out: dict = {'problems': []}
    lc = sorted(p.name for p in live_x.iterdir() if p.suffix == '.pkg')
    nc = sorted(p.name for p in new_x.iterdir() if p.suffix == '.pkg')
    out['components'] = {'live': lc, 'new': nc}
    if lc != nc:
        out['problems'].append(f'component packages differ: {lc} vs {nc}')
    fl, fn = payload_files(live_x), payload_files(new_x)
    out['onlyLive'] = sorted(set(fl) - set(fn))[:30]
    out['onlyNew'] = sorted(set(fn) - set(fl))[:30]
    if out['onlyLive'] or out['onlyNew']:
        out['problems'].append(f'file lists differ: only live {out["onlyLive"][:8]}, only new {out["onlyNew"][:8]}')
    binaries, metadata, differing = [], [], []
    for rel in sorted(set(fl) & set(fn)):
        a, b = fl[rel], fn[rel]
        if is_macho(a) or is_macho(b):
            binaries.append(rel)
            continue
        if a.name in ('Info.plist', 'moduleinfo.json'):
            try:
                same = without_versions(plist_or_json(a)) == without_versions(plist_or_json(b))
            except Exception:
                same = digest(a) == digest(b)
            if not same:
                differing.append(rel)
            metadata.append(rel)
            continue
        if '/_CodeSignature/' in rel:
            continue  # re-signed ad hoc with the new binary
        if digest(a) != digest(b):
            differing.append(rel)
    out['binariesReplaced'] = binaries
    out['metadataCompared'] = len(metadata)
    out['differingFiles'] = differing[:40]
    if differing:
        out['problems'].append(f'{len(differing)} files differ: {differing[:8]}')
    checks = []
    for rel in binaries:
        p = fn[rel]
        archs = sh(['lipo', '-archs', p], 60).stdout.split()
        minos_new = sorted(set(re.findall(r'minos\s+([\d.]+)', sh(['vtool', '-show-build', p], 60).stdout)))
        minos_live = sorted(set(re.findall(r'minos\s+([\d.]+)', sh(['vtool', '-show-build', fl[rel]], 60).stdout)))
        checks.append({'binary': rel, 'archs': archs, 'minosNew': minos_new, 'minosLive': minos_live,
                       'clientRevisionMarker': b'clientRevision' in p.read_bytes()})
        if sorted(archs) != ['arm64', 'x86_64']:
            out['problems'].append(f'{rel}: architectures {archs}')
        if minos_new != minos_live:
            out['problems'].append(f'{rel}: minimum macOS {minos_live} -> {minos_new}')
    out['binaryChecks'] = checks
    for bundle in {re.sub(r'(\.(vst3|component|clap))/.*$', r'\1', rel) for rel in binaries}:
        comp, inner = bundle.split('/', 1)
        path = new_x / comp / 'Payload' / inner
        r = sh(['codesign', '--verify', '--strict', '--deep', path], 120)
        if r.returncode:
            out['problems'].append(f'codesign --verify failed: {bundle}')
    return out


def install(pkg: Path, log: Path) -> tuple[bool, list[str]]:
    before = set(sh(['pkgutil', '--pkgs'], 60).stdout.split())
    r = sh(['sudo', 'installer', '-pkg', pkg, '-target', '/'], 1800, log)
    after = set(sh(['pkgutil', '--pkgs'], 60).stdout.split())
    return r.returncode == 0, sorted(after - before)


def installed(x: Path) -> tuple[list[Path], list[Path]]:
    vst3, au = [], []
    for comp in (p for p in x.iterdir() if p.suffix == '.pkg' and p.is_dir()):
        info = (comp / 'PackageInfo').read_text(errors='replace')
        location = (re.findall(r'install-location="([^"]+)"', info) or ['/'])[0]
        for b in (comp / 'Payload').rglob('*'):
            if b.is_dir() and b.suffix in ('.vst3', '.component') and not any(q.suffix in ('.vst3', '.component') for q in b.parents):
                target = Path(location) / b.relative_to(comp / 'Payload')
                (vst3 if b.suffix == '.vst3' else au).append(target)
    return vst3, au


def probe(paths: list[Path], probe_py: Path, python: str, logs: Path, tag: str) -> list[dict]:
    out = []
    for p in paths:
        r = sh([python, probe_py, p], 300, logs / f'{tag}.{p.suffix[1:]}.probe.txt')
        try:
            res = json.loads(r.stdout.strip().splitlines()[-1])
        except Exception:
            res = {'verdict': f'probe crashed (rc {r.returncode})', 'stderr': (r.stderr or '')[-300:]}
        res['format'] = p.suffix[1:]
        out.append(res)
    return out


PARAMS = 'import sys, json, pedalboard\np = pedalboard.load_plugin(sys.argv[1])\nprint(json.dumps(list(p.parameters.keys())))\n'


def params_of(python: str, path: Path):
    lines = (sh([python, '-c', PARAMS, path], 300).stdout or '').strip().splitlines()
    try:
        return json.loads(lines[-1]) if lines else None
    except Exception:
        return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('slug')
    ap.add_argument('live', type=Path)
    ap.add_argument('new', type=Path)
    ap.add_argument('result', type=Path)
    ap.add_argument('--probe', type=Path, required=True)
    ap.add_argument('--pluginval', type=Path, required=True)
    ap.add_argument('--view-probe', type=Path)
    a = ap.parse_args()
    python = shutil.which('python3')
    work = a.result.parent / f'work-{a.slug}'
    shutil.rmtree(work, ignore_errors=True)
    logs = a.result.parent / f'logs-{a.slug}'
    logs.mkdir(parents=True, exist_ok=True)
    r: dict = {'slug': a.slug, 'liveDmg': digest(a.live), 'newDmg': digest(a.new), 'problems': []}
    live_pkg, live_x = expand(a.live, work / 'live')
    new_pkg, new_x = expand(a.new, work / 'new')
    r['T4'] = t4(live_x, new_x)
    vst3, au = installed(new_x)
    # The live build first: the control for T3 and the parameter list for T1.
    ok, receipts = install(live_pkg, logs / 'install-live.txt')
    r['installLive'] = {'ok': ok, 'receipts': receipts}
    sh(['killall', '-9', 'AudioComponentRegistrar'], 30)
    time.sleep(2)
    r['T3live'] = probe(vst3 + au, a.probe, python, logs, 'live')
    params_live = [params_of(python, p) for p in vst3]
    ok, receipts = install(new_pkg, logs / 'install-new.txt')
    r['installNew'] = {'ok': ok, 'receipts': receipts}
    if not ok:
        r['problems'].append('installer failed for the new PKG')
    sh(['killall', '-9', 'AudioComponentRegistrar'], 30)
    time.sleep(2)
    r['T3new'] = probe(vst3 + au, a.probe, python, logs, 'new')
    params_new = [params_of(python, p) for p in vst3]
    comps = []
    for p in au:
        info = plistlib.loads((p / 'Contents' / 'Info.plist').read_bytes())
        comps += [{k: c.get(k) for k in ('type', 'subtype', 'manufacturer', 'name')} for c in info.get('AudioComponents', [])]
    live_comps = []
    for rel, f in payload_files(live_x).items():
        if rel.endswith('.component/Contents/Info.plist') and rel.count('.component/') == 1:
            live_comps += [{k: c.get(k) for k in ('type', 'subtype', 'manufacturer', 'name')}
                           for c in plistlib.loads(f.read_bytes()).get('AudioComponents', [])]
    r['T1'] = {'audioComponentsEqual': sorted(map(json.dumps, comps)) == sorted(map(json.dumps, live_comps)) and bool(comps),
               'parameters': {'live': [len(x or []) for x in params_live], 'new': [len(x or []) for x in params_new],
                              'equalInOrder': params_live == params_new and all(params_live)}}
    if not r['T1']['audioComponentsEqual']:
        r['problems'].append(f'AU components differ: {live_comps} vs {comps}')
    if not r['T1']['parameters']['equalInOrder']:
        r['problems'].append('parameter names or order differ')
    r['auval'] = []
    for c in comps:
        res = sh(['auval', '-v', c['type'], c['subtype'], c['manufacturer']], 900, logs / f"auval-{c['subtype']}.txt")
        okv = 'AU VALIDATION SUCCEEDED' in res.stdout
        r['auval'].append({'component': c, 'passed': okv,
                           'failures': [l.strip() for l in res.stdout.splitlines() if 'FAIL' in l or 'ERROR' in l][:6]})
        if not okv:
            r['problems'].append(f"auval failed {c['subtype']}")
    r['pluginval'] = []
    for p in vst3:
        t = time.time()
        res = sh([a.pluginval, '--strictness-level', '5', '--skip-gui-tests', '--timeout-ms', '120000', '--validate', p],
                 1200, logs / f'pluginval-{p.stem}.txt')
        r['pluginval'].append({'bundle': p.name, 'passed': res.returncode == 0, 'seconds': round(time.time() - t),
                               'failures': [l.strip() for l in res.stdout.splitlines() if '!!!' in l][:8]})
        if res.returncode:
            r['problems'].append(f'pluginval failed {p.name}')
    if a.view_probe and comps:
        c = comps[0]
        res = sh([a.view_probe, c['type'], c['subtype'], c['manufacturer'], logs / 'auview.png'], 180, logs / 'auview.txt')
        r['T5'] = {'rc': res.returncode, 'tail': (res.stdout or '')[-800:]}
    new_verdicts = [x.get('verdict') for x in r['T3new']]
    if any(v != 'processes' for v in new_verdicts):
        r['problems'].append(f'new build with no licence: {new_verdicts}')
    r['problems'] = r['T4']['problems'] + r['problems']
    a.result.write_text(json.dumps(r, indent=1) + '\n')
    print(json.dumps({'slug': a.slug, 'problems': r['problems'],
                      'T3': {'live': [x.get('verdict') for x in r['T3live']], 'new': new_verdicts}}, indent=1))
    shutil.rmtree(work, ignore_errors=True)


if __name__ == '__main__':
    main()
