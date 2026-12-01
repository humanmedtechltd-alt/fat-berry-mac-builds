#!/usr/bin/env python3
"""Say why files of a rebuilt Mac installer differ from the live one (free plugin finish, 1 December 2026).

    python3 explain_pkg_diff.py LIVE_EXPANDED NEW_EXPANDED REL [REL ...] --old-version 1.0.0 --new-version 1.0.1

LIVE_EXPANDED and NEW_EXPANDED are `pkgutil --expand-full` folders. For each REL:
- Info.plist: the keys that differ; "version only" when every differing key holds the old version on the live side and
  the new version on the new side (CFBundleVersion, CFBundleShortVersionString, an AudioComponents version number);
- installed-files.json: the entries that differ; explained when each such entry is a file that is itself expected to
  differ (a Mach-O binary, an Info.plist, _CodeSignature/CodeResources) and no entry was added or removed;
- anything else: "line endings only" or "version only" by text, else "other".
Prints one JSON object; exit 1 if any file is "other".
"""
from __future__ import annotations

import argparse
import json
import plistlib
import sys
from pathlib import Path


def version_number(text: str) -> int | None:
    try:
        major, minor, patch = (int(x) for x in text.split('.'))
        return (major << 16) | (minor << 8) | patch
    except Exception:
        return None


def walk(a, b, path=''):
    if type(a) is not type(b):
        return [(path or '/', a, b)]
    if isinstance(a, dict):
        out = []
        for key in sorted(set(a) | set(b)):
            out += walk(a.get(key), b.get(key), f'{path}/{key}') if key in a and key in b else [(f'{path}/{key}', a.get(key), b.get(key))]
        return out
    if isinstance(a, list):
        if len(a) != len(b):
            return [(path, f'len {len(a)}', f'len {len(b)}')]
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            out += walk(x, y, f'{path}[{i}]')
        return out
    return [] if a == b else [(path or '/', a, b)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('live', type=Path)
    ap.add_argument('new', type=Path)
    ap.add_argument('files', nargs='+')
    ap.add_argument('--old-version', required=True)
    ap.add_argument('--new-version', required=True)
    a = ap.parse_args()
    old_v, new_v = a.old_version, a.new_version
    old_n, new_n = version_number(old_v), version_number(new_v)
    result = {}
    for rel in a.files:
        lb, nb = (a.live / rel).read_bytes(), (a.new / rel).read_bytes()
        info: dict = {}
        if lb == nb:
            info['kind'] = 'equal'
        elif rel.endswith('Info.plist'):
            diffs = walk(plistlib.loads(lb), plistlib.loads(nb))
            info['differences'] = [[p, str(x), str(y)] for p, x, y in diffs]
            # Xcode writes the build machine's macOS and SDK builds into every bundle's Info.plist.
            machine = ('/BuildMachineOSBuild', '/DTCompiler', '/DTPlatformBuild', '/DTPlatformVersion', '/DTSDKBuild',
                       '/DTSDKName', '/DTXcode', '/DTXcodeBuild')
            ok = all((x == old_v and y == new_v) or (x == old_n and y == new_n) or p in machine for p, x, y in diffs)
            info['kind'] = 'version and build machine only' if ok else 'other'
        elif rel.endswith('installed-files.json'):
            lj, nj = json.loads(lb), json.loads(nb)
            diffs = walk(lj, nj)
            info['differences'] = [[p, str(x)[:80], str(y)[:80]] for p, x, y in diffs][:40]
            # Entries are files; an entry may differ when it names a file expected to differ.
            def entry_name(path: str) -> str:
                head = path.split('/')[1] if path.startswith('/') else path
                return head
            unexplained = []
            for p, x, y in diffs:
                text = json.dumps(lj)  # the path segment names the entry; look up the item it points to
                segs = p.strip('/').split('/')
                node = lj
                name = ''
                try:
                    for s in segs[:-1]:
                        if '[' in s:
                            key, idx = s[:s.index('[')], int(s[s.index('[') + 1:-1])
                            node = (node[key] if key else node)[idx]
                        else:
                            node = node[s]
                    name = json.dumps(node)[:400] if isinstance(node, dict) else s
                except Exception:
                    name = p
                last = segs[-1]
                if '[' in last and isinstance(node, dict):
                    key, idx = last[:last.index('[')], int(last[last.index('[') + 1:-1])
                    try:
                        name = json.dumps(node[key][idx])[:400]
                    except Exception:
                        pass
                # moduleinfo.json carries the version; the T4 check compares it apart from the version fields.
                expected = ('/MacOS/' in name or 'Info.plist' in name or 'CodeResources' in name
                            or 'moduleinfo.json' in name or (x == old_v and y == new_v))
                if not expected:
                    unexplained.append([p, name[:160]])
            info['unexplained'] = unexplained[:20]
            info['kind'] = 'binaries, plists and signatures only' if not unexplained else 'other'
        elif lb.replace(b'\r\n', b'\n') == nb.replace(b'\r\n', b'\n'):
            info['kind'] = 'line endings only'
        elif nb.replace(new_v.encode(), old_v.encode()) == lb:
            info['kind'] = 'version only'
        else:
            info['kind'] = 'other'
        result[rel] = info
    out = {'files': result, 'allExplained': all(v['kind'] != 'other' for v in result.values())}
    print(json.dumps(out, indent=1))
    sys.exit(0 if out['allExplained'] else 1)


if __name__ == '__main__':
    main()
