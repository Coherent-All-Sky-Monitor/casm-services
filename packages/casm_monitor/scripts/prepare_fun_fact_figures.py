#!/usr/bin/env python3
"""Refresh static Fun facts assets offline. Never run during a web request.

Only resize existing plots or crop figures from the recorded paper. No science
data are read or recalculated. Requires pdftoppm and Pillow in the offline env.
"""
import base64
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from PIL import Image
from casm_io.site import site_path

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "frontend/src/assets/fun-facts"
PAPER = site_path("paper_pdf")
SOLAR = site_path("solar_figure")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    DEST.mkdir(parents=True, exist_ok=True)
    figures = {}

    def record(key, path, fact_ids, caption, alt, source, preparation):
        image = Image.open(path).convert("RGB")
        image.thumbnail((640, 400), Image.Resampling.LANCZOS)
        thumb = io.BytesIO()
        image.save(thumb, format="WEBP", quality=85, method=6)
        figures[key] = dict(
            facts=fact_ids, caption=caption, alt=alt, original=path.name,
            width=image.width, height=image.height,
            thumbnail="data:image/webp;base64," + base64.b64encode(thumb.getvalue()).decode(),
            source=source.name, source_sha256=digest(source),
            original_sha256=digest(path), preparation=preparation,
        )

    path = DEST / "solar-burst-20260820.png"
    shutil.copyfile(SOLAR, path)
    record("solar", path, ["solar-burst"],
           "20 Aug 2026 · 01:12 UTC · incoherent beam",
           "Saved solar-burst spectrum from 390 to 484 MHz, with several bright sub-bursts over about 17 seconds.",
           SOLAR, "Unchanged historical mean-pool figure; thumbnail resized to fit 640 × 400 pixels. "
           "Generator: event_fullburst_native.py")

    # Coordinates refer to the pdftoppm rendering at the recorded scale.
    # Include the complete plotted figure and its axes; omit adjacent prose.
    crops = [
        ("antenna", 10, 1100, (260, 350, 590, 645),
         ["printed-dipoles", "pcb-size", "dual-pol"],
         "Antenna design · paper Fig. 5 · June 2026 draft",
         "Paper antenna model showing four sets of printed dipoles and two polarization feed points."),
        ("spectrum", 12, 1400, (248, 108, 840, 460),
         ["full-band", "science-band", "channel-spacing", "processed-band"],
         "Example spectrum · paper Fig. 8 · June 2026 draft",
         "Historical full-band antenna spectrum with the transmitted science band shaded orange."),
    ]
    with tempfile.TemporaryDirectory() as temporary:
        for key, page, scale, box, facts, caption, alt in crops:
            prefix = Path(temporary) / key
            subprocess.run(["pdftoppm", "-f", str(page), "-l", str(page),
                            "-scale-to", str(scale), "-singlefile", "-png",
                            str(PAPER), str(prefix)], check=True)
            path = DEST / f"paper-{key}.png"
            with Image.open(prefix.with_suffix(".png")) as image:
                image.crop(box).save(path)
            record(key, path, facts, caption, alt, PAPER,
                   f"PDF page {page}, pdftoppm -scale-to {scale}; crop {box}. "
                   "Thumbnail resized to fit 640 × 400 pixels; original axes preserved.")
    (DEST / "figures.json").write_text(json.dumps(figures, indent=2) + "\n")
    print("Saved", len(figures), "figures; inline thumbnails:",
          sum(len(base64.b64decode(f["thumbnail"].split(",")[1])) for f in figures.values()), "bytes")


if __name__ == "__main__":
    main()
