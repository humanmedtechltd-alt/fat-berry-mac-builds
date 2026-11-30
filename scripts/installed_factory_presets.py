"""Resolve and verify the frozen factory files after actual installation."""
import hashlib
import os
from pathlib import Path, PurePosixPath


def verify(records, images, platform, *, program_data=None):
    if not records:
        return []
    if [p['name'] for p in records] != [p['name'] for p in images]:
        raise ValueError('Installed factory file coverage differs from the complete authored bank')
    root = Path('/') if platform == 'macos' else Path(program_data or os.environ['PROGRAMDATA'])
    verified = []
    for record in records:
        spelling = record['path']
        if platform == 'windows':
            if not spelling.startswith('{commonappdata}/'):
                raise ValueError('Factory preset has an unsupported Windows destination')
            spelling = spelling.removeprefix('{commonappdata}/')
        relative = PurePosixPath(spelling)
        if relative.is_absolute() or '..' in relative.parts or ':' in spelling or '\\' in spelling:
            raise ValueError('Factory preset escapes the installed content directory')
        path = root / spelling
        if path.stat().st_size != record['bytes']:
            raise ValueError('An actual installed factory preset has the wrong size')
        with path.open('rb') as stream:
            actual = hashlib.file_digest(stream, 'sha256').hexdigest()
        if actual != record['sha256']:
            raise ValueError('An actual installed factory preset changed')
        verified.append({'name': record['name'], 'path': str(path)})
    return verified


def require_complete_bank(authored, payload):
    """Support plan B-03 (1 December 2026): every factory file a product's repository authors must ship in its
    installer. Drum Berry shipped without its 12,432 kits until 26 November. `authored` and `payload` are relative
    paths; files are matched by name. Returns the count the manifest records as factoryPresets (0 when none)."""
    shipped = {PurePosixPath(str(p).replace('\\', '/')).name for p in payload}
    missing = [p for p in authored if PurePosixPath(str(p).replace('\\', '/')).name not in shipped]
    if missing:
        raise ValueError(f'{len(missing)} authored factory files are not in the installer payload (first: {missing[0]})')
    return len(authored)
