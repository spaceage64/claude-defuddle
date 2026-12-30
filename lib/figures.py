"""Figures: grey or few-colour PNGs, and #invert for dark mode."""

import json, shutil, subprocess


# Scans above 160 dpi go to 150 dpi at JPEG quality 75, fonts are trimmed to the characters used.
# Forms and protected files are left alone; the result is only used if pages and text are unchanged.
_FIGURES = r'''
import io, json, os, subprocess, sys
import numpy as np
from PIL import Image

def invert_kind(path):
    """'ink': black or grey ink on white or transparent, which #invert shows well in dark mode;
    'colour': a flat-colour chart or diagram on white or transparent; None: anything else (photos,
    screenshots, dark images). The image at most 400 px, SVGs drawn by resvg."""
    if path.lower().endswith('.svg'):
        import resvg_py
        im = Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_path=path, width=400))))
    else:
        im = Image.open(path)
    im = im.convert('RGBA')
    im.thumbnail((400, 400))
    a = np.asarray(im, dtype=np.int32)
    h, w = a.shape[:2]
    if h < 8 or w < 8:
        return None
    rgb, alpha = a[..., :3], a[..., 3]
    background = (alpha < 32) | (rgb.min(axis=2) > 230)            # transparent or white
    ring = max(1, round(min(h, w) * 0.03))
    edge = np.ones((h, w), bool); edge[ring:-ring, ring:-ring] = False
    if background[edge].mean() < 0.75 or background.mean() < 0.5:   # 0.75: a diagram may touch its edges
        return None                                                  # no white or clear margin and background
    ink = rgb[~background]
    if not len(ink):
        return None
    counts = np.sort(np.bincount(((ink >> 4) @ np.array([256, 16, 1])).ravel()))[::-1]
    if np.searchsorted(np.cumsum(counts), 0.95 * len(ink)) + 1 > 48:
        return None                                                  # more than 48 flat colours: shading
    return 'ink' if ((ink.max(axis=1) - ink.min(axis=1)) > 60).mean() <= 0.15 else 'colour'

def box(a, r=3):
    p = np.pad(a, r + 1, mode='edge').cumsum(0).cumsum(1); k = 2 * r + 1
    s = p[k:, k:] - p[:-k, k:] - p[k:, :-k] + p[:-k, :-k]
    return s[:a.shape[0], :a.shape[1]] / (k * k)

gray_on, color_on, invert_on, invert_colour = (a == '1' for a in sys.argv[1:5])
out, inverted = {}, []
for path in sys.argv[5:]:
    if not (gray_on or color_on) or path.lower().endswith('.svg'):
        continue
    try:
        im = Image.open(path)
        if im.mode in ('RGBA', 'LA', 'P') and 'transparency' in im.info or im.mode in ('RGBA', 'LA'):
            continue                                        # keep transparency as it is
        rgb = np.asarray(im.convert('RGB'), dtype=np.float64)
        colour = np.percentile(np.ptp(rgb, axis=2), 99) > 24
        if not (color_on if colour else gray_on):
            continue
        g = rgb.mean(axis=2)
        mean = box(g); std = np.sqrt(np.maximum(box(g * g) - mean ** 2, 0))
        smooth = (g > 40) & (g < 215) & (std < 6)            # grey areas without edges: where bands would show
        tmp = os.path.splitext(path)[0] + '.fig.png'
        if colour:
            # a chart or diagram has a background: one colour (16 levels per channel) covers most of it
            keys = (rgb.astype(np.int32) >> 4) @ np.array([256, 16, 1])
            if np.bincount(keys.ravel()).max() / keys.size < 0.65:
                continue                                    # a photo
            # JPEG noise to pure white / black, so the palette isn't spent on it
            clean = np.where((rgb.min(axis=2) > 225)[..., None], 255, np.where((rgb.max(axis=2) < 30)[..., None], 0, rgb))
            Image.fromarray(clean.astype(np.uint8), 'RGB').save(tmp)
            for levels in (16, 64):
                if subprocess.run(['pngquant', '--force', '--nofs', '--speed', '1', '--output', tmp, str(levels), tmp],
                                  capture_output=True).returncode != 0:
                    break
                q = np.asarray(Image.open(tmp).convert('RGB'), dtype=np.float64)
                err = np.sqrt(((q - clean) ** 2).sum(axis=2))
                band = float(err[smooth].mean()) if smooth.sum() > 500 else 0.0
                if smooth.mean() <= 0.03 or band <= (6.0 if levels == 16 else 12.0):
                    break
                Image.fromarray(clean.astype(np.uint8), 'RGB').save(tmp)
            else:
                os.remove(tmp); continue                    # bands even with 64 colours: shading, not flat colour
        else:
            clean = np.where(g > 225, 255, np.where(g < 30, 0, g))   # scan noise to pure white / black
            if ((g > 40) & (g < 215)).mean() > 0.6 and smooth.mean() < 0.1:
                continue                                    # mostly textured grey: a photo, not a figure
            base = Image.fromarray(clean.astype(np.uint8), 'L')
            for levels in (8, 32):
                q = base.quantize(colors=levels, dither=Image.Dither.NONE)
                band = float(np.abs(np.asarray(q.convert('L'), dtype=np.float64) - mean)[smooth].mean()) if smooth.sum() > 500 else 0.0
                if smooth.mean() <= 0.03 or band <= 3.0:
                    q.save(tmp, optimize=True)
                    subprocess.run(['pngquant', '--force', '--skip-if-larger', '--speed', '1', '--quality', '90-100',
                                    '--ext', '.png', tmp], capture_output=True)
                    break
            else:
                continue                                    # a photo: bands even with 32 greys
        if not os.path.exists(tmp):
            continue
        if os.path.getsize(tmp) > 2 * os.path.getsize(path):
            os.remove(tmp); continue
        final = os.path.splitext(path)[0] + '.png'
        os.replace(tmp, final)
        if final != path:
            os.remove(path)
        out[path] = final
    except Exception:
        continue
# Judged on the final image: a download's antialiasing or JPEG noise can look like shading, until
# the figure is reduced to its few greys or colours
for path in (out.get(p, p) for p in sys.argv[5:]) if invert_on else ():
    try:
        kind = invert_kind(path)
        if kind == 'ink' or kind == 'colour' and invert_colour:
            inverted.append(path)
    except Exception:
        pass
print(json.dumps({'changed': out, 'invert': inverted}))
'''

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
                            'python', '-c', _FIGURES, *(str(int(f)) for f in (gray, color, invert, invert_colour)),
                            *paths], capture_output=True, text=True, timeout=600)
        out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
        return out.get('changed', {}), out.get('invert', [])
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}, []
