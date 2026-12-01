#!/usr/bin/env python3
"""Does a plugin make sound with no licence on the computer? (support plan audit, 1 December 2026)

    python audio_probe.py PLUGIN_PATH [--name PLUGIN_NAME]      prints one JSON object

Loads the VST3 or AU headlessly with pedalboard (no editor, no window) and renders 2 seconds at 48 kHz:
- an effect gets stereo noise at -20 dBFS; an instrument gets middle C, E and G held for 1.5 seconds;
- first with the plugin's default parameters, then three times with every parameter set to a seeded random value
  (parameters named bypass, mute, power, on/off or enable are left alone).
Each render is classed: "silent" (peak under -120 dBFS), "dry" (an effect's output equal to its input within
-100 dB), or "sound" (anything else). The verdict is "processes" if any render is "sound", otherwise the class
all renders shared ("silent" or "dry"), or "mixed". A gated plugin with no licence renders silence (or dry).
Run it once per plugin in its own process: a plugin that crashes takes only this process with it.
"""
from __future__ import annotations

import argparse
import json
import sys

import numpy as np
import pedalboard

SR = 48000
SKIP = ('bypass', 'mute', 'power', 'on/off', 'enable', 'enabled', 'active')


def classify(out: np.ndarray, ref: np.ndarray | None) -> dict:
    peak = float(np.max(np.abs(out))) if out.size else 0.0
    info = {'peakDb': round(20 * np.log10(peak), 1) if peak > 0 else None}
    if peak < 1e-6:
        info['class'] = 'silent'
        return info
    if ref is not None:
        n = min(out.shape[-1], ref.shape[-1])
        if out.shape[0] == ref.shape[0]:
            diff = float(np.sqrt(np.mean((out[:, :n] - ref[:, :n]) ** 2)))
            info['diffDb'] = round(20 * np.log10(diff), 1) if diff > 0 else None
            if diff < 1e-5 * max(float(np.sqrt(np.mean(ref ** 2))), 1e-9):
                info['class'] = 'dry'
                return info
    info['class'] = 'sound'
    return info


def render(plugin, instrument: bool, ref: np.ndarray | None) -> np.ndarray:
    plugin.reset()
    if instrument:
        # A chord, and General MIDI drum notes on the drum channel and on channel 1 (a drum instrument may map only
        # those: kick 36, snare 38, closed hat 42, open hat 46, crash 49).
        chord, drums = (60, 64, 67), (36, 38, 42, 46, 49)
        notes = ([(bytes([0x90, n, 100]), 0.05) for n in chord] + [(bytes([0x80, n, 0]), 1.55) for n in chord]
                 + [(bytes([0x99, n, 110]), 0.10 + 0.25 * i) for i, n in enumerate(drums)]
                 + [(bytes([0x89, n, 0]), 0.20 + 0.25 * i) for i, n in enumerate(drums)]
                 + [(bytes([0x90, n, 110]), 0.12 + 0.25 * i) for i, n in enumerate(drums)]
                 + [(bytes([0x80, n, 0]), 0.22 + 0.25 * i) for i, n in enumerate(drums)])
        notes.sort(key=lambda m: m[1])
        return np.asarray(plugin(notes, duration=2.0, sample_rate=SR, num_channels=2))
    return np.asarray(plugin(ref, SR))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('path')
    ap.add_argument('--name')
    a = ap.parse_args()
    result: dict = {'path': a.path}
    paths = [a.path]
    if sys.platform == 'win32' and a.path.lower().endswith('.vst3'):
        # pedalboard on Windows scans the module inside the bundle, not the bundle folder
        from pathlib import Path
        inner = sorted((Path(a.path) / 'Contents' / 'x86_64-win').glob('*.vst3'))
        paths = [str(p) for p in inner] + paths
    plugin, errors = None, []
    for path in paths:
        try:
            plugin = pedalboard.load_plugin(path, plugin_name=a.name) if a.name else pedalboard.load_plugin(path)
            break
        except Exception as error:
            errors.append(str(error)[:300])
    if plugin is None:
        result.update(verdict='did not load', error=' | '.join(errors))
        print(json.dumps(result))
        return
    instrument = bool(getattr(plugin, 'is_instrument', False))
    result['instrument'] = instrument
    result['parameters'] = len(plugin.parameters)
    rng = np.random.default_rng(20261201)
    ref = None if instrument else (rng.standard_normal((2, SR * 2)) * 0.1).astype(np.float32)
    renders = []
    try:
        renders.append({'params': 'default', **classify(render(plugin, instrument, ref), ref)})
        names = [k for k in plugin.parameters if not any(s in k.lower() for s in SKIP)]
        for seed in (1, 2, 3):
            prng = np.random.default_rng(seed)
            for name in names:
                try:
                    plugin.parameters[name].raw_value = float(prng.random())
                except Exception:
                    pass
            renders.append({'params': f'random-{seed}', **classify(render(plugin, instrument, ref), ref)})
    except Exception as error:
        result['error'] = str(error)[:400]
    result['renders'] = renders
    classes = {r['class'] for r in renders}
    if not renders:
        result['verdict'] = 'did not render'
    elif 'sound' in classes:
        result['verdict'] = 'processes'
    elif len(classes) == 1:
        result['verdict'] = classes.pop()
    else:
        result['verdict'] = 'mixed'
    print(json.dumps(result))
    sys.stdout.flush()


if __name__ == '__main__':
    main()
