#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""One-command health check for the SolidWorks AI bridge.

Builds a 40 x 20 x 8 mm plate with one Ø6 mm through hole, then checks the
measured volume against theory.  If this passes, the whole chain works:
license → COM → sketch → extrude → cut → measurement → save → export → render.

    python smoke.py            # builds, verifies, leaves the model open
    python smoke.py --quit     # ... and closes SolidWorks afterwards
"""
from __future__ import annotations

import argparse
import json
import math
import os
import socket
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out")

# geometry under test
W, L, T, D = 40.0, 20.0, 8.0, 6.0


def port_open(port=25734) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1.0)
        return s.connect_ex(("127.0.0.1", port)) == 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quit", action="store_true", help="exit SolidWorks when done")
    ap.add_argument("--keep", action="store_true", help="keep the output files")
    a = ap.parse_args()

    report = {"steps": [], "ok": False}

    def step(name, ok, **detail):
        report["steps"].append({"step": name, "ok": bool(ok), **detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
        if not ok:
            print(json.dumps({"ok": False, "completed": False, "failed_step": name}))
            raise SystemExit(1)

    step("license port 25734", port_open())

    from swapi import SolidWorks  # imported late so the port check prints first

    sw = SolidWorks(visible=True)
    step("COM attach", True, revision=sw.revision)
    if a.quit and sw._value(sw.app, "GetDocumentCount"):
        raise SystemExit("Refusing --quit while existing documents are open")

    sw.new_part()
    step("new part", True, title=sw.title())
    with open(os.path.join(HERE, "examples", "plate_contract.json"), encoding="utf-8") as source:
        sw.set_contract(json.load(source))

    sw.sketch_on(1).rect(-W / 2, -L / 2, W / 2, L / 2).end_sketch()
    sw.extrude(T)
    sw.rebuild()
    v1 = sw.mass_props()["volume_mm3"]
    expected1 = W * L * T
    step("extrude", abs(v1 - expected1) < expected1 * 0.005,
         measured_mm3=round(v1, 2), expected_mm3=round(expected1, 2))

    sw.sketch_on(1).circle(0, 0, D / 2).end_sketch()
    sw.cut(through_all=True)
    sw.rebuild()
    v2 = sw.mass_props()["volume_mm3"]
    expected2 = expected1 - math.pi * (D / 2) ** 2 * T
    err = abs(v2 - expected2) / expected2 * 100
    step("through hole", err < 0.5,
         measured_mm3=round(v2, 2), expected_mm3=round(expected2, 2),
         error_pct=round(err, 4))
    report["volume_mm3"] = round(v2, 3)

    box = sw.bbox_mm()
    step("bounding box", all(abs(box.get(k, 0) - expected) < 0.001
                             for k, expected in (("dx", W), ("dy", T), ("dz", L))), bbox=box)

    os.makedirs(OUT, exist_ok=True)
    out = tempfile.mkdtemp(prefix="smoke-", dir=OUT)
    part = os.path.join(out, "smoke.SLDPRT")
    code = sw.save(part)
    step("save SLDPRT", code == 0 and os.path.exists(part), path=part)

    step_file = os.path.join(out, "smoke.step")
    export_code = sw.export(step_file)
    step("export STEP", export_code == 0 and os.path.exists(step_file) and os.path.getsize(step_file) > 1000,
         size=os.path.getsize(step_file) if os.path.exists(step_file) else 0)

    sw.iso()
    png = os.path.join(out, "smoke.png")
    ok = sw.save_bmp(png[:-4] + ".bmp", 1200, 800)
    if ok:
        from PIL import Image
        Image.open(png[:-4] + ".bmp").convert("RGB").save(png)
        os.remove(png[:-4] + ".bmp")
    step("render PNG", ok and os.path.exists(png), path=png)

    verification = sw.verify()
    step("acceptance contract", verification["ok"], checks=len(verification["checks"]))
    completion = sw.complete()
    step("completion gate", completion["completed"])
    report["ok"] = all(s["ok"] for s in report["steps"])
    print("\n" + json.dumps({"ok": report["ok"], "completed": completion["completed"],
                             "volume_mm3": report["volume_mm3"], "output": out}, ensure_ascii=False))

    if a.quit:
        sw.app._FlagAsMethod("ExitApp")
        sw.app.ExitApp()
        print("SolidWorks closed")

    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
