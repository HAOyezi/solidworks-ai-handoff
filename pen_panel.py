"""A small pen-friendly launcher for native SolidWorks planar face editing."""

import ctypes
import math
import tkinter as tk
from tkinter import ttk

from swapi import SolidWorks
from swctl import command_lock
from swgate import GateError


class PenPanel:
    def __init__(self, root):
        self.root = root
        root.title("平面推拉 · SolidWorks")
        root.geometry("420x780+400+100")
        root.minsize(420, 780)
        root.attributes("-topmost", True)
        root.configure(background="#f4f6f8")
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("Pen.TButton", font=("Microsoft YaHei UI", 15), padding=(12, 14))
        style.configure("TFrame", background="#f4f6f8")
        style.configure("TLabel", background="#f4f6f8", font=("Microsoft YaHei UI", 11))
        frame = ttk.Frame(root, padding=20)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="选面，然后推拉", font=("Microsoft YaHei UI", 20, "bold")).pack(anchor="w")
        ttk.Label(frame, text="单零件 · 实体平面 · 原生预览").pack(anchor="w", pady=(6, 12))
        ttk.Label(frame, text="1  选面推拉，拖动确定方向和距离\n2  在 SolidWorks 点绿色勾确认\n3  读入距离，可填数值精确调整",
                  wraplength=375, justify="left").pack(anchor="w", pady=(0, 12))
        self.start_button = ttk.Button(frame, text="推拉已选平面", style="Pen.TButton", command=self.start)
        self.start_button.pack(fill="x", pady=(0, 8))
        self.read_button = ttk.Button(frame, text="读入已确认的推拉距离", style="Pen.TButton", command=self.read_distance)
        self.read_button.pack(fill="x", pady=(0, 10))
        ttk.Label(frame, text="本次移动距离（mm，正数）").pack(anchor="w")
        numeric = ttk.Frame(frame)
        numeric.pack(fill="x", pady=(6, 6))
        self.distance = tk.StringVar()
        self.distance_entry = ttk.Entry(numeric, textvariable=self.distance, font=("Microsoft YaHei UI", 20), width=9)
        self.distance_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.distance_entry.bind("<Return>", lambda event: self.apply_distance())
        self.apply_button = ttk.Button(numeric, text="应用", style="Pen.TButton", command=self.apply_distance)
        self.apply_button.pack(side="right")
        ttk.Label(frame, text="保留拖动方向；不是零件的最终总厚度。",
                  foreground="#546272").pack(anchor="w", pady=(0, 10))
        self.check_button = ttk.Button(frame, text="确认后实测", style="Pen.TButton", command=self.check)
        self.check_button.pack(fill="x", pady=(0, 12))
        self.status = tk.StringVar(value="等待选面。\n装配体请先单独打开零件。")
        ttk.Label(frame, textvariable=self.status, wraplength=375, justify="left").pack(anchor="w", fill="x")
        ttk.Label(frame, text="原生红叉取消；数值应用后可用原生撤销。\n每次应用重新实测，不放宽验收条件。",
                  foreground="#546272", wraplength=375).pack(side="bottom", anchor="w", pady=(10, 0))
        self.busy = False
        self.move_target = None
        self.move_session = None
        self.controls = (self.start_button, self.read_button, self.check_button, self.apply_button, self.distance_entry)
        self.update_controls()

    def update_controls(self):
        for control in self.controls:
            control.state(["disabled" if self.busy else "!disabled"])
        if self.move_target is None:
            self.apply_button.state(["disabled"])
            self.distance_entry.state(["disabled"])

    def run(self, action):
        if self.busy:
            return
        self.busy = True
        self.update_controls()
        self.root.update_idletasks()
        try:
            with command_lock():
                action(SolidWorks())
        except Exception as exc:
            self.status.set(f"操作未通过，请检查模型\n{exc}")
        finally:
            self.busy = False
            self.update_controls()

    def start(self):
        self.move_target = None
        self.distance.set("")
        def action(sw):
            sw.selected_planar_face()
            self.move_session = sw.face_move_marker()
            info = sw.begin_face_move()
            self.status.set(f"已打开原生移动面\n{info['title']}\n选“平移”拖箭头，或选“等距”。\n绿色勾确认后，点“读入距离”。")
        self.run(action)

    def read_distance(self):
        self.move_target = None
        self.distance.set("")
        def action(sw):
            self.move_target = sw.read_face_move_distance(self.move_session)
            self.distance.set(format(self.move_target["distance_mm"], ".12g"))
            self.status.set(f"已读入：{self.move_target['feature_name']}\n沿原方向修改本次位移，不叠加距离。\n可输入正数后点“应用”或按 Enter。")
        self.run(action)
        if self.move_target is not None:
            self.distance_entry.focus_set()
            self.distance_entry.selection_range(0, "end")

    def apply_distance(self):
        def action(sw):
            if self.move_target is None:
                raise GateError("请先读入已确认的推拉距离")
            try:
                distance = float(self.distance.get().strip())
            except ValueError as exc:
                raise GateError("请输入有效的毫米数值，例如 5 或 2.5") from exc
            if not math.isfinite(distance) or distance <= 0:
                raise GateError("距离必须是大于 0 的有限数值；方向沿用原推拉")
            target = self.move_target
            self.move_target = None
            result = sw.set_face_move_distance(target, distance)
            self.move_target = result["target"]
            self.distance.set(format(self.move_target["distance_mm"], ".12g"))
            box = result["snapshot"]["bbox_mm"]
            self.status.set(f"位移实测 {result['measured_distance_mm']:.6g} mm\n"
                            f"外形 {box['dx']:.3f} × {box['dy']:.3f} × {box['dz']:.3f} mm\n"
                            "已更新同一个移动面；未声明整体验收通过。")
        self.run(action)

    def check(self):
        def action(sw):
            if sw._identity()["type"] != 1:
                raise GateError("请先单独打开零件")
            if not sw._method(sw.app, "IsCommandEnabled").IsCommandEnabled(538):
                raise GateError("请先在 SolidWorks 中勾选确认或取消当前操作")
            sw.doc.ClearSelection2(True)
            measured = sw.snapshot()
            box = measured["bbox_mm"]
            summary = (f"{sw.title()}\n外形 {box['dx']:.3f} × {box['dy']:.3f} × {box['dz']:.3f} mm"
                       f"\n体积 {measured['volume_mm3']:.3f} mm³")
            try:
                result = sw.verify()
            except GateError as exc:
                self.status.set(summary + f"\n\n未获验收通过：{exc}")
                return
            if result["ok"]:
                self.status.set(summary + "\n\n清单检查通过，尚未声明任务完成。")
            else:
                failed = [c["id"] for c in result["checks"] if c["status"] != "PASS"]
                self.status.set(summary + "\n\n未通过：" + "、".join(failed[:4]))
        self.run(action)


def main():
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    root = tk.Tk()
    PenPanel(root)
    root.mainloop()


if __name__ == "__main__":
    main()
