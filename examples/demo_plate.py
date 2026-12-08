# -*- coding: utf-8 -*-
"""End-to-end example: an 80 x 50 x 10 mm plate with four Ø6 mm holes.

Verifies the measured volume against theory and writes .SLDPRT, .STEP and .PNG.

    python examples/demo_plate.py
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from swapi import SolidWorks  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "out")

W, L, T = 80.0, 50.0, 10.0
HOLE_D, EDGE = 6.0, 10.0


def main():
    sw = SolidWorks()
    print("SolidWorks", sw.revision)
    sw.new_part()

    # base plate
    sw.sketch_on(1).rect(-W / 2, -L / 2, W / 2, L / 2).end_sketch()
    sw.extrude(T)

    # four through holes
    r = HOLE_D / 2
    sw.sketch_on(1)
    for x in (-W / 2 + EDGE, W / 2 - EDGE):
        for y in (-L / 2 + EDGE, L / 2 - EDGE):
            sw.circle(x, y, r)
    sw.end_sketch()
    sw.cut(through_all=True)
    sw.rebuild()

    vol = sw.mass_props()["volume_mm3"]
    expected = W * L * T - 4 * math.pi * r ** 2 * T
    error = abs(vol - expected) / expected * 100
    box = sw.bbox_mm()

    print(f"volume   {vol:10.3f} mm3")
    print(f"expected {expected:10.3f} mm3   error {error:.4f}%")
    print(f"bbox     {box['dx']:.1f} x {box['dy']:.1f} x {box['dz']:.1f} mm")
    print("features", sw.feature_tree()[-4:])
    assert error < 0.5, "volume does not match theory — do not trust the model"

    os.makedirs(OUT, exist_ok=True)
    print("save  ", sw.save(os.path.join(OUT, "demo_plate.SLDPRT")))
    print("step  ", sw.export(os.path.join(OUT, "demo_plate.step")))

    sw.iso()
    bmp = os.path.join(OUT, "demo_plate.bmp")
    sw.save_bmp(bmp, 1600, 1000)
    try:
        from PIL import Image
        Image.open(bmp).convert("RGB").save(os.path.join(OUT, "demo_plate.png"))
        os.remove(bmp)
    except Exception as exc:  # noqa: BLE001
        print("png conversion skipped:", exc)


if __name__ == "__main__":
    main()
