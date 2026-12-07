# python3 -I tools/gen_frames.py dump.json frames/ : one PNG per frame in the dump, blown up UP times
# with nearest-neighbour so the terminal's smooth scaling shrinks it a little instead of blurring it up.
# Transparent background: a terminal that keeps the picture's aspect letterboxes it inside its cells
# (tall cells, e.g. Ghostty's adjust-cell-height), so an opaque card-coloured frame showed two tones.
# Transparent, the box is one colour everywhere. The shadow is translucent black for the same reason.
import json
import sys
from pathlib import Path
from typing import cast

from PIL import Image

CLEAR = 0x02000000
SHADOW = 0x03000000
UP = 4


def pixel(p: int) -> tuple[int, int, int, int]:
    if p == CLEAR:
        return (0, 0, 0, 0)
    if p == SHADOW:
        return (0, 0, 0, 72)
    return ((p >> 16) & 255, (p >> 8) & 255, p & 255, 255)


def main(dump: Path, out: Path) -> None:
    data = cast("dict[str, list[int]]", json.loads(dump.read_text(encoding="utf-8")))
    width, height = data.pop("__size")
    out.mkdir(parents=True, exist_ok=True)
    for name, px in data.items():
        im = Image.new("RGBA", (width, height))
        im.putdata([pixel(p) for p in px])
        im.resize((width * UP, height * UP), Image.NEAREST).save(str(out / name), optimize=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
