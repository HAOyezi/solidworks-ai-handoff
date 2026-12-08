"""Line-delimited JSON bridge for the in-process SolidWorks task pane."""

import argparse
import base64
import json
import math
import os
import sys

from swapi import SolidWorks
from swctl import command_lock
from swgate import GateError


class PenSession:
    def __init__(self, process_id):
        self.process_id = process_id
        self.sw = None
        self.target = None
        self.session = None

    def execute(self, request):
        command = request.get("command")
        if request.get("discard_target") is True or command in ("prepare", "direct_create"):
            self.target = None
            self.session = None
        if command not in ("start", "prepare", "read", "read_new", "apply", "check", "direct_create", "direct_apply"):
            raise GateError("不支持的面板操作")
        with command_lock():
            if self.sw is None:
                self.sw = SolidWorks()
            sw = self.sw
            if sw._process_id != self.process_id:
                self.target = None
                raise GateError("连接到其他 SolidWorks 实例，已阻止操作")
            if command in ("direct_create", "direct_apply"):
                target, self.target = self.target, None
                self.session = None
                value = SolidWorks._direct_distance(request.get("distance_mm"))
                if command == "direct_create":
                    result = sw.direct_create(value, request.get("expected"))
                else:
                    if target is None:
                        raise GateError("没有有效的直接推拉目标，请重新选面")
                    result = sw.direct_apply(target, value, request.get("expected"))
                updated = result["target"]
                box = result["snapshot"]["bbox_mm"]
                response = {
                    "distance_mm": updated["distance_mm"],
                    "signed_distance_mm": updated["direction"] * updated["distance_mm"],
                    "direction": updated["direction"],
                    "face_reference": base64.b64encode(updated["face_reference"]).decode("ascii"),
                    "model_stamp": updated["model_stamp"], "configuration": updated["configuration"],
                    "message": (f"相对原始平面位移实测 {result['signed_distance_mm']:+.6g} mm\n"
                                f"外形 {box['dx']:.3f} × {box['dy']:.3f} × {box['dz']:.3f} mm\n"
                                "已更新同一原生移动面；未声明整体验收通过。"),
                }
                self.target = updated
                return response
            if command in ("start", "prepare"):
                self.target = None
                self.session = None
                face = sw.selected_planar_face()
                marker = sw.face_move_marker()
                if "expected" in request:
                    expected = request["expected"]
                    document = sw._identity()
                    actual = {
                        "title": document["title"], "path": document["path"],
                        "configuration": sw.doc.ConfigurationManager.ActiveConfiguration.Name,
                        "model_stamp": sw._method(sw.doc, "GetUpdateStamp").GetUpdateStamp(),
                        "face_reference": base64.b64encode(bytes(sw.doc.Extension.GetPersistReference3(face))).decode("ascii"),
                    }
                    if not isinstance(expected, dict) or set(expected) != set(actual):
                        raise GateError("笔旁选面信息无效，请重新选面")
                    expected = {**expected, "path": os.path.normcase(expected["path"])}
                    if expected != actual:
                        raise GateError("所选平面或模型已变化，请重新选面")
                if command == "prepare":
                    sw._invalidate()
                    self.session = marker
                    return {"message": "推拉准备就绪，等待界面启动原生移动面。"}
                info = sw.begin_face_move()
                self.session = marker
                return {"message": f"已打开原生移动面\n{info['title']}\n拖动后点绿色勾，再读入距离。"}
            if command in ("read", "read_new"):
                self.target = None
                if command == "read_new" and self.session is None:
                    raise GateError("没有本次推拉记录，不会读入其他移动面")
                self.target = sw.read_face_move_distance(self.session)
                direction = "向外" if self.target["direction"] > 0 else "向内"
                return {"distance_mm": self.target["distance_mm"], "direction": self.target["direction"],
                        "message": f"{self.target['feature_name']} · {direction}\n修改本次总位移，不叠加距离。"}
            if command == "apply":
                if self.target is None:
                    raise GateError("请先读入已确认的推拉距离")
                value = request.get("distance_mm")
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                    raise GateError("请输入大于 0 的有限毫米数值")
                target, self.target = self.target, None
                result = sw.set_face_move_distance(target, value)
                self.target = result["target"]
                box = result["snapshot"]["bbox_mm"]
                return {"distance_mm": self.target["distance_mm"],
                        "message": (f"位移实测 {result['measured_distance_mm']:.6g} mm\n"
                                    f"外形 {box['dx']:.3f} × {box['dy']:.3f} × {box['dz']:.3f} mm\n"
                                    "已更新原生移动面；未声明整体验收通过。")}
            document = sw._identity()
            measured = sw.snapshot()
            box = measured["bbox_mm"]
            message = (f"{document['title']}\n外形 {box['dx']:.3f} × {box['dy']:.3f} × {box['dz']:.3f} mm\n"
                       f"体积 {measured['volume_mm3']:.3f} mm³")
            try:
                result = sw.verify()
            except GateError as exc:
                message += f"\n未获验收通过：{exc}"
            else:
                if result["ok"]:
                    message += "\n清单检查通过，尚未声明任务完成。"
                else:
                    failed = [check["id"] for check in result["checks"] if check["status"] != "PASS"]
                    message += "\n未通过：" + "、".join(failed[:4])
            if (sw._identity() != document
                    or sw.doc.ConfigurationManager.ActiveConfiguration.Name != measured["configuration"]
                    or sw._method(sw.doc, "GetUpdateStamp").GetUpdateStamp() != measured["model_stamp"]):
                self.target = None
                sw._invalidate()
                raise GateError("实测期间文档或配置发生变化，请重新实测")
            return {"message": message}

    def respond(self, request):
        try:
            if not isinstance(request, dict):
                raise GateError("请求必须是 JSON 对象")
            result = {"ok": True, **self.execute(request)}
        except Exception as exc:
            message = f"操作未通过，请检查模型\n{exc}"
            if isinstance(request, dict) and request.get("command") in ("direct_create", "direct_apply"):
                self.target = None
                self.session = None
                if self.sw is not None:
                    try:
                        self.sw._invalidate()
                    except Exception as invalidation_error:
                        message += f"\n验收标记作废失败：{invalidation_error}"
                message += "\n模型可能已改变；请检查并使用 SolidWorks 原生撤销（Undo）。不会自动回滚。"
            result = {"ok": False, "message": message}
        return {**result, "completed": False, "can_apply": self.target is not None}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--process-id", type=int, required=True)
    args = parser.parse_args()
    session = PenSession(args.process_id)
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except (ValueError, TypeError):
            result = {"ok": False, "completed": False, "can_apply": False, "message": "无效的 JSON 请求"}
        else:
            result = session.respond(request)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
