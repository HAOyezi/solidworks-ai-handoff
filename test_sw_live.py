"""Opt-in SolidWorks regression tests: set SW_LIVE_TESTS=1 to run."""

import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from swgate import Gate, GateError


ROOT = Path(__file__).resolve().parent
PLATE = {
    "requirements": [
        {"id": "width", "property": "bbox_mm.dx", "expected": 10, "abs_tol": 0.001},
        {"id": "thickness", "property": "bbox_mm.dy", "expected": 4, "abs_tol": 0.001},
        {"id": "length", "property": "bbox_mm.dz", "expected": 8, "abs_tol": 0.001},
        {"id": "volume", "property": "volume_mm3", "expected": 320, "abs_tol": 0.001},
        {"id": "solids", "property": "solid_count", "expected": 1},
    ]
}


@unittest.skipUnless(os.environ.get("SW_LIVE_TESTS") == "1", "requires live SolidWorks opt-in")
class SolidWorksGateTests(unittest.TestCase):
    def setUp(self):
        from swapi import SolidWorks

        self.temporary = tempfile.TemporaryDirectory(prefix="swgate-live-")
        self.addCleanup(self.temporary.cleanup)
        self.sw = SolidWorks()
        original = self.sw.doc
        self.original = None if original is None else (
            self.sw._value(original, "GetPathName") or self.sw._value(original, "GetTitle"))
        self.created = []
        self.addCleanup(self.close_created)
        for name in ("swapi.py", "swgate.py", "swctl.py"):
            shutil.copy2(ROOT / name, Path(self.temporary.name) / name)
        self.sw._gate = Gate(Path(self.temporary.name) / ".swgate.json")
        self.make_plate()

    def activate(self, document):
        import pythoncom
        import win32com.client as win32

        error = win32.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        active = self.sw._method(self.sw.app, "ActivateDoc3").ActivateDoc3(document, False, 0, error)
        self.assertIsNotNone(active, f"Activation failed: {error.value}")

    def close_created(self):
        for doc in reversed(self.created):
            self.sw.app.CloseDoc(self.sw._value(doc, "GetTitle"))
        if self.original:
            self.activate(self.original)

    def make_plate(self, reverse=False):
        self.created.append(self.sw.new_part())
        self.sw.sketch_on(1).rect(-5, -4, 5, 4).end_sketch()
        self.extrusion = self.sw.extrude(4, reverse=reverse)
        self.sw.rebuild()

    def bind_and_verify(self):
        self.sw.set_contract(PLATE)
        result = self.sw.verify()
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["completed"])
        return result

    def cli(self, *args):
        result = subprocess.run(
            [sys.executable, "-B", str(Path(self.temporary.name) / "swctl.py"), *map(str, args)],
            capture_output=True, text=True, encoding="utf-8", timeout=60,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        payload = json.loads(result.stdout)
        self.assertEqual(result.returncode == 0, payload.get("ok") is not False, result.stderr)
        return result.returncode, payload

    def select_top_face(self):
        self.sw.doc.ClearSelection2(True)
        bodies = self.sw._method(self.sw.doc, "GetBodies2").GetBodies2(0, False)
        for face in self.sw._method(bodies[0], "GetFaces").GetFaces():
            normal = self.sw._value(face, "Normal")
            if normal and normal[1] > 0.99:
                data = self.sw._method(self.sw.doc.SelectionManager, "CreateSelectData").CreateSelectData()
                self.assertTrue(face.Select4(False, data))
                return face
        self.fail("No upward planar face")

    def test_selected_planar_face_info_and_empty_selection(self):
        with self.assertRaises(GateError):
            self.sw.selected_face_info()
        self.select_top_face()
        info = self.sw.selected_face_info()
        self.assertAlmostEqual(info["area_mm2"], 80, places=5)
        self.assertEqual(info["normal"], [0, 1, 0])

    def test_native_face_move_requires_confirm_or_cancel_before_verifying(self):
        import win32con
        import win32gui

        self.bind_and_verify()
        self.select_top_face()
        result = self.sw.begin_face_move()
        frame = self.sw._method(self.sw.app, "Frame").Frame()
        hwnd = self.sw._value(frame, "GetHWnd")
        buttons = []

        def find_cancel(child, _):
            if (win32gui.IsWindowVisible(child) and win32gui.GetClassName(child) == "Button"
                    and win32gui.GetDlgCtrlID(child) == 4903):
                buttons.append(child)

        win32gui.EnumChildWindows(hwnd, find_cancel, None)
        self.assertEqual(len(buttons), 1)
        try:
            self.assertIs(result["completed"], False)
            self.assertEqual(result["status"], "EDITING")
            with self.assertRaises(GateError):
                self.sw.verify()
            with self.assertRaises(GateError):
                self.sw.complete()
        finally:
            win32gui.SendMessage(buttons[0], win32con.BM_CLICK, 0, 0)
        with self.assertRaises(GateError):
            self.sw.complete()
        self.assertTrue(self.sw.verify()["ok"])

    def insert_face_move(self, mode=0, distance=2, reverse=False):
        import pythoncom
        import win32com.client as win32

        face = self.select_top_face()
        selection = self.sw._method(self.sw.doc.SelectionManager, "CreateSelectData").CreateSelectData()
        selection.Mark = 1
        self.assertTrue(face.Select4(False, selection))
        vector = (win32.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [0, distance * 0.001, 0])
                  if mode == 1 else None)
        feature = self.sw._method(self.sw.doc.FeatureManager, "InsertMoveFace3").InsertMoveFace3(
            mode, reverse, 0.0, distance * 0.001 if mode == 0 else 0.0, vector, None, 0, 0.0)
        self.assertIsNotNone(feature)
        self.sw.rebuild()
        return feature

    def test_numeric_panel_replaces_offset_and_measures_geometry(self):
        import tkinter as tk
        from unittest.mock import patch
        import pen_panel

        self.sw.set_contract(PLATE)
        marker = self.sw.face_move_marker()
        self.insert_face_move()
        root = tk.Tk()
        self.addCleanup(root.destroy)
        panel = pen_panel.PenPanel(root)
        panel.move_session = marker
        root.update()
        with patch.object(pen_panel, "SolidWorks", return_value=self.sw):
            panel.read_button.invoke()
            root.update()
            self.assertIsNotNone(panel.move_target, panel.status.get())
            self.assertEqual(float(panel.distance.get()), 2)
            for distance in (3, 1.25):
                panel.distance.set(str(distance))
                panel.apply_button.invoke()
                root.update()
                self.assertIsNotNone(panel.move_target, panel.status.get())
                measured = self.sw.snapshot()
                self.assertAlmostEqual(measured["bbox_mm"]["dy"], 4 + distance, places=5)
                self.assertAlmostEqual(measured["bbox_mm"]["dx"], 10, places=5)
                self.assertAlmostEqual(measured["bbox_mm"]["dz"], 8, places=5)
                self.assertAlmostEqual(measured["volume_mm3"], 80 * (4 + distance), places=5)
                self.assertEqual(sum("(MoveFace)" in name for name in measured["features"]), 1)
            original = self.sw.snapshot()
            panel.distance.set("nan")
            panel.apply_button.invoke()
            self.assertEqual(original, self.sw.snapshot())
            target = panel.move_target
            feature = self.sw._last_face_move()
            self.sw._method(feature, "Parameter").Parameter("D1").SystemValue = 0.00175
            self.sw.rebuild()
            with self.assertRaises(GateError):
                self.sw.set_face_move_distance(target, 2)
            self.assertFalse(self.sw.verify()["ok"])
            with self.assertRaises(GateError):
                self.sw.complete()
            marker = self.sw.face_move_marker()
            with self.assertRaisesRegex(GateError, "取消"):
                self.sw.read_face_move_distance(marker)

    def test_numeric_triad_and_inward_offset_preserve_direction(self):
        self.insert_face_move(mode=1, distance=-1)
        target = self.sw.read_face_move_distance()
        self.assertEqual(target["direction"], -1)
        for distance in (1.5, 0.5):
            result = self.sw.set_face_move_distance(target, distance)
            target = result["target"]
            self.assertFalse(result["completed"])
            self.assertAlmostEqual(result["snapshot"]["bbox_mm"]["dy"], 4 - distance, places=5)
            self.assertLess(target["vector_m"][1], 0)
        self.insert_face_move(mode=0, distance=0.5, reverse=True)
        target = self.sw.read_face_move_distance()
        self.assertEqual(target["direction"], -1)
        result = self.sw.set_face_move_distance(target, 1)
        self.assertTrue(result["target"]["reverse"])
        self.assertAlmostEqual(result["snapshot"]["bbox_mm"]["dy"], 2.5, places=5)

    def test_precise_move_survives_native_save_close_and_reopen(self):
        spec = copy.deepcopy(PLATE)
        for requirement in spec["requirements"]:
            if requirement["id"] == "thickness":
                requirement["expected"] = 6.5
            elif requirement["id"] == "volume":
                requirement["expected"] = 520
        self.sw.set_contract(spec)
        self.insert_face_move(distance=2)
        target = self.sw.read_face_move_distance()
        applied = self.sw.set_face_move_distance(target, 2.5)
        path = Path(self.temporary.name) / "native-precise-move.SLDPRT"
        self.assertEqual(self.sw.save(str(path)), 0)
        title = self.sw.title()
        self.sw.app.CloseDoc(title)
        self.created.pop()
        reopened = self.sw.open(str(path))
        self.created.append(reopened)
        measured = self.sw.snapshot()
        for key in ("bbox_mm", "solid_count", "features"):
            self.assertEqual(measured[key], applied["snapshot"][key])
        self.assertAlmostEqual(measured["volume_mm3"], 520, places=5)
        reread = self.sw.read_face_move_distance()
        self.assertAlmostEqual(reread["distance_mm"], 2.5, places=6)
        self.assertEqual(reread["direction"], 1)
        self.assertTrue(self.sw.verify()["ok"])
        self.assertTrue(self.sw.complete()["completed"])

    @unittest.skipUnless(os.environ.get("SW_PEN_ADDIN_TESTS") == "1", "requires installed native pen pane")
    def test_native_task_pane_numeric_edit_and_persistence(self):
        import time
        import win32con
        import win32gui

        frame = self.sw._value(self.sw._method(self.sw.app, "Frame").Frame(), "GetHWnd")
        controls = []
        win32gui.EnumChildWindows(frame, lambda h, _: controls.append(h)
                                  if win32gui.GetClassName(h).startswith("WindowsForms10") else None, None)
        self.assertTrue(controls, "Native task pane must already be loaded")
        buttons = {win32gui.GetWindowText(h): h for h in controls
                   if ".BUTTON." in win32gui.GetClassName(h)}
        check_button = buttons["确认后实测"]
        status = next(h for h in controls[controls.index(check_button) + 1:]
                      if win32gui.GetClassName(h).startswith("WindowsForms10.STATIC"))
        entry = next(h for h in controls if ".EDIT." in win32gui.GetClassName(h))
        start = buttons["推拉已选平面"]
        pane, host = controls[0], win32gui.GetParent(controls[0])
        original_size = win32gui.GetClientRect(host)
        try:
            win32gui.SetWindowPos(host, 0, 0, 0, original_size[2] - 30, original_size[3] - 20,
                                 win32con.SWP_NOMOVE | win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
            self.assertEqual(win32gui.GetClientRect(pane), win32gui.GetClientRect(host))
        finally:
            win32gui.SetWindowPos(host, 0, 0, 0, original_size[2], original_size[3],
                                 win32con.SWP_NOMOVE | win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)

        def click(text):
            button = buttons[text]
            self.assertTrue(win32gui.IsWindowEnabled(button), text)
            win32gui.SendMessage(button, win32con.BM_CLICK, 0, 0)
            deadline = time.monotonic() + 90
            while not win32gui.IsWindowEnabled(start):
                self.assertLess(time.monotonic(), deadline, "Native pane worker did not return")
                time.sleep(0.05)
            return win32gui.GetWindowText(status)

        spec = copy.deepcopy(PLATE)
        for requirement in spec["requirements"]:
            if requirement["id"] == "thickness":
                requirement["expected"] = 6.5
            elif requirement["id"] == "volume":
                requirement["expected"] = 520
        self.sw.set_contract(spec)
        self.sw.doc.ClearSelection2(True)
        baseline = self.sw.snapshot()
        self.assertIn("操作未通过", click("推拉已选平面"))
        self.assertEqual(baseline, self.sw.snapshot())
        self.select_top_face()
        self.assertIn("已打开原生移动面", click("推拉已选平面"))
        cancel = []
        win32gui.EnumChildWindows(frame, lambda h, _: cancel.append(h)
                                  if win32gui.IsWindowVisible(h) and win32gui.GetClassName(h) == "Button"
                                  and win32gui.GetDlgCtrlID(h) == 4903 else None, None)
        self.assertEqual(len(cancel), 1)
        win32gui.SendMessage(cancel[0], win32con.BM_CLICK, 0, 0)
        self.assertEqual(baseline, self.sw.snapshot())
        self.assertIn("操作未通过", click("读入已确认的推拉距离"))
        self.assertFalse(win32gui.IsWindowEnabled(buttons["应用"]))
        self.insert_face_move(distance=2)
        self.assertIn("向外", click("读入已确认的推拉距离"))
        import ctypes
        from ctypes import wintypes
        send = ctypes.windll.user32.SendMessageW
        send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        send.restype = wintypes.LPARAM
        text = ctypes.create_unicode_buffer(256)
        send(entry, win32con.WM_GETTEXT, len(text), ctypes.addressof(text))
        self.assertEqual(float(text.value), 2)
        win32gui.SendMessage(entry, win32con.WM_SETTEXT, 0, "2.5")
        self.assertIn("位移实测 2.5 mm", click("应用"))
        measured = self.sw.snapshot()
        self.assertAlmostEqual(measured["bbox_mm"]["dy"], 6.5, places=5)
        self.assertAlmostEqual(measured["volume_mm3"], 520, places=5)
        self.assertEqual(sum("(MoveFace)" in name for name in measured["features"]), 1)
        for invalid in ("nan", "0", "abc", "-1"):
            win32gui.SendMessage(entry, win32con.WM_SETTEXT, 0, invalid)
            self.assertIn("请输入", click("应用"))
            self.assertEqual(measured, self.sw.snapshot())
        win32gui.SendMessage(entry, win32con.WM_SETTEXT, 0, "2.5")
        self.assertIn("520.000", click("确认后实测"))
        path = Path(self.temporary.name) / "native-pane-verified.SLDPRT"
        self.assertEqual(self.sw.save(str(path)), 0)
        self.sw.app.CloseDoc(self.sw.title())
        self.created.pop()
        self.created.append(self.sw.open(str(path)))
        self.assertEqual(measured["bbox_mm"], self.sw.snapshot()["bbox_mm"])
        self.assertAlmostEqual(self.sw.read_face_move_distance()["distance_mm"], 2.5, places=6)
        self.assertTrue(self.sw.verify()["ok"])
        self.assertTrue(self.sw.complete()["completed"])

    @unittest.skipUnless(os.environ.get("SW_PEN_ADDIN_TESTS") == "1", "requires installed pen context bar")
    def pen_ui(self):
        import ctypes
        import math
        import time
        from ctypes import wintypes
        from types import SimpleNamespace

        import pythoncom
        import win32con
        import win32gui
        import win32process
        import win32com.client as win32

        ctypes.windll.user32.SetProcessDPIAware()
        send = ctypes.windll.user32.SendMessageW
        send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        send.restype = wintypes.LPARAM
        frame = self.sw._value(self.sw._method(self.sw.app, "Frame").Frame(), "GetHWnd")
        win32gui.ShowWindow(frame, win32con.SW_RESTORE)
        shell = win32.Dispatch("WScript.Shell")
        for _ in range(8):
            shell.AppActivate(self.sw._process_id)
            time.sleep(0.3)
            if win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1] == self.sw._process_id:
                break
        self.assertEqual(win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1], self.sw._process_id)

        def children(window):
            result = []
            win32gui.EnumChildWindows(window, lambda h, _: result.append(h), None)
            return result

        def text(window):
            value = ctypes.create_unicode_buffer(4096)
            send(window, win32con.WM_GETTEXT, len(value), ctypes.addressof(value))
            return value.value

        def button(window, caption):
            return next(h for h in children(window) if ".BUTTON." in win32gui.GetClassName(h) and text(h) == caption)

        def click(window):
            self.assertTrue(win32gui.IsWindowEnabled(window), text(window))
            win32gui.SendMessage(window, win32con.BM_CLICK, 0, 0)

        def popup():
            window = win32gui.FindWindow(None, "笔旁推拉")
            return window if window and win32gui.IsWindowVisible(window) else 0

        def wait_for(condition, message, timeout=90):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                value = condition()
                if value:
                    return value
                time.sleep(0.05)
            self.fail(message)

        def labels(window):
            return [text(h) for h in children(window)]

        def measured_label(previous=None):
            window = popup()
            if not window:
                return None
            found = [t for t in labels(window) if "位移实测" in t and t != previous]
            return found[0] if found else None

        self.sw._method(self.sw.doc, "ViewZoomtofit2").ViewZoomtofit2()
        time.sleep(0.3)
        view = self.sw._method(self.sw.doc, "ActiveView").ActiveView()
        view_hwnd = self.sw._method(view, "GetViewHWnd").GetViewHWnd()
        transform = self.sw._method(view, "Transform").Transform()
        math_util = self.sw._method(self.sw.app, "GetMathUtility").GetMathUtility()
        self.sw._method(math_util, "CreatePoint")

        def project(point):
            array = win32.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, point)
            math_point = self.sw._method(math_util.CreatePoint(array), "MultiplyTransform").MultiplyTransform(transform)
            data = list(self.sw._method(math_point, "ArrayData").ArrayData())
            pt = wintypes.POINT(int(data[0]), int(data[1]))
            ctypes.windll.user32.ClientToScreen(view_hwnd, ctypes.byref(pt))
            return pt.x, pt.y

        def drag_arrow(face, pixels=45):
            normal = list(self.sw._value(face, "Normal"))
            box = list(self.sw._method(face, "GetBox").GetBox())
            origin = [(box[0] + box[3]) / 2, (box[1] + box[4]) / 2, (box[2] + box[5]) / 2]
            plane = list(self.sw._value(self.sw._method(face, "GetSurface").GetSurface(), "PlaneParams"))[3:6]
            correction = sum(n * (o - q) for n, o, q in zip(normal, origin, plane))
            origin = [o - correction * n for o, n in zip(origin, normal)]
            base = project(origin)
            unit = project([o + n * 0.001 for o, n in zip(origin, normal)])
            ppm = math.hypot(unit[0] - base[0], unit[1] - base[1])
            arrow_mm = min(50.0, max(1.0, 90 / max(1, ppm)))
            tip = project([o + n * arrow_mm * 0.001 for o, n in zip(origin, normal)])
            direction = ((unit[0] - base[0]) / ppm, (unit[1] - base[1]) / ppm)
            grab = (int(tip[0] + direction[0] * 22), int(tip[1] + direction[1] * 22))
            user32 = ctypes.windll.user32
            user32.SetCursorPos(*grab)
            time.sleep(0.25)
            user32.mouse_event(0x0002, 0, 0, 0, 0)
            time.sleep(0.15)
            for i in range(1, 11):
                user32.SetCursorPos(int(grab[0] + direction[0] * pixels * i / 10),
                                    int(grab[1] + direction[1] * pixels * i / 10))
                time.sleep(0.05)
            user32.mouse_event(0x0004, 0, 0, 0, 0)
            return ppm

        def tap_empty():
            rect = win32gui.GetWindowRect(view_hwnd)
            user32 = ctypes.windll.user32
            user32.SetCursorPos((rect[0] + rect[2]) // 2, rect[3] - 60)
            time.sleep(0.2)
            user32.mouse_event(0x0002, 0, 0, 0, 0)
            time.sleep(0.05)
            user32.mouse_event(0x0004, 0, 0, 0, 0)

        return SimpleNamespace(frame=frame, children=children, text=text, button=button, click=click,
                               popup=popup, wait_for=wait_for, labels=labels, measured_label=measured_label,
                               project=project, drag_arrow=drag_arrow, tap_empty=tap_empty)

    @unittest.skipUnless(os.environ.get("SW_PEN_ADDIN_TESTS") == "1", "requires installed pen context bar")
    def test_native_pen_context_arrow_drag_keypad_and_scope(self):
        import time
        import win32con
        import win32gui

        ui = self.pen_ui()
        self.bind_and_verify()
        original_title = self.sw.title()
        pane_start = ui.button(ui.frame, "推拉已选平面")
        pane = win32gui.GetParent(win32gui.GetParent(pane_start))
        pane_apply = ui.button(pane, "应用")
        pane_read = ui.button(pane, "读入已确认的推拉距离")
        pane_check = ui.button(pane, "确认后实测")
        pane_entry = next(h for h in ui.children(pane) if ".EDIT." in win32gui.GetClassName(h))
        self.sw.doc.ClearSelection2(True)
        time.sleep(0.4)
        self.assertFalse(ui.popup(), "Empty selection offered pen popup")
        face = self.select_top_face()
        popup = ui.wait_for(ui.popup, "Single planar face did not arm pen arrow")
        self.assertEqual(win32gui.GetWindow(popup, win32con.GW_OWNER), ui.frame)
        body = self.sw._method(face, "GetBody").GetBody()
        other = next(f for f in self.sw._method(body, "GetFaces").GetFaces() if self.sw._value(f, "Normal")[1] < -0.99)
        selection = self.sw._method(self.sw.doc.SelectionManager, "CreateSelectData").CreateSelectData()
        ui.tap_empty()
        ui.wait_for(lambda: not ui.popup(), "Tap empty did not release arrow before guard checks")
        edge = self.sw._method(face, "GetEdges").GetEdges()[0]
        self.assertTrue(edge.Select4(False, selection))
        self.assertTrue(face.Select4(True, selection))
        self.assertTrue(other.Select4(True, selection))
        self.assertEqual(self.sw.doc.SelectionManager.GetSelectedObjectCount2(-1), 3)
        time.sleep(0.5)
        self.assertFalse(ui.popup(), "Multiple selected objects offered pen popup")
        self.sw.doc.ClearSelection2(True)
        self.assertTrue(edge.Select4(False, selection))
        time.sleep(0.4)
        self.assertFalse(ui.popup(), "An edge offered face push/pull")
        face = self.select_top_face()
        ui.wait_for(ui.popup, "Popup failed after reselecting one plane")
        ui.drag_arrow(face)
        commit = ui.wait_for(ui.measured_label, "Arrow release did not produce measured commit")
        dragged = float(commit.split("位移实测")[1].split("mm")[0].strip())
        self.assertGreaterEqual(dragged, 1)
        measured = self.sw.snapshot()
        self.assertAlmostEqual(measured["bbox_mm"]["dy"], 4 + dragged, places=5)
        self.assertAlmostEqual(measured["volume_mm3"], 80 * (4 + dragged), places=4)
        self.assertEqual(sum("(MoveFace)" in name for name in measured["features"]), 1)
        popup = ui.popup()
        label = next(h for h in ui.children(popup) if ".BUTTON." in win32gui.GetClassName(h)
                     and ui.text(h).endswith("mm"))
        ui.click(label)
        entry = next(h for h in ui.children(popup) if ".EDIT." in win32gui.GetClassName(h))
        ui.click(ui.button(popup, "数字键盘"))
        for caption in ("±", "2"):
            ui.click(ui.button(popup, caption))
        self.assertEqual(ui.text(entry), "-2")
        for caption in ("7", "0", "退格"):
            left, top, right, bottom = win32gui.GetWindowRect(ui.button(popup, caption))
            self.assertGreaterEqual(bottom - top, 48)
            outer = win32gui.GetWindowRect(popup)
            self.assertTrue(outer[0] <= left < right <= outer[2] and outer[1] <= top < bottom <= outer[3])
        ui.click(ui.button(popup, "确定"))
        commit = ui.wait_for(lambda: ui.measured_label(commit), "Keypad apply did not produce measured commit")
        self.assertEqual(float(commit.split("位移实测")[1].split("mm")[0].strip()), -2)
        measured = self.sw.snapshot()
        self.assertAlmostEqual(measured["bbox_mm"]["dy"], 2, places=5)
        self.assertAlmostEqual(measured["volume_mm3"], 160, places=4)
        self.assertEqual(sum("(MoveFace)" in name for name in measured["features"]), 1)
        spec = copy.deepcopy(PLATE)
        for requirement in spec["requirements"]:
            if requirement["id"] == "thickness":
                requirement["expected"] = 2
            elif requirement["id"] == "volume":
                requirement["expected"] = 160
        self.sw.set_contract(spec)
        self.assertTrue(self.sw.verify()["ok"])
        for invalid in ("nan", "0", "abc"):
            popup = ui.popup()
            label = next(h for h in ui.children(popup) if ".BUTTON." in win32gui.GetClassName(h)
                         and ui.text(h).endswith("mm"))
            ui.click(label)
            win32gui.SendMessage(entry, win32con.WM_SETTEXT, 0, invalid)
            ui.click(ui.button(popup, "确定"))
            time.sleep(0.4)
            self.assertEqual(measured, self.sw.snapshot())
            cancel = ui.button(popup, "取消输入")
            if win32gui.IsWindowVisible(cancel):
                ui.click(cancel)
        ui.tap_empty()
        ui.wait_for(lambda: not ui.popup(), "Tap on empty space did not end session")
        self.assertEqual(self.sw.doc.SelectionManager.GetSelectedObjectCount2(-1), 0)
        self.select_top_face()
        ui.wait_for(ui.popup, "Re-arm after tap-empty failed")
        original_configuration = self.sw.doc.ConfigurationManager.ActiveConfiguration.Name
        configuration = self.sw._method(self.sw.doc, "AddConfiguration3").AddConfiguration3("PenScope", "", "", 0)
        self.assertIsNotNone(configuration)
        self.assertEqual(self.sw.doc.ConfigurationManager.ActiveConfiguration.Name, "PenScope")
        ui.wait_for(lambda: not win32gui.IsWindowEnabled(pane_apply), "Configuration switch retained edit target")
        self.assertTrue(self.sw._method(self.sw.doc, "ShowConfiguration2").ShowConfiguration2(original_configuration))
        time.sleep(0.3)
        ui.click(pane_check)
        ui.wait_for(lambda: win32gui.IsWindowEnabled(pane_start), "Measurement after selection invalidation did not finish")
        self.assertFalse(win32gui.IsWindowEnabled(pane_apply), "Measurement resurrected discarded target")
        ui.click(pane_read)
        ui.wait_for(lambda: win32gui.IsWindowEnabled(pane_start), "Sidebar fallback read did not finish")
        self.assertTrue(win32gui.IsWindowEnabled(pane_apply))
        self.assertEqual(float(ui.text(pane_entry)), 2)
        for distance in (1.5, 2.5):
            win32gui.SendMessage(pane_entry, win32con.WM_SETTEXT, 0, str(distance))
            ui.click(pane_apply)
            ui.wait_for(lambda: win32gui.IsWindowEnabled(pane_start), "Sidebar fallback apply did not finish")
            self.assertAlmostEqual(self.sw.snapshot()["volume_mm3"], 80 * (4 - distance), places=4)
        self.select_top_face()
        ui.wait_for(ui.popup, "No popup before document switch")
        self.created.append(self.sw.new_part())
        self.sw.sketch_on(1).circle(0, 0, 2).end_sketch()
        self.sw.extrude(4)
        self.sw.rebuild()
        self.sw.doc.ClearSelection2(True)
        ui.wait_for(lambda: not ui.popup(), "Document switch retained old popup")
        cylinder = self.sw._method(self.sw.doc, "GetBodies2").GetBodies2(0, False)[0]
        curved = next(f for f in self.sw._method(cylinder, "GetFaces").GetFaces()
                      if not self.sw._method(self.sw._method(f, "GetSurface").GetSurface(), "IsPlane").IsPlane())
        selection = self.sw._method(self.sw.doc.SelectionManager, "CreateSelectData").CreateSelectData()
        self.assertTrue(curved.Select4(False, selection))
        time.sleep(0.4)
        self.assertFalse(ui.popup(), "Curved face offered unsupported push/pull")
        self.activate(original_title)
        self.sw.doc.ClearSelection2(True)
        ui.wait_for(lambda: not ui.popup(), "Returning to document restored stale popup")
        for requirement in spec["requirements"]:
            if requirement["id"] == "thickness":
                requirement["expected"] = 1.5
            elif requirement["id"] == "volume":
                requirement["expected"] = 120
        self.sw.set_contract(spec)
        self.assertTrue(self.sw.verify()["ok"])
        path = Path(self.temporary.name) / "pen-context-verified.SLDPRT"
        self.assertEqual(self.sw.save(str(path)), 0)
        self.sw.app.CloseDoc(self.sw.title())
        self.created.pop(0)
        self.created.append(self.sw.open(str(path)))
        self.assertAlmostEqual(self.sw.snapshot()["volume_mm3"], 120, places=4)
        self.assertAlmostEqual(self.sw.read_face_move_distance()["distance_mm"], 2.5, places=6)
        self.assertTrue(self.sw.verify()["ok"])
        self.assertTrue(self.sw.complete()["completed"])

    @unittest.skipUnless(os.environ.get("SW_PEN_ADDIN_TESTS") == "1", "requires installed pen context bar")
    def test_native_pen_context_discards_selection_changed_while_busy(self):
        import win32con
        import win32gui

        ui = self.pen_ui()
        self.bind_and_verify()
        pane_start = ui.button(ui.frame, "推拉已选平面")
        pane = win32gui.GetParent(win32gui.GetParent(pane_start))
        pane_apply = ui.button(pane, "应用")
        self.select_top_face()
        popup = ui.wait_for(ui.popup, "No popup before busy test")
        label = next(h for h in ui.children(popup) if ".BUTTON." in win32gui.GetClassName(h)
                     and ui.text(h).endswith("mm"))
        ui.click(label)
        entry = next(h for h in ui.children(popup) if ".EDIT." in win32gui.GetClassName(h))
        ui.click(ui.button(popup, "数字键盘"))
        ui.click(ui.button(popup, "3"))
        self.assertEqual(ui.text(entry), "3")
        spec = copy.deepcopy(PLATE)
        for requirement in spec["requirements"]:
            if requirement["id"] == "thickness":
                requirement["expected"] = 7
            elif requirement["id"] == "volume":
                requirement["expected"] = 560
        self.sw.set_contract(spec)
        ui.click(ui.button(popup, "确定"))
        self.assertFalse(win32gui.IsWindowEnabled(pane_start), "Worker was not busy during selection change")
        body = self.sw._method(self.sw.doc, "GetBodies2").GetBodies2(0, False)[0]
        other = next(f for f in self.sw._method(body, "GetFaces").GetFaces() if self.sw._value(f, "Normal")[1] < -0.99)
        selection = self.sw._method(self.sw.doc.SelectionManager, "CreateSelectData").CreateSelectData()
        self.assertTrue(other.Select4(False, selection))
        ui.wait_for(lambda: win32gui.IsWindowEnabled(pane_start), "Busy apply did not finish")
        ui.wait_for(lambda: not win32gui.IsWindowEnabled(pane_apply), "Stale result kept edit target")
        window = ui.popup()
        self.assertFalse(any("位移实测 3" in t for t in ui.labels(window or ui.frame)), "Stale measured label shown")
        ui.click(ui.button(pane, "确认后实测"))
        ui.wait_for(lambda: win32gui.IsWindowEnabled(pane_start), "Measurement did not finish")
        self.assertFalse(win32gui.IsWindowEnabled(pane_apply), "Check resurrected the discarded worker target")
        self.assertTrue(self.sw.verify()["ok"])
        self.assertTrue(self.sw.complete()["completed"])

    def test_no_contract_or_no_verify_cannot_complete(self):
        with self.assertRaises(GateError):
            self.sw.complete()
        self.sw.set_contract(PLATE)
        with self.assertRaises(GateError):
            self.sw.complete()

    def test_fresh_verification_can_complete(self):
        self.bind_and_verify()
        self.assertTrue(self.sw.complete()["completed"])

    def test_wrong_dimension_fails_and_blocks_completion(self):
        spec = copy.deepcopy(PLATE)
        spec["requirements"][0]["expected"] = 11
        self.sw.set_contract(spec)
        result = self.sw.verify()
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(result["checks"][0]["status"], "FAIL")
        with self.assertRaises(GateError):
            self.sw.complete()

    def test_unsupported_measurement_is_unverified(self):
        self.sw.set_contract({"requirements": [
            {"id": "wall", "property": "minimum_wall_mm", "expected": 2}
        ]})
        result = self.sw.verify()
        self.assertEqual(result["status"], "UNVERIFIED")
        with self.assertRaises(GateError):
            self.sw.complete()

    def test_wrapper_mutation_invalidates_even_without_volume_change(self):
        self.bind_and_verify()
        self.sw.rebuild()
        with self.assertRaises(GateError):
            self.sw.complete()
        self.assertTrue(self.sw.verify()["ok"])
        self.assertTrue(self.sw.complete()["completed"])

    def test_open_sketch_cannot_be_verified(self):
        self.bind_and_verify()
        self.sw.sketch_on(1)
        with self.assertRaises(GateError):
            self.sw.verify()
        with self.assertRaises(GateError):
            self.sw.complete()
        self.sw.end_sketch()

    def test_raw_com_dimension_change_is_detected(self):
        self.bind_and_verify()
        dimension = self.sw._method(self.extrusion, "Parameter").Parameter("D1")
        self.assertIsNotNone(dimension)
        dimension.SystemValue = 0.005
        self.assertTrue(self.sw._method(self.sw.doc, "EditRebuild3").EditRebuild3())
        self.assertAlmostEqual(self.sw.mass_props()["volume_mm3"], 400, places=5)
        with self.assertRaises(GateError):
            self.sw.complete()
        self.assertFalse(self.sw.verify()["ok"])

    def test_raw_com_change_with_same_volume_is_detected(self):
        self.bind_and_verify()
        before = self.sw.snapshot()
        self.sw.doc.ClearSelection2(True)
        self.assertTrue(self.sw.planes()[1].Select2(False, 0))
        sketch = self.sw._method(self.sw.doc.SketchManager, "InsertSketch")
        sketch.InsertSketch(True)
        self.assertIsNotNone(sketch.CreateCircleByRadius(0.02, 0.0, 0.0, 0.001))
        sketch.InsertSketch(True)
        after = self.sw.snapshot()
        self.assertAlmostEqual(before["volume_mm3"], after["volume_mm3"], places=8)
        self.assertNotEqual(before["model_stamp"], after["model_stamp"])
        with self.assertRaises(GateError):
            self.sw.complete()

    def test_switching_active_document_rejects_old_proof(self):
        first = self.sw.title()
        self.make_plate()
        second = self.sw.title()
        self.activate(first)
        self.bind_and_verify()
        self.activate(second)
        self.assertEqual(self.sw.title(), second)
        with self.assertRaisesRegex(GateError, "identity"):
            self.sw.complete()
        self.activate(first)
        with self.assertRaises(GateError):
            self.sw.complete()

    def test_save_as_rebind_requires_new_verification(self):
        old_hash = self.bind_and_verify()["contract_sha256"]
        path = Path(self.temporary.name) / "saved-test.SLDPRT"
        self.assertEqual(self.sw.save(str(path)), 0)
        self.assertTrue(path.is_file())
        with self.assertRaises(GateError):
            self.sw.complete()
        verified = self.sw.verify()
        self.assertTrue(verified["ok"])
        self.assertEqual(verified["contract_sha256"], old_hash)
        self.assertTrue(self.sw.complete()["completed"])

    def test_reverse_extrusion_uses_negative_normal(self):
        self.make_plate(reverse=True)
        measured = self.sw.snapshot()
        self.assertAlmostEqual(measured["volume_mm3"], 320, places=5)
        self.assertAlmostEqual(measured["bbox_mm"]["min"][1], -4, places=5)
        self.assertAlmostEqual(measured["bbox_mm"]["max"][1], 0, places=5)

    def test_silent_cut_failure_is_an_error(self):
        self.bind_and_verify()
        before = self.sw.mass_props()["volume_mm3"]
        self.sw.sketch_on(1).circle(0, 0, 1).end_sketch()
        with self.assertRaisesRegex(GateError, "Cut returned no feature"):
            self.sw.cut(dir_into_material=False)
        self.assertAlmostEqual(self.sw.mass_props()["volume_mm3"], before, places=8)
        with self.assertRaises(GateError):
            self.sw.complete()

    def test_cli_lock_rejects_concurrent_command(self):
        import msvcrt

        with (Path(self.temporary.name) / ".swgate.lock").open("w+b") as lock:
            lock.write(b"0")
            lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                code, result = self.cli("status")
                self.assertNotEqual(code, 0)
                self.assertFalse(result["completed"])
                self.assertIn("Another SolidWorks", result["error"])
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)

    def test_cli_processes_completion_and_failure_exit_codes(self):
        production_state = ROOT / ".swgate.json"
        previous = production_state.read_bytes() if production_state.exists() else None
        self.addCleanup(lambda: self.assertEqual(
            production_state.read_bytes() if production_state.exists() else None, previous))
        spec = Path(self.temporary.name) / "contract.json"
        spec.write_text(json.dumps(PLATE), encoding="utf-8")
        code, bound = self.cli("contract", spec)
        self.assertEqual(code, 0)
        self.assertFalse(bound["completed"])
        code, pending = self.cli("done")
        self.assertNotEqual(code, 0)
        self.assertFalse(pending["completed"])
        self.assertFalse(self.cli("measure")[1]["completed"])
        self.assertNotEqual(self.cli("done")[0], 0)
        self.assertTrue(self.cli("verify")[1]["ok"])
        self.assertTrue(self.cli("done")[1]["completed"])
        self.assertEqual(self.cli("sketch-begin", "--plane", "top")[0], 0)
        self.assertNotEqual(self.cli("done")[0], 0)
        self.assertEqual(self.cli("sketch-circle", "0", "0", "1")[0], 0)
        self.assertEqual(self.cli("sketch-end")[0], 0)
        code, cut = self.cli("cut", "--reverse")
        self.assertNotEqual(code, 0)
        self.assertFalse(cut["ok"])
        self.assertFalse(cut["completed"])
        self.assertNotEqual(self.cli("done")[0], 0)


if __name__ == "__main__":
    unittest.main()
