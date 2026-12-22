#!/usr/bin/env python3
"""Builds homepage/index.html: index.src.html with the font put inside it, so
that the page is one file and fetches nothing from anyone else.

Needs python3-fonttools, python3-brotli and fonts-spleen (Debian). Only for
changing the page's source; index.html is ready to use as it is.
"""
import base64
import os
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
FONTS = "/usr/share/fonts/opentype/spleen/spleen-%s.otf"


def font(size, chars):
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "f.woff2")
        subprocess.run(["pyftsubset", FONTS % size, "--unicodes=" + chars, "--flavor=woff2",
                        "--output-file=" + out], check=True)
        with open(out, "rb") as fh:
            return base64.b64encode(fh.read()).decode()


with open(os.path.join(HERE, "index.src.html"), encoding="utf-8") as fh:
    page = fh.read()
page = page.replace("@FONT_TEXT@", font("8x16", "U+20-7E,U+A0-FF,U+2019,U+2581-2588"))
page = page.replace("@FONT_BIG@", font("32x64", "U+20-7E,U+C4,U+C5,U+D6,U+E4,U+E5,U+F6"))
with open(os.path.join(HERE, "index.html"), "w", encoding="utf-8") as fh:
    fh.write(page)
print("index.html:", len(page) // 1024, "kB")
