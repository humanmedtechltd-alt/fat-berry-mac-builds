#!/usr/bin/env python3
"""Download live Mac installers from the private store onto the session Mac (support plan audit, 1 December 2026).

    python3 mac_fetch.py LOCATORS OUTDIR SLUG[,SLUG...] < token

LOCATORS is {slug: storage locator}. Parts are fetched in order (GitHub answers the asset URL with a redirect to a
signed address, which is followed without the token), joined, and the whole file's sha256 is checked. Writes
OUTDIR/<slug>.dmg and then OUTDIR/<slug>.ok (the sha256), or OUTDIR/<slug>.fail with the reason. The token is read
from standard input for this run only and never written anywhere.
"""
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def main() -> None:
    locators = json.loads(Path(sys.argv[1]).read_text())
    out = Path(sys.argv[2])
    slugs = [s for s in sys.argv[3].split(',') if s]
    token = sys.stdin.readline().strip()
    sys.stdin.close()
    out.mkdir(parents=True, exist_ok=True)
    opener = urllib.request.build_opener(NoRedirect)
    for slug in slugs:
        loc = locators.get(slug)
        target = out / (loc.get('name') if loc and loc.get('name') else f'{slug}.dmg')
        try:
            if not loc or not loc.get('parts'):
                raise RuntimeError('no store locator')
            whole = hashlib.sha256()
            with target.open('wb') as stream:
                for part in loc['parts']:
                    url = f"https://api.github.com/repos/{loc['repository']}/releases/assets/{part['assetId']}"
                    request = urllib.request.Request(url, headers={'Authorization': f'Bearer {token}',
                                                                  'Accept': 'application/octet-stream'})
                    try:
                        reply = opener.open(request, timeout=600)
                        location = None
                    except urllib.error.HTTPError as error:
                        if error.code not in (301, 302, 303, 307, 308):
                            raise
                        location = error.headers['Location']
                    if location:
                        reply = urllib.request.urlopen(urllib.request.Request(location), timeout=600)
                    got = hashlib.sha256()
                    size = 0
                    while True:
                        data = reply.read(8 * 1024 * 1024)
                        if not data:
                            break
                        got.update(data)
                        whole.update(data)
                        stream.write(data)
                        size += len(data)
                    if got.hexdigest() != part['sha256'] or size != part['bytes']:
                        raise RuntimeError(f"part {part['assetId']} differs ({size} bytes)")
            if whole.hexdigest() != loc['sha256']:
                raise RuntimeError('whole-file sha256 differs from the locator')
            (out / f'{slug}.ok').write_text(whole.hexdigest())
            print(time.strftime('%H:%M:%S'), slug, 'ok', target.stat().st_size, flush=True)
        except Exception as error:
            (out / f'{slug}.fail').write_text(str(error)[:500])
            print(time.strftime('%H:%M:%S'), slug, 'FAILED', error, flush=True)


if __name__ == '__main__':
    main()
