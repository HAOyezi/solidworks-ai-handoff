"""Cylinder-boundary evidence tests without launching SolidWorks."""

import math
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from contextlib import nullcontext

from pen_worker import PenSession

from swapi import SolidWorks
from swgate import GateError
from pen_panel import PenPanel


def rim(y, span=2 * math.pi, circular=True):
    params = [0.003, y / 1000, 0, 0.003, y / 1000, 0, 0, span]
    return SimpleNamespace(
        GetCurve=lambda: SimpleNamespace(IsCircle=lambda: circular),
        GetCurveParams2=lambda: params,
    )


class CylinderEvidenceTests(unittest.TestCase):
    def measure(self, edges):
        sw = SolidWorks.__new__(SolidWorks)
        face = SimpleNamespace(GetEdges=lambda: edges)
        return sw._full_cylinder_span(face, [0, 0, 0], [0, 1, 0], 0, 8)

    def test_two_complete_circular_rims_prove_full_span(self):
        self.assertIs(self.measure([rim(8), rim(0)]), True)

    def test_reversed_curve_parameter_direction_is_supported(self):
        self.assertIs(self.measure([rim(0, -2 * math.pi), rim(8)]), True)

    def test_helical_boundaries_are_not_circular_coverage(self):
        self.assertIsNone(self.measure([rim(0, circular=False), rim(8, circular=False)]))

    def test_partial_circular_arcs_are_unverified(self):
        self.assertIsNone(self.measure([rim(0, math.pi), rim(8)]))

    def test_extra_trim_edges_are_unverified(self):
        self.assertIsNone(self.measure([rim(0), rim(8), rim(4)]))

    def test_missing_boundaries_are_unverified(self):
        for edges in (None, [], [rim(0)]):
            with self.subTest(edges=edges):
                self.assertIsNone(self.measure(edges))

    def test_rims_must_match_both_axial_ends(self):
        self.assertIsNone(self.measure([rim(0), rim(0)]))
        self.assertIsNone(self.measure([rim(1), rim(8)]))

    def test_nonfinite_edge_parameters_are_unverified(self):
        for span in (float("nan"), float("inf"), -float("inf")):
            with self.subTest(span=span):
                self.assertIsNone(self.measure([rim(0, span), rim(8)]))
        self.assertIsNone(self.measure([rim(float("nan")), rim(8)]))


class SelectedFaceTests(unittest.TestCase):
    def setUp(self):
        self.face = SimpleNamespace(
            GetSurface=lambda: SimpleNamespace(IsPlane=lambda: True),
            GetBody=lambda: SimpleNamespace(GetType=0),
            Normal=[0, 1, 0], GetArea=lambda: 0.00008,
        )
        self.selection = SimpleNamespace(
            GetSelectedObjectCount2=lambda mark: 1,
            GetSelectedObjectType3=lambda index, mark: 2,
            GetSelectedObject6=lambda index, mark: self.face,
        )
        self.document = SimpleNamespace(
            SketchManager=SimpleNamespace(ActiveSketch=None),
            SelectionManager=self.selection,
        )
        self.sw = SolidWorks.__new__(SolidWorks)
        self.sw._app = SimpleNamespace(ActiveDoc=self.document)
        self.sw._doc = self.document
        self.document._oleobj_ = object()
        self.sw._identity = Mock(return_value={"type": 1})
        self.sw.title = Mock(return_value="Test plate")

    def test_selected_solid_plane_has_measured_info(self):
        info = self.sw.selected_face_info()
        self.assertEqual(info["normal"], [0, 1, 0])
        self.assertAlmostEqual(info["area_mm2"], 80)

    def test_assembly_is_rejected(self):
        self.sw._identity.return_value = {"type": 2}
        with self.assertRaises(GateError):
            self.sw.selected_planar_face()

    def test_active_sketch_is_rejected(self):
        self.document.SketchManager.ActiveSketch = object()
        with self.assertRaises(GateError):
            self.sw.selected_planar_face()

    def test_empty_or_multiple_selection_is_rejected(self):
        for count in (0, 2):
            self.selection.GetSelectedObjectCount2 = lambda mark: count
            with self.subTest(count=count), self.assertRaises(GateError):
                self.sw.selected_planar_face()

    def test_edge_selection_is_rejected(self):
        self.selection.GetSelectedObjectType3 = lambda index, mark: 1
        with self.assertRaises(GateError):
            self.sw.selected_planar_face()

    def test_curved_face_is_rejected(self):
        self.face.GetSurface = lambda: SimpleNamespace(IsPlane=lambda: False)
        with self.assertRaises(GateError):
            self.sw.selected_planar_face()

    def test_sheet_body_is_rejected(self):
        self.face.GetBody = lambda: SimpleNamespace(GetType=1)
        with self.assertRaises(GateError):
            self.sw.selected_planar_face()

    def test_native_launch_invalidates_before_starting_without_completing(self):
        self.sw._app.IsCommandEnabled = Mock(return_value=True)
        self.sw._invalidate = Mock()
        self.sw._app.RunCommand = Mock(side_effect=lambda *args: self.sw._invalidate.called)
        result = self.sw.begin_face_move()
        self.sw._app.RunCommand.assert_called_once_with(538, "")
        self.assertEqual(result["status"], "EDITING")
        self.assertIs(result["completed"], False)

    def test_unavailable_command_does_not_start(self):
        self.sw._app.IsCommandEnabled = Mock(return_value=False)
        self.sw._app.RunCommand = Mock()
        self.sw._invalidate = Mock()
        with self.assertRaises(GateError):
            self.sw.begin_face_move()
        self.sw._app.RunCommand.assert_not_called()

    def test_native_launch_failure_never_claims_success(self):
        self.sw._app.IsCommandEnabled = Mock(return_value=True)
        self.sw._app.RunCommand = Mock(return_value=False)
        self.sw._invalidate = Mock()
        with self.assertRaises(GateError):
            self.sw.begin_face_move()
        self.sw._invalidate.assert_called_once()


class NumericFaceMoveTests(unittest.TestCase):
    def setUp(self):
        self.sw = SolidWorks.__new__(SolidWorks)
        self.document = SimpleNamespace(
            _oleobj_=object(), GetUpdateStamp=lambda: 4,
            ConfigurationManager=SimpleNamespace(ActiveConfiguration=SimpleNamespace(Name="Default")),
        )
        self.sw._doc = self.document
        self.sw._app = SimpleNamespace(ActiveDoc=self.document)
        self.sw._identity = Mock(return_value={"type": 1, "path": "test"})
        self.data = SimpleNamespace(MoveType=0, Distance=0.002, ReverseDirection=False)
        self.dimension = SimpleNamespace(SystemValue=0.002, SetSystemValue3=Mock(return_value=0))
        self.feature = SimpleNamespace(GetID=lambda: 7, GetDefinition=lambda: self.data,
                                       Parameter=lambda name: self.dimension, GetErrorCode2=lambda warning: 0)
        self.sw._last_face_move = Mock(return_value=self.feature)
        self.sw._invalidate = Mock()
        self.target = {"document": self.sw._identity(), "configuration": "Default", "model_stamp": 4,
                       "feature_id": 7, "direction": 1, "mode": 0, "distance_mm": 2,
                       "reverse": False, "vector_m": None}
        self.snapshot = {"solid_count": 1, "features": ["MoveFace1"], "model_stamp": 4,
                         "configuration": "Default"}
        self.sw.snapshot = Mock(return_value=self.snapshot)
        self.sw._measured_face_move = Mock(return_value=3)

    def test_invalid_distance_never_reaches_cad(self):
        for distance in (0, -1, math.inf, math.nan, True, 5e-324, 1e-7):
            with self.subTest(distance=distance), self.assertRaises(GateError):
                self.sw.set_face_move_distance(self.target, distance)
        self.sw._last_face_move.assert_not_called()
        self.dimension.SetSystemValue3.assert_not_called()

    def test_changed_identity_configuration_stamp_or_feature_is_rejected(self):
        for key, value in (("document", {"path": "other"}), ("configuration", "Other"),
                           ("model_stamp", 99), ("feature_id", 99)):
            with self.subTest(key=key), self.assertRaises(GateError):
                self.sw.set_face_move_distance({**self.target, key: value}, 3)
        self.dimension.SetSystemValue3.assert_not_called()

    def test_rebuild_stamp_change_is_rejected_before_write(self):
        self.sw.snapshot.return_value = {**self.snapshot, "model_stamp": 6}
        with self.assertRaisesRegex(GateError, "重建后"):
            self.sw.set_face_move_distance(self.target, 3)
        self.dimension.SetSystemValue3.assert_not_called()

    def test_large_finite_input_never_sends_nan_triad_components(self):
        self.data.MoveType = 1
        self.data.EndCondition = 0
        self.data.TriadTranslationParameters = (0, -0.0005, 0)
        self.data.AccessSelections = Mock(return_value=True)
        self.data.ReleaseSelectionAccess = Mock()
        self.feature.ModifyDefinition = Mock(return_value=False)
        target = {**self.target, "mode": 1, "distance_mm": 0.5, "vector_m": [0, -0.0005, 0]}
        with self.assertRaises(GateError):
            self.sw.set_face_move_distance(target, 1e308)
        vector = self.data.TriadTranslationParameters.value
        self.assertTrue(all(map(math.isfinite, vector)))
        self.assertEqual(vector[0], 0)
        self.assertLess(vector[1], 0)
        self.data.ReleaseSelectionAccess.assert_called_once()

    def test_parameter_drift_is_rejected_before_write(self):
        self.data.Distance = 0.004
        with self.assertRaises(GateError):
            self.sw.set_face_move_distance(self.target, 3)
        self.dimension.SetSystemValue3.assert_not_called()

    def test_silent_geometry_failure_revokes_proof(self):
        self.sw._measured_face_move.return_value = 2
        with self.assertRaisesRegex(GateError, "几何"):
            self.sw.set_face_move_distance(self.target, 3)
        self.sw._invalidate.assert_called_once()
        self.dimension.SetSystemValue3.assert_called_once()
        value, scope, configurations = self.dimension.SetSystemValue3.call_args.args
        self.assertEqual((value, scope), (0.003, 3))
        self.assertEqual(list(configurations.value), ["Default"])

    def test_dimension_error_cannot_report_success(self):
        self.dimension.SetSystemValue3.return_value = 1
        with self.assertRaisesRegex(GateError, "拒绝修改"):
            self.sw.set_face_move_distance(self.target, 3)
        self.sw._invalidate.assert_called_once()

    def test_signed_triad_uses_net_magnitude(self):
        self.data.MoveType = 1
        self.data.EndCondition = 0
        self.data.TriadTranslationParameters = (0, -0.003, -0.004)
        parameters = self.sw._face_move_parameters(self.data)
        self.assertEqual(parameters["distance_mm"], 5)
        self.assertEqual(parameters["vector_m"], [0, -0.003, -0.004])

    def test_rotation_up_to_and_zero_direction_are_rejected(self):
        for mode, end, vector in ((2, 0, (0, 1, 0)), (1, 4, (0, 1, 0)),
                                  (1, 0, (0, 0, 0)), (1, 0, (0, math.nan, 0))):
            self.data.MoveType, self.data.EndCondition = mode, end
            self.data.TriadTranslationParameters = vector
            with self.subTest(mode=mode, end=end, vector=vector), self.assertRaises(GateError):
                self.sw._face_move_parameters(self.data)


class DirectFaceOffsetTests(unittest.TestCase):
    """Mock native parameters and geometry independently, including silent API failures."""

    def setUp(self):
        self.sw = SolidWorks.__new__(SolidWorks)
        self.stamp, self.base, self.geometry = 4, 10.0, 0.0
        self.rollback, self.actual_reverse = False, False
        self.ids, self.features, self.solids = [1], ["Boss1 (Boss)"], 1
        self.reference = b"face"
        self.surface = SimpleNamespace(IsPlane=lambda: True, PlaneParams=lambda: [
            0, 1, 0, 0, (self.base + (0 if self.rollback else self.geometry)) / 1000, 0])
        self.face = SimpleNamespace(
            GetSurface=lambda: self.surface, GetBody=lambda: SimpleNamespace(GetType=0),
            Normal=[0, 1, 0], GetEdges=Mock(return_value=[]), Select4=Mock(return_value=True))
        self.selection_data = SimpleNamespace(Mark=0)
        self.selection = SimpleNamespace(
            GetSelectedObjectCount2=Mock(return_value=1), GetSelectedObjectType3=lambda *args: 2,
            GetSelectedObject6=lambda *args: self.face,
            CreateSelectData=lambda: self.selection_data)
        self.document = SimpleNamespace(
            _oleobj_=object(), SelectionManager=self.selection,
            SketchManager=SimpleNamespace(ActiveSketch=None),
            ConfigurationManager=SimpleNamespace(ActiveConfiguration=SimpleNamespace(Name="Default")),
            GetUpdateStamp=lambda: self.stamp, ClearSelection2=Mock(),
            Extension=SimpleNamespace(
                GetPersistReference3=Mock(side_effect=lambda face: self.reference),
                GetObjectByPersistReference3=lambda ref, error: self.face if bytes(ref.value) == b"face" else None),
            FeatureManager=SimpleNamespace(InsertMoveFace3=Mock(side_effect=self.insert)))
        self.sw._doc = self.document
        self.sw._app = SimpleNamespace(ActiveDoc=self.document)
        self.sw._identity = Mock(return_value={"type": 1, "title": "Plate", "path": "plate.sldprt"})
        self.sw._invalidate = Mock()
        self.data = SimpleNamespace(MoveType=0, Distance=0.002, ReverseDirection=False, Faces=[self.face],
                                    AccessSelections=Mock(side_effect=self.access),
                                    ReleaseSelectionAccess=Mock(side_effect=self.release))
        self.dimension = SimpleNamespace(SystemValue=0.002, SetSystemValue3=Mock(side_effect=self.set_distance))
        self.feature = SimpleNamespace(
            Name="MoveFace1", GetTypeName2=lambda: "MoveFace", GetID=Mock(return_value=7),
            GetDefinition=lambda: self.data, Parameter=Mock(return_value=self.dimension),
            GetErrorCode2=Mock(return_value=0), ModifyDefinition=Mock(side_effect=self.modify))
        self.sw._last_face_move = Mock(return_value=self.feature)
        self.sw.face_move_marker = Mock(side_effect=lambda: {
            "document": self.sw._identity(), "configuration": "Default", "feature_ids": list(self.ids)})
        self.sw.snapshot = Mock(side_effect=self.snapshot)

    def expected(self):
        return {"title": "Plate", "path": "plate.sldprt", "configuration": "Default",
                "model_stamp": self.stamp, "face_reference": "ZmFjZQ=="}

    def snapshot(self, *args, **kwargs):
        self.assertFalse(self.rollback)
        return {"model_stamp": self.stamp, "configuration": "Default", "features": list(self.features),
                "feature_ids": list(self.ids),
                "solid_count": self.solids, "bbox_mm": {"dx": 10, "dy": 20 + self.geometry, "dz": 8}}

    def insert(self, mode, reverse, angle, distance, *args):
        self.assertTrue(self.sw._invalidate.called)
        self.assertEqual(self.selection_data.Mark, 1)
        self.ids.append(7)
        self.features.append("MoveFace1 (MoveFace)")
        self.data.ReverseDirection = self.actual_reverse = reverse
        self.set_distance(distance, 3, None)
        return self.feature

    def access(self, document, null):
        self.assertIs(document, self.document)
        self.assertIsNone(null.value)
        self.assertTrue(self.sw._invalidate.called)
        self.rollback = True
        return True

    def release(self):
        self.rollback = False

    def modify(self, data, document, null):
        self.assertTrue(self.rollback)
        self.assertIs(document, self.document)
        self.assertIsNone(null.value)
        self.actual_reverse = data.ReverseDirection
        self.rollback = False
        self.geometry = (-1 if self.actual_reverse else 1) * self.dimension.SystemValue * 1000
        self.stamp += 1
        return True

    def set_distance(self, value, scope, configurations):
        self.assertTrue(self.sw._invalidate.called)
        self.assertGreater(value, 0)
        self.data.Distance = self.dimension.SystemValue = value
        self.geometry = (-1 if self.actual_reverse else 1) * value * 1000
        self.stamp += 1
        return 0

    def created(self, signed=2):
        target = self.sw.direct_create(signed, self.expected())["target"]
        for mock in (self.data.AccessSelections, self.data.ReleaseSelectionAccess,
                     self.dimension.SetSystemValue3, self.sw._invalidate):
            mock.reset_mock()
        return target

    def assert_no_write(self):
        self.dimension.SetSystemValue3.assert_not_called()
        self.feature.ModifyDefinition.assert_not_called()

    def test_create_both_signs_marks_one_face_and_verifies_original_plane(self):
        for signed in (2, -2):
            with self.subTest(signed=signed):
                self.setUp()
                result = self.sw.direct_create(signed, self.expected())
                self.document.FeatureManager.InsertMoveFace3.assert_called_once_with(
                    0, signed < 0, 0.0, 0.002, None, None, 0, 0)
                self.face.Select4.assert_called_once_with(False, self.selection_data)
                self.assertFalse(result["completed"])
                self.assertEqual(result["signed_distance_mm"], signed)
                self.assertEqual(result["target"]["distance_mm"], 2)
                self.assertEqual(result["target"]["direction"], 1 if signed > 0 else -1)
                self.assertEqual(result["target"]["base_position_mm"], 10)
                self.assertEqual(result["target"]["original_face_reference"], b"face")
                self.assertEqual(result["snapshot"]["solid_count"], 1)
                self.assertEqual(result["target"]["feature_ids"], [1, 7])

    def test_invalid_signed_distances_rejected_before_any_cad_access(self):
        for value in (None, "3", True, 0, 1e-6, -1e-6, 1e-7, -1e-7,
                      math.nan, math.inf, -math.inf, 1e6 + 1, -1e308, 10 ** 400):
            with self.subTest(value=value):
                for action in (lambda: self.sw.direct_create(value, self.expected()),
                               lambda: self.sw.direct_apply(None, value, self.expected())):
                    with self.assertRaises(GateError):
                        action()
        self.selection.GetSelectedObjectCount2.assert_not_called()
        self.sw.snapshot.assert_not_called()
        self.document.FeatureManager.InsertMoveFace3.assert_not_called()
        self.assert_no_write()

    def test_create_context_required_and_exact_before_rebuild_or_mutation(self):
        expected = self.expected()
        invalid = [None, [], {}, {**expected, "extra": True}, {**expected, "model_stamp": True}]
        invalid += [{**expected, key: value} for key, value in (
            ("title", "Other"), ("path", "other.sldprt"), ("configuration", "Other"),
            ("model_stamp", 99), ("face_reference", "b3RoZXI="))]
        invalid += [{key: value for key, value in expected.items() if key != field} for field in expected]
        for context in invalid:
            with self.subTest(context=context), self.assertRaises(GateError):
                self.sw.direct_create(2, context)
        self.sw.snapshot.assert_not_called()
        self.document.ClearSelection2.assert_not_called()
        self.document.FeatureManager.InsertMoveFace3.assert_not_called()
        self.sw._invalidate.assert_not_called()

    def test_create_rejects_curved_sheet_and_sketch_faces(self):
        for invalid in ("curved", "sheet", "sketch"):
            with self.subTest(invalid=invalid):
                self.setUp()
                if invalid == "curved":
                    self.surface.IsPlane = lambda: False
                elif invalid == "sheet":
                    self.face.GetBody = lambda: SimpleNamespace(GetType=1)
                else:
                    self.document.SketchManager.ActiveSketch = object()
                with self.assertRaises(GateError):
                    self.sw.direct_create(2, self.expected())
                self.document.FeatureManager.InsertMoveFace3.assert_not_called()
                self.sw.snapshot.assert_not_called()

    def test_create_accepts_planar_face_with_circular_hole_edges(self):
        self.face.GetEdges.return_value = [rim(0)]
        result = self.sw.direct_create(2, self.expected())
        self.assertEqual(result["signed_distance_mm"], 2)

    def test_create_resolves_face_by_reference_when_selection_cleared(self):
        self.selection.GetSelectedObjectCount2.return_value = 0
        result = self.sw.direct_create(2, self.expected())
        self.assertEqual(result["signed_distance_mm"], 2)

    def test_create_rebuild_stamp_drift_rejects_before_insert(self):
        expected = self.expected()
        def rebuild(*args, **kwargs):
            self.stamp += 1
            return self.snapshot()
        self.sw.snapshot.side_effect = rebuild
        with self.assertRaises(GateError):
            self.sw.direct_create(2, expected)
        self.document.FeatureManager.InsertMoveFace3.assert_not_called()

    def test_impossible_offset_cannot_report_success(self):
        self.document.FeatureManager.InsertMoveFace3.side_effect = None
        self.document.FeatureManager.InsertMoveFace3.return_value = None
        with self.assertRaisesRegex(GateError, "未生成"):
            self.sw.direct_create(-50, self.expected())
        self.sw._invalidate.assert_called_once()
        self.sw._last_face_move.assert_not_called()

    def test_create_silent_or_wrong_sign_geometry_cannot_report_success(self):
        for signed, geometry in ((2, 0), (-2, 2), (2e-6, 0)):
            with self.subTest(signed=signed, geometry=geometry):
                self.setUp()
                def insert(*args):
                    feature = self.insert(*args)
                    self.geometry = geometry
                    return feature
                self.document.FeatureManager.InsertMoveFace3.side_effect = insert
                with self.assertRaises(GateError):
                    self.sw.direct_create(signed, self.expected())

    def test_create_checks_solid_count_and_exactly_one_added_feature(self):
        for drift in ("solid", "feature", "id"):
            with self.subTest(drift=drift):
                self.setUp()
                def insert(*args):
                    feature = self.insert(*args)
                    if drift == "solid":
                        self.solids = 2
                    elif drift == "feature":
                        self.features.append("Unexpected (MoveFace)")
                    else:
                        self.ids.append(8)
                    return feature
                self.document.FeatureManager.InsertMoveFace3.side_effect = insert
                with self.assertRaisesRegex(GateError, "结构"):
                    self.sw.direct_create(2, self.expected())

    def test_apply_reuses_one_feature_for_total_signed_offsets(self):
        target = self.created()
        for signed in (3, -1.5, -4, 2):
            with self.subTest(signed=signed):
                result = self.sw.direct_apply(target, signed, self.expected())
                target = result["target"]
                self.assertEqual(target["feature_id"], 7)
                self.assertEqual(target["distance_mm"], abs(signed))
                self.assertEqual(target["direction"], 1 if signed > 0 else -1)
                self.assertEqual(target["reverse"], signed < 0)
                self.assertEqual(target["base_position_mm"], 10)
                self.assertEqual(target["model_stamp"], self.stamp)
                self.assertAlmostEqual(result["signed_distance_mm"], signed)
                self.assertFalse(result["completed"])
        self.document.FeatureManager.InsertMoveFace3.assert_called_once()
        self.assertEqual(self.feature.ModifyDefinition.call_count, 2)
        self.assertEqual(self.dimension.SetSystemValue3.call_count, 4)
        for call in self.dimension.SetSystemValue3.call_args_list:
            self.assertGreater(call.args[0], 0)
            self.assertEqual(call.args[1], 3)
            self.assertEqual(list(call.args[2].value), ["Default"])

    def test_apply_validates_every_expected_context_before_mutation(self):
        target = self.created()
        expected = self.expected()
        invalid = [None, {}, {**expected, "extra": 1}]
        invalid += [{**expected, key: value} for key, value in (
            ("title", "Other"), ("path", "other.sldprt"), ("configuration", "Other"),
            ("model_stamp", 99), ("face_reference", "b3RoZXI="))]
        for context in invalid:
            with self.subTest(context=context), self.assertRaises(GateError):
                self.sw.direct_apply(target, -3, context)
        self.assert_no_write()
        self.data.AccessSelections.assert_not_called()

    def test_apply_rejects_matching_expected_but_different_target_face(self):
        target = self.created()
        self.reference = b"other"
        with self.assertRaises(GateError):
            self.sw.direct_apply(target, -3, {**self.expected(), "face_reference": "b3RoZXI="})
        self.assert_no_write()

    def test_apply_rejects_stale_identity_stamp_features_and_parameters(self):
        for key, value in (("document", {}), ("configuration", "Other"), ("model_stamp", 99),
                           ("feature_id", 99), ("features", []), ("feature_ids", []), ("solid_count", 2),
                           ("mode", 1), ("reverse", True), ("distance_mm", 4), ("direct", False)):
            with self.subTest(key=key):
                self.setUp()
                target = self.created()
                with self.assertRaises(GateError):
                    self.sw.direct_apply({**target, key: value}, -3, self.expected())
                self.assert_no_write()
                self.data.AccessSelections.assert_not_called()

    def test_apply_rejects_rebuild_drift_before_definition_access(self):
        target = self.created()
        def rebuild(*args, **kwargs):
            self.stamp += 1
            return self.snapshot()
        self.sw.snapshot.side_effect = rebuild
        with self.assertRaisesRegex(GateError, "重建后"):
            self.sw.direct_apply(target, -3, self.expected())
        self.assert_no_write()
        self.data.AccessSelections.assert_not_called()

    def test_apply_validates_original_single_plane_before_writing(self):
        for invalid in ("empty", "multiple", "curved", "position"):
            with self.subTest(invalid=invalid):
                self.setUp()
                target = self.created()
                def access(document, null):
                    result = self.access(document, null)
                    if invalid == "empty":
                        self.data.Faces = []
                    elif invalid == "multiple":
                        self.data.Faces = [self.face, self.face]
                    elif invalid == "curved":
                        self.surface.IsPlane = lambda: False
                    else:
                        self.base += 5
                    return result
                self.data.AccessSelections.side_effect = access
                with self.assertRaises(GateError):
                    self.sw.direct_apply(target, -3, self.expected())
                self.assert_no_write()
                self.data.ReleaseSelectionAccess.assert_called_once()

    def test_apply_silent_dimension_or_direction_failure_is_detected_by_geometry(self):
        for silent in ("dimension", "direction"):
            with self.subTest(silent=silent):
                self.setUp()
                target = self.created()
                if silent == "dimension":
                    def ignored(value, scope, configurations):
                        self.data.Distance = self.dimension.SystemValue = value
                        return 0
                    self.dimension.SetSystemValue3.side_effect = ignored
                else:
                    def ignored(data, document, null):
                        self.rollback = False
                        return True
                    self.feature.ModifyDefinition.side_effect = ignored
                with self.assertRaisesRegex(GateError, "几何"):
                    self.sw.direct_apply(target, -3, self.expected())
                self.sw._invalidate.assert_called_once()
                self.document.FeatureManager.InsertMoveFace3.assert_called_once()

    def test_apply_native_errors_never_report_success(self):
        for failure in ("access", "modify", "dimension", "warning"):
            with self.subTest(failure=failure):
                self.setUp()
                target = self.created()
                if failure == "access":
                    self.data.AccessSelections.side_effect = None
                    self.data.AccessSelections.return_value = False
                elif failure == "modify":
                    self.feature.ModifyDefinition.side_effect = None
                    self.feature.ModifyDefinition.return_value = False
                elif failure == "dimension":
                    self.dimension.SetSystemValue3.side_effect = None
                    self.dimension.SetSystemValue3.return_value = 1
                else:
                    def warning(value):
                        value.value = True
                        return 0
                    self.feature.GetErrorCode2.side_effect = warning
                with self.assertRaises(GateError):
                    self.sw.direct_apply(target, -3, self.expected())
                if failure == "modify":
                    self.data.ReleaseSelectionAccess.assert_called_once()
                    self.dimension.SetSystemValue3.assert_not_called()


class NumericPanelTests(unittest.TestCase):
    def setUp(self):
        self.panel = PenPanel.__new__(PenPanel)
        self.target = {"feature_name": "MoveFace1", "distance_mm": 3}
        self.panel.move_target = self.target
        self.panel.distance = Mock()
        self.panel.status = Mock()
        self.sw = Mock()
        self.panel.run = lambda action: action(self.sw)

    def test_invalid_input_keeps_target_without_modifying_cad(self):
        for value in ("", "abc", "2mm", "nan", "inf", "-3", "0"):
            self.panel.distance.get.return_value = value
            with self.subTest(value=value), self.assertRaises(GateError):
                self.panel.apply_distance()
            self.assertIs(self.panel.move_target, self.target)
        self.sw.set_face_move_distance.assert_not_called()

    def test_apply_replaces_distance_and_refreshes_evidence(self):
        self.panel.distance.get.return_value = " 2.5 "
        new_target = {"distance_mm": 2.5}
        self.sw.set_face_move_distance.return_value = {
            "target": new_target, "measured_distance_mm": 2.5,
            "snapshot": {"bbox_mm": {"dx": 10, "dy": 6.5, "dz": 8}},
        }
        self.panel.apply_distance()
        self.sw.set_face_move_distance.assert_called_once_with(self.target, 2.5)
        self.assertIs(self.panel.move_target, new_target)
        self.panel.distance.set.assert_called_once_with("2.5")

    def test_failed_cad_write_discards_target(self):
        self.panel.distance.get.return_value = "2"
        self.sw.set_face_move_distance.side_effect = GateError("rebuild failed")
        with self.assertRaises(GateError):
            self.panel.apply_distance()
        self.assertIsNone(self.panel.move_target)

    def test_no_target_cannot_apply(self):
        self.panel.move_target = None
        with self.assertRaises(GateError):
            self.panel.apply_distance()
        self.sw.set_face_move_distance.assert_not_called()


class PenWorkerTests(unittest.TestCase):
    def setUp(self):
        self.session = PenSession(123)
        self.sw = Mock()
        self.sw._process_id = 123
        self.session.sw = self.sw
        lock = patch("pen_worker.command_lock", return_value=nullcontext())
        lock.start()
        self.addCleanup(lock.stop)

    def configure_expected_context(self):
        expected = {"title": "支架", "path": r"c:\模型\支架.sldprt", "configuration": "默认",
                    "model_stamp": 4, "face_reference": "ZmFjZQ=="}
        self.sw._identity.return_value = {"title": expected["title"], "path": expected["path"]}
        self.sw.doc.ConfigurationManager.ActiveConfiguration.Name = expected["configuration"]
        self.sw._method.return_value.GetUpdateStamp.return_value = expected["model_stamp"]
        self.sw.doc.Extension.GetPersistReference3.return_value = b"face"
        return expected

    def test_prepare_records_matching_chinese_context_without_launching(self):
        expected = self.configure_expected_context()
        self.session.target = {"distance_mm": 2}
        self.session.session = {"old": True}
        marker = self.sw.face_move_marker.return_value

        def invalidate():
            self.assertIsNone(self.session.target)
            self.assertIsNone(self.session.session)
            self.sw.face_move_marker.assert_called_once_with()
            self.sw.doc.Extension.GetPersistReference3.assert_called_once_with(
                self.sw.selected_planar_face.return_value)

        self.sw._invalidate.side_effect = invalidate
        response = self.session.respond({"command": "prepare", "expected": expected, "discard_target": True})
        self.assertTrue(response["ok"])
        self.assertFalse(response["completed"])
        self.assertFalse(response["can_apply"])
        self.assertEqual(set(response), {"ok", "completed", "can_apply", "message"})
        self.assertIn("准备就绪", response["message"])
        self.assertNotIn("已打开", response["message"])
        self.assertIs(self.session.session, marker)
        self.sw.selected_planar_face.assert_called_once_with()
        self.sw._invalidate.assert_called_once_with()
        self.sw.begin_face_move.assert_not_called()

        target = {"feature_name": "移动面1", "direction": 1, "distance_mm": 3}
        self.sw.read_face_move_distance.return_value = target
        response = self.session.respond({"command": "read_new"})
        self.assertTrue(response["ok"])
        self.assertTrue(response["can_apply"])
        self.assertFalse(response["completed"])
        self.assertIs(self.session.target, target)
        self.sw.read_face_move_distance.assert_called_once_with(marker)

    def test_rejected_prepare_clears_previous_target_and_session(self):
        expected = self.configure_expected_context()
        invalid = [None, [], {**expected, "extra": True},
                   {key: value for key, value in expected.items() if key != "face_reference"}]
        invalid += [{**expected, key: value} for key, value in (
            ("title", "其他"), ("path", r"c:\模型\其他.sldprt"), ("configuration", "其他"),
            ("model_stamp", 9), ("face_reference", "b3RoZXI="))]
        for context in invalid:
            with self.subTest(expected=context):
                self.session.target = {"distance_mm": 2}
                self.session.session = {"old": True}
                response = self.session.respond({"command": "prepare", "expected": context})
                self.assertFalse(response["ok"])
                self.assertFalse(response["completed"])
                self.assertFalse(response["can_apply"])
                self.assertIsNone(self.session.target)
                self.assertIsNone(self.session.session)
        self.sw._invalidate.assert_not_called()
        self.sw.begin_face_move.assert_not_called()

    def test_failed_prepare_validation_marker_or_invalidation_cannot_keep_session(self):
        expected = self.configure_expected_context()
        for name in ("selected_planar_face", "face_move_marker", "_invalidate"):
            with self.subTest(method=name):
                self.session.target = {"distance_mm": 2}
                self.session.session = {"old": True}
                method = getattr(self.sw, name)
                method.side_effect = GateError("prepare failed")
                response = self.session.respond({"command": "prepare", "expected": expected})
                method.side_effect = None
                self.assertFalse(response["ok"])
                self.assertFalse(response["completed"])
                self.assertFalse(response["can_apply"])
                self.assertIsNone(self.session.target)
                self.assertIsNone(self.session.session)
                response = self.session.respond({"command": "read_new"})
                self.assertFalse(response["ok"])
                self.assertFalse(response["completed"])
                self.assertFalse(response["can_apply"])
        self.sw.begin_face_move.assert_not_called()
        self.sw.read_face_move_distance.assert_not_called()

    def test_check_discards_target_and_session_only_for_boolean_true(self):
        expected = self.configure_expected_context()
        self.sw.snapshot.return_value = {
            "configuration": expected["configuration"], "model_stamp": 4, "volume_mm3": 320,
            "bbox_mm": {"dx": 10, "dy": 4, "dz": 8},
        }
        self.sw.verify.return_value = {"ok": True}
        for flags in ({}, {"discard_target": False}, {"discard_target": None},
                      {"discard_target": 1}, {"discard_target": "true"}, {"discard_target": True}):
            with self.subTest(flags=flags):
                target, marker = {"distance_mm": 2}, {"old": True}
                self.session.target, self.session.session = target, marker
                response = self.session.respond({"command": "check", **flags})
                discarded = flags.get("discard_target") is True
                self.assertTrue(response["ok"])
                self.assertFalse(response["completed"])
                self.assertIs(response["can_apply"], not discarded)
                self.assertIs(self.session.target, None if discarded else target)
                self.assertIs(self.session.session, None if discarded else marker)
        response = self.session.respond({"command": "read_new"})
        self.assertFalse(response["ok"])
        self.assertFalse(response["completed"])
        self.assertFalse(response["can_apply"])
        self.sw.read_face_move_distance.assert_not_called()

    def test_discard_target_survives_rejected_and_failed_requests(self):
        expected = self.configure_expected_context()
        self.sw.snapshot.side_effect = GateError("measurement failed")
        for request in ({"command": "unknown"}, {"command": "apply", "distance_mm": math.nan},
                        {"command": "prepare", "expected": {**expected, "model_stamp": 9}},
                        {"command": "check"}, {"command": "read_new"}):
            with self.subTest(request=request):
                self.session.target = {"distance_mm": 2}
                self.session.session = {"old": True}
                response = self.session.respond({**request, "discard_target": True})
                self.assertFalse(response["ok"])
                self.assertFalse(response["completed"])
                self.assertFalse(response["can_apply"])
                self.assertIsNone(self.session.target)
                self.assertIsNone(self.session.session)
                response = self.session.respond({"command": "read_new"})
                self.assertFalse(response["ok"])
                self.assertFalse(response["completed"])
                self.assertFalse(response["can_apply"])
        self.sw.begin_face_move.assert_not_called()
        self.sw.set_face_move_distance.assert_not_called()
        self.sw.read_face_move_distance.assert_not_called()

    def test_prepare_or_discard_clears_state_before_connection_failure(self):
        for request in ({"command": "prepare"}, {"command": "check", "discard_target": True}):
            with self.subTest(request=request):
                self.session.sw = None
                self.session.target = {"distance_mm": 2}
                self.session.session = {"old": True}
                with patch("pen_worker.SolidWorks", side_effect=GateError("connection failed")) as connect:
                    response = self.session.respond(request)
                connect.assert_called_once_with()
                self.assertFalse(response["ok"])
                self.assertFalse(response["completed"])
                self.assertFalse(response["can_apply"])
                self.assertIsNone(self.session.target)
                self.assertIsNone(self.session.session)

    def test_auto_read_without_started_session_cannot_target_old_feature(self):
        response = self.session.respond({"command": "read_new"})
        self.assertFalse(response["ok"])
        self.assertFalse(response["can_apply"])
        self.sw.read_face_move_distance.assert_not_called()

    def test_context_start_refuses_changed_selection_or_identity(self):
        expected = {"title": "Plate", "path": "plate.sldprt", "configuration": "Default",
                    "model_stamp": 4, "face_reference": "ZmFjZQ=="}
        self.sw._identity.return_value = {"title": "Plate", "path": "plate.sldprt"}
        self.sw.doc.ConfigurationManager.ActiveConfiguration.Name = "Default"
        self.sw._method.return_value.GetUpdateStamp.return_value = 4
        self.sw.doc.Extension.GetPersistReference3.return_value = b"face"
        for key, value in (("title", "Other"), ("path", "other.sldprt"), ("configuration", "Other"),
                           ("model_stamp", 9), ("face_reference", "b3RoZXI=")):
            with self.subTest(key=key):
                self.session.session = {"old": True}
                response = self.session.respond({"command": "start", "expected": {**expected, key: value}})
                self.assertFalse(response["ok"])
                self.assertIsNone(self.session.session)
        self.sw.begin_face_move.assert_not_called()
        self.sw.begin_face_move.return_value = {"title": "Plate"}
        response = self.session.respond({"command": "start", "expected": expected})
        self.assertTrue(response["ok"])
        self.assertFalse(response["completed"])
        self.assertFalse(response["can_apply"])
        self.assertTrue(response["message"].startswith("已打开原生移动面\n"))
        self.assertIs(self.session.session, self.sw.face_move_marker.return_value)
        self.sw.begin_face_move.assert_called_once_with()

    def test_failed_start_clears_previous_auto_read_session(self):
        self.session.session = {"old": True}
        self.sw.begin_face_move.side_effect = GateError("unavailable")
        self.assertFalse(self.session.respond({"command": "start"})["ok"])
        self.assertIsNone(self.session.session)
        self.assertFalse(self.session.respond({"command": "read_new"})["ok"])
        self.sw.read_face_move_distance.assert_not_called()

    def test_wrong_host_process_is_rejected(self):
        self.sw._process_id = 456
        self.session.target = {"distance_mm": 2}
        response = self.session.respond({"command": "apply", "distance_mm": 3})
        self.assertFalse(response["ok"])
        self.assertFalse(response["can_apply"])
        self.sw.set_face_move_distance.assert_not_called()

    def test_read_and_apply_keep_target_private_and_never_complete(self):
        target = {"feature_name": "MoveFace1", "direction": -1, "distance_mm": 2, "face_reference": b"private"}
        self.sw.read_face_move_distance.return_value = target
        response = self.session.respond({"command": "read"})
        self.assertTrue(response["ok"])
        self.assertFalse(response["completed"])
        self.assertNotIn("target", response)
        self.assertNotIn("face_reference", response)
        self.sw.set_face_move_distance.return_value = {
            "target": {**target, "distance_mm": 3}, "measured_distance_mm": 3,
            "snapshot": {"bbox_mm": {"dx": 10, "dy": 1, "dz": 8}},
        }
        response = self.session.respond({"command": "apply", "distance_mm": 3})
        self.assertTrue(response["ok"])
        self.assertTrue(response["can_apply"])
        self.assertFalse(response["completed"])
        self.assertEqual(response["distance_mm"], 3)
        self.sw.set_face_move_distance.assert_called_once_with(target, 3)

    def test_direct_commands_keep_target_private_and_return_signed_binding(self):
        expected = self.configure_expected_context()
        first = {"feature_name": "MoveFace1", "feature_id": 7, "direct": True,
                 "distance_mm": 2, "direction": -1, "face_reference": b"face",
                 "model_stamp": 5, "configuration": "默认", "document": {"private": True}}
        second = {**first, "distance_mm": 3, "direction": 1, "model_stamp": 6}
        snapshot = {"bbox_mm": {"dx": 10, "dy": 4, "dz": 8}}
        self.session.target, self.session.session = {"old": True}, {"old": True}
        def create(value, context):
            self.assertIsNone(self.session.target)
            self.assertIsNone(self.session.session)
            return {"target": first, "snapshot": snapshot, "signed_distance_mm": -2}
        self.sw.direct_create.side_effect = create
        response = self.session.respond({"command": "direct_create", "distance_mm": -2, "expected": expected})
        self.sw.direct_create.assert_called_once_with(-2, expected)
        self.assertTrue(response["ok"])
        self.assertTrue(response["can_apply"])
        self.assertFalse(response["completed"])
        self.assertEqual(response["distance_mm"], 2)
        self.assertEqual(response["signed_distance_mm"], -2)
        self.assertEqual(response["direction"], -1)
        self.assertEqual(response["face_reference"], "ZmFjZQ==")
        self.assertEqual(response["model_stamp"], 5)
        self.assertEqual(response["configuration"], "默认")
        self.assertEqual(set(response), {"ok", "completed", "can_apply", "message", "distance_mm",
                                         "signed_distance_mm", "direction", "face_reference", "model_stamp", "configuration"})
        self.assertIn("-2 mm", response["message"])
        self.assertIn("10.000 × 4.000 × 8.000", response["message"])
        self.assertIs(self.session.target, first)
        self.sw.direct_apply.return_value = {"target": second, "snapshot": snapshot, "signed_distance_mm": 3}
        expected = {**expected, "model_stamp": 5}
        response = self.session.respond({"command": "direct_apply", "distance_mm": 3, "expected": expected})
        self.sw.direct_apply.assert_called_once_with(first, 3, expected)
        self.assertIs(self.session.target, second)
        self.assertTrue(response["ok"])
        self.assertTrue(response["can_apply"])
        self.assertFalse(response["completed"])
        self.assertEqual(response["distance_mm"], 3)
        self.assertEqual(response["signed_distance_mm"], 3)
        self.assertEqual(response["direction"], 1)
        self.assertEqual(response["model_stamp"], 6)
        self.sw.begin_face_move.assert_not_called()
        self.sw.set_face_move_distance.assert_not_called()

    def test_direct_invalid_distances_discard_target_session_and_gate(self):
        for command in ("direct_create", "direct_apply"):
            for value in (None, True, "2", 0, 1e-6, -1e-6, math.inf, math.nan, 1e308):
                with self.subTest(command=command, value=value):
                    self.session.target, self.session.session = {"old": True}, {"old": True}
                    response = self.session.respond({"command": command, "distance_mm": value})
                    self.assertFalse(response["ok"])
                    self.assertFalse(response["completed"])
                    self.assertFalse(response["can_apply"])
                    self.assertIsNone(self.session.target)
                    self.assertIsNone(self.session.session)
                    self.assertIn("Undo", response["message"])
                    self.sw._invalidate.assert_called()
        self.sw.direct_create.assert_not_called()
        self.sw.direct_apply.assert_not_called()

    def test_direct_failure_revokes_all_state_and_warns_about_native_undo(self):
        for command in ("direct_create", "direct_apply"):
            with self.subTest(command=command):
                self.session.target, self.session.session = {"old": True}, {"old": True}
                getattr(self.sw, command).side_effect = GateError("geometry failed")
                response = self.session.respond({"command": command, "distance_mm": -3,
                                                 "expected": self.configure_expected_context()})
                self.assertFalse(response["ok"])
                self.assertFalse(response["completed"])
                self.assertFalse(response["can_apply"])
                self.assertIsNone(self.session.target)
                self.assertIsNone(self.session.session)
                self.assertIn("模型可能已改变", response["message"])
                self.assertIn("Undo", response["message"])
                self.sw._invalidate.assert_called()
                self.assertFalse(self.session.respond({"command": "read_new"})["ok"])
        self.sw.read_face_move_distance.assert_not_called()

    def test_direct_apply_discard_flag_and_missing_target_prevent_write(self):
        for target, flags in ((None, {}), ({"old": True}, {"discard_target": True})):
            with self.subTest(flags=flags):
                self.session.target, self.session.session = target, {"old": True}
                response = self.session.respond({"command": "direct_apply", "distance_mm": -3, **flags})
                self.assertFalse(response["ok"])
                self.assertFalse(response["can_apply"])
                self.assertIsNone(self.session.session)
        self.sw.direct_apply.assert_not_called()

    def test_direct_connection_and_gate_failure_cannot_retain_state(self):
        for command in ("direct_create", "direct_apply"):
            with self.subTest(command=command):
                self.session.sw = None
                self.session.target, self.session.session = {"old": True}, {"old": True}
                with patch("pen_worker.SolidWorks", side_effect=GateError("connection failed")):
                    response = self.session.respond({"command": command, "distance_mm": -3})
                self.assertFalse(response["ok"])
                self.assertFalse(response["can_apply"])
                self.assertIsNone(self.session.session)
        self.session.sw = self.sw
        self.session.target, self.session.session = {"old": True}, {"old": True}
        self.sw.direct_apply.side_effect = GateError("model failure")
        self.sw._invalidate.side_effect = GateError("gate failure")
        response = self.session.respond({"command": "direct_apply", "distance_mm": -3})
        self.assertFalse(response["ok"])
        self.assertFalse(response["can_apply"])
        self.assertIsNone(self.session.session)
        self.assertIn("作废失败", response["message"])
        self.assertIn("Undo", response["message"])

    def test_write_failure_discards_edit_target(self):
        self.session.target = {"distance_mm": 2}
        self.sw.set_face_move_distance.side_effect = GateError("rebuild failed")
        response = self.session.respond({"command": "apply", "distance_mm": 3})
        self.assertFalse(response["ok"])
        self.assertFalse(response["can_apply"])
        self.assertFalse(response["completed"])

    def test_check_rejects_document_configuration_or_stamp_changes(self):
        document = {"title": "Plate", "path": "plate.sldprt"}
        measured = {"configuration": "Default", "model_stamp": 4, "volume_mm3": 320,
                    "bbox_mm": {"dx": 10, "dy": 4, "dz": 8}}
        self.sw.snapshot.return_value = measured
        self.sw.verify.return_value = {"ok": True}
        for identity, configuration, stamp in (({"title": "Other"}, "Default", 4),
                                               (document, "Other", 4), (document, "Default", 5)):
            with self.subTest(identity=identity, configuration=configuration, stamp=stamp):
                self.session.target = {"distance_mm": 2}
                self.sw._identity.side_effect = [document, identity]
                self.sw.doc.ConfigurationManager.ActiveConfiguration.Name = configuration
                self.sw._method.return_value.GetUpdateStamp.return_value = stamp
                response = self.session.respond({"command": "check"})
                self.assertFalse(response["ok"])
                self.assertFalse(response["can_apply"])
                self.assertNotIn("清单检查通过", response["message"])

    def test_check_displays_bound_title_without_claiming_completion(self):
        self.sw._identity.return_value = {"title": "Plate"}
        self.sw.snapshot.return_value = {
            "configuration": "Default", "model_stamp": 4, "volume_mm3": 320,
            "bbox_mm": {"dx": 10, "dy": 4, "dz": 8},
        }
        self.sw.doc.ConfigurationManager.ActiveConfiguration.Name = "Default"
        self.sw._method.return_value.GetUpdateStamp.return_value = 4
        self.sw.verify.return_value = {"ok": True}
        response = self.session.respond({"command": "check"})
        self.assertTrue(response["ok"])
        self.assertFalse(response["completed"])
        self.assertTrue(response["message"].startswith("Plate\n"))
        self.sw.title.assert_not_called()

    def test_invalid_commands_and_inputs_do_not_modify_models(self):
        for request in (None, [], {"command": "save"}, {"command": "done"},
                        {"command": "apply", "distance_mm": True},
                        {"command": "apply", "distance_mm": "3"},
                        {"command": "apply", "distance_mm": math.nan}):
            self.session.target = {"distance_mm": 2}
            response = self.session.respond(request)
            self.assertFalse(response["ok"])
            self.assertFalse(response["completed"])
        self.sw.set_face_move_distance.assert_not_called()


if __name__ == "__main__":
    unittest.main()
