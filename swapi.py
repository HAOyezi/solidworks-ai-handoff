# -*- coding: utf-8 -*-
"""SwAI — a small, verifiable SolidWorks COM bridge.

Design notes
------------
* SolidWorks' COM server is late-bound: pywin32 cannot build a typelib wrapper,
  and parameterless members are sometimes resolved as properties.  Every such
  member is flagged with ``_FlagAsMethod`` before use.
* All public dimensions are millimetres; the COM API works in metres, so the
  conversion happens at this boundary only.
* Modelling invalidates verification; only fresh native measurements checked
  against a fixed contract can authorize completion.
"""
from __future__ import annotations

import base64
import math
import os

import pythoncom
import win32api
import win32process
import win32com.client as win32

from swgate import Gate, GateError

MM = 0.001

DEFAULT_TEMPLATE = r"C:\ProgramData\SOLIDWORKS\SOLIDWORKS 2025\templates\gb_part.prtdot"

# swEndCond_e
END_BLIND = 0
END_THROUGH_ALL = 1
END_THROUGH_NEXT = 2

# swStandardViews_e
VIEW_ISO = 7


def _fmt(value, unit="mm"):
    return f"{value:.3f} {unit}"


class SolidWorks:
    """Thin, pythonic wrapper around the SolidWorks COM API."""

    def __init__(self, visible: bool = True, template: str | None = None):
        pythoncom.CoInitialize()
        self._app = win32.Dispatch("SldWorks.Application")
        self._app.Visible = visible
        self._template = template or DEFAULT_TEMPLATE
        self._doc = None
        self._gate = Gate(os.path.join(os.path.dirname(__file__), ".swgate.json"))
        self._process_id = self._method(self._app, "GetProcessID").GetProcessID()
        handle = win32api.OpenProcess(0x1000, False, self._process_id)
        try:
            self._process_started = win32process.GetProcessTimes(handle)["CreationTime"].isoformat()
        finally:
            handle.Close()

    # -- plumbing ---------------------------------------------------------
    @staticmethod
    def _method(obj, *names):
        for name in names:
            try:
                obj._FlagAsMethod(name)
            except Exception:  # noqa: BLE001
                pass
        return obj

    @property
    def app(self):
        return self._app

    @property
    def doc(self):
        active = self._app.ActiveDoc
        if active is None:
            self._doc = None
        elif self._doc is None or self._doc._oleobj_ != active._oleobj_:
            self._doc = active
        return self._doc

    def _ext(self):
        ext = self.doc.Extension
        return self._method(ext, "SelectByID2", "CreateMassProperty", "SaveAs")

    @property
    def revision(self) -> str:
        return self._app.RevisionNumber

    @staticmethod
    def _value(obj, name):
        value = getattr(obj, name)
        return value() if callable(value) else value

    def _identity(self):
        if self.doc is None:
            raise GateError("No active document")
        return {
            "process_id": self._process_id,
            "process_started": self._process_started,
            "title": self.title(),
            "path": os.path.normcase(self._value(self.doc, "GetPathName")),
            "type": self._value(self.doc, "GetType"),
        }

    def _invalidate(self):
        self._gate.invalidate(self._identity() if self.doc is not None else {})

    def set_contract(self, spec):
        if self._identity()["type"] != 1:
            raise GateError("Verification currently supports part documents only")
        return self._gate.set_contract(self._identity(), spec)

    def verify(self):
        self._invalidate()
        snapshot = self.snapshot()
        return self._gate.verify(self._identity(), snapshot)

    def complete(self):
        try:
            snapshot = self.snapshot()
            return self._gate.complete(self._identity(), snapshot)
        except Exception:
            self._invalidate()
            raise

    # -- documents --------------------------------------------------------
    def new_part(self, template: str | None = None):
        self._invalidate()
        doc = self._method(self._app, "NewDocument").NewDocument(template or self._template, 0, 0, 0)
        if doc is None:
            raise RuntimeError("NewDocument failed — check the part template path")
        return self._method(doc, "FirstFeature", "ClearSelection2", "ShowNamedView2", "ViewZoomtofit2")

    def open(self, path: str):
        """Open a document.

        ``OpenDoc6`` and friends take by-ref out parameters that pywin32's late
        binding cannot fill (COM type mismatch).  The reliable route is
        ``GetOpenDocSpec`` + ``OpenDoc7``; ``OpenDoc(name, type)`` is the
        two-argument fallback.
        """
        self._invalidate()
        path = os.path.abspath(path)
        if not os.path.isfile(path):
            raise FileNotFoundError(path)
        doc = None
        try:
            self._app._FlagAsMethod("GetOpenDocSpec")
            self._app._FlagAsMethod("OpenDoc7")
            spec = self._app.GetOpenDocSpec(path)
            spec.Silent = True
            doc = self._app.OpenDoc7(spec)
        except Exception:  # noqa: BLE001
            lower = path.lower()
            kind = 2 if lower.endswith(".sldasm") else 3 if lower.endswith(".slddrw") else 1
            doc = self._app.OpenDoc(path, kind)
        if doc is None:
            raise RuntimeError(f"Could not open document: {path}")
        return doc

    def title(self) -> str:
        return self._value(self.doc, "GetTitle")

    def close(self):
        # CloseDoc discards unsaved edits without prompting; IModelDoc2.Close is absent in SW2025.
        self._invalidate()
        self._app.CloseDoc(self.title())

    def selected_planar_face(self):
        if self._identity()["type"] != 1:
            raise GateError("请先单独打开零件；第一版不支持在装配体内推拉")
        if self.doc.SketchManager.ActiveSketch is not None:
            raise GateError("请先退出草图编辑，再选择实体平面")
        selection = self.doc.SelectionManager
        if selection.GetSelectedObjectCount2(-1) != 1:
            raise GateError("请用画笔只选择一个实体平面")
        if selection.GetSelectedObjectType3(1, -1) != 2:
            raise GateError("请选择模型上的面，不是边线、特征或基准面")
        face = selection.GetSelectedObject6(1, -1)
        surface = self._method(face, "GetSurface").GetSurface()
        if not self._method(surface, "IsPlane").IsPlane():
            raise GateError("第一版只支持平面，暂不支持曲面推拉")
        body = self._method(face, "GetBody").GetBody()
        if self._value(body, "GetType") != 0:
            raise GateError("请选择实体的平面，暂不支持曲面体")
        return face

    def selected_face_info(self):
        face = self.selected_planar_face()
        return {
            "title": self.title(),
            "face_type": "plane",
            "normal": list(self._value(face, "Normal")),
            "area_mm2": self._method(face, "GetArea").GetArea() / MM ** 2,
        }

    def begin_face_move(self):
        info = self.selected_face_info()
        app = self._method(self.app, "IsCommandEnabled", "RunCommand")
        if not app.IsCommandEnabled(538):
            raise GateError("移动面命令暂不可用，请先完成或取消当前操作")
        self._invalidate()
        if not app.RunCommand(538, ""):
            raise GateError("SolidWorks 未能打开移动面；模型尚未验收")
        return {**info, "completed": False, "status": "EDITING", "command": "MoveFace"}

    def _last_face_move(self):
        if self._identity()["type"] != 1:
            raise GateError("请先单独打开零件")
        if (self.doc.SketchManager.ActiveSketch is not None
                or not self._method(self.app, "IsCommandEnabled").IsCommandEnabled(538)):
            raise GateError("请先在 SolidWorks 中勾选确认或取消当前操作")
        last = None
        feature = self._method(self.doc, "FirstFeature").FirstFeature()
        while feature:
            last = feature
            feature = self._method(feature, "GetNextFeature").GetNextFeature()
        if last is None or self._value(last, "GetTypeName2") != "MoveFace":
            raise GateError("请先完成一次推拉；只精调特征树末尾的移动面")
        return last

    def face_move_marker(self):
        _, ids = self._feature_index(with_names=False)
        return {"document": self._identity(), "configuration": self.doc.ConfigurationManager.ActiveConfiguration.Name,
                "feature_ids": ids}

    def _face_move_parameters(self, data):
        mode = data.MoveType
        if mode not in (0, 1) or (mode == 1 and data.EndCondition != END_BLIND):
            raise GateError("数值框只支持等距或给定距离的平移，不支持旋转或到面终止")
        vector = list(data.TriadTranslationParameters) if mode == 1 else None
        distance = math.hypot(*vector) if mode == 1 else data.Distance
        if (not math.isfinite(distance) or distance <= 1e-9
                or (vector is not None and (len(vector) != 3 or not all(map(math.isfinite, vector))))):
            raise GateError("当前位移为零或方向无效，请先拖出有效方向")
        return {"mode": mode, "vector_m": vector, "distance_mm": distance / MM,
                "reverse": bool(data.ReverseDirection)}

    def _plane_evidence(self, face):
        surface = self._method(face, "GetSurface").GetSurface()
        if (not self._method(surface, "IsPlane").IsPlane()
                or self._value(self._method(face, "GetBody").GetBody(), "GetType") != 0):
            raise GateError("数值精调只支持一个实体平面")
        normal = list(self._value(face, "Normal"))
        point = list(self._value(surface, "PlaneParams"))[3:6]
        if (len(normal) != 3 or len(point) != 3 or not all(map(math.isfinite, normal + point))
                or not math.isclose(math.hypot(*normal), 1, abs_tol=1e-8)):
            raise GateError("无法读取有效平面几何")
        return normal, sum(n * p for n, p in zip(normal, point)) / MM

    def _face_from_reference(self, reference):
        error = win32.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        reference = win32.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_UI1, reference)
        face = self.doc.Extension.GetObjectByPersistReference3(reference, error)
        if error.value != 0 or face is None:
            raise GateError("移动面引用已失效，无法验证实际位移")
        return face

    def _measured_face_move(self, target):
        face = self._face_from_reference(target["face_reference"])
        normal, position = self._plane_evidence(face)
        if sum(a * b for a, b in zip(normal, target["normal"])) < 1 - 1e-8:
            raise GateError("平面方向已变化，无法验证推拉距离")
        return position - target["base_position_mm"]

    def read_face_move_distance(self, session=None):
        return self._read_move_target(session=session)[0]

    def _read_move_target(self, feature=None, session=None):
        """Read one committed MoveFace into an edit target plus its fresh measurement.
        The post-access snapshot is the authoritative rebuild; no separate pre-snapshot."""
        feature = feature if feature is not None else self._last_face_move()
        document = self._identity()
        feature_id = self._method(feature, "GetID").GetID()
        if session is not None and (document != session["document"]
                                    or self.doc.ConfigurationManager.ActiveConfiguration.Name != session["configuration"]
                                    or feature_id in session["feature_ids"]):
            raise GateError("本次推拉尚未生成新特征，可能已取消；不会改动上一次推拉")
        data = self._method(feature, "GetDefinition").GetDefinition()
        parameters = self._face_move_parameters(data)
        null = win32.VARIANT(pythoncom.VT_DISPATCH, None)
        self._invalidate()
        if not data.AccessSelections(self.doc, null):
            raise GateError("无法读取移动面的原始引用")
        try:
            faces = data.Faces or []
            if len(faces) != 1:
                raise GateError("数值精调只支持一次移动一个实体平面")
            normal, position = self._plane_evidence(faces[0])
            if parameters["mode"] == 1:
                ref_type = win32.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
                if data.GetDirectionReference(ref_type) is not None:
                    raise GateError("请用原生距离框编辑带方向参考的平移")
                vector = parameters["vector_m"]
                if not math.isclose(abs(sum(a * b for a, b in zip(vector, normal))), math.hypot(*vector), rel_tol=1e-8):
                    raise GateError("数值精调只支持沿面法向推拉，请使用垂直于面的箭头")
            reference = bytes(self.doc.Extension.GetPersistReference3(faces[0]))
            if not reference:
                raise GateError("无法绑定推拉平面的持久引用")
        finally:
            self._method(data, "ReleaseSelectionAccess").ReleaseSelectionAccess()
        measured = self.snapshot(full=False)
        target = {"document": document, "configuration": measured["configuration"],
                  "model_stamp": measured["model_stamp"], "feature_id": feature_id,
                  "feature_name": feature.Name, "face_reference": reference,
                  "normal": normal, "base_position_mm": position, **parameters}
        displacement = self._measured_face_move(target)
        if not math.isclose(abs(displacement), target["distance_mm"], abs_tol=1e-5, rel_tol=1e-8):
            raise GateError("特征参数与平面实际位移不符，拒绝精调")
        target["direction"] = 1 if displacement > 0 else -1
        return target, measured

    def set_face_move_distance(self, target, distance_mm):
        if isinstance(distance_mm, bool) or not math.isfinite(distance_mm) or distance_mm <= 0:
            raise GateError("距离必须是大于 0 的有限数值")
        distance_m = distance_mm * MM
        if not math.isfinite(distance_m) or distance_m <= 1e-9:
            raise GateError("距离太小或超出可表示范围，无法可靠保持推拉方向")
        feature = self._last_face_move()
        if (self._identity() != target["document"]
                or self.doc.ConfigurationManager.ActiveConfiguration.Name != target["configuration"]
                or self._method(self.doc, "GetUpdateStamp").GetUpdateStamp() != target["model_stamp"]
                or self._method(feature, "GetID").GetID() != target["feature_id"]):
            raise GateError("文档、配置或模型已变化，请重新读入距离")
        before = self.snapshot(full=False)
        if (self._identity() != target["document"] or before["configuration"] != target["configuration"]
                or before["model_stamp"] != target["model_stamp"]):
            raise GateError("重建后模型已变化，请重新读入距离")
        data = self._method(feature, "GetDefinition").GetDefinition()
        if self._face_move_parameters(data) != {key: target[key] for key in ("mode", "vector_m", "distance_mm", "reverse")}:
            raise GateError("推拉参数已变化，请重新读入距离")
        vector = None
        if target["mode"] == 1:
            vector = [(v / (target["distance_mm"] * MM)) * distance_m for v in target["vector_m"]]
            if not all(map(math.isfinite, vector)) or not math.isfinite(math.hypot(*vector)):
                raise GateError("换算后的平移向量超出可表示范围")
        if (self._identity() != target["document"]
                or self.doc.ConfigurationManager.ActiveConfiguration.Name != target["configuration"]
                or self._method(self.doc, "GetUpdateStamp").GetUpdateStamp() != target["model_stamp"]):
            raise GateError("模型在读取期间发生变化，请重新读入距离")
        self._invalidate()
        if target["mode"] == 0:
            dimension = self._method(feature, "Parameter").Parameter("D1")
            if dimension is None or not math.isclose(dimension.SystemValue / MM, target["distance_mm"], abs_tol=1e-6):
                raise GateError("无法确定等距移动的驱动尺寸")
            # Distance's setter can silently leave an offset feature unchanged in SW 2025.
            configurations = win32.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, [target["configuration"]])
            if dimension.SetSystemValue3(distance_m, 3, configurations) != 0:
                raise GateError("原生驱动尺寸拒绝修改，请检查尺寸约束")
        else:
            null = win32.VARIANT(pythoncom.VT_DISPATCH, None)
            if not data.AccessSelections(self.doc, null):
                raise GateError("无法编辑移动面的引用")
            modified = False
            try:
                data.TriadTranslationParameters = win32.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, vector)
                modified = feature.ModifyDefinition(data, self.doc, null)
                if not modified:
                    raise GateError("原生移动面修改失败；模型未获验收")
            finally:
                if not modified:
                    self._method(data, "ReleaseSelectionAccess").ReleaseSelectionAccess()
        after = self.snapshot(full=False)
        if self._identity() != target["document"] or after["configuration"] != target["configuration"]:
            raise GateError("修改期间文档或配置发生变化；模型未获验收")
        warning = win32.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
        if self._method(feature, "GetErrorCode2").GetErrorCode2(warning) != 0:
            raise GateError("移动面重建存在错误或警告，请在 SolidWorks 检查或撤销")
        displacement = self._measured_face_move(target)
        if (not math.isclose(displacement, target["direction"] * distance_mm, abs_tol=1e-5, rel_tol=1e-8)
                or before["solid_count"] != after["solid_count"]
                or before["features"] != after["features"]):
            raise GateError("修改后几何未通过位移或结构检查，请在 SolidWorks 检查或撤销")
        parameters = self._face_move_parameters(self._method(feature, "GetDefinition").GetDefinition())
        if (parameters["mode"] != target["mode"] or parameters["reverse"] != target["reverse"]
                or not math.isclose(parameters["distance_mm"], distance_mm, abs_tol=1e-6, rel_tol=1e-8)):
            raise GateError("修改后的原生参数与请求不符；模型未获验收")
        updated = {**target, **parameters, "model_stamp": after["model_stamp"]}
        return {"completed": False, "target": updated, "snapshot": after,
                "measured_distance_mm": abs(displacement)}

    @staticmethod
    def _direct_distance(distance_mm):
        # Bound direct gestures to a finite, nonzero modelling range (1 km).
        if (isinstance(distance_mm, bool) or not isinstance(distance_mm, (int, float))
                or not 1e-6 < abs(distance_mm) <= 1e6):
            raise GateError("有符号距离的绝对值必须大于 0.000001 且不超过 1000000 mm")
        return float(distance_mm)

    def _direct_context(self, expected):
        keys = {"title", "path", "configuration", "model_stamp", "face_reference"}
        if (not isinstance(expected, dict) or set(expected) != keys
                or type(expected["model_stamp"]) is not int
                or any(not isinstance(expected[key], str) for key in keys - {"model_stamp"})):
            raise GateError("笔旁选面信息无效，请重新选面")
        try:
            reference = base64.b64decode(expected["face_reference"], validate=True)
        except (ValueError, TypeError):
            raise GateError("笔旁选面信息无效，请重新选面")
        # Resolve by persist reference: SolidWorks clears the UI selection when a
        # manipulator is removed, so live selection is not a reliable intent token.
        face = self._face_from_reference(reference)
        document = self._identity()
        if document["type"] != 1:
            raise GateError("请先单独打开零件；第一版不支持在装配体内推拉")
        if self.doc.SketchManager.ActiveSketch is not None:
            raise GateError("请先退出草图编辑，再选择实体平面")
        self._plane_evidence(face)
        actual = {"title": document["title"], "path": document["path"],
                  "configuration": self.doc.ConfigurationManager.ActiveConfiguration.Name,
                  "model_stamp": self._method(self.doc, "GetUpdateStamp").GetUpdateStamp(),
                  "face_reference": base64.b64encode(
                      bytes(self.doc.Extension.GetPersistReference3(face))).decode("ascii")}
        if not reference or {**expected, "path": os.path.normcase(expected["path"])} != actual:
            raise GateError("所选平面或模型已变化，请重新选面")
        return face

    @staticmethod
    def _direct_close(actual, expected):
        # A fixed 1e-5 mm tolerance alone would accept a silently ignored tiny move.
        return math.isclose(actual, expected, abs_tol=min(1e-5, abs(expected) * 1e-4), rel_tol=1e-8)

    def _direct_result(self, target, signed, feature, after=None):
        if after is None:
            after = self.snapshot(full=False)
        marker = {"document": target["document"], "configuration": after["configuration"],
                  "feature_ids": after["feature_ids"]}
        parameters = self._face_move_parameters(self._method(feature, "GetDefinition").GetDefinition())
        warning = win32.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
        if self._method(feature, "GetErrorCode2").GetErrorCode2(warning) != 0 or warning.value:
            raise GateError("移动面重建存在错误或警告，请检查或撤销")
        if (marker["document"] != target["document"] or marker["configuration"] != target["configuration"]
                or after["configuration"] != target["configuration"]
                or marker["feature_ids"] != target["feature_ids"]
                or after["features"] != target["features"] or after["solid_count"] != target["solid_count"]
                or self._method(feature, "GetID").GetID() != target["feature_id"]):
            raise GateError("直接推拉后文档、配置或特征结构不符，请检查或撤销")
        if (parameters["mode"] != 0 or parameters["reverse"] != (signed < 0)
                or not self._direct_close(parameters["distance_mm"], abs(signed))):
            raise GateError("修改后的原生参数与请求不符；模型未获验收")
        evidence = {**target, "face_reference": target["original_face_reference"]}
        displacement = self._measured_face_move(evidence)
        if not self._direct_close(displacement, signed):
            raise GateError("几何实测未达到相对原始平面的有符号位移，请检查或撤销")
        face = self._face_from_reference(target["original_face_reference"])
        self._plane_evidence(face)
        reference = bytes(self.doc.Extension.GetPersistReference3(face))
        if (not reference or self._identity() != target["document"]
                or self.doc.ConfigurationManager.ActiveConfiguration.Name != after["configuration"]
                or self._method(self.doc, "GetUpdateStamp").GetUpdateStamp() != after["model_stamp"]):
            raise GateError("实测期间模型发生变化，无法保留推拉目标")
        updated = {**target, **parameters, "direction": 1 if signed > 0 else -1,
                   "face_reference": reference, "model_stamp": after["model_stamp"]}
        return {"completed": False, "target": updated, "snapshot": after,
                "measured_distance_mm": abs(displacement), "signed_distance_mm": displacement}

    def direct_create(self, distance_mm, expected):
        """Create one offset, retaining independent evidence of the original plane."""
        signed = self._direct_distance(distance_mm)
        face = self._direct_context(expected)
        document = self._identity()
        normal, position = self._plane_evidence(face)
        reference = bytes(self.doc.Extension.GetPersistReference3(face))
        before = self.snapshot(full=False)
        marker = {"document": document, "configuration": before["configuration"],
                  "feature_ids": before["feature_ids"]}
        face = self._direct_context(expected)
        if (marker["document"] != document or self._identity() != document
                or before["configuration"] != expected["configuration"]
                or before["model_stamp"] != expected["model_stamp"]
                or marker["configuration"] != expected["configuration"]):
            raise GateError("重建后模型已变化，请重新选面")
        self._invalidate()
        selection_data = self._method(self.doc.SelectionManager, "CreateSelectData").CreateSelectData()
        selection_data.Mark = 1
        self._method(self.doc, "ClearSelection2").ClearSelection2(True)
        if not self._method(face, "Select4").Select4(False, selection_data):
            raise GateError("无法标记直接推拉的平面")
        feature = self._method(self.doc.FeatureManager, "InsertMoveFace3").InsertMoveFace3(
            0, signed < 0, 0.0, abs(signed) * MM, None, None, 0, 0)
        if feature is None or self._value(feature, "GetTypeName2") != "MoveFace":
            raise GateError("原生移动面未生成有效特征，请检查偏移是否可行")
        target, measured = self._read_move_target(feature=feature, session=marker)
        if (target["document"] != document or target["configuration"] != marker["configuration"]
                or target["feature_id"] != self._method(feature, "GetID").GetID()
                or target["face_reference"] != reference
                or any(not math.isclose(a, b, abs_tol=1e-8) for a, b in zip(target["normal"], normal))
                or not math.isclose(target["base_position_mm"], position, abs_tol=1e-6, rel_tol=0)):
            raise GateError("新移动面与原始选面证据不符，请检查或撤销")
        target = {**target, "direct": True, "normal": normal, "base_position_mm": position,
                  "original_face_reference": reference, "solid_count": before["solid_count"],
                  "features": before["features"] + [f"{feature.Name} (MoveFace)"],
                  "feature_ids": marker["feature_ids"] + [target["feature_id"]]}
        return self._direct_result(target, signed, feature, after=measured)

    def direct_apply(self, target, distance_mm, expected):
        """Edit the same feature's total signed offset, never add another feature."""
        signed = self._direct_distance(distance_mm)
        face = self._direct_context(expected)
        self._plane_evidence(face)
        if (not isinstance(target, dict) or target.get("direct") is not True
                or bytes(self.doc.Extension.GetPersistReference3(face)) != target["face_reference"]):
            raise GateError("没有与当前选面绑定的直接推拉目标，请重新选面")
        feature = self._last_face_move()
        if (self._identity() != target["document"]
                or self.doc.ConfigurationManager.ActiveConfiguration.Name != target["configuration"]
                or self._method(self.doc, "GetUpdateStamp").GetUpdateStamp() != target["model_stamp"]
                or self._method(feature, "GetID").GetID() != target["feature_id"]):
            raise GateError("文档、配置或模型已变化，请重新选面")
        before = self.snapshot(full=False)
        marker = {"document": target["document"], "configuration": before["configuration"],
                  "feature_ids": before["feature_ids"]}
        if (before["model_stamp"] != target["model_stamp"] or before["configuration"] != target["configuration"]
                or marker["document"] != target["document"] or marker["configuration"] != target["configuration"]
                or marker["feature_ids"] != target["feature_ids"] or before["features"] != target["features"]
                or before["solid_count"] != target["solid_count"]):
            raise GateError("重建后模型或特征已变化，请重新选面")
        data = self._method(feature, "GetDefinition").GetDefinition()
        parameters = self._face_move_parameters(data)
        dimension = self._method(feature, "Parameter").Parameter("D1")
        if (parameters != {key: target[key] for key in ("mode", "vector_m", "distance_mm", "reverse")}
                or parameters["mode"] != 0 or dimension is None
                or not self._direct_close(dimension.SystemValue / MM, target["distance_mm"])
                or not self._direct_close(self._measured_face_move(
                    {**target, "face_reference": target["original_face_reference"]}),
                    target["direction"] * target["distance_mm"])):
            raise GateError("推拉参数或几何已变化，请重新选面")
        self._direct_context(expected)
        self._invalidate()
        null = win32.VARIANT(pythoncom.VT_DISPATCH, None)
        if not self._method(data, "AccessSelections").AccessSelections(self.doc, null):
            raise GateError("无法编辑移动面的引用")
        modified = False
        try:
            faces = data.Faces or []
            if len(faces) != 1:
                raise GateError("直接推拉只支持一个实体平面")
            normal, position = self._plane_evidence(faces[0])
            if (bytes(self.doc.Extension.GetPersistReference3(faces[0])) != target["original_face_reference"]
                    or any(not math.isclose(a, b, abs_tol=1e-8) for a, b in zip(normal, target["normal"]))
                    or not math.isclose(position, target["base_position_mm"], abs_tol=1e-6, rel_tol=0)):
                raise GateError("移动面的原始引用已变化，请重新选面")
            if parameters["reverse"] != (signed < 0):
                data.ReverseDirection = not parameters["reverse"]
                modified = self._method(feature, "ModifyDefinition").ModifyDefinition(data, self.doc, null)
                if not modified:
                    raise GateError("原生移动面拒绝改变方向，请检查或撤销")
        finally:
            if not modified:
                self._method(data, "ReleaseSelectionAccess").ReleaseSelectionAccess()
        if self._identity() != target["document"] or self.doc.ConfigurationManager.ActiveConfiguration.Name != target["configuration"]:
            raise GateError("编辑期间文档或配置已变化，请检查或撤销")
        # Reacquire D1 after ModifyDefinition; the Distance setter can silently fail.
        dimension = self._method(feature, "Parameter").Parameter("D1")
        if dimension is None or not self._direct_close(dimension.SystemValue / MM, target["distance_mm"]):
            raise GateError("无法确定等距移动的驱动尺寸")
        configurations = win32.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, [target["configuration"]])
        if dimension.SetSystemValue3(abs(signed) * MM, 3, configurations) != 0:
            raise GateError("原生驱动尺寸拒绝修改，请检查或撤销")
        return self._direct_result(target, signed, feature)

    # -- feature tree -----------------------------------------------------
    def planes(self):
        """Return the first three reference planes, language independent."""
        planes, feat = [], self._method(self.doc, "FirstFeature").FirstFeature()
        while feat:
            self._method(feat, "GetNextFeature", "Select2")
            if feat.GetTypeName2 == "RefPlane":
                planes.append(feat)
            feat = feat.GetNextFeature()
        return planes

    def sketch_on(self, index: int = 1):
        """Start a sketch on plane 0=front, 1=top, 2=right."""
        self._invalidate()
        if self.doc.SketchManager.ActiveSketch is not None:
            raise GateError("A sketch is already being edited")
        planes = self.planes()
        if index < 0 or index >= len(planes):
            raise ValueError(f"plane {index} not found (have {len(planes)})")
        self.doc.ClearSelection2(True)
        if not planes[index].Select2(False, 0):
            raise RuntimeError("could not select plane")
        self._method(self.doc.SketchManager, "InsertSketch").InsertSketch(True)
        self._require_sketch()
        return self

    def _require_sketch(self):
        if self.doc.SketchManager.ActiveSketch is None:
            raise GateError("No sketch is being edited")

    def end_sketch(self):
        self._invalidate()
        self._require_sketch()
        self._method(self.doc.SketchManager, "InsertSketch").InsertSketch(True)
        if self.doc.SketchManager.ActiveSketch is not None:
            raise GateError("Could not exit sketch editing")
        return self

    # -- sketch primitives (millimetres) ----------------------------------
    def rect(self, x1, y1, x2, y2):
        self._invalidate()
        self._require_sketch()
        segments = self.doc.SketchManager.CreateCornerRectangle(x1 * MM, y1 * MM, 0.0, x2 * MM, y2 * MM, 0.0)
        if not segments:
            raise GateError("Rectangle creation returned no geometry")
        return self

    def circle(self, cx, cy, r):
        self._invalidate()
        self._require_sketch()
        if not math.isfinite(r) or r <= 0:
            raise ValueError("Radius must be finite and positive")
        if self.doc.SketchManager.CreateCircleByRadius(cx * MM, cy * MM, 0.0, r * MM) is None:
            raise GateError("Circle creation returned no geometry")
        return self

    def line(self, x1, y1, x2, y2):
        self._invalidate()
        self._require_sketch()
        if self.doc.SketchManager.CreateLine(x1 * MM, y1 * MM, 0.0, x2 * MM, y2 * MM, 0.0) is None:
            raise GateError("Line creation returned no geometry")
        return self

    def _dims(self, count_before):
        """Return the sketch dimensions added since ``count_before``."""
        sk = self.doc.SketchManager.ActiveSketch
        if sk is None:
            return []
        display = sk.GetSketchDisplayDimensions()
        return list(display or [])

    # -- features ---------------------------------------------------------
    def extrude(self, depth_mm: float, reverse: bool = False):
        self._invalidate()
        if not math.isfinite(depth_mm) or depth_mm <= 0:
            raise ValueError("Depth must be finite and positive")
        fm = self._method(self.doc.FeatureManager, "FeatureExtrusion3")
        feature = fm.FeatureExtrusion3(
            True, False, reverse,          # Sd (single ended), Flip, Dir
            END_BLIND, END_BLIND,          # T1, T2
            depth_mm * MM, 0.0,            # D1, D2
            False, False, False, False,    # Dchk1, Dchk2, Ddir1, Ddir2
            0.0, 0.0,                      # Dang1, Dang2
            False, False, False, False,    # OffsetReverse1/2, TranslateSurface1/2
            True, True, True,              # Merge, UseFeatScope, UseAutoSelect
            0.0, 0.0, False,               # T0, StartOffset, FlipStartOffset
        )
        if feature is None:
            raise GateError("Extrusion returned no feature; model remains unverified")
        return feature

    def cut(self, depth_mm: float | None = None, through_all: bool = True,
            flip: bool = False, dir_into_material: bool = True):
        """Cut direction depends on the sketch normal and material location."""
        self._invalidate()
        if not through_all and (depth_mm is None or not math.isfinite(depth_mm) or depth_mm <= 0):
            raise ValueError("Blind-cut depth must be finite and positive")
        fm = self._method(self.doc.FeatureManager, "FeatureCut")
        end_cond = END_THROUGH_ALL if through_all else END_BLIND
        feature = fm.FeatureCut(
            True, flip, dir_into_material,   # Sd, Flip, Dir
            end_cond, END_BLIND,             # T1, T2
            (depth_mm or 0.0) * MM, 0.0,     # D1, D2
            False, False, False, False,      # Dchk1, Dchk2, Ddir1, Ddir2
            0.0, 0.0,                        # Dang1, Dang2
            False, False,                    # OffsetReverse1, OffsetReverse2
            False, False,                    # TranslateSurface1, TranslateSurface2
            False, True, True,               # NormalCut, UseFeatScope, UseAutoSelect
        )
        if feature is None:
            raise GateError("Cut returned no feature; check the sketch and cutting direction")
        return feature

    # -- measurement ------------------------------------------------------
    def mass_props(self) -> dict:
        ext = self._ext()
        mp = ext.CreateMassProperty
        if callable(mp):          # pywin32 may expose it as a method or a property
            mp = mp()
        if mp is None or isinstance(mp, int):
            mp = ext.CreateMassProperty2
            if callable(mp):
                mp = mp()
        return {
            "volume_mm3": mp.Volume / MM ** 3,
            "area_mm2": mp.SurfaceArea / MM ** 2,
            "mass_kg": mp.Mass,
        }

    def bbox_mm(self) -> dict:
        box = self._method(self.doc, "GetPartBox").GetPartBox(True)
        if not box:
            return {}
        x1, y1, z1, x2, y2, z2 = box[:6]
        return {
            "dx": (x2 - x1) / MM,
            "dy": (y2 - y1) / MM,
            "dz": (z2 - z1) / MM,
            "min": [round(x1 / MM, 3), round(y1 / MM, 3), round(z1 / MM, 3)],
            "max": [round(x2 / MM, 3), round(y2 / MM, 3), round(z2 / MM, 3)],
        }

    def _feature_index(self, with_names=True):
        """One native walk collecting feature names and ids together."""
        doc = self._method(self.doc, "FirstFeature")
        names, ids, feat = [], [], doc.FirstFeature()
        while feat:
            self._method(feat, "GetNextFeature", "GetID")
            if with_names:
                names.append(f"{feat.Name} ({feat.GetTypeName2})")
            ids.append(feat.GetID())
            feat = feat.GetNextFeature()
        return names, ids

    def feature_tree(self) -> list[str]:
        return self._feature_index()[0]

    def _full_cylinder_span(self, face, origin, axis, start, end):
        edges = self._method(face, "GetEdges").GetEdges() or []
        if len(edges) != 2 or end <= start:
            return None
        rims = []
        for edge in edges:
            curve = self._method(edge, "GetCurve").GetCurve()
            if not self._method(curve, "IsCircle").IsCircle():
                return None
            params = self._method(edge, "GetCurveParams2").GetCurveParams2()
            if not params or len(params) < 8 or not abs(abs(params[7] - params[6]) - 2 * math.pi) < 1e-7:
                return None
            rims.append(sum((params[i] / MM - origin[i]) * axis[i] for i in range(3)))
        if all(abs(actual - expected) < 1e-5 for actual, expected in zip(sorted(rims), (start, end))):
            return True
        return None

    def snapshot(self, full=True):
        """Fresh native measurement. full=False skips mass/cylinder scans that the
        planar push-pull proof never reads; verify/done/measure keep full=True."""
        doc = self.doc
        document = self._identity()
        if document["type"] != 1:
            raise GateError("Verification currently supports part documents only")
        if doc.SketchManager.ActiveSketch is not None:
            raise GateError("Exit sketch editing before verification")
        if not self._method(self.app, "IsCommandEnabled").IsCommandEnabled(538):
            raise GateError("Finish or cancel the active SolidWorks command before verification")
        self._method(doc, "EditRebuild3", "GetUpdateStamp", "GetBodies2")
        if not doc.EditRebuild3():
            self._invalidate()
            raise GateError("Rebuild failed")
        stamp = doc.GetUpdateStamp()
        bodies = doc.GetBodies2(0, False) or []
        if not bodies:
            raise GateError("No solid bodies to verify")
        bounds = [[], []]
        cylinders = []
        for body in bodies:
            self._method(body, "GetExtremePoint", "GetFaces")
            for side, sign in enumerate((-1.0, 1.0)):
                point = []
                for axis in range(3):
                    direction = [0.0, 0.0, 0.0]
                    direction[axis] = sign
                    xyz = [win32.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_R8, 0.0) for _ in range(3)]
                    if not body.GetExtremePoint(*direction, *xyz):
                        raise GateError("Could not measure exact body bounds")
                    point.append(xyz[axis].value / MM)
                bounds[side].append(point)
            if not full:
                continue
            for face in body.GetFaces() or []:
                self._method(face, "GetSurface", "GetUVBounds")
                surface = face.GetSurface()
                self._method(surface, "IsCylinder", "Evaluate")
                if not surface.IsCylinder():
                    continue
                params = self._value(surface, "CylinderParams")
                origin = [p / MM for p in params[:3]]
                axis = list(params[3:6])
                norm = math.sqrt(sum(v * v for v in axis))
                if norm == 0:
                    raise GateError("Cylinder has no measurable axis")
                axis = [v / norm for v in axis]
                first = next(v for v in axis if abs(v) > 1e-12)
                axis = [v if first > 0 else -v for v in axis]
                u0, u1, v0, v1 = face.GetUVBounds()
                positions = []
                for v in (v0, v1):
                    point = surface.Evaluate(u0, v, 0, 0)
                    if point is None:
                        raise GateError("Could not measure cylinder extent")
                    positions.append(sum((point[i] / MM - origin[i]) * axis[i] for i in range(3)))
                start, end = sorted(positions)
                # UV bounds alone do not prove coverage of a trimmed cylindrical face.
                full_circle = None
                if abs(abs(u1 - u0) - 2 * math.pi) < 1e-7:
                    full_circle = self._full_cylinder_span(face, origin, axis, start, end)
                cylinders.append({
                    "diameter_mm": params[6] * 2 / MM,
                    "axis": axis,
                    "start_mm": [origin[i] + start * axis[i] for i in range(3)],
                    "end_mm": [origin[i] + end * axis[i] for i in range(3)],
                    "length_mm": end - start,
                    "full_circle": full_circle,
                    "surface_sense": bool(self._value(face, "FaceInSurfaceSense")),
                })
        low = [min(p[i] for p in bounds[0]) for i in range(3)]
        high = [max(p[i] for p in bounds[1]) for i in range(3)]
        cylinders.sort(key=lambda c: (*c["axis"], *c["start_mm"], *c["end_mm"], c["diameter_mm"]))
        names, ids = self._feature_index()
        snapshot = {
            "model_stamp": stamp,
            "configuration": doc.ConfigurationManager.ActiveConfiguration.Name,
            "rebuild_ok": True,
            "solid_count": len(bodies),
            "bbox_mm": {"dx": high[0] - low[0], "dy": high[1] - low[1], "dz": high[2] - low[2],
                        "min": low, "max": high},
            "features": names,
            "feature_ids": ids,
        }
        if full:
            snapshot.update(self.mass_props())
            snapshot["cylindrical_face_count"] = len(cylinders)
            snapshot["cylindrical_faces"] = cylinders
        if doc.GetUpdateStamp() != stamp or self._identity() != document:
            self._invalidate()
            raise GateError("Document changed during measurement; retry verification")
        return snapshot

    # -- persistence ------------------------------------------------------
    def save(self, path: str, fmt: int = 0, options: int = 1) -> int:
        previous = self._identity()
        self._invalidate()
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        code = self._method(self.doc, "SaveAs3").SaveAs3(os.path.abspath(path), fmt, options)
        if code == 0:
            self._gate.rebind(previous, self._identity())
        return code

    def export(self, path: str) -> int:
        """Save-as with the extension deciding the format (e.g. .step, .stl, .dxf)."""
        return self.save(path, 0, 1)

    def save_bmp(self, path: str, width: int = 1600, height: int = 1000) -> bool:
        """Graphics-area snapshot straight from SolidWorks (no screen scraping)."""
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        return bool(self._method(self.doc, "SaveBMP").SaveBMP(os.path.abspath(path), width, height))

    # -- view -------------------------------------------------------------
    def iso(self):
        self._method(self.doc, "ShowNamedView2", "ViewZoomtofit2")
        try:
            self.doc.ShowNamedView2("*Isometric", VIEW_ISO)
        except Exception:  # noqa: BLE001
            pass
        self.doc.ViewZoomtofit2()
        return self

    def rebuild(self):
        self._invalidate()
        if not self._method(self.doc, "EditRebuild3").EditRebuild3():
            raise GateError("Rebuild failed")
        return self
