#!/usr/bin/env python3
"""Check every live Mac installer on the session Mac (support plan audit, 1 December 2026).

    python3 audit_live_mac.py MANIFEST DLDIR WORK RESULTS SLUG[,SLUG...] --pluginval EXE --probe audio_probe.py
                              --view-probe au_view_probe

Run inside the desktop session (launchctl asuser) with an unlocked default keychain, as mac_audit_session.sh does.
The session Mac has never held a Fat Berry licence, so every plugin runs unlicensed. Per product, in the order
given, after mac_fetch.py has written DLDIR/<slug>.ok:
- the DMG: volume name and contents; the PKG expanded with pkgutil; the Distribution's minimum macOS and version;
- every .vst3 and .component in the payloads: Info.plist version, identifier and minimum macOS; the main binary's
  architectures (lipo), minimum macOS per architecture (vtool), ad hoc signature and codesign --verify --strict
  --deep; sha256 against the manifest's vst3Sha256 / auSha256; the Keygen product id, https://fatberrydsp.com and
  "clientRevision" (licensing client revision 6) in the binary; factory presets in the payload;
- install with `installer -pkg` (sudo), then auval on every AudioComponents entry, pluginval 1.0.4 at strictness 5
  with --skip-gui-tests on the installed VST3, audio_probe.py on the installed VST3 and AU (does it make sound with
  no licence?), and the AU editor opened as Logic opens it (au_view_probe: view tree and how much is not black).
One JSON line per product in RESULTS. The DMG and expanded package are deleted after each product.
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


def sh(args, timeout=600, log: Path | None = None) -> subprocess.CompletedProcess:
    try:
        r = subprocess.run([str(a) for a in args], capture_output=True, text=True, errors='replace', timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as error:
        r = subprocess.CompletedProcess(args, 124, (error.stdout or b'').decode(errors='replace') if isinstance(error.stdout, bytes) else (error.stdout or ''), 'TIMEOUT')
    if log:
        log.write_text(r.stdout + '\n--- stderr ---\n' + (r.stderr or ''))
    return r


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def plist(path: Path) -> dict:
    try:
        return plistlib.loads(path.read_bytes())
    except Exception:
        return {}


def binary_of(bundle: Path) -> Path | None:
    info = plist(bundle / 'Contents' / 'Info.plist')
    exe = info.get('CFBundleExecutable')
    candidate = bundle / 'Contents' / 'MacOS' / exe if exe else None
    if candidate and candidate.exists():
        return candidate
    found = sorted((bundle / 'Contents' / 'MacOS').glob('*')) if (bundle / 'Contents' / 'MacOS').exists() else []
    return found[0] if found else None


def bundle_facts(bundle: Path, rec: dict) -> dict:
    info = plist(bundle / 'Contents' / 'Info.plist')
    f = {'bundle': bundle.name, 'identifier': info.get('CFBundleIdentifier'),
         'version': info.get('CFBundleShortVersionString'), 'build': info.get('CFBundleVersion'),
         'plistMinimumOS': info.get('LSMinimumSystemVersion')}
    if bundle.suffix == '.component':
        f['audioComponents'] = [{k: c.get(k) for k in ('type', 'subtype', 'manufacturer', 'name', 'version')}
                                for c in info.get('AudioComponents', [])]
    binary = binary_of(bundle)
    if not binary:
        f['problem'] = 'no main binary'
        return f
    f['archs'] = sh(['lipo', '-archs', binary], 60).stdout.split()
    builds = sh(['vtool', '-show-build', binary], 60).stdout
    f['minos'] = sorted(set(re.findall(r'minos\s+([\d.]+)', builds)))
    sig = sh(['codesign', '-dv', '--verbose=2', binary], 60)
    f['signature'] = 'adhoc' if 'Signature=adhoc' in sig.stderr else (re.findall(r'Authority=(.*)', sig.stderr)[:1] or ['none'])[0]
    f['codesignVerify'] = sh(['codesign', '--verify', '--strict', '--deep', bundle], 120).returncode == 0
    f['sha256'] = digest(binary)
    want = rec.get('vst3Sha256') if bundle.suffix == '.vst3' else rec.get('auSha256')
    f['matchesManifest'] = f['sha256'] == want
    data = binary.read_bytes()
    f['keygenProductIdInBinary'] = rec.get('keygenProductId', '').encode() in data
    f['originInBinary'] = b'https://fatberrydsp.com' in data
    f['clientRevisionMarker'] = b'clientRevision' in data
    f['usesWKWebView'] = b'WKWebView' in data
    f['mentionsWebView2'] = b'WebView2' in data
    return f


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('manifest', type=Path)
    ap.add_argument('dl', type=Path)
    ap.add_argument('work', type=Path)
    ap.add_argument('results', type=Path)
    ap.add_argument('slugs')
    ap.add_argument('--pluginval', type=Path, required=True)
    ap.add_argument('--probe', type=Path, required=True)
    ap.add_argument('--view-probe', type=Path)
    a = ap.parse_args()
    manifest = {r['slug']: r for r in json.loads(a.manifest.read_text())['releases']}
    done = set()
    if a.results.exists():
        done = {json.loads(l)['slug'] for l in a.results.read_text().splitlines() if l.strip()}
    logs = a.work / 'logs'
    logs.mkdir(parents=True, exist_ok=True)
    python = shutil.which('python3')
    for slug in [s for s in a.slugs.split(',') if s and s not in done]:
        rec = manifest[slug]
        r: dict = {'slug': slug, 'version': rec['version'], 'pluginVersion': rec.get('pluginVersion'),
                   'manifestClient': rec.get('licensingClientCommit'), 'manifestMinimumOS': rec.get('minimumOS'),
                   'problems': [], 'notes': []}
        problems, notes = r['problems'], r['notes']
        started = time.time()
        dmg = a.dl / f'{slug}.dmg'
        waited = 0
        while not (a.dl / f'{slug}.ok').exists() and not (a.dl / f'{slug}.fail').exists() and waited < 3600:
            time.sleep(10)
            waited += 10
        if not (a.dl / f'{slug}.ok').exists():
            problems.append('download failed: ' + ((a.dl / f'{slug}.fail').read_text() if (a.dl / f'{slug}.fail').exists() else 'timed out'))
            with a.results.open('a') as out:
                out.write(json.dumps(r) + '\n')
            continue
        r['dmgSha256OK'] = (a.dl / f'{slug}.ok').read_text().strip() == rec['sha256']
        if not r['dmgSha256OK']:
            problems.append('DMG bytes differ from the manifest')
        mnt = a.work / 'mnt'
        sh(['hdiutil', 'detach', mnt, '-force', '-quiet'], 60)
        mnt.mkdir(parents=True, exist_ok=True)
        att = sh(['hdiutil', 'attach', dmg, '-nobrowse', '-readonly', '-mountpoint', mnt], 300)
        if att.returncode:
            problems.append(f'hdiutil attach failed: {att.stderr[-200:]}')
            with a.results.open('a') as out:
                out.write(json.dumps(r) + '\n')
            continue
        r['volumeName'] = re.findall(r'Volume Name:\s*(.*)', sh(['diskutil', 'info', mnt], 60).stdout)[:1]
        r['dmgItems'] = sorted(p.name for p in mnt.iterdir())
        pkgs = sorted(mnt.glob('*.pkg'))
        ex = a.work / 'ex' / slug
        shutil.rmtree(ex, ignore_errors=True)
        if not pkgs:
            problems.append('no .pkg in the DMG')
        else:
            pkg = a.work / f'{slug}.pkg'
            shutil.copyfile(pkgs[0], pkg)
            sh(['hdiutil', 'detach', mnt, '-quiet'], 120)
            exp = sh(['pkgutil', '--expand-full', pkg, ex], 900)
            if exp.returncode:
                problems.append('pkgutil --expand-full failed')
            dist = (ex / 'Distribution').read_text(errors='replace') if (ex / 'Distribution').exists() else ''
            r['distributionMinOS'] = re.findall(r'<os-version\s+min="([^"]+)"', dist)
            r['distributionVersions'] = sorted(set(re.findall(r'<pkg-ref[^>]*version="([^"]+)"', dist)))
            r['distributionTitle'] = re.findall(r'<title>(.*?)</title>', dist)[:1]
            bundles = sorted({p for p in ex.rglob('*') if p.is_dir() and p.suffix in ('.vst3', '.component', '.app')
                              and (p / 'Contents').exists() and not any(q.suffix in ('.vst3', '.component', '.app') for q in p.parents)})
            r['payloadBundles'] = [str(b.relative_to(ex)) for b in bundles]
            r['factoryPresets'] = sum(1 for p in ex.rglob('*') if p.suffix.lower() in ('.vstpreset', '.aupreset'))
            r['bundles'] = [bundle_facts(b, rec) for b in bundles]
            names = [b['bundle'] for b in r['bundles']]
            if not any(n.endswith('.vst3') for n in names):
                problems.append('no VST3 in the package')
            if not any(n.endswith('.component') for n in names):
                problems.append('no AU in the package')
            for b in r['bundles']:
                if b.get('problem'):
                    problems.append(f"{b['bundle']}: {b['problem']}")
                    continue
                if sorted(b.get('archs', [])) != ['arm64', 'x86_64']:
                    problems.append(f"{b['bundle']}: architectures {b.get('archs')}")
                if not b.get('codesignVerify'):
                    problems.append(f"{b['bundle']}: codesign --verify failed")
                if any(float(v.split('.')[0]) > 11 for v in b.get('minos', [])):
                    notes.append(f"{b['bundle']}: needs macOS {b.get('minos')}")
                if not b.get('matchesManifest') and b['bundle'].endswith(('.vst3', '.component')):
                    problems.append(f"{b['bundle']}: binary differs from the manifest")
                if b.get('mentionsWebView2') and not b.get('usesWKWebView'):
                    notes.append(f"{b['bundle']}: names WebView2 and not WKWebView")
            before = set(sh(['pkgutil', '--pkgs'], 60).stdout.split())
            inst = sh(['sudo', 'installer', '-pkg', pkg, '-target', '/'], 1800, logs / f'{slug}.install.txt')
            r['installed'] = inst.returncode == 0
            if inst.returncode:
                problems.append(f'installer failed: {inst.stdout[-200:]} {inst.stderr[-200:]}')
            r['newReceipts'] = sorted(set(sh(['pkgutil', '--pkgs'], 60).stdout.split()) - before)
            pkg.unlink(missing_ok=True)
            vst3 = [Path('/Library/Audio/Plug-Ins/VST3') / n for n in names if n.endswith('.vst3')]
            comps = [Path('/Library/Audio/Plug-Ins/Components') / n for n in names if n.endswith('.component')]
            for path in vst3 + comps:
                if not path.exists():
                    problems.append(f'{path} is not where the package put it')
            sh(['killall', '-9', 'AudioComponentRegistrar'], 30)
            time.sleep(2)
            r['auval'] = []
            for b in r['bundles']:
                for c in b.get('audioComponents', []):
                    res = sh(['auval', '-v', c['type'], c['subtype'], c['manufacturer']], 600,
                             logs / f"{slug}.auval.{c['subtype']}.txt")
                    ok = 'AU VALIDATION SUCCEEDED' in res.stdout
                    reason = [l.strip() for l in res.stdout.splitlines() if 'FAIL' in l or 'ERROR' in l][:6]
                    r['auval'].append({'component': c, 'passed': ok, 'failures': reason})
                    if not ok:
                        problems.append(f"auval failed {c['type']} {c['subtype']} {c['manufacturer']}: {reason[:2]}")
            r['pluginval'] = []
            for path in vst3:
                if not path.exists():
                    continue
                t = time.time()
                res = sh([a.pluginval, '--strictness-level', '5', '--skip-gui-tests', '--timeout-ms', '120000',
                          '--validate', path], 900, logs / f'{slug}.{path.stem}.pluginval.txt')
                passed = res.returncode == 0
                fails = [l.strip() for l in res.stdout.splitlines() if '!!!' in l][:10]
                r['pluginval'].append({'bundle': path.name, 'passed': passed, 'rc': res.returncode,
                                       'seconds': round(time.time() - t), 'failures': fails})
                if not passed:
                    problems.append(f'pluginval failed {path.name} (rc {res.returncode}): {fails[:2]}')
            r['audio'] = []
            for path in vst3 + comps:
                if not path.exists():
                    continue
                res = sh([python, a.probe, path], 300, logs / f'{slug}.{path.suffix[1:]}.probe.txt')
                try:
                    probe = json.loads(res.stdout.strip().splitlines()[-1])
                except Exception:
                    probe = {'verdict': f'probe crashed (rc {res.returncode})', 'stderr': res.stderr[-300:]}
                probe['format'] = path.suffix[1:]
                r['audio'].append(probe)
            if a.view_probe:
                r['auView'] = []
                for b in r['bundles']:
                    for c in b.get('audioComponents', [])[:1]:
                        png = logs / f'{slug}.auview.png'
                        res = sh([a.view_probe, c['type'], c['subtype'], c['manufacturer'], png], 120,
                                 logs / f'{slug}.auview.txt')
                        r['auView'].append({'rc': res.returncode, 'tail': res.stdout[-600:]})
        shutil.rmtree(ex, ignore_errors=True)
        dmg.unlink(missing_ok=True)
        r['seconds'] = round(time.time() - started)
        with a.results.open('a') as out:
            out.write(json.dumps(r) + '\n')
        print(time.strftime('%H:%M:%S'), slug, 'problems' if problems else 'ok', problems[:3], flush=True)


if __name__ == '__main__':
    main()
