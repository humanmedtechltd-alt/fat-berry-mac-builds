#!/usr/bin/env python3
"""Say why files of a rebuilt plugin bundle differ from the live one (free plugin finish, 1 December 2026).

    python explain_bundle_diff.py LIVE_BUNDLE NEW_BUNDLE REL_PATH [REL_PATH ...] --old-version 0.1.0 --new-version 0.1.1

T1 (same plugin) allows exactly two kinds of difference in a rebuilt bundle's files:
- line endings only: equal once CRLF is read as LF (a text file copied from a Windows checkout);
- version only: equal once the new version string and the new content hash are put back to the live ones. The
  content hash is read from product-ui.json (key contentHash) in both bundles. A manifest of file hashes
  (asset-manifest.json) may differ only in the entries of files that themselves differ for one of these reasons.
Anything else is reported as "other" with the first differing JSON paths or bytes. Prints one JSON object; exit 1 if
any file is "other".
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path


def json_paths(a, b, path='') -> list[str]:
    if type(a) is not type(b):
        return [path or '/']
    if isinstance(a, dict):
        out = []
        for key in sorted(set(a) | set(b)):
            if key not in a or key not in b:
                out.append(f'{path}/{key}')
            else:
                out += json_paths(a[key], b[key], f'{path}/{key}')
        return out
    if isinstance(a, list):
        if len(a) != len(b):
            return [f'{path}[len {len(a)} vs {len(b)}]']
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            out += json_paths(x, y, f'{path}[{i}]')
        return out
    return [] if a == b else [path or '/']


def content_hash(bundle: Path) -> str | None:
    for p in bundle.rglob('product-ui.json'):
        try:
            return json.loads(p.read_bytes()).get('contentHash')
        except Exception:
            return None
    return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('live', type=Path)
    ap.add_argument('new', type=Path)
    ap.add_argument('files', nargs='+')
    ap.add_argument('--old-version', required=True)
    ap.add_argument('--new-version', required=True)
    a = ap.parse_args()
    old_hash, new_hash = content_hash(a.live), content_hash(a.new)
    swaps = [(a.new_version.encode(), a.old_version.encode())]
    if old_hash and new_hash and old_hash != new_hash:
        swaps.append((new_hash.encode(), old_hash.encode()))
    result = {'contentHash': {'live': old_hash, 'new': new_hash}, 'files': {}}
    explained = set()
    manifests = []
    for rel in a.files:
        live_b, new_b = (a.live / rel).read_bytes(), (a.new / rel).read_bytes()
        info = {'liveSha256': hashlib.sha256(live_b).hexdigest()[:16], 'newSha256': hashlib.sha256(new_b).hexdigest()[:16]}
        if live_b == new_b:
            info['kind'] = 'equal'
        elif live_b.replace(b'\r\n', b'\n') == new_b.replace(b'\r\n', b'\n'):
            info['kind'] = 'line endings only'
        elif rel.endswith('asset-manifest.json'):
            manifests.append(rel)
            continue
        else:
            back = new_b
            for new, old in swaps:
                back = back.replace(new, old)
            if back == live_b:
                info['kind'] = 'version only'
                info['swapped'] = [s[0].decode() for s in swaps if s[0] in new_b]
            elif rel.endswith('.json'):
                try:
                    info['kind'] = 'other'
                    info['jsonPaths'] = json_paths(json.loads(live_b), json.loads(new_b))[:20]
                except Exception:
                    info['kind'] = 'other'
            else:
                n = next((i for i, (x, y) in enumerate(zip(live_b, back)) if x != y), min(len(live_b), len(back)))
                info.update(kind='other', firstDifferenceAt=n, liveBytes=len(live_b), newBytes=len(new_b),
                            liveAround=live_b[max(0, n - 60):n + 60].decode('utf-8', 'replace'),
                            newAround=back[max(0, n - 60):n + 60].decode('utf-8', 'replace'))
        if info['kind'] in ('equal', 'line endings only', 'version only'):
            explained.add(rel)
        result['files'][rel] = info
    for rel in manifests:
        live_j, new_j = json.loads((a.live / rel).read_bytes()), json.loads((a.new / rel).read_bytes())
        paths = json_paths(live_j, new_j)
        base = str(Path(rel).parent).replace('\\', '/')
        # An entry under /assets[i] describes the file named by its own "path"; it is explained when that file is.
        # A top-level value that is the content hash on both sides (live old, new new) is version-derived.
        unexplained = []
        for p in paths:
            ok = False
            if p.startswith('/assets['):
                i = int(p[len('/assets['):p.index(']')])
                entry = new_j['assets'][i] if i < len(new_j.get('assets', [])) else {}
                same_path = i < len(live_j.get('assets', [])) and live_j['assets'][i].get('path') == entry.get('path')
                ok = same_path and f"{base}/{entry.get('path')}" in explained
            elif p.count('/') == 1:
                key = p[1:]
                lv, nv = str(live_j.get(key, '')), str(new_j.get(key, ''))
                ok = bool(old_hash and new_hash) and lv.endswith(old_hash) and nv.endswith(new_hash) \
                    and lv[:-len(old_hash)] == nv[:-len(new_hash)]
            if not ok:
                unexplained.append(p)
        result['files'][rel] = {'kind': 'manifest of explained files' if not unexplained else 'other',
                                'differingEntries': paths[:30], 'unexplained': unexplained[:30]}
    result['allExplained'] = all(v['kind'] != 'other' for v in result['files'].values())
    print(json.dumps(result, indent=1))
    sys.exit(0 if result['allExplained'] else 1)


if __name__ == '__main__':
    main()
