#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""swctl — a command-line surface for the SolidWorks COM bridge.

Why this exists
---------------
An AI agent (or a human in a shell) should be able to drive SolidWorks
without writing Python for every step.  Every subcommand attaches to the
running SolidWorks instance, does one thing, and prints JSON.

State lives in SolidWorks, not in this process: `sketch-begin`, then
`sketch-rect`, then `sketch-end` are three separate invocations that operate
on the same document.

Units: every length on this command line is MILLIMETRES.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import msvcrt
import os
import sys

from swapi import SolidWorks
from swgate import GateError

PLANES = {"front": 0, "top": 1, "right": 2}


def emit(**kw):
    kw.setdefault("completed", False)
    print(json.dumps(kw, ensure_ascii=False, indent=1, allow_nan=False))
    if kw.get("ok") is False:
        raise SystemExit(2)


@contextmanager
def command_lock():
    path = os.path.join(os.path.dirname(__file__), ".swgate.lock")
    with open(path, "a+b") as lock:
        if os.path.getsize(path) == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise GateError("Another SolidWorks tool command is running") from exc
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def connect() -> SolidWorks:
    return SolidWorks(visible=True)


# ---------------------------------------------------------------- commands
def cmd_status(_):
    import win32com.client as win32

    try:
        app = win32.GetActiveObject("SldWorks.Application")
    except Exception:  # noqa: BLE001
        emit(solidworks_running=False,
             hint="run `python swctl.py new-part` to start it, "
                  "or start SLDWORKS.exe manually")
        return
    docs = []
    for d in app.GetDocuments or []:
        t = {1: "PART", 2: "ASSEMBLY", 3: "DRAWING"}.get(d.GetType, d.GetType)
        docs.append({"title": d.GetTitle, "type": t, "saved": bool(d.GetPathName)})
    active = app.ActiveDoc
    emit(
        solidworks_running=True,
        revision=app.RevisionNumber,
        document_count=app.GetDocumentCount,
        active=("" if active is None else active.GetTitle),
        active_type=("" if active is None else
                     {1: "PART", 2: "ASSEMBLY", 3: "DRAWING"}.get(active.GetType)),
        documents=docs,
    )


def cmd_new_part(a):
    sw = connect()
    sw.new_part(a.template)
    emit(ok=True, title=sw.title(), revision=sw.revision)


def cmd_open(a):
    sw = connect()
    sw.open(a.path)
    emit(ok=True, active=sw.title())


def cmd_face_info(_):
    emit(ok=True, **connect().selected_face_info())


def cmd_push_pull(_):
    emit(ok=True, **connect().begin_face_move())


def cmd_sketch_begin(a):
    sw = connect()
    sw.sketch_on(PLANES[a.plane])
    emit(ok=True, plane=a.plane, sketch_active=True)


def cmd_sketch_rect(a):
    sw = connect()
    sw.rect(a.x1, a.y1, a.x2, a.y2)
    emit(ok=True, shape="rectangle", width_mm=abs(a.x2 - a.x1), height_mm=abs(a.y2 - a.y1))


def cmd_sketch_circle(a):
    sw = connect()
    sw.circle(a.cx, a.cy, a.r)
    emit(ok=True, shape="circle", diameter_mm=a.r * 2)


def cmd_sketch_line(a):
    sw = connect()
    sw.line(a.x1, a.y1, a.x2, a.y2)
    emit(ok=True, shape="line")


def cmd_sketch_end(_):
    sw = connect()
    sw.end_sketch()
    emit(ok=True, sketch_active=False)


def cmd_extrude(a):
    sw = connect()
    before = sw.mass_props()["volume_mm3"]
    sw.extrude(a.depth, reverse=a.reverse)
    sw.rebuild()
    after = sw.mass_props()["volume_mm3"]
    if after <= before:
        raise GateError("Extrusion did not increase solid volume")
    emit(ok=True, depth_mm=a.depth, volume_before_mm3=round(before, 2),
         volume_after_mm3=round(after, 2), added_mm3=round(after - before, 2))


def cmd_cut(a):
    sw = connect()
    before = sw.mass_props()["volume_mm3"]
    sw.cut(depth_mm=a.depth, through_all=a.depth is None, flip=a.flip,
           dir_into_material=not a.reverse)
    sw.rebuild()
    after = sw.mass_props()["volume_mm3"]
    if after >= before:
        raise GateError("Cut did not remove solid volume")
    emit(ok=True, through_all=a.depth is None, removed_mm3=round(before - after, 2),
         volume_after_mm3=round(after, 2))


def cmd_measure(_):
    sw = connect()
    emit(title=sw.title(), **sw.snapshot())


def cmd_contract(a):
    with open(a.spec, encoding="utf-8-sig") as source:
        spec = json.load(source)
    result = connect().set_contract(spec)
    emit(ok=True, status="CONTRACT_BOUND", **result)


def cmd_verify(_):
    emit(**connect().verify())


def cmd_done(_):
    emit(**connect().complete())


def cmd_save(a):
    sw = connect()
    code = sw.save(a.path)
    emit(ok=code == 0, save_code=code, path=os.path.abspath(a.path))


def cmd_export(a):
    sw = connect()
    code = sw.export(a.path)
    emit(ok=code == 0, save_code=code, path=os.path.abspath(a.path),
         exists=os.path.exists(a.path))


def cmd_shot(a):
    sw = connect()
    if a.path.lower().endswith(".png"):
        bmp = os.path.splitext(a.path)[0] + ".bmp"
        ok = sw.save_bmp(bmp, a.width, a.height)
        if ok:
            from PIL import Image
            Image.open(bmp).convert("RGB").save(a.path)
            os.remove(bmp)
    else:
        ok = sw.save_bmp(a.path, a.width, a.height)
    emit(ok=ok, path=os.path.abspath(a.path), exists=os.path.exists(a.path))


def cmd_view(a):
    sw = connect()
    if a.name == "iso":
        sw.iso()
    else:
        sw.doc.ShowNamedView2("", {"front": 1, "top": 3, "right": 4}[a.name])
        sw.doc.ViewZoomtofit2()
    emit(ok=True, view=a.name)


def _val(obj, name, default=None):
    """Read a COM member that may be exposed either as a property or a method."""
    try:
        v = getattr(obj, name)
    except Exception:  # noqa: BLE001
        return default
    try:
        return v() if callable(v) else v
    except Exception:  # noqa: BLE001
        return default


def cmd_asm_info(_):
    sw = connect()
    asm = sw.doc
    if asm is None or asm.GetType != 2:
        emit(ok=False, error="active document is not an assembly",
             active=None if asm is None else sw.title(),
             hint="open a .SLDASM first, or run `swctl.py open <path>.SLDASM`")
        return
    comps = asm.GetComponents(False) or []
    names = []
    for c in comps:
        path = _val(c, "GetPathName")
        names.append(os.path.basename(path) if path else _val(c, "Name2", "?"))
    vols = {}
    for n in names:
        vols[n] = vols.get(n, 0) + 1
    mates = []
    try:
        mates = [m.Name for m in (asm.GetMates() or [])]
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
    emit(title=sw.title(), instances=len(names), unique_parts=len(vols),
         parts=dict(sorted(vols.items(), key=lambda kv: -kv[1])),
         mate_count=len(mates), mates=mates, mass_kg=round(mp["mass_kg"], 4),
         volume_mm3=round(mp["volume_mm3"], 1), bbox=box)


def cmd_quit(_):
    sw = connect()
    sw.app._FlagAsMethod("ExitApp")
    sw.app.ExitApp()
    emit(ok=True, message="SolidWorks ExitApp called")


# ------------------------------------------------------------------ parser
def build_parser():
    p = argparse.ArgumentParser(prog="swctl", description="Drive SolidWorks over COM (mm units)")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="report whether SolidWorks is running and what is open")

    sp = sub.add_parser("new-part", help="create a new part from the template")
    sp.add_argument("--template", default=None)

    sp = sub.add_parser("open", help="open a document")
    sp.add_argument("path")

    sub.add_parser("face-info", help="inspect the single selected solid planar face")
    sub.add_parser("push-pull", help="open native Move Face for the selected plane; does not commit geometry")

    sp = sub.add_parser("sketch-begin", help="start a sketch on a reference plane")
    sp.add_argument("--plane", choices=list(PLANES), default="top")

    sp = sub.add_parser("sketch-rect")
    sp.add_argument("x1", type=float); sp.add_argument("y1", type=float)
    sp.add_argument("x2", type=float); sp.add_argument("y2", type=float)

    sp = sub.add_parser("sketch-circle")
    sp.add_argument("cx", type=float); sp.add_argument("cy", type=float)
    sp.add_argument("r", type=float)

    sp = sub.add_parser("sketch-line")
    sp.add_argument("x1", type=float); sp.add_argument("y1", type=float)
    sp.add_argument("x2", type=float); sp.add_argument("y2", type=float)

    sub.add_parser("sketch-end")

    sp = sub.add_parser("extrude", help="blind extrude of the active sketch")
    sp.add_argument("depth", type=float)
    sp.add_argument("--reverse", action="store_true")

    sp = sub.add_parser("cut", help="cut-extrude of the active sketch")
    sp.add_argument("--depth", type=float, default=None, help="omit for through-all")
    sp.add_argument("--flip", action="store_true")
    sp.add_argument("--reverse", action="store_true", help="reverse the default cutting direction")

    sub.add_parser("measure", help="fresh native geometry; does not authorize completion")
    sp = sub.add_parser("contract", help="bind a fixed acceptance checklist to the active part")
    sp.add_argument("spec", help="JSON file with requirements; replacing it invalidates verification")
    sub.add_parser("verify", help="measure and check every requirement in the bound contract")
    sub.add_parser("done", help="claim completion only after verify, with no intervening changes")

    sp = sub.add_parser("save")
    sp.add_argument("path")

    sp = sub.add_parser("export", help="save as .step / .stl / .dxf by extension")
    sp.add_argument("path")

    sp = sub.add_parser("shot", help="render the graphics area to png")
    sp.add_argument("path")
    sp.add_argument("--width", type=int, default=1600)
    sp.add_argument("--height", type=int, default=1000)

    sp = sub.add_parser("view")
    sp.add_argument("name", choices=["iso", "front", "top", "right"])

    sub.add_parser("asm-info", help="components, mates, mass, bbox of the active assembly")
    sub.add_parser("quit", help="exit SolidWorks cleanly (ExitApp)")

    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    handler = {
        "status": cmd_status, "new-part": cmd_new_part, "open": cmd_open,
        "face-info": cmd_face_info, "push-pull": cmd_push_pull,
        "sketch-begin": cmd_sketch_begin, "sketch-rect": cmd_sketch_rect,
        "sketch-circle": cmd_sketch_circle, "sketch-line": cmd_sketch_line,
        "sketch-end": cmd_sketch_end, "extrude": cmd_extrude, "cut": cmd_cut,
        "measure": cmd_measure, "save": cmd_save, "export": cmd_export,
        "shot": cmd_shot, "view": cmd_view, "asm-info": cmd_asm_info,
        "quit": cmd_quit, "contract": cmd_contract, "verify": cmd_verify, "done": cmd_done,
    }[args.command]
    try:
        with command_lock():
            handler(args)
    except Exception as exc:
        emit(ok=False, completed=False, error=str(exc), error_type=type(exc).__name__)


if __name__ == "__main__":
    main()
