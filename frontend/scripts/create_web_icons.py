"""Web library icons (frontend/public): raster copies of frontend/public/icon.svg (same 64-unit geometry),
drawn with Pillow at 8x and downscaled. Not run by the build; the outputs are committed. Run after editing
icon.svg (keep TOP / BOTTOM in sync with its gradient): python frontend/scripts/create_web_icons.py"""
import json
import os
import sys
from PIL import Image, ImageDraw

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'public')
S = 8                       # supersampling factor over the 64-unit design
TOP, BOTTOM = (0xF9, 0xA8, 0xD4), (0xDB, 0x27, 0x77)    # pink, same as icon.svg


def render(rounded=True) -> Image.Image:
    n = 64 * S
    grad = Image.new('RGB', (1, n))
    for y in range(n):
        t = y / (n - 1)
        grad.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(TOP, BOTTOM)))
    grad = grad.resize((n, n))
    mask = Image.new('L', (n, n), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, n - 1, n - 1], radius=14 * S if rounded else 0, fill=255)
    img = Image.new('RGBA', (n, n), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)

    d = ImageDraw.Draw(img)
    p = lambda x, y: (x * S, y * S)
    tri = [p(25, 17.5), p(25, 40.5), p(44, 29)]
    d.polygon(tri, fill='white')
    d.line(tri + tri[:2], fill='white', width=4 * S, joint='curve')      # stroke-linejoin: round
    for x, y in tri:                                                      # round the outer corners
        d.ellipse([x - 2 * S, y - 2 * S, x + 2 * S, y + 2 * S], fill='white')
    bar = Image.new('RGBA', img.size, (0, 0, 0, 0))
    ImageDraw.Draw(bar).rounded_rectangle([12 * S, 48 * S, 52 * S, 52 * S], radius=2 * S, fill=(255, 255, 255, 89))
    img = Image.alpha_composite(img, bar)
    ImageDraw.Draw(img).rounded_rectangle([12 * S, 48 * S, 34 * S, 52 * S], radius=2 * S, fill='white')
    return img


def save(img, size, name):
    img.resize((size, size), Image.Resampling.LANCZOS).save(os.path.join(OUT, name))


big = render()
save(big, 192, 'icon-192.png')
save(big, 512, 'icon-512.png')
# iOS rounds the corners itself and shows transparency as black: full-bleed square
save(render(rounded=False).convert('RGB'), 180, 'apple-touch-icon.png')
sizes = [(16, 16), (32, 32), (48, 48)]
big.resize((256, 256), Image.Resampling.LANCZOS).save(os.path.join(OUT, 'favicon.ico'), format='ICO', sizes=sizes)

with open(os.path.join(OUT, 'manifest.webmanifest'), 'w', encoding='utf-8') as f:
    json.dump({
        'name': '影片庫', 'short_name': '影片庫',
        'start_url': '/library/', 'scope': '/library/',
        'background_color': '#0a0a0a', 'theme_color': '#0a0a0a',
        'icons': [{'src': 'icon-192.png', 'sizes': '192x192', 'type': 'image/png'},
                  {'src': 'icon-512.png', 'sizes': '512x512', 'type': 'image/png'},
                  {'src': 'icon.svg', 'sizes': 'any', 'type': 'image/svg+xml'}],
    }, f, ensure_ascii=False, indent=2)
print('written to', OUT)
