#!/usr/bin/env python3
"""T1 and T3 of the free plugin finish plan for one Windows plugin (docs/plans/2026-12-01-finish-free-plugins-plan.md).

    py win_finish_checks.py SLUG NEW_BUNDLE LIVE_INSTALLER RESULT_JSON --innounp EXE --probe audio_probe.py
                            [--live-bundle-name NAME.vst3] [--skip-t3]

T1 Same plugin: the new VST3 bundle against the live installer's bundle. VST3 classes in moduleinfo.json (CID,
   name, category, sub categories), parameter names in order (pedalboard), the bundle's file list, and every file's
   bytes except the plugin binary and moduleinfo.json, whose fields are compared with "Version" left out.
T3 Sound with no licence: the product's two licence files in %LOCALAPPDATA%\\Fat Berry DSP\\Licensing\\v1
   (<slug>.fblicence, <slug>.state.json) are moved to a holding folder, audio_probe.py plays the new build and, as
   the control, the live build, and the files are put back in a finally block; their sha256 is checked after the
   restore and the run fails loudly if it differs. Owner, 1 December 2026: "Yes, briefly".

Background only (D7): no window opens, nothing is installed. Exit code 0 only if T1 holds and T3 shows the new
build processing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000
PARAMS = r'''
import sys, json, pedalboard
p = pedalboard.load_plugin(sys.argv[1])
print(json.dumps({"instrument": bool(getattr(p, "is_instrument", False)), "params": list(p.parameters.keys())}))
'''


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def run(args, timeout=600):
    return subprocess.run([str(a) for a in args], capture_output=True, text=True, errors='replace', timeout=timeout,
                          stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)


def moduleinfo(bundle: Path):
    for p in (bundle / 'Contents' / 'Resources' / 'moduleinfo.json', bundle / 'Contents' / 'moduleinfo.json'):
        if p.exists():
            return json.loads(re.sub(r',(\s*[}\]])', r'\1', p.read_text(encoding='utf-8-sig')))
    return None


def without_versions(value):
    if isinstance(value, dict):
        return {k: without_versions(v) for k, v in value.items() if k.lower() != 'version'}
    if isinstance(value, list):
        return [without_versions(v) for v in value]
    return value


def binary(bundle: Path) -> Path:
    return sorted((bundle / 'Contents' / 'x86_64-win').glob('*.vst3'))[0]


def params(bundle: Path) -> dict:
    r = run([sys.executable, '-c', PARAMS, binary(bundle)], 300)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        return {'error': (r.stderr or r.stdout)[-400:]}


def t1(new: Path, live: Path) -> dict:
    out: dict = {'problems': []}
    a, b = moduleinfo(live), moduleinfo(new)
    classes = lambda m: [(c.get('CID'), c.get('Name'), c.get('Category'), c.get('Sub Categories'))
                         for c in (m or {}).get('Classes', [])]
    out['classesEqual'] = classes(a) == classes(b) and bool(classes(a))
    if not out['classesEqual']:
        out['problems'].append(f'classes differ: live {classes(a)} new {classes(b)}')
    out['moduleinfoEqualApartFromVersions'] = without_versions(a) == without_versions(b)
    if not out['moduleinfoEqualApartFromVersions']:
        out['problems'].append('moduleinfo.json differs beyond version fields')
    out['versions'] = {'live': [c.get('Version') for c in (a or {}).get('Classes', [])],
                       'new': [c.get('Version') for c in (b or {}).get('Classes', [])]}
    pl, pn = params(live), params(new)
    out['parameters'] = {'live': len(pl.get('params') or []), 'new': len(pn.get('params') or []),
                         'equalInOrder': pl.get('params') == pn.get('params') and pl.get('params') is not None}
    for tag, p in (('live', pl), ('new', pn)):
        if 'error' in p:
            out['problems'].append(f'{tag} parameters could not be read: {p["error"]}')
    if not out['parameters']['equalInOrder']:
        out['problems'].append('parameter names or order differ')
    files = lambda root: {str(p.relative_to(root)).replace('\\', '/'): p for p in root.rglob('*') if p.is_file()}
    fa, fb = files(live), files(new)
    out['onlyLive'] = sorted(set(fa) - set(fb))
    out['onlyNew'] = sorted(set(fb) - set(fa))
    if out['onlyLive'] or out['onlyNew']:
        out['problems'].append(f'file lists differ: only live {out["onlyLive"][:10]}, only new {out["onlyNew"][:10]}')
    skip = {str(binary(live).relative_to(live)).replace('\\', '/'), 'Contents/Resources/moduleinfo.json',
            'Contents/moduleinfo.json'}
    differing = [rel for rel in sorted(set(fa) & set(fb)) if rel not in skip and digest(fa[rel]) != digest(fb[rel])]
    out['differingFiles'] = differing
    out['comparedFiles'] = len(set(fa) & set(fb)) - len(skip & set(fa))
    if differing:
        out['problems'].append(f'{len(differing)} files differ in bytes: {differing[:10]}')
    return out


def t3(slug: str, new: Path, live: Path, probe: Path, hold_root: Path) -> dict:
    store = Path(os.environ['LOCALAPPDATA']) / 'Fat Berry DSP' / 'Licensing' / 'v1'
    names = [f'{slug}.fblicence', f'{slug}.state.json']
    present = {n: digest(store / n) for n in names if (store / n).exists()}
    hold = hold_root / slug
    hold.mkdir(parents=True, exist_ok=True)
    out: dict = {'licenceFilesHeld': sorted(present), 'problems': []}
    try:
        for n in present:
            shutil.move(str(store / n), str(hold / n))
        leftover = [n for n in names if (store / n).exists()]
        if leftover:
            raise RuntimeError(f'licence files still present after the move: {leftover}')
        for tag, bundle in (('new', new), ('live', live)):
            r = run([sys.executable, probe, bundle], 300)
            try:
                out[tag] = json.loads(r.stdout.strip().splitlines()[-1])
            except Exception:
                out[tag] = {'verdict': f'probe failed (rc {r.returncode})', 'stderr': r.stderr[-300:]}
            # A plugin may write a fresh state file while unlicensed: it is removed before the next run and the restore.
            for n in names:
                if (store / n).exists():
                    (store / n).unlink()
    finally:
        for n in names:
            if (store / n).exists():
                (store / n).unlink()
        for n in present:
            shutil.move(str(hold / n), str(store / n))
        restored = {n: digest(store / n) for n in present if (store / n).exists()}
        out['licenceFilesRestored'] = restored == present
        if restored != present:
            print('LICENCE FILE RESTORE MISMATCH for ' + slug + ': ' + json.dumps({'before': present, 'after': restored}),
                  file=sys.stderr)
    if not out['licenceFilesRestored']:
        out['problems'].append('licence files not restored byte for byte')
    if out.get('new', {}).get('verdict') != 'processes':
        out['problems'].append(f'new build with no licence: {out.get("new", {}).get("verdict")}')
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('slug')
    ap.add_argument('new_bundle', type=Path)
    ap.add_argument('live_installer', type=Path)
    ap.add_argument('result', type=Path)
    ap.add_argument('--innounp', type=Path, required=True)
    ap.add_argument('--probe', type=Path, required=True)
    ap.add_argument('--live-bundle-name')
    ap.add_argument('--skip-t3', action='store_true')
    a = ap.parse_args()
    work = Path(tempfile.mkdtemp(prefix=f'fb-finish-{a.slug}-', dir='D:/fbprobe'))
    try:
        x = work / 'live'
        x.mkdir()
        r = run([a.innounp, '-x', '-a', '-m', '-y', '-b', f'-d{x}', a.live_installer], 1800)
        name = a.live_bundle_name or a.new_bundle.name
        found = [p for p in x.rglob(name) if p.is_dir() and (p / 'Contents').exists()]
        if not found:
            raise SystemExit(f'no {name} in the live installer (innounp rc {r.returncode})')
        # Plain copies: pedalboard and some hosts dislike braces in innounp's folder names.
        live = work / 'plain-live' / name
        new = work / 'plain-new' / name
        shutil.copytree(found[0], live)
        shutil.copytree(a.new_bundle, new)
        result = {'slug': a.slug, 'newBinarySha256': digest(binary(new)), 'liveBinarySha256': digest(binary(live)),
                  'newClientRevisionMarker': b'clientRevision' in binary(new).read_bytes(),
                  'T1': t1(new, live)}
        if not a.skip_t3:
            result['T3'] = t3(a.slug, new, live, a.probe, Path('D:/fbprobe/licence-hold'))
        result['problems'] = result['T1']['problems'] + result.get('T3', {}).get('problems', [])
        a.result.parent.mkdir(parents=True, exist_ok=True)
        a.result.write_text(json.dumps(result, indent=1) + '\n', encoding='utf-8')
        print(json.dumps({'slug': a.slug, 'problems': result['problems'],
                          'T3': {k: result.get('T3', {}).get(k, {}).get('verdict') for k in ('new', 'live')}}, indent=1))
        raise SystemExit(1 if result['problems'] else 0)
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == '__main__':
    main()
