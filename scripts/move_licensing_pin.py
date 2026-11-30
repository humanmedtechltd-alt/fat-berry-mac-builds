#!/usr/bin/env python3
"""Move one product to a new licensing client commit (support plan B-02, 1 December 2026).

    python move_licensing_pin.py PRODUCT_REPO NEW_CLIENT_COMMIT CLIENT_REPO FREE_PRODUCTS_JSON [--apply]

Without --apply it only reports what it would change. With --apply it changes files in the product repository and
leaves the commit to the operator (one product per commit):

1. Refuses a product whose working tree is not clean.
2. Writes NEW_CLIENT_COMMIT to fatberry-licensing-client.lock and to config/licensing.json "clientRevision".
3. Checks every tools/patches/licensing-*.patch with `git apply --check` against the new client commit (in a
   throwaway worktree of CLIENT_REPO). A patch that does not apply stops this product: the operator rebases it by hand.
4. Bumps the patch version in the one place the product defines it (CMake project VERSION or product.json).
5. For a product in FREE_PRODUCTS_JSON only: sets "activationOptional": true in config/licensing.json. A product not in
   that list is refused if it already has the flag (support plan R-02: a paid product never processes unactivated).
   The code changes that read the flag (processingAllowed(), the Connect strip) depend on the framework and are
   printed as a checklist, never guessed.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True, check=check)


def bump(version: str) -> str:
    parts = version.split('.')
    if len(parts) < 3 or not all(part.isdigit() for part in parts[:3]):
        raise SystemExit(f'cannot bump version {version!r}')
    parts[2] = str(int(parts[2]) + 1)
    return '.'.join(parts)


def version_sources(repo: Path) -> list[tuple[Path, str, str]]:
    """(file, current, replacement text) for every place a version is defined."""
    found = []
    cmake = repo / 'CMakeLists.txt'
    if cmake.exists():
        text = cmake.read_text(encoding='utf-8')
        match = re.search(r'project\s*\(\s*[\w-]+\s+VERSION\s+(\d+\.\d+\.\d+)', text)
        if match:
            found.append((cmake, match.group(1), text[:match.start(1)] + bump(match.group(1)) + text[match.end(1):]))
    for name in ('product.json', 'config/product.json'):
        path = repo / name
        if path.exists():
            data = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(data.get('version'), str):
                text = path.read_text(encoding='utf-8')
                old = f'"version": "{data["version"]}"'
                if text.count(old) == 1:
                    found.append((path, data['version'], text.replace(old, f'"version": "{bump(data["version"])}"')))
    return found


def main() -> None:
    if len(sys.argv) < 5:
        raise SystemExit(__doc__)
    repo, commit, client = Path(sys.argv[1]).resolve(), sys.argv[2], Path(sys.argv[3]).resolve()
    free = {p['slug'] for p in json.loads(Path(sys.argv[4]).read_text(encoding='utf-8'))['products']}
    apply = '--apply' in sys.argv[5:]
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise SystemExit('the client commit must be a full 40-character hash')
    if git(repo, 'status', '--porcelain').stdout.strip():
        raise SystemExit(f'{repo.name}: the working tree is not clean; stopping')
    config_path = repo / 'config/licensing.json'
    config = json.loads(config_path.read_text(encoding='utf-8')) if config_path.exists() else None
    slug = (config or {}).get('productSlug') or repo.name.removeprefix('fat-berry-')
    is_free = slug in free
    if config and config.get('activationOptional') and not is_free:
        raise SystemExit(f'{slug}: activationOptional is set on a product that is not free; refusing')

    # 3. Product patches against the new client.
    problems = []
    patches = sorted((repo / 'tools/patches').glob('licensing-*.patch')) if (repo / 'tools/patches').exists() else []
    if patches:
        with tempfile.TemporaryDirectory() as scratch:
            work = Path(scratch) / 'client'
            git(client, 'worktree', 'add', '--detach', str(work), commit)
            try:
                for patch in patches:
                    result = subprocess.run(['git', '-C', str(work), 'apply', '--check', '-v', str(patch)],
                                            capture_output=True, text=True)
                    if result.returncode:
                        problems.append((patch.name, result.stderr.strip()))
            finally:
                git(client, 'worktree', 'remove', '--force', str(work), check=False)
    for name, detail in problems:
        print(f'{slug}: {name} does not apply to {commit[:7]}:\n{detail}\n')
    if problems:
        raise SystemExit(f'{slug}: rebase the patches by hand (drop hunks that only changed the 2 s limit), one product per commit')

    versions = version_sources(repo)
    if len(versions) != 1:
        raise SystemExit(f'{slug}: found {len(versions)} version definitions ({[str(v[0]) for v in versions]}); set it by hand')
    version_file, current, replaced = versions[0]

    print(f'{slug}: lock -> {commit[:7]}; version {current} -> {bump(current)} in {version_file.relative_to(repo)}; '
          f'patches {len(patches)} apply; free={is_free}')
    if not apply:
        return
    (repo / 'fatberry-licensing-client.lock').write_text(commit + '\n', encoding='utf-8', newline='\n')
    version_file.write_bytes(replaced.encode('utf-8'))
    if config is not None:
        config['clientRevision'] = commit
        if is_free:
            config['activationOptional'] = True
        config_path.write_text(json.dumps(config, indent=2) + '\n', encoding='utf-8', newline='\n')
    if is_free:
        print('Checklist for a free product (support plan D1):\n'
              '  - pass FATBERRY_ACTIVATION_OPTIONAL=1 (or fatberry_enable_licensing(... ACTIVATION_OPTIONAL)) from config/licensing.json\n'
              '  - gate audio on client.processingAllowed() instead of mayProcessAudio()\n'
              '  - JUCE wrapper products: nothing else (the wrapper shows the strip); shell and iPlug2 products: the\n'
              '    page or panel shows the Connect strip instead of the full licence screen')


if __name__ == '__main__':
    main()
