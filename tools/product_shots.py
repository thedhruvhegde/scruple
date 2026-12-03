"""Product shots for the site: the engine's own sample reports, rendered and cropped.

Renders engine/docs/samples/{suite,lens}_report_sample.html in their dark scheme at 2x and
writes the top of each (title, verdict or summary, first table) to assets/product/*.webp.
These are real engine outputs on synthetic data; the reports carry that label themselves.

  python3 -m http.server 8765 &      # from the repository root
  python3 tools/product_shots.py [--chrome /path/to/chrome]

Needs playwright and Pillow.
"""
import argparse, io, pathlib
from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parent.parent
SHOTS = {  # name: (sample file, css px of the top to keep)
    "suite-report": ("suite_report_sample.html", 660),
    "lens-report": ("lens_report_sample.html", 600),
}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8765/engine/docs/samples/")
    ap.add_argument("--chrome", default=None)
    a = ap.parse_args()
    out = ROOT / "assets" / "product"; out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=a.chrome) if a.chrome else p.chromium.launch()
        for name, (src, keep) in SHOTS.items():
            ctx = b.new_context(viewport={"width": 1120, "height": keep}, device_scale_factor=2, color_scheme="dark")
            pg = ctx.new_page(); pg.goto(a.base + src, wait_until="networkidle")
            im = Image.open(io.BytesIO(pg.screenshot(clip={"x": 0, "y": 0, "width": 1120, "height": keep}))).convert("RGB")
            im = im.resize((1600, round(im.height * 1600 / im.width)), Image.LANCZOS)
            im.save(out / f"{name}.webp", "WEBP", quality=84, method=6)
            print(name, im.size)
            ctx.close()
        b.close()

if __name__ == "__main__":
    main()
