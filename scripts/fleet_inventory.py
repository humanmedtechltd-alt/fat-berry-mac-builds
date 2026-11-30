#!/usr/bin/env python3
"""Fleet inventory for the support plan (B-01, 1 December 2026): what each live installer is built from.

Reads the two live artifact manifests (copied privately from Contabo, never into Git), finds each product's
repository in the GitHub organisation (the manifest's sourceCommit must exist there) and records, from the files at
that commit: framework, where audio is gated on the licence, where the licence screen is shown, the licensing lock,
licensing patches, config/licensing.json, version, Mac minimum, factory content and whether the product is free.

Nothing is guessed. A product whose repository or commit cannot be found is listed as blocked with the reason.

    python fleet_inventory.py WINDOWS_MANIFEST MAC_MANIFEST FREE_PRODUCTS_JSON OUTPUT_DIR [--org humanmedtechltd-alt]

Writes OUTPUT_DIR/fleet.json (private) and prints a table with no secrets. Uses the gh CLI (read only).
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
from pathlib import Path

GATE = re.compile(r'(processingAllowed|mayProcessAudio)\s*\(')
SCREEN = re.compile(r'LicensingEditorWrapper|wrapEditor<|LicensingPanel|ActivationOverlay|createPanel\s*\(')
FACTORY = re.compile(r'(^|/)(presets|factory|kits)(/|$)|\.(vstpreset|aupreset|fxp|fxb)$', re.I)
SOURCE = re.compile(r'\.(cpp|h|hpp|mm)$')
LIKELY = re.compile(r'(Processor|Editor|Licen[cs]e|Licensing|Activation|Plugin)[A-Za-z]*\.(cpp|h|mm)$')
# Known names that are not fat-berry-<slug> (verified against the manifests' commits).
ALIASES = {'fb-985': ['fb-blofeld'], 'work-horse': ['fat-berry-work-horse-synth'], 'drum-berry': ['drum-berry', 'fat-berry-drum-berry']}


def gh(path: str):
    result = subprocess.run(['gh', 'api', path], capture_output=True, text=True, encoding='utf-8')
    if result.returncode != 0:
        return None
    return json.loads(result.stdout) if result.stdout.strip() else None


def blob_text(org: str, repo: str, sha: str, path: str) -> str | None:
    data = gh(f'repos/{org}/{repo}/contents/{path}?ref={sha}')
    if not isinstance(data, dict) or data.get('encoding') != 'base64':
        return None
    return base64.b64decode(data['content']).decode('utf-8', errors='replace')


def candidates(slug: str, repos: list[str]) -> list[str]:
    names = ALIASES.get(slug, []) + [f'fat-berry-{slug}', slug, f'fb-{slug}', f'fat-berry-{slug}-synth']
    compact = slug.replace('-', '')
    names += [name for name in repos if compact in name.replace('-', '').lower()]
    seen, ordered = set(), []
    for name in names:
        if name in repos and name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered


def framework(paths: list[str], texts: dict[str, str]) -> str:
    joined = '\n'.join(texts.values())
    if any('iPlug' in p or 'iplug' in p.lower() for p in paths) or 'IPlug' in joined:
        return 'iPlug2'
    if 'ui/bridge.js' in paths or 'PluginShell' in joined:
        return 'plugin shell (JUCE + web page)'
    if 'WebBrowserComponent' in joined or 'withBackend' in joined:
        return 'JUCE web view'
    return 'JUCE native'


def locate(pattern: re.Pattern, texts: dict[str, str]) -> list[str]:
    found = []
    for path, text in texts.items():
        for number, line in enumerate(text.splitlines(), 1):
            if pattern.search(line):
                found.append(f'{path}:{number}')
    return found[:6]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('windows')
    parser.add_argument('mac')
    parser.add_argument('free')
    parser.add_argument('output')
    parser.add_argument('--org', default='humanmedtechltd-alt')
    args = parser.parse_args()
    windows = {e['slug']: e for e in json.loads(Path(args.windows).read_text())['releases']}
    mac = {e['slug']: e for e in json.loads(Path(args.mac).read_text())['releases']}
    free = {p['slug'] for p in json.loads(Path(args.free).read_text())['products']}
    repos = [r['name'] for r in json.loads(subprocess.run(
        ['gh', 'repo', 'list', args.org, '--limit', '400', '--json', 'name'], capture_output=True, text=True, check=True).stdout)]

    fleet = []
    for slug in sorted(set(windows) | set(mac)):
        entry = {'slug': slug, 'free': slug in free, 'windows': windows.get(slug, {}).get('version'),
                 'mac': mac.get(slug, {}).get('version'), 'macMinimum': mac.get(slug, {}).get('minimumOS'),
                 'licensingClientCommit': (windows.get(slug) or mac.get(slug) or {}).get('licensingClientCommit')}
        commits = {e.get('sourceCommit') for e in (windows.get(slug), mac.get(slug)) if e and e.get('sourceCommit')}
        entry['sourceCommits'] = sorted(commits)
        found = None
        for repo in candidates(slug, repos):
            for commit in sorted(commits):
                if gh(f'repos/{args.org}/{repo}/commits/{commit}'):
                    found = (repo, commit)
                    break
            if found:
                break
        if not found:
            entry['blocked'] = 'repository or source commit not found in ' + args.org
            fleet.append(entry)
            print(f'{slug}: blocked')
            continue
        repo, commit = found
        entry.update(repository=repo, sourceCommit=commit)
        tree = gh(f'repos/{args.org}/{repo}/git/trees/{commit}?recursive=1') or {}
        paths = [item['path'] for item in tree.get('tree', []) if item.get('type') == 'blob']
        entry['truncatedTree'] = bool(tree.get('truncated'))
        vendor = re.compile(r'(^|/)(third_party|vendor|external|JUCE|_deps|node_modules|build)/', re.I)
        own = [p for p in paths if not vendor.search(p)]
        entry['lockFile'] = 'fatberry-licensing-client.lock' in paths
        if entry['lockFile']:
            entry['lockCommit'] = (blob_text(args.org, repo, commit, 'fatberry-licensing-client.lock') or '').strip()
        entry['licensingPatches'] = [p for p in own if re.search(r'tools/patches/licensing-.*\.patch$', p)]
        entry['licensingConfig'] = 'config/licensing.json' if 'config/licensing.json' in paths else None
        entry['factoryContent'] = len([p for p in own if FACTORY.search(p)])
        texts = {}
        for path in [p for p in own if SOURCE.search(p) and LIKELY.search(p.split('/')[-1])][:24]:
            text = blob_text(args.org, repo, commit, path)
            if text:
                texts[path] = text
        entry['framework'] = framework(paths, texts)
        entry['gate'] = locate(GATE, texts)
        entry['licenceScreen'] = locate(SCREEN, texts)
        entry['uiBridge'] = 'ui/bridge.js' in paths
        fleet.append(entry)
        print(f'{slug}: {repo} {commit[:7]} {entry["framework"]}')

    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    (out / 'fleet.json').write_text(json.dumps(fleet, indent=2) + '\n')
    print('\n| Product | Free | Repository | Framework | Gate | Licence screen | Factory files | Patches | Mac min |')
    print('|---|---|---|---|---|---|---|---|---|')
    for e in fleet:
        if e.get('blocked'):
            print(f"| {e['slug']} | {'yes' if e['free'] else ''} | blocked: {e['blocked']} | | | | | | {e.get('macMinimum') or ''} |")
            continue
        print(f"| {e['slug']} | {'yes' if e['free'] else ''} | {e['repository']}@{e['sourceCommit'][:7]} | {e['framework']} | "
              f"{(e['gate'] or ['not found'])[0]} | {(e['licenceScreen'] or ['not found'])[0]} | {e['factoryContent']} | "
              f"{len(e['licensingPatches'])} | {e.get('macMinimum') or ''} |")


if __name__ == '__main__':
    main()
