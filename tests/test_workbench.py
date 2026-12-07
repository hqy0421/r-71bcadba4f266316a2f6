from dataclasses import replace
import json
import math
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

from seamgrade import cutting, grading, model, patterns, walking


SAMPLE = Path(__file__).resolve().parents[1] / "seamgrade" / "samples" / "lantern.json"
NS = {"s": "http://www.w3.org/2000/svg"}


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.project = model.load(SAMPLE)

    def test_grading_offsets_are_absolute_and_points_are_shared(self):
        base = grading.resolve(self.project, "M")
        small = grading.resolve(self.project, "S")
        large = grading.resolve(self.project, "L")
        self.assertEqual(base["front"].points["hip"], (120, 160))
        self.assertEqual(small["front"].points["hip"], (112, 148))
        self.assertEqual(large["front"].points["hip"], (130, 174))
        self.assertEqual(large["front"].traces["side"].points[-1],
                         large["front"].traces["hem"].points[0])
        self.assertEqual(large["front"].points["side-curve"], (156, 87))

    def test_walk_uses_direction_for_stations_and_cursor(self):
        proof = patterns.prepare(self.project, "M")
        result = proof.walks["body-side"]
        self.assertTrue(result.fits)
        self.assertGreater(result.left_length, 160)
        self.assertAlmostEqual(result.stations[0].left, result.left_length * .28)
        self.assertAlmostEqual(result.stations[0].difference, 0)
        self.assertEqual(walking.walk_positions(result.match, proof.pieces, 0),
                         ((120, 0), (0, 0)))
        direct = walking.compare(replace(result.match, reverse=False), proof.pieces)
        self.assertAlmostEqual(direct.difference, 0)
        self.assertFalse(direct.fits)
        self.assertGreater(direct.stations[0].difference, 65)

    def test_size_specific_mismatch_can_be_corrected_without_affecting_small(self):
        large = patterns.prepare(self.project, "L")
        self.assertFalse(large.walks["body-side"].fits)
        self.assertTrue(large.walks["collar"].fits)
        self.assertGreater(large.walks["body-side"].difference, 5)
        corrected = self.project.edit_point("L", "back", "side-curve", (0, 7))
        self.assertTrue(patterns.prepare(corrected, "L").walks["body-side"].fits)
        self.assertEqual(grading.resolve(self.project, "S"), grading.resolve(corrected, "S"))

    def test_straight_allowance_and_notch_have_physical_distances(self):
        proof = patterns.prepare(self.project, "M")
        self.assertFalse(proof.issues)
        cut = proof.cuts["back"]
        notch = next(item for item in cut.notches if item.name == "Collar stay")
        self.assertAlmostEqual(notch.stitch_point[0], 42)
        self.assertAlmostEqual(notch.rim[0], 42)
        self.assertAlmostEqual(notch.rim[1], -10)
        self.assertAlmostEqual(math.dist(notch.tip, notch.rim), 3)

    def test_mirrored_ring_gets_outward_allowance(self):
        base = self.project.pieces["back"]
        reflected = replace(base, points={name: (-x, y) for name, (x, y) in base.points.items()})
        project = replace(self.project, pieces={**self.project.pieces, "back": reflected})
        back = grading.resolve(project, "M")["back"]
        self.assertLess(cutting.signed_area(back.ring()), 0)
        cut = cutting.build(back)
        self.assertEqual(cut.contour[1], (-110, -10))

    def test_export_contains_actual_geometry_and_warning_for_selected_size(self):
        root = ET.fromstring(patterns.svg(patterns.prepare(self.project, "L")))
        view_box = root.attrib["viewBox"].split()
        self.assertEqual(root.attrib["width"], view_box[2] + "mm")
        self.assertEqual(root.attrib["height"], view_box[3] + "mm")
        scale = root.find("s:line[@class='scale-reference']", NS)
        self.assertEqual(float(scale.attrib["x2"]) - float(scale.attrib["x1"]), 100)
        self.assertIn("REVIEW 1", root.find("s:text", NS).text)
        front = root.find("s:g[@data-piece='front']", NS)
        self.assertEqual(front.attrib["data-size"], "L")
        self.assertIn("Q 156,87 130,174", front.find("s:path", NS).attrib["d"])
        self.assertEqual(len(front.findall("s:polyline[@class='notch']", NS)), 2)

    def test_invalid_geometry_cannot_replace_existing_export(self):
        project = self.project.edit_point("M", "front", "shoulder", (0, 0))
        proof = patterns.prepare(project, "M")
        self.assertIn("front", proof.issues)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pattern.svg"
            path.write_text("prior export", encoding="utf-8")
            with self.assertRaises(cutting.CutError):
                patterns.export(proof, path)
            self.assertEqual(path.read_text(encoding="utf-8"), "prior export")

    def test_save_reopen_keeps_changed_direction_and_offset(self):
        project = self.project.edit_point("L", "back", "side-curve", (0, 7))
        changed = replace(project.matches[0], reverse=False, tolerance=0.5)
        project = project.edit_match(changed)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fitting.json"
            model.save(project, path)
            stored = model.load(path)
        self.assertEqual(stored, project)
        self.assertFalse(patterns.prepare(stored, "L").walks["body-side"].fits)

    def test_bad_pair_is_rejected(self):
        row = self.project.matches[0]
        with self.assertRaisesRegex(ValueError, "different pieces"):
            self.project.edit_match(replace(row, left=row.right))

    def test_sample_loads_a_chest_opening_with_its_own_grade(self):
        front = self.project.pieces["front"]
        self.assertEqual(tuple(item.id for item in front.openings), ("chest-keyhole",))
        opening = front.openings[0]
        self.assertEqual(len(opening.edges), 4)
        small = grading.resolve(self.project, "S")["front"].openings[0]
        base = grading.resolve(self.project, "M")["front"].openings[0]
        # S carries its own keyhole deltas while M keeps authored coordinates.
        self.assertEqual(base.points["key-right"], (76, 52))
        self.assertEqual(small.points["key-right"], (72, 49))

    def test_inner_allowance_grows_into_the_hole_and_mark_sits_on_cut_line(self):
        proof = patterns.prepare(self.project, "M")
        self.assertFalse(proof.issues)
        cut = proof.cuts["front"]
        opening = cut.openings[0]
        self.assertLess(abs(cutting.signed_area(opening.contour)),
                        abs(cutting.signed_area(opening.seam)))
        # Every inner cut vertex stays inside the inner sewing ring.
        self.assertTrue(all(cutting.inside(point, opening.seam) for point in opening.contour))
        notch = opening.notches[0]
        self.assertAlmostEqual(math.dist(notch.stitch_point, notch.rim),
                               self.project.pieces["front"].allowance)
        self.assertAlmostEqual(math.dist(notch.tip, notch.rim), 3)
        self.assertLessEqual(cutting.ring_gap(opening.contour, cut.contour), float("inf"))
        self.assertGreater(cutting.ring_gap(opening.contour, cut.contour), 0)

    def test_opening_point_edits_are_independent_per_size(self):
        edited = self.project.edit_point("S", "front", "key-top", (-12, -10))
        small = grading.resolve(edited, "S")["front"].openings[0].points["key-top"]
        medium = grading.resolve(edited, "M")["front"].openings[0].points["key-top"]
        self.assertEqual(small, (40, 20))
        self.assertEqual(medium, (52, 30))
        # Base-size opening edits move the shared origin, like outer points.
        lifted = self.project.edit_point("M", "front", "key-top", (52, 24))
        self.assertEqual(
            grading.resolve(lifted, "M")["front"].openings[0].points["key-top"], (52, 24))

    def test_crushed_inner_ring_blocks_only_its_size_and_focuses_the_preview(self):
        crushed = self.project.edit_point("L", "front", "key-right", (-22, 0))
        crushed = crushed.edit_point("L", "front", "key-left", (22, 0))
        crushed = crushed.edit_point("L", "front", "key-bottom", (0, -24))
        crushed = crushed.edit_point("L", "front", "key-top", (0, 20))
        blocked = patterns.prepare(crushed, "L")
        self.assertIn("front", blocked.issues)
        alert = blocked.alerts["front"][0]
        self.assertEqual(alert.opening_id, "chest-keyhole")
        self.assertIsNotNone(alert.focus)
        for size in ("S", "M"):
            proof = patterns.prepare(crushed, size)
            self.assertFalse(proof.issues)
            patterns.svg(proof)
            self.assertEqual(proof.cuts["front"].contour,
                             patterns.prepare(self.project, size).cuts["front"].contour)
        with self.assertRaises(cutting.CutError):
            patterns.svg(blocked)

    def test_inner_ring_touching_the_outer_outline_is_reported_per_size(self):
        touching = self.project.edit_point("L", "front", "key-left", (-60, 4))
        blocked = patterns.prepare(touching, "L")
        self.assertTrue(blocked.alerts["front"])
        self.assertFalse(patterns.prepare(touching, "M").issues)

    def test_export_svg_draws_inner_rings_and_notches(self):
        root = ET.fromstring(patterns.svg(patterns.prepare(self.project, "M")))
        opening = root.find(".//s:g[@class='opening']", NS)
        self.assertIsNotNone(opening)
        self.assertEqual(opening.attrib["data-opening"], "chest-keyhole")
        self.assertIsNotNone(opening.find("s:polygon[@class='cut opening-cut']", NS))
        self.assertIsNotNone(opening.find("s:path[@class='sew opening-sew']", NS))
        self.assertTrue(opening.findall("s:polyline[@class='notch']", NS))

    def test_openings_survive_json_round_trip_and_reject_duplicate_points(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "opening.json"
            model.save(self.project, path)
            self.assertEqual(model.load(path), self.project)
        raw = json.loads(Path(SAMPLE).read_text(encoding="utf-8"))
        raw["pieces"][0]["openings"][0]["points"]["neck"] = [1, 1]
        with self.assertRaisesRegex(ValueError, "unique across"):
            model.decode(raw)
