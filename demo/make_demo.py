"""Create a folder of made-up files for trying mediasweep safely.

    .venv/bin/python demo/make_demo.py ~/mediasweep-demo

Nothing here is real: the photos are drawn by this script, the "movies" are tiny
text files with movie-like names, and the GPS positions are public landmarks in
Portugal (a made-up home in Lisbon, a weekend in Sintra, a day in Porto).

What you can try with it:
- Duplicates: exact copies (Backup/, Downloads/), similar photos (resized and
  re-saved copies) and the same movie in two qualities.
- Movies & TV: badly named movies and episodes in Downloads/ (needs a TMDB key).
- Photos & Videos: phone photos with dates and GPS, a RAW+JPEG pair, a burst,
  a photo without GPS and a screenshot dated only by its name. Set the home area
  to Lisbon to see the weekend in Sintra become one event.
"""

from __future__ import annotations

import math
import os
import random
import shutil
import sys
from pathlib import Path

from PIL import Image, ImageDraw

HOME = (38.7107, -9.1393)      # Lisbon, Baixa
HOME_B = (38.7139, -9.1334)    # Lisbon, Castelo de São Jorge
SINTRA = (38.7876, -9.3905)    # Sintra, Palácio da Pena
SINTRA_B = (38.7976, -9.3906)  # Sintra, Quinta da Regaleira area
CABO = (38.7804, -9.4989)      # Cabo da Roca (9 km from Sintra)
PORTO = (41.1408, -8.6110)     # Porto, Ribeira

# file name, date & time taken, position (None = no GPS), picture seed
PHOTOS = [
    ("PXL_20250405_093011.jpg", "2025:04:05 09:30:11", HOME, 1),
    ("PXL_20250405_101522.jpg", "2025:04:05 10:15:22", HOME_B, 2),
    ("PXL_20250405_113004.jpg", "2025:04:05 11:30:04", None, 3),
    ("PXL_20250406_160030.jpg", "2025:04:06 16:00:30", HOME, 4),
    ("PXL_20250412_101112.jpg", "2025:04:12 10:11:12", SINTRA, 5),
    ("PXL_20250412_101112_1.jpg", "2025:04:12 10:11:12", SINTRA, 6),   # burst: same second
    ("PXL_20250412_143510.jpg", "2025:04:12 14:35:10", SINTRA_B, 7),
    ("PXL_20250413_092002.jpg", "2025:04:13 09:20:02", SINTRA, 8),
    ("PXL_20250413_123044.jpg", "2025:04:13 12:30:44", CABO, 9),
    ("PXL_20250503_111500.jpg", "2025:05:03 11:15:00", PORTO, 10),
    ("PXL_20250503_154012.jpg", "2025:05:03 15:40:12", PORTO, 11),
]

MOVIES = [
    "Downloads/The.Matrix.1999.1080p.BluRay.x264-DEMO.mkv",
    "Downloads/The.Matrix.1999.720p.WEB-DL.x264-DEMO.mkv",
    "Downloads/Mission Impossible - Fallout (2018).mp4",
    "Downloads/Breaking.Bad.S01E01.720p.WEB-DL.mkv",
    "Downloads/Breaking.Bad.S01E02.720p.WEB-DL.mkv",
    "Downloads/Breaking.Bad.S01E02.720p.WEB-DL.en.srt",
    "Downloads/The.Office.US.S02E01E02.HDTV.mkv",
]


def landscape(seed: int, size=(1600, 1200)) -> Image.Image:
    """A simple made-up landscape: sky, sun, hills and sea, different for every seed."""
    rnd = random.Random(seed)
    w, h = size
    im = Image.new("RGB", size)
    d = ImageDraw.Draw(im)
    top = (rnd.randint(40, 120), rnd.randint(110, 170), rnd.randint(190, 245))
    bottom = (min(255, top[0] + 110), min(255, top[1] + 70), min(255, top[2] + 10))
    for y in range(h):
        t = y / h
        d.line([(0, y), (w, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)))
    sx, sy, r = rnd.randint(w // 6, 5 * w // 6), rnd.randint(h // 8, h // 3), rnd.randint(50, 110)
    d.ellipse([sx - r, sy - r, sx + r, sy + r], fill=(255, rnd.randint(200, 240), 120))
    for layer in range(3):
        base = h // 2 + layer * h // 9
        amp, freq, phase = rnd.randint(40, 120), rnd.uniform(1.5, 4), rnd.uniform(0, 6)
        col = (rnd.randint(40, 90) + layer * 25, rnd.randint(90, 140) + layer * 15, rnd.randint(50, 90))
        pts = [(x, base - amp * math.sin(freq * x / w * math.pi + phase)) for x in range(0, w + 20, 20)]
        d.polygon(pts + [(w, h), (0, h)], fill=col)
    d.rectangle([0, int(h * 0.82), w, h], fill=(rnd.randint(20, 60), rnd.randint(90, 130), rnd.randint(150, 200)))
    return im


def exif_for(when: str, gps) -> Image.Exif:
    ex = Image.Exif()
    ex[0x010F], ex[0x0110] = "DemoPhone", "Demo 1"
    ex.get_ifd(0x8769)[0x9003] = when
    if gps:
        g = ex.get_ifd(0x8825)
        for ref, val, pos, neg, tag in ((1, gps[0], "N", "S", 2), (3, gps[1], "E", "W", 4)):
            v = abs(val)
            g[ref] = pos if val >= 0 else neg
            g[tag] = (float(int(v)), float(int(v * 60 % 60)), round(v * 3600 % 60, 2))
    return ex


def main(dest: str) -> None:
    root = Path(os.path.expanduser(dest))
    if root.exists() and any(root.iterdir()):
        sys.exit(f"{root} already exists and isn't empty; choose a new folder.")
    cam = root / "Phone" / "DCIM" / "Camera"
    for p in (cam, root / "Pictures" / "Holiday", root / "Backup" / "Pictures", root / "Downloads",
              root / "Documents", root / "Phone" / "Pictures" / "Screenshots"):
        p.mkdir(parents=True, exist_ok=True)

    for name, when, gps, seed in PHOTOS:
        landscape(seed).save(cam / name, quality=88, exif=exif_for(when, gps))
    # RAW + JPEG pair (the "RAW" is a stand-in file; the JPEG carries the date)
    (cam / "PXL_20250412_143510.dng").write_bytes(b"made-up stand-in for a RAW file\n" * 2000)
    # a screenshot dated only by its name
    landscape(40, (1080, 2400)).save(root / "Phone/Pictures/Screenshots/Screenshot_20250412-151530.png")

    # Duplicates: exact copies and similar (resized / re-saved) copies
    for name in ("PXL_20250405_093011.jpg", "PXL_20250412_101112.jpg", "PXL_20250503_111500.jpg"):
        shutil.copy2(cam / name, root / "Backup" / "Pictures" / name)
    shutil.copy2(cam / "PXL_20250503_154012.jpg", root / "Downloads" / "PXL_20250503_154012 (1).jpg")
    big = Image.open(cam / "PXL_20250412_143510.jpg")
    big.resize((800, 600)).save(root / "Pictures" / "Holiday" / "sintra-small.jpg", quality=70)
    big.resize((400, 300)).save(root / "Downloads" / "IMG-20250414-WA0003.jpg", quality=55)  # sent by chat app
    pdf = b"%PDF-1.4\n% made-up demo document\n" + bytes(range(256)) * 4000
    (root / "Documents" / "report.pdf").write_bytes(pdf)
    (root / "Downloads" / "report.pdf").write_bytes(pdf)

    for rel in MOVIES:
        p = root / rel
        if rel.endswith(".srt"):
            p.write_text("1\n00:00:01,000 --> 00:00:03,000\nDemo subtitle\n")
        else:
            p.write_bytes((rel.encode() + b" made-up demo video ") * (40000 if "1080p" in rel else 20000))
    print(f"Made a demo folder at {root}")
    print("In mediasweep: Add folder... -> choose it, tick it, then try each page.")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "~/mediasweep-demo")
