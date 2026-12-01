#!/usr/bin/env python3
"""Rebuild a shell product's live Windows installer with a new plugin bundle, from its own Inno recipe.

    repack_shell.py --live LIVE.exe --bundle NEW.vst3 --recipe generated/installer.iss --version 1.0.1
                    --tools TOOLS --work WORK --define Name=Value [--define ...]

Attic Club, Second Helping and First Press were packaged by their own scripts (packaging/windows/*.iss.in), not
by installer_script.py, and their [Code] (prerequisite checks) exists only in that recipe: innounp cannot
decompile compiled Pascal. So the recipe is the product's own generated script, and everything else comes from
the live installer: its documents, notices and runtimes ({app} and {tmp}) are staged unchanged, and only the
plugin bundle is new. Resources files of the live bundle that the new build lacks are carried over; any other
lost file stops the run. The result is compiled with the pinned Inno Setup 7 (TOOLS/inno/ISCC.exe), unpacked
again with the pinned innounp and compared: payload bytes, no extra files, the same {tmp} files, and the
[Setup] differences listed (the version and the output name are expected to differ).

The --define values are the recipe's own preprocessor inputs; Stage/StageDir and PackageDir are added here.
TOOLS holds innounp.exe and inno/ISCC.exe. Writes WORK/release/installer-win.exe and WORK/release/repack.json.
"""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def run(*args: str, log: Path) -> None:
    with log.open('a', encoding='utf-8') as out:
        out.write('\n$ ' + ' '.join(args) + '\n')
        out.flush()
        result = subprocess.run(args, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=3600)
    if result.returncode:
        raise SystemExit(f'failed ({result.returncode}): {args[0]}; see {log}')


def extract(tools: Path, installer: Path, destination: Path, log: Path) -> None:
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    run(str(tools / 'innounp.exe'), '-t', '-b', '-q', str(installer), log=log)
    run(str(tools / 'innounp.exe'), '-x', '-a', '-m', '-y', '-b', f'-d{destination}', str(installer), log=log)


def inventory(root: Path, top: Path) -> list[dict]:
    return [{'path': p.relative_to(root).as_posix(), 'bytes': p.stat().st_size, 'sha256': digest(p)}
            for p in sorted(top.rglob('*')) if p.is_file()]


def setup_values(script: Path) -> dict:
    text = script.read_text(encoding='utf-8-sig')
    block = re.search(r'^\[Setup\]\s*$(.*?)(?=^\[)', text, re.M | re.S).group(1)
    return dict(l.strip().split('=', 1) for l in block.splitlines() if '=' in l and not l.strip().startswith(';'))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('--live', type=Path, required=True)
    ap.add_argument('--bundle', type=Path, required=True)
    ap.add_argument('--recipe', type=Path, required=True)
    ap.add_argument('--version', required=True)
    ap.add_argument('--tools', type=Path, required=True)
    ap.add_argument('--work', type=Path, required=True)
    ap.add_argument('--stage-define', default='StageDir', help='the recipe\'s name for the stage folder')
    ap.add_argument('--output-define', default='PackageDir', help='the recipe\'s name for the output folder')
    ap.add_argument('--path-define', action='append', default=[], help='NAME=relative: another stage folder')
    ap.add_argument('--bundle-dir', default='payload', help='stage folder holding <name>.vst3')
    ap.add_argument('--app-map', default='Documentation=docs,Notices=notices',
                    help='live {app} child=stage folder, or *=folder to put every {app} child there')
    ap.add_argument('--tmp-dir', default='prerequisites', help='stage folder for the live {tmp} files')
    ap.add_argument('--include', action='append', default=[], type=Path, help='file the recipe #includes')
    ap.add_argument('--define', action='append', default=[])
    ap.add_argument('--app-root', default='{app}', help='the live payload folder the --app-map children are in')
    ap.add_argument('--post-stage', help='command run after staging; {stage} is replaced (e.g. a payload manifest)')
    ap.add_argument('--allow-changed', action='append', default=[],
                    help='path under --app-root that --post-stage rewrites (compared with the stage, not the live copy)')
    ap.add_argument('--drop-tmp', action='append', default=[],
                    help='live {tmp} file the new recipe no longer carries (recorded, must be absent)')
    ap.add_argument('--extra-file', action='append', default=[],
                    help='STAGE_REL=LIVE_REL=SOURCE: another new plugin file (e.g. a CLAP) staged at STAGE_REL that the '
                         'live installer has at LIVE_REL; the final installer must carry SOURCE there')
    a = ap.parse_args()
    work = a.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    log = work / 'repack-shell.log'
    original = work / 'original'
    extract(a.tools, a.live, original, log)
    bundle_name = a.bundle.name
    live_bundle = original / '{commoncf64}' / 'VST3' / bundle_name
    if not live_bundle.is_dir():
        raise SystemExit('the live installer has no ' + bundle_name + ' under {commoncf64}\\VST3')
    stage = work / 'stage'
    if stage.exists():
        shutil.rmtree(stage)
    shutil.copytree(a.bundle, stage / a.bundle_dir / bundle_name)
    new_bundle = stage / a.bundle_dir / bundle_name
    carried = []
    for item in inventory(live_bundle, live_bundle):
        target = new_bundle / item['path']
        if target.exists():
            continue
        if not item['path'].startswith('Contents/Resources/'):
            raise SystemExit('the new bundle lacks a live file outside Resources: ' + item['path'])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(live_bundle / item['path'], target)
        carried.append(item['path'])
    app = original / a.app_root
    known = dict(item.split('=', 1) for item in a.app_map.split(','))

    def staged(name: str) -> Path:
        if '*' in known:
            return stage / known['*'] / name
        if name in known:
            return stage / known[name]
        raise SystemExit('the live installer has a payload item this recipe does not stage: ' + name)

    for child in app.iterdir() if app.exists() else []:
        target = staged(child.name)
        target.parent.mkdir(parents=True, exist_ok=True)
        (shutil.copytree if child.is_dir() else shutil.copy2)(child, target)
    (stage / a.tmp_dir).mkdir(parents=True, exist_ok=True)
    for child in (original / '{tmp}').iterdir():
        if child.name not in a.drop_tmp:
            shutil.copy2(child, stage / a.tmp_dir / child.name)
    extras = []
    for spec in a.extra_file:
        stage_rel, live_rel, source = spec.split('=', 2)
        live_file = original / live_rel
        if not live_file.is_file():
            raise SystemExit('the live installer has no ' + live_rel + ' for --extra-file')
        source_path = Path(source)
        target = stage / stage_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_path, target)
        extras.append({'path': Path(live_rel).as_posix(), 'stage': stage_rel,
                       'live': {'bytes': live_file.stat().st_size, 'sha256': digest(live_file)},
                       'new': {'bytes': source_path.stat().st_size, 'sha256': digest(source_path)}})
    included_comment_lines = 0
    for include in a.include:
        # The same Inno 7 [Code] comment conversion as for the recipe below, so an included file compiles too.
        inc_lines = include.read_text(encoding='utf-8-sig').split('\n')
        in_code = False
        for i, line in enumerate(inc_lines):
            if re.fullmatch(r'\s*\[[A-Za-z]+\]\s*', line):
                in_code = line.strip().lower() == '[code]'
            elif in_code and line.lstrip().startswith(';'):
                inc_lines[i] = line.replace(';', '//', 1)
                included_comment_lines += 1
        (a.recipe.resolve().parent / include.name).write_text('\n'.join(inc_lines), encoding='utf-8')
    if a.post_stage:
        subprocess.run(a.post_stage.replace('{stage}', str(stage)), shell=True, check=True, timeout=600)
    release = work / 'release'
    if release.exists():
        shutil.rmtree(release)
    release.mkdir()
    out = work / 'out'
    if out.exists():
        shutil.rmtree(out)
    out.mkdir()
    # Inno 6 (the live installers) skipped a ';' line inside [Code]; Inno 7 parses it as Pascal and stops.
    # Compile a copy with such lines as '//' comments; nothing else in the recipe changes.
    lines = a.recipe.read_text(encoding='utf-8-sig').split('\n')
    in_code, comment_lines = False, 0
    for i, line in enumerate(lines):
        if re.fullmatch(r'\s*\[[A-Za-z]+\]\s*', line):
            in_code = line.strip().lower() == '[code]'
        elif in_code and line.lstrip().startswith(';'):
            lines[i] = line.replace(';', '//', 1)
            comment_lines += 1
    recipe_copy = a.recipe.resolve().parent / ('repack-' + a.recipe.name)
    recipe_copy.write_text('\n'.join(lines), encoding='utf-8')
    defines = [f'/D{a.stage_define}={stage}', f'/D{a.output_define}={out}',
               *[f'/D{d.split("=", 1)[0]}={stage / d.split("=", 1)[1]}' for d in a.path_define],
               *[f'/D{d}' for d in a.define]]
    run(str(a.tools / 'inno' / 'ISCC.exe'), '/Q', *defines, str(recipe_copy), log=log)
    # Most recipes take the output folder as a define; First Press writes into {Stage}\Output.
    built = [p for folder in (out, stage / 'Output') if folder.is_dir() for p in folder.iterdir()
             if p.suffix.lower() == '.exe']
    if len(built) != 1:
        raise SystemExit('expected one installer from the recipe, found ' + str(len(built)))
    final = release / 'installer-win.exe'
    shutil.move(built[0], final)

    verify = work / 'verified'
    extract(a.tools, final, verify, log)
    app_files = inventory(original, app) if app.exists() else []
    root_prefix = Path(a.app_root).as_posix() + '/'
    changed = []
    for item in app_files:
        relative = item['path'][len(root_prefix):]
        if relative in a.allow_changed:
            first, _, rest = relative.partition('/')
            source = staged(first) / rest if rest else staged(first)
            item.update(bytes=source.stat().st_size, sha256=digest(source))
            changed.append(relative)
    if sorted(changed) != sorted(a.allow_changed):
        raise SystemExit('an --allow-changed path is not in the live payload')
    tmp_files = [f for f in inventory(original, original / '{tmp}') if Path(f['path']).name not in a.drop_tmp]
    expected = ([{**f, 'path': '{commoncf64}/VST3/' + bundle_name + '/' + f['path']} for f in inventory(new_bundle, new_bundle)]
                + app_files + tmp_files
                + [{'path': e['path'], 'bytes': e['new']['bytes'], 'sha256': e['new']['sha256']} for e in extras])
    for item in expected:
        actual = verify / item['path']
        if not actual.is_file() or actual.stat().st_size != item['bytes'] or digest(actual) != item['sha256']:
            raise SystemExit('final payload differs: ' + item['path'])
    present = {f['path'] for top in verify.iterdir() if top.is_dir() and top.name.startswith('{')
               for f in inventory(verify, top)}
    extra = sorted(present - {e['path'] for e in expected})
    if extra:
        raise SystemExit('final installer has unexpected files: ' + ', '.join(extra))
    old_setup = setup_values(original / 'install_script.iss')
    new_setup = setup_values(verify / 'install_script.iss')
    old_version = old_setup.get('AppVersion', '')
    changes = {k: [old_setup.get(k), new_setup.get(k)] for k in sorted(set(old_setup) | set(new_setup))
               if (old_setup.get(k) or '').replace(old_version, a.version) != (new_setup.get(k) or '')}
    tmp_old = sorted(p.name for p in (original / '{tmp}').iterdir())
    tmp_new = sorted(p.name for p in (verify / '{tmp}').iterdir())
    binary = new_bundle / 'Contents' / 'x86_64-win' / bundle_name
    record = {'installer': {'sha256': digest(final), 'bytes': final.stat().st_size},
              'live': {'sha256': digest(a.live), 'bytes': a.live.stat().st_size, 'version': old_version},
              'version': a.version, 'bundle': bundle_name, 'vst3Sha256': digest(binary),
              'replacedBundle': {'old': inventory(live_bundle, live_bundle), 'new': inventory(new_bundle, new_bundle),
                                 'carriedOver': carried},
              'extraFiles': extras,
              'runtimeIncluded': any('vc_redist' in n.lower() for n in tmp_new),
              'webView2Included': any('webview2' in n.lower() for n in tmp_new),
              'recipe': {'path': str(a.recipe), 'sha256': digest(a.recipe), 'defines': a.define,
                         'codeCommentLinesConverted': comment_lines,
                         'includedCodeCommentLinesConverted': included_comment_lines, 'compiler': 'Inno Setup 7 (pinned)',
                         'appRoot': a.app_root, 'postStage': a.post_stage, 'rewritten': changed,
                         'droppedTmp': a.drop_tmp},
              'checks': {'archiveIntegrity': 'passed', 'payloadHashes': 'passed', 'noExtraFiles': 'passed',
                         'setupDifferences': changes, 'tmpFilesSame': tmp_old == tmp_new}}
    (release / 'repack.json').write_text(json.dumps(record, indent=1) + '\n', encoding='utf-8')
    print(json.dumps({'installer': record['installer'], 'vst3Sha256': record['vst3Sha256'], 'carriedOver': carried,
                      'setupDifferences': changes, 'tmpFilesSame': record['checks']['tmpFilesSame']}, indent=1))


if __name__ == '__main__':
    main()
