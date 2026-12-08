# -*- coding: utf-8 -*-
"""Assembly report: components, mass, bounding box, and four rendered views.

    python examples/asm_report.py [path.sldasm]

With no argument it uses the assembly that is already open.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from swapi import SolidWorks  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "out")


def val(obj, name, default=None):
    try:
        v = getattr(obj, name)
    except Exception:  # noqa: BLE001
        return default
    try:
        return v() if callable(v) else v
    except Exception:  # noqa: BLE001
        return default


def main(path=None):
    sw = SolidWorks()
    if path:
        sw.open(path)
    asm = sw.doc
    if asm is None or asm.GetType != 2:
        raise SystemExit("no assembly open")

    comps = asm.GetComponents(False) or []
    parts = {}
    for c in comps:
        p = val(c, "GetPathName")
        name = os.path.basename(p) if p else val(c, "Name2", "?")
        parts[name] = parts.get(name, 0) + 1

    mates = []
    try:
        mates = [val(m, "Name", "?") for m in (asm.GetMates() or [])]
    except Exception:  # noqa: BLE001
        pass

    box = None
    try:
        asm._FlagAsMethod("GetBox")
        asm.UpdateBox()
        b = asm.GetBox(0)
        if b:
            box = {"dx_mm": round((b[3] - b[0]) * 1000, 1),
                   "dy_mm": round((b[4] - b[1]) * 1000, 1),
                   "dz_mm": round((b[5] - b[2]) * 1000, 1)}
    except Exception:  # noqa: BLE001
        pass

    mp = sw.mass_props()
    report = {
        "title": val(asm, "GetTitle"),
        "instances": len(comps),
        "unique_parts": len(parts),
        "parts": dict(sorted(parts.items(), key=lambda kv: (-kv[1], kv[0]))),
        "mate_count": len(mates),
        "mates": mates,
        "mass_kg": round(mp["mass_kg"], 4),
        "volume_mm3": round(mp["volume_mm3"], 1),
        "bbox": box,
    }
    print(json.dumps(report, ensure_ascii=False, indent=1))

    os.makedirs(OUT, exist_ok=True)
    for label, vid in (("iso", 7), ("front", 1), ("top", 3), ("right", 4)):
        if vid == 7:
            sw.iso()
        else:
            asm.ShowNamedView2("", vid)
            asm.ViewZoomtofit2()
        bmp = os.path.join(OUT, f"asm_{label}.bmp")
        asm.SaveBMP(bmp, 2000, 1300)
        try:
            from PIL import Image
            Image.open(bmp).convert("RGB").save(os.path.join(OUT, f"asm_{label}.png"))
            os.remove(bmp)
        except Exception:  # noqa: BLE001
            pass
        print("rendered", label)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
