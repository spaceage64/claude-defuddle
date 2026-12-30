"""Figures: grey or few-colour PNGs, and #invert for dark mode."""

import json, shutil, subprocess
from lib import programs


# figures: helpers/figures.py

def optimize_figures(paths, gray=True, color=True, invert=False, invert_colour=False):
    """Figures as small palette PNGs: grey images (scanned graphs, line art) with 8 grey levels, or 32
    when 8 would show bands in smooth shading; colour charts and diagrams (one colour, the background,
    covers at least 65% of the image) with 16 colours, or 64. Photos and transparent images are left
    alone, and so is an image whose PNG would be more than twice its size. With invert, also which
    images show well with Obsidian's #invert in dark mode: black ink on white or transparent (at least
    75% of the border and half the image white or clear, at most 15% coloured ink, at most 48 flat
    colours), and with invert_colour flat-colour charts too. One uv run for all paths (Pillow + numpy,
    resvg for SVGs, in isolation). Returns ({old path: new path} for the images that changed, [the
    final paths to invert])."""
    if not paths or not (gray or color or invert) or not shutil.which('uv'):
        return {}, []
    svg = ['--with', 'resvg-py'] if invert and any(p.lower().endswith('.svg') for p in paths) else []
    try:
        r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'pillow', '--with', 'numpy', *svg,
                            'python', programs.helper('figures.py'), *(str(int(f)) for f in (gray, color, invert, invert_colour)),
                            *paths], capture_output=True, text=True, timeout=600)
        out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
        return out.get('changed', {}), out.get('invert', [])
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}, []
