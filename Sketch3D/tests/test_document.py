"""Headless checks for the document object and the coin scene graph.

Run it with FreeCAD's own interpreter:

    "<FreeCAD install>/bin/FreeCADCmd.exe" tests/test_document.py

Nothing here needs the GUI, so it also checks that the saved file keeps its
constraints across a save/reload (the constraint list is a ``PropertyPythonObject``).
"""

import math
import os
import re
import sys
import tempfile
from types import SimpleNamespace

_HERE = os.path.dirname(os.path.abspath(__file__))
_ADDON_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _ADDON_ROOT)

import FreeCAD as App  # noqa: E402
import Part  # noqa: E402

try:
    import PartDesign  # noqa: E402,F401
    import Sketcher  # noqa: E402,F401
except Exception:  # pragma: no cover - a build without the PartDesign module
    PartDesign = None
    Sketcher = None

import freecad as _freecad_namespace  # noqa: E402

# FreeCAD's addon loader appends each addon's ``freecad`` directory to the
# namespace package; do the same so the test finds the addon without installing it.
_freecad_namespace.__path__.append(os.path.join(_ADDON_ROOT, "freecad"))

from freecad.Sketch3D import core, geometry, helix, nodes  # noqa: E402

# The value each dialog starts on lives in FreeCAD's preferences.  Keep the tests
# in their own group, so they neither read nor change the user's own settings.
core.LAST_VALUES_PATH = "User parameter:BaseApp/Preferences/Mod/Sketch3D/TestLastValues"


def test_a_sketch_saved_without_gui_data_gets_its_view_provider():
    """A missing GuiDocument.xml must not leave the sketch without a view."""
    from freecad.Sketch3D import viewprovider

    attached = []
    original = viewprovider.ViewProviderSketch

    class RecordingViewProvider(original):
        def __init__(self, view_object):
            attached.append(view_object)

        def __del__(self):
            pass  # nothing was attached, so there is nothing to unwatch

    already_has_one = SimpleNamespace(
        ViewObject=SimpleNamespace(Proxy=object.__new__(RecordingViewProvider))
    )

    viewprovider.ViewProviderSketch = RecordingViewProvider
    try:
        without_view = SimpleNamespace(ViewObject=None)
        viewprovider.restore_view_provider(without_view)
        assert attached == [], attached

        viewprovider.restore_view_provider(already_has_one)
        assert attached == [], attached

        no_proxy = SimpleNamespace(ViewObject=SimpleNamespace(Proxy=None))
        viewprovider.restore_view_provider(no_proxy)
        assert attached == [no_proxy.ViewObject], attached

        # A plain view provider from a document saved without GUI data has a
        # proxy that is not this one; the sketch view replaces it.
        plain_view = SimpleNamespace(ViewObject=SimpleNamespace(Proxy=object()))
        viewprovider.restore_view_provider(plain_view)
        assert attached == [no_proxy.ViewObject, plain_view.ViewObject], attached
    finally:
        viewprovider.ViewProviderSketch = original


def test_the_document_restore_asks_for_its_view_back():
    """onDocumentRestored must call the view fallback, or it is dead code."""
    document = App.newDocument("sketch3d_restore_view_hook")
    sketch = core.create(document)
    asked = []
    original = core._restore_view_provider

    def restore(obj):
        asked.append(obj)

    core._restore_view_provider = restore
    try:
        sketch.Proxy.onDocumentRestored(sketch)
    finally:
        core._restore_view_provider = original
    assert asked == [sketch], asked
    App.closeDocument(document.Name)


def test_saved_legacy_imported_lock_flags_migrate_to_unlockable_rows():
    """Restore turns permanent imported flags into visible Lock rows."""
    document = App.newDocument("sketch3d_restore_imported_lock")
    sketch = core.create(document)
    original_restore = core._restore_view_provider
    core._restore_view_provider = lambda obj: None
    try:
        line = Part.makeLine(App.Vector(0, 0, 0), App.Vector(10, 0, 0))
        core.import_external_geometry(sketch, [line])
        # Simulate a file from before visible Lock rows: no rows, legacy flags.
        core._set_constraints(sketch, [])
        sketch.addProperty(
            "App::PropertyBoolList", "ImportedLockPoints", "Sketch", "legacy flags"
        )
        sketch.ImportedLockPoints = [True, True]
        sketch.SolverMessage = "No constraints yet: 3 degree(s) of freedom left."
        sketch.Proxy.onDocumentRestored(sketch)
        assert list(sketch.ImportedLockPoints) == []
        rows = core.constraints_of(sketch)
        assert len(rows) == 1 and rows[0]["type"] == "Lock", rows
        assert rows[0]["refs"] == [0, 1], rows
        assert core.locked_points(sketch) == {0, 1}
        assert (
            "All 1 constraint(s) satisfied" in sketch.SolverMessage
        ), sketch.SolverMessage

        # Unlock one end: the other stays pinned, and the free end edits.
        count, locked = core.toggle_lock(sketch, points=[0])
        assert (count, locked) == (1, False), (count, locked)
        assert core.locked_points(sketch) == {1}
        rows = core.constraints_of(sketch)
        assert len(rows) == 1 and rows[0]["refs"] == [1], rows
        core.set_point(sketch, 0, (49, 3, 0))
        assert tuple(sketch.Points[0])[:2] == (49.0, 3.0), tuple(sketch.Points[0])
        core.set_point(sketch, 1, (99, 0, 0))
        assert tuple(sketch.Points[1])[:2] == (10.0, 0.0), tuple(sketch.Points[1])
    finally:
        core._restore_view_provider = original_restore
        App.closeDocument(document.Name)


def test_the_last_values_are_kept_for_every_sketch():
    """A fillet or chamfer size typed once is the next dialog's start."""
    document = App.newDocument("sketch3d_last_values")
    core.create(document)
    core.create(document, origin=(0, 0, 50))

    core.set_last_value("Fillet", 3.5)
    core.set_last_value("Chamfer", 2.25)
    assert core.last_value("Fillet") == 3.5, core.last_value("Fillet")
    assert core.last_value("Chamfer") == 2.25, core.last_value("Chamfer")
    # Distance, Radius and Diameter are measured as-is, so they are never
    # remembered sizes.
    assert core.set_last_value("Distance", 12.0) is None
    assert core.set_last_value("Radius", 5.0) is None
    assert core.set_last_value("Diameter", 8.0) is None
    assert core.last_value("Distance") is None
    assert core.last_value("Radius") is None
    assert core.last_value("Diameter") is None

    # The values sit in FreeCAD's preferences, so a restart keeps them.
    group = App.ParamGet(core.LAST_VALUES_PATH)
    assert abs(group.GetFloat("Fillet", 0.0) - 3.5) < 1e-12

    # A number that is not a size is no starting value: the dialog falls back.
    assert core.set_last_value("Fillet", 0.0) is None
    assert core.set_last_value("Chamfer", float("nan")) is None
    assert core.last_value("Fillet") == 3.5, core.last_value("Fillet")
    assert core.last_value("Chamfer") == 2.25, core.last_value("Chamfer")

    # Values older versions kept for Distance, Radius and Diameter are cleared.
    for key, value in (("Distance", 12.0), ("Radius", 5.0), ("Diameter", 8.0)):
        group.SetFloat(key, value)
    core.forget_last_values()
    assert core.last_value("Fillet") is None
    for key in ("Distance", "Radius", "Diameter"):
        assert abs(group.GetFloat(key, 0.0)) < 1e-12, key
    App.closeDocument(document.Name)


def test_build_and_solve():
    doc = App.newDocument("sketch3d_test")
    sketch = core.create(doc, origin=(0, 0, 0), normal=(0, 0, 1), size=80)

    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (3, 4, 1))
    third = core.add_point(sketch, (3, 4, 9))
    core.add_segment(sketch, first, second)
    core.add_segment(sketch, second, third)

    core.add_constraint(sketch, {"type": "Lock", "refs": [first], "value": [0, 0, 0]})
    core.add_constraint(sketch, {"type": "Distance", "refs": [first, second], "value": 10.0})
    core.add_constraint(sketch, {"type": "AlignZ", "refs": [first, second]})
    core.add_constraint(sketch, {"type": "OnPlane", "refs": [third]})
    core.add_constraint(sketch, {"type": "Distance", "refs": [second, third], "value": 6.0})
    core.add_constraint(sketch, {"type": "AlignY", "refs": [second, third]})

    report = core.solve(sketch)
    assert report["ok"], report
    assert sketch.SolvedOK, sketch.SolverMessage
    assert "satisfied" in sketch.SolverMessage, sketch.SolverMessage

    points = [tuple(point) for point in sketch.Points]
    assert abs(points[0][0]) < 1e-7 and abs(points[0][1]) < 1e-7
    assert abs(points[1][2]) < 1e-7, points  # AlignZ to the locked origin
    assert abs((points[1][0] ** 2 + points[1][1] ** 2) ** 0.5 - 10.0) < 1e-6, points
    assert abs(points[2][2]) < 1e-7, points  # OnPlane pulls it back to z = 0
    assert abs(points[2][1] - points[1][1]) < 1e-6, points
    distance = sum((points[2][index] - points[1][index]) ** 2 for index in range(3)) ** 0.5
    assert abs(distance - 6.0) < 1e-6, (distance, points)

    doc.recompute()
    assert len(sketch.Shape.Edges) == 2, len(sketch.Shape.Edges)
    # The compound also carries a standalone vertex per point, so edge endpoints
    # and point vertices are both counted here.
    assert len(sketch.Shape.Vertexes) >= 3, len(sketch.Shape.Vertexes)
    assert sketch.Shape.isValid()
    App.closeDocument(doc.Name)


def test_on_plane_uses_the_sketch_plane_not_xy():
    """OnPlane follows the sketch plane, even when it is tilted off XY."""
    document = App.newDocument("sketch3d_on_plane")
    normal = (1.0, 2.0, 3.0)
    length = math.sqrt(sum(component * component for component in normal))
    normal = tuple(component / length for component in normal)
    origin = (10.0, 20.0, 30.0)
    sketch = core.create(document, origin=origin, normal=normal)
    point = core.add_point(sketch, (10.0, 20.0, 50.0))
    core.add_constraint(sketch, {"type": "OnPlane", "refs": [point]})

    report = core.solve(sketch)
    assert report["ok"], report
    moved = tuple(float(coordinate) for coordinate in sketch.Points[point])
    offset = [moved[index] - origin[index] for index in range(3)]
    distance = sum(offset[index] * normal[index] for index in range(3))
    assert abs(distance) < 1e-6, (moved, distance)
    # The global XY plane is z = 0; the point must not have been pulled there.
    assert abs(moved[2]) > 1.0, moved
    App.closeDocument(document.Name)


def test_a_sketch_plane_distance_holds_the_point_off_the_plane():
    """A value on an OnPlane row is a signed distance along the sketch normal."""
    document = App.newDocument("sketch3d_sketch_plane_distance")
    normal = (1.0, 2.0, 3.0)
    length = math.sqrt(sum(component * component for component in normal))
    normal = tuple(component / length for component in normal)
    origin = (10.0, 20.0, 30.0)
    sketch = core.create(document, origin=origin, normal=normal)
    point = core.add_point(sketch, (10.0, 20.0, 50.0))
    core.add_constraint(sketch, {"type": "OnPlane", "refs": [point], "value": 4.0})

    report = core.solve(sketch)
    assert report["ok"], report
    assert report["dof"] == 2, report["dof"]
    moved = tuple(float(coordinate) for coordinate in sketch.Points[point])
    offset = [moved[index] - origin[index] for index in range(3)]
    distance = sum(offset[index] * normal[index] for index in range(3))
    assert abs(distance - 4.0) < 1e-6, (moved, distance)
    text = core.constraint_text(core.constraints_of(sketch)[0], sketch)
    assert text == "P1 is 4 from the sketch plane", text

    # Zero is the on-the-plane case, said with a number.
    core.set_constraint_value(sketch, 0, 0.0)
    report = core.solve(sketch)
    assert report["ok"], report
    moved = tuple(float(coordinate) for coordinate in sketch.Points[point])
    offset = [moved[index] - origin[index] for index in range(3)]
    distance = sum(offset[index] * normal[index] for index in range(3))
    assert abs(distance) < 1e-6, (moved, distance)
    text = core.constraint_text(core.constraints_of(sketch)[0], sketch)
    assert text == "P1 on the sketch plane", text
    App.closeDocument(document.Name)


def test_the_sketch_plane_distance_uses_a_unit_normal():
    """A normal with a length is read as a direction, so 4 means 4 units."""
    document = App.newDocument("sketch3d_sketch_plane_length")
    sketch = core.create(document, origin=(0.0, 0.0, 0.0), normal=(0.0, 0.0, 2.0))
    point = core.add_point(sketch, (0.0, 0.0, 10.0))
    assert abs(core.sketch_plane_distance(sketch, sketch.Points[point]) - 10.0) < 1e-6

    core.add_constraint(sketch, {"type": "OnPlane", "refs": [point], "value": 4.0})
    report = core.solve(sketch)
    assert report["ok"], report
    moved = tuple(float(coordinate) for coordinate in sketch.Points[point])
    assert abs(moved[2] - 4.0) < 1e-6, moved
    App.closeDocument(document.Name)


def test_a_zero_plane_distance_holds_a_point_on_the_global_plane():
    """A distance of 0 pins a point to a global plane, not the sketch plane."""
    for kind, axis in (
        ("PlaneDistanceXY", 2),
        ("PlaneDistanceXZ", 1),
        ("PlaneDistanceYZ", 0),
    ):
        document = App.newDocument("sketch3d_zero_" + kind)
        normal = (1.0, 2.0, 3.0)
        length = math.sqrt(sum(component * component for component in normal))
        normal = tuple(component / length for component in normal)
        sketch = core.create(document, origin=(10.0, 20.0, 30.0), normal=normal)
        point = core.add_point(sketch, (12.0, 24.0, 40.0))
        core.add_constraint(sketch, {"type": kind, "refs": [point], "value": 0.0})

        report = core.solve(sketch)
        assert report["ok"], (kind, report)
        assert report["dof"] == 2, (kind, report["dof"])
        moved = tuple(float(coordinate) for coordinate in sketch.Points[point])
        assert abs(moved[axis]) < 1e-7, (kind, moved)
        text = core.constraint_text(core.constraints_of(sketch)[0], sketch)
        assert text == "P1 on the global {} plane".format(kind[-2:]), (kind, text)
        App.closeDocument(document.Name)


def test_off_plane_points_are_allowed():
    """The plane is a drawing aid: constraints may pull points off it."""
    doc = App.newDocument("sketch3d_offplane")
    sketch = core.create(doc)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (5, 0, 0))
    core.add_constraint(sketch, {"type": "Lock", "refs": [first], "value": [0, 0, 0]})
    core.add_constraint(sketch, {"type": "Lock", "refs": [second], "value": [5, 0, 12]})
    core.add_constraint(sketch, {"type": "Distance", "refs": [first, second], "value": 13.0})

    report = core.solve(sketch)
    assert report["ok"], report
    assert abs(tuple(sketch.Points[second])[2] - 12.0) < 1e-9
    App.closeDocument(doc.Name)


def test_over_constrained_reports_without_moving_geometry_wildly():
    doc = App.newDocument("sketch3d_conflict")
    sketch = core.create(doc)
    core.set_auto_remove_redundants(sketch, False)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (1, 0, 0))
    core.add_constraint(sketch, {"type": "Lock", "refs": [first], "value": [0, 0, 0]})
    core.add_constraint(sketch, {"type": "Lock", "refs": [second], "value": [1, 0, 0]})
    core.add_constraint(sketch, {"type": "Distance", "refs": [first, second], "value": 5.0})

    before = [tuple(float(c) for c in point) for point in sketch.Points]
    report = core.solve(sketch)
    assert not report["ok"]
    assert not sketch.SolvedOK
    assert "over-constrained" in sketch.SolverMessage, sketch.SolverMessage
    # A row that cannot hold must not move the points to a best fit.
    after = [tuple(float(c) for c in point) for point in sketch.Points]
    for moved, original in zip(after, before):
        for axis in range(3):
            assert abs(moved[axis] - original[axis]) < 1e-9, (moved, original)
    App.closeDocument(doc.Name)


def test_auto_remove_redundants_drops_a_constraint_the_sketch_holds():
    document = App.newDocument("sketch3d_redundant_removed")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (3, 4, 0))
    core.add_constraint(sketch, {"type": "Lock", "refs": [first], "value": [0, 0, 0]})
    core.add_constraint(sketch, {"type": "Lock", "refs": [second], "value": [3, 4, 0]})
    assert core.solve(sketch)["ok"]
    assert core.auto_remove_redundants(sketch)
    assert sketch.AutoRemoveRedundants

    # On by default, the new row is the one that gives way: the two locks
    # already hold the distance.
    distance = {"type": "Distance", "refs": [first, second], "value": 5.0}
    assert core.add_constraint(sketch, distance) is None
    assert len(core.constraints_of(sketch)) == 2
    report = core.solve(sketch)
    assert report["ok"], report
    assert "One redundant constraint was removed." in sketch.SolverMessage, (
        sketch.SolverMessage
    )

    # Turned off, the row is kept even though the two locks hold it.
    core.set_auto_remove_redundants(sketch, False)
    assert not sketch.AutoRemoveRedundants
    assert core.add_constraint(sketch, distance) == 2
    assert len(core.constraints_of(sketch)) == 3
    App.closeDocument(document.Name)


def test_auto_remove_redundants_drops_an_axis_row_a_lock_already_holds():
    """A point-on-axis row repeats a Lock, though one of its rows is always 0."""
    document = App.newDocument("sketch3d_redundant_axis_removed")
    sketch = core.create(document)
    point = core.add_point(sketch, (3, 4, 5))
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [point], "value": [3.0, 4.0, 5.0]}
    )
    core.set_auto_remove_redundants(sketch, True)
    # The Lock holds all three coordinates.  The Y axis holds two of them, and
    # the third row of the row is always zero; that zero used to hide the
    # repeat, so the row was added and the sketch became over-constrained.
    row = {"type": "OnAxis", "refs": [point], "axis": 1}
    assert core.add_constraint(sketch, row) is None
    assert len(core.constraints_of(sketch)) == 1
    report = core.solve(sketch)
    assert report["ok"], report
    assert "One redundant constraint was removed." in sketch.SolverMessage, (
        sketch.SolverMessage
    )
    App.closeDocument(document.Name)


def test_auto_remove_redundants_keeps_a_measurement_the_sketch_needs():
    document = App.newDocument("sketch3d_redundant_kept")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (3, 4, 0))
    core.set_auto_remove_redundants(sketch, True)
    distance = {"type": "Distance", "refs": [first, second], "value": 5.0}
    assert core.add_constraint(sketch, distance) == 0
    report = core.solve(sketch)
    assert report["ok"], report
    assert "redundant" not in sketch.SolverMessage.lower(), sketch.SolverMessage
    App.closeDocument(document.Name)


def test_a_batch_add_keeps_one_of_two_equal_rows():
    """Rows added together get the same auto-remove answer as one at a time."""
    document = App.newDocument("sketch3d_batch_add")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (3, 4, 0))
    core.set_auto_remove_redundants(sketch, True)
    distance = {"type": "Distance", "refs": [first, second], "value": 5.0}

    assert core.add_constraints(sketch, [distance, distance]) == [0]
    assert len(core.constraints_of(sketch)) == 1
    report = core.solve(sketch)
    assert report["ok"], report
    assert "One redundant constraint was removed." in sketch.SolverMessage, (
        sketch.SolverMessage
    )
    App.closeDocument(document.Name)


def test_a_fillet_keeps_its_rows_with_auto_remove_on():
    """A fillet's own rows all add a direction, so none of them is dropped."""
    document = App.newDocument("sketch3d_fillet_redundants")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    corner = core.add_point(sketch, (10, 0, 0))
    last = core.add_point(sketch, (10, 10, 0))
    core.add_segment(sketch, first, corner)
    core.add_segment(sketch, corner, last)
    core.set_auto_remove_redundants(sketch, True)

    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=False)
    assert ok, message
    assert "redundant" not in message.lower(), message
    # The radius, the two tangents and the arc middle, all kept.
    assert len(core.constraints_of(sketch)) == 4, core.constraints_of(sketch)
    App.closeDocument(document.Name)


def test_delete_point_renumbers():
    doc = App.newDocument("sketch3d_delete")
    sketch = core.create(doc)
    for position in ((0, 0, 0), (1, 0, 0), (2, 0, 0)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 1, 2)
    core.add_constraint(sketch, {"type": "Distance", "refs": [1, 2], "value": 3.0})

    assert core.delete_point(sketch, 0)
    assert len(sketch.Points) == 2
    assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
    constraints = core.constraints_of(sketch)
    assert len(constraints) == 1
    assert constraints[0]["refs"] == [0, 1], constraints[0]
    App.closeDocument(doc.Name)


def test_save_reload_keeps_constraints():
    doc = App.newDocument("sketch3d_save")
    sketch = core.create(doc, origin=(1, 2, 3), normal=(0, 0, 1))
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (1, 0, 0))
    core.add_segment(sketch, first, second)
    core.add_constraint(sketch, {"type": "Distance", "refs": [first, second], "value": 4.0})
    core.add_constraint(sketch, {"type": "Lock", "refs": [first], "value": [0, 0, 0]})
    core.solve(sketch)

    path = os.path.join(tempfile.gettempdir(), "sketch3d_roundtrip.FCStd")
    if os.path.exists(path):
        os.remove(path)
    doc.saveAs(path)
    App.closeDocument(doc.Name)

    reopened = App.openDocument(path)
    restored = reopened.getObject("Sketch3D")
    assert restored is not None
    constraints = core.constraints_of(restored)
    assert len(constraints) == 2, constraints
    assert constraints[0]["type"] == "Distance" and constraints[0]["value"] == 4.0, constraints
    assert abs(tuple(restored.PlaneOrigin)[2] - 3.0) < 1e-9
    assert abs(tuple(restored.Points[1])[0] - 4.0) < 1e-6, tuple(restored.Points[1])
    assert core.solve(restored)["ok"]

    App.closeDocument(reopened.Name)
    os.remove(path)


def test_points_are_ten_pixels_across():
    """A dot has to be found among lines of the same amber, so it is big."""
    builder = nodes.SketchNodes()
    builder.update(
        points=[(0, 0, 0), (10, 0, 0)],
        segments=[(0, 1)],
        plane_size=80,
        grid_spacing=10,
    )
    assert 10.0 in collect_point_sizes(builder.geometry_root), collect_point_sizes(
        builder.geometry_root
    )

    # A sketch that asks for another size keeps it.
    builder.update(points=[(0, 0, 0)], segments=[], point_size=4.0)
    sizes = collect_point_sizes(builder.geometry_root)
    assert 4.0 in sizes, sizes


def test_plane_is_not_rebuilt_for_geometry_changes():
    """A drag moves points on every mouse event: the plane must not follow."""
    builder = nodes.SketchNodes()
    builder.update(
        points=[(0, 0, 0)], segments=[], plane_size=80, grid_spacing=10, editing=True
    )
    assert builder.plane_rebuilds == 1, builder.plane_rebuilds

    builder.update(
        points=[(0, 0, 0), (10, 0, 0)],
        segments=[(0, 1)],
        plane_size=80,
        grid_spacing=10,
        editing=True,
    )
    assert builder.plane_rebuilds == 1, builder.plane_rebuilds

    builder.update(
        points=[(0, 0, 0), (10, 0, 0)],
        segments=[(0, 1)],
        plane_size=80,
        grid_spacing=10,
        editing=True,
        selected_points=[1],
        selected_segments=[0],
    )
    assert builder.plane_rebuilds == 1, builder.plane_rebuilds

    builder.update(
        points=[(0, 0, 0)],
        segments=[],
        plane_size=80,
        editing=True,
        show_plane=False,
    )
    assert builder.plane_rebuilds == 2, builder.plane_rebuilds


def test_origin_reference_pins_a_point_to_the_plane_origin():
    """A constraint may reference the sketch origin, which never moves."""
    doc = App.newDocument("sketch3d_origin")
    sketch = core.create(doc, origin=(4, 5, 6), normal=(0, 0, 1))
    index = core.add_point(sketch, (10, 20, 30))

    core.add_constraint(sketch, {"type": "Coincident", "refs": [index, core.ORIGIN]})
    report = core.solve(sketch)
    assert report["ok"], report

    point = tuple(sketch.Points[index])
    assert abs(point[0] - 4.0) < 1e-6, point
    assert abs(point[1] - 5.0) < 1e-6, point
    assert abs(point[2] - 6.0) < 1e-6, point

    constraint = core.constraints_of(sketch)[0]
    assert constraint["refs"] == [index, core.ORIGIN], constraint
    assert "Origin" in core.constraint_text(constraint, sketch), core.constraint_text(
        constraint, sketch
    )
    App.closeDocument(doc.Name)


def collect_coordinates(node):
    """Every coordinate an ``SoCoordinate3`` inside *node* holds."""
    found = []
    try:
        if hasattr(node, "point"):
            found.extend(tuple(value) for value in node.point.getValues())
    except (AttributeError, TypeError):
        pass
    try:
        for index in range(node.getNumChildren()):
            found.extend(collect_coordinates(node.getChild(index)))
    except AttributeError:
        pass
    return found


def collect_colors(node):
    """Every colour a ``SoBaseColor`` inside *node* holds, in drawing order."""
    found = []
    try:
        if hasattr(node, "rgb"):
            found.extend(tuple(value) for value in node.rgb.getValues())
    except (AttributeError, TypeError):
        pass
    try:
        for index in range(node.getNumChildren()):
            found.extend(collect_colors(node.getChild(index)))
    except AttributeError:
        pass
    return found


def close_color(color, expected, tolerance=1e-5):
    """Coin stores colours as 32 bit floats, so compare them loosely."""
    return all(abs(float(a) - float(b)) <= tolerance for a, b in zip(color, expected))


def close_point(point, expected, tolerance=1e-5):
    """Coin stores coordinates as 32 bit floats, so compare them loosely."""
    return all(abs(float(a) - float(b)) <= tolerance for a, b in zip(point, expected))


def collect_patterns(node):
    """Every non-solid line pattern a ``SoDrawStyle`` inside *node* holds."""
    found = []
    try:
        pattern = int(node.linePattern.getValue())
        if pattern != 0xFFFF:  # Coin's solid default
            found.append(pattern)
    except (AttributeError, TypeError, RuntimeError):
        pass
    try:
        for index in range(node.getNumChildren()):
            found.extend(collect_patterns(node.getChild(index)))
    except AttributeError:
        pass
    return found


def collect_point_sizes(node):
    """Every point size a ``SoDrawStyle`` inside *node* holds."""
    found = []
    try:
        found.append(float(node.pointSize.getValue()))
    except (AttributeError, TypeError, RuntimeError):
        pass
    try:
        for index in range(node.getNumChildren()):
            found.extend(collect_point_sizes(node.getChild(index)))
    except AttributeError:
        pass
    return found


def collect_texts(node):
    """Every string an ``SoText2`` inside *node* draws."""
    found = []
    try:
        if hasattr(node, "string"):
            found.append(node.string[0])
    except (AttributeError, IndexError):
        pass
    try:
        for index in range(node.getNumChildren()):
            found.extend(collect_texts(node.getChild(index)))
    except AttributeError:
        pass
    return found


def test_distance_and_lock_constraints_are_drawn():
    builder = nodes.SketchNodes()
    builder.update(
        points=[(0, 0, 0), (10, 0, 0), (5, 5, 5)],
        segments=[],
        plane_size=80,
        grid_spacing=10,
        distances=[((0, 0, 0), (10, 0, 0), 12.5)],
        locked=[(5, 5, 5)],
    )
    # Dimension line, one tick at each end, the value, and the lock box.
    assert builder.constraints_root.getNumChildren() == 5, (
        builder.constraints_root.getNumChildren()
    )
    assert collect_texts(builder.constraints_root) == ["12.5"], collect_texts(
        builder.constraints_root
    )

    # A distance between two coincident points has nothing to draw.
    builder.update(
        points=[(1, 1, 1), (1, 1, 1)],
        segments=[],
        distances=[((1, 1, 1), (1, 1, 1), 0.0)],
        locked=[],
    )
    assert builder.constraints_root.getNumChildren() == 0, (
        builder.constraints_root.getNumChildren()
    )


def test_global_planes_and_distance_marks():
    builder = nodes.SketchNodes()
    builder.update(
        points=[(0, 0, 10)],
        segments=[],
        plane_size=80,
        grid_spacing=10,
        plane_distances=[((0, 0, 10), "XY")],
        editing=True,
    )
    # Three global planes, each a grid plus its outline.
    assert builder.global_root.getNumChildren() == 6, builder.global_root.getNumChildren()
    # The sketch on XY still draws its own working plane, separate from the
    # coloured world plane that shares its place; the origin triad has a layer
    # of its own.
    assert builder.plane_root.getNumChildren() == 2, builder.plane_root.getNumChildren()
    assert builder.axis_root.getNumChildren() == 1, builder.axis_root.getNumChildren()
    # A drop line plus the two tick lines at its foot.
    assert builder.constraints_root.getNumChildren() == 3, (
        builder.constraints_root.getNumChildren()
    )

    # A point already on the plane has no drop line; a cross marks it instead.
    builder.update(
        points=[(0, 0, 0)],
        segments=[],
        plane_size=80,
        grid_spacing=10,
        plane_distances=[((0, 0, 0), "XY")],
        editing=True,
    )
    assert builder.constraints_root.getNumChildren() == 1, (
        builder.constraints_root.getNumChildren()
    )

    # Off the world planes the sketch plane draws its own surface again.
    builder.update(
        points=[(0, 0, 10)],
        segments=[],
        plane_size=80,
        grid_spacing=10,
        plane_origin=(0, 0, 5),
        plane_normal=(0, 1, 0),
        editing=True,
    )
    assert builder.global_root.getNumChildren() == 6, builder.global_root.getNumChildren()
    assert builder.plane_root.getNumChildren() >= 2, builder.plane_root.getNumChildren()

    builder.update(
        points=[(0, 0, 10)], segments=[], show_global_planes=False, editing=True
    )
    assert builder.global_root.getNumChildren() == 0


def test_the_working_plane_and_the_world_planes_are_separate():
    """Each switch controls its own planes, and their grids do not share a line."""
    builder = nodes.SketchNodes()
    builder.update(
        points=[],
        segments=[],
        plane_size=100,
        grid_spacing=10,
        editing=True,
    )
    # Both the coloured XY world plane and the sketch's own working plane draw.
    assert builder.global_root.getNumChildren() == 6, builder.global_root.getNumChildren()
    assert builder.plane_root.getNumChildren() == 2, builder.plane_root.getNumChildren()
    # Over a visible world plane the working grid is dashed, so both stay seen.
    assert collect_patterns(builder.plane_root) == [0x3333, 0x3333], collect_patterns(
        builder.plane_root
    )

    # Hiding the working plane leaves all three world planes alone.
    builder.update(
        points=[],
        segments=[],
        plane_size=100,
        grid_spacing=10,
        editing=True,
        working_plane=False,
    )
    assert builder.global_root.getNumChildren() == 6, builder.global_root.getNumChildren()
    assert builder.plane_root.getNumChildren() == 0, builder.plane_root.getNumChildren()

    # Hiding the world XY plane leaves the working plane and its style alone.
    builder.update(
        points=[],
        segments=[],
        plane_size=100,
        grid_spacing=10,
        editing=True,
        plane_visibility={"XY": False},
    )
    assert builder.global_root.getNumChildren() == 4, builder.global_root.getNumChildren()
    assert builder.plane_root.getNumChildren() == 2, builder.plane_root.getNumChildren()
    assert collect_patterns(builder.plane_root) == [0x3333, 0x3333], collect_patterns(
        builder.plane_root
    )

    # The world plane grids leave their borders and axes to their own lines.
    root = builder.global_root
    for plane_index in range(0, root.getNumChildren(), 2):
        grid = root.getChild(plane_index)  # grid first, outline second
        coords = collect_coordinates(grid)
        assert coords, "a world plane grid is missing"
        # No grid point sits on a world axis (two or more coordinates zero).
        for point in coords:
            assert sum(1 for value in point if abs(value) < 1e-9) <= 1, point
        # No grid segment lies along the edge of its plane.
        for start, end in zip(coords[0::2], coords[1::2]):
            delta = [end[axis] - start[axis] for axis in range(3)]
            assert max(abs(value) for value in delta) > 1e-9, (start, end)
            fixed = [axis for axis in range(3) if abs(delta[axis]) < 1e-9]
            for axis in fixed:
                assert abs(abs(start[axis]) - 50.0) > 1e-6, (start, end)



def test_a_sketch_plane_distance_draws_a_drop_line():
    """A point held off the sketch plane gets a drop line and a foot cross."""
    builder = nodes.SketchNodes()
    builder.update(
        points=[(10, 6, 10)],
        segments=[],
        plane_size=80,
        grid_spacing=10,
        sketch_plane_distances=[((10, 6, 10), (10, 6, 6))],
        editing=True,
    )
    # The drop line and a tick at its foot in each in-plane direction.
    assert builder.constraints_root.getNumChildren() == 3, (
        builder.constraints_root.getNumChildren()
    )
    coordinates = collect_coordinates(builder.constraints_root)
    assert any(close_point(spot, (10, 6, 10)) for spot in coordinates), coordinates
    assert any(close_point(spot, (10, 6, 6)) for spot in coordinates), coordinates
    # The line runs to the foot it was given, never to a world plane.
    assert not any(close_point(spot, (10, 6, 0)) for spot in coordinates), coordinates
    assert close_color(
        collect_colors(builder.constraints_root)[0], nodes.DIMENSION_COLOR
    ), collect_colors(builder.constraints_root)

    # A point on the plane has no gap to draw.
    builder.update(
        points=[(0, 0, 0)],
        segments=[],
        sketch_plane_distances=[((0, 0, 0), (0, 0, 0))],
        editing=True,
    )
    assert builder.constraints_root.getNumChildren() == 0, (
        builder.constraints_root.getNumChildren()
    )


def test_the_plane_colours_are_pale_mixes_of_their_two_axes():
    # Red and green light make yellow, red and blue make magenta, green and blue
    # make cyan.  Each grid takes the light of the two axes it holds, paled so
    # that it cannot be taken for the one axis it does not hold: a blue XY grid
    # used to read as the Z axis.
    planes = {
        "XY": ("axis_x", "axis_y", 2),
        "XZ": ("axis_x", "axis_z", 1),
        "YZ": ("axis_y", "axis_z", 0),
    }
    for plane, (first, second, missing) in planes.items():
        colour = nodes.PLANE_COLORS[plane]
        axes = (nodes.COLORS[first], nodes.COLORS[second])
        assert sum(colour) / 3.0 > max(sum(axis) / 3.0 for axis in axes), (
            plane,
            colour,
        )
        held = [colour[index] for index in range(3) if index != missing]
        assert colour[missing] < min(held), (plane, colour)
    assert core.PLANE_HINTS == {
        "XY": "pale yellow",
        "XZ": "pale magenta",
        "YZ": "pale cyan",
    }


def test_the_grids_are_drawn_in_the_plane_colours():
    builder = nodes.SketchNodes()
    builder.update(
        points=[(0, 0, 10)],
        segments=[],
        plane_size=40,
        grid_spacing=10,
        plane_distances=[((0, 0, 10), "XY")],
        editing=True,
    )

    def drawn(root):
        return [
            tuple(round(float(channel), 3) for channel in colour)
            for colour in collect_colors(root)
        ]

    def pale(name):
        return tuple(round(float(c), 3) for c in nodes.PLANE_COLORS[name])

    def marks(name):
        return tuple(round(float(c), 3) for c in nodes.PLANE_MARK_COLORS[name])

    # A grid and its outline per plane, in XY, XZ, YZ order.
    assert drawn(builder.global_root) == [
        pale("XY"),
        pale("XY"),
        pale("XZ"),
        pale("XZ"),
        pale("YZ"),
        pale("YZ"),
    ], drawn(builder.global_root)
    # The drop line and its two ticks carry a deeper shade of the plane's colour,
    # so they stay readable over the pale grid.
    assert drawn(builder.constraints_root) == [marks("XY")] * 3, drawn(
        builder.constraints_root
    )

    # A zero distance has no drop line; its cross carries the same colour.
    builder.update(
        points=[(0, 0, 0)],
        segments=[],
        plane_size=40,
        grid_spacing=10,
        plane_distances=[((0, 0, 0), "XY")],
        editing=True,
    )
    assert drawn(builder.constraints_root) == [marks("XY")], drawn(
        builder.constraints_root
    )


def test_the_plane_distance_marks_stay_readable():
    def luminance(colour):
        def channel(value):
            value = float(value)
            if value <= 0.03928:
                return value / 12.92
            return ((value + 0.055) / 1.055) ** 2.4

        red, green, blue = (channel(value) for value in colour)
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    def contrast(first, second):
        high, low = sorted((luminance(first), luminance(second)), reverse=True)
        return (high + 0.05) / (low + 0.05)

    for plane in ("XY", "XZ", "YZ"):
        colour = nodes.PLANE_COLORS[plane]
        mark = nodes.PLANE_MARK_COLORS[plane]
        # A deeper shade of the same mix: never lighter in any channel.
        assert all(0.0 <= value <= 1.0 for value in mark), (plane, mark)
        assert all(deeper <= pale for deeper, pale in zip(mark, colour)), (plane, mark)
        assert sum(mark) / 3.0 < sum(colour) / 3.0, (plane, mark)
        # The same mix, only deeper: the channels keep their order, so a grey or
        # an off-hue mark cannot pass.
        assert [sorted(mark).index(value) for value in mark] == [
            sorted(colour).index(value) for value in colour
        ], (plane, mark, colour)
        # Readable on a white background and on the dark 3D one.
        assert contrast(mark, (1.0, 1.0, 1.0)) >= 3.0, (plane, contrast(mark, (1.0, 1.0, 1.0)))
        assert contrast(mark, (0.2, 0.2, 0.2)) >= 3.0, (plane, contrast(mark, (0.2, 0.2, 0.2)))


def test_the_plane_and_snap_icons_carry_the_plane_colours():
    # The old axis colours, one per plane, must be gone from both icons.
    replaced = {"XY": "#4d80f2", "XZ": "#40bf59", "YZ": "#eb4d47"}
    icons = os.path.join(_ADDON_ROOT, "Resources", "Icons")
    for plane in ("XY", "XZ", "YZ"):
        code = "#{:02x}{:02x}{:02x}".format(
            *(int(round(float(c) * 255.0)) for c in nodes.PLANE_COLORS[plane])
        )
        for name in (
            "Sketch3DPlane{}.svg".format(plane),
            "Sketch3DSnap{}.svg".format(plane),
        ):
            with open(os.path.join(icons, name), "r", encoding="utf-8") as handle:
                svg = handle.read()
            assert code in svg, (name, code)
            assert replaced[plane] not in svg, (name, replaced[plane])
            # No path may keep a third colour: the plane icon has one colour,
            # and a snap icon adds only the amber of its ring and dot.
            hexes = set(re.findall(r"#[0-9a-fA-F]{6}", svg))
            allowed = {code}
            if name.startswith("Sketch3DSnap"):
                allowed |= {"#ffc44d", "#d97819", "#c26a12"}
            # The XY snap icon also draws a dark rim round its grid, so that the
            # button does not read as Snap Points at toolbar size.
            if name == "Sketch3DSnapXY.svg":
                # The rim is the point of that icon, so require it, not just allow it.
                assert "#40391a" in svg, name
                allowed.add("#40391a")
            assert hexes <= allowed, (name, hexes - allowed)


def test_the_endless_axes_stay_out_of_fit_all():
    import pivy.coin as coin

    builder = nodes.SketchNodes()
    builder.update(
        points=[(0, 0, 0)],
        segments=[],
        plane_size=100.0,
        editing=True,
        axis_reach=250.0,
    )

    def find_skip(node):
        try:
            if node.getTypeId().getName() == "SoSkipBoundingGroup":
                return node
        except AttributeError:
            return None
        try:
            for index in range(node.getNumChildren()):
                found = find_skip(node.getChild(index))
                if found is not None:
                    return found
        except AttributeError:
            pass
        return None

    entry = coin.SoType.fromName("SoSkipBoundingGroup")
    if entry is not None and entry.createInstance() is not None:
        # This build has the node FreeCAD's own Sketcher uses: the axes are in
        # it, and its mode already excludes them, so a fit does not stretch the
        # view out to their far ends.
        group = find_skip(builder.axis_root)
        assert group is not None
        assert group.getField("mode").getValue() == 1, group.getField("mode").getValue()
    # Closed, the short triad is ordinary drawing and is fitted like the rest.
    builder.update(points=[(0, 0, 0)], segments=[], plane_size=100.0)
    assert find_skip(builder.axis_root) is None


def test_the_origin_axes_run_across_the_view_while_the_sketch_is_open():
    builder = nodes.SketchNodes()
    builder.update(
        points=[(0, 0, 0)],
        segments=[],
        plane_size=100.0,
        grid_spacing=10.0,
        editing=True,
        axis_reach=250.0,
    )
    # The camera says the axes must go 250 units to cross the view; they run
    # both ways through the origin, so they leave it on every side.
    coordinates = collect_coordinates(builder.axis_root)
    reach = nodes.axis_length(100.0, 250.0)
    assert reach == 250.0, reach
    for axis in range(3):
        for sign in (1.0, -1.0):
            expected = [0.0, 0.0, 0.0]
            expected[axis] = sign * reach
            assert any(close_point(point, expected) for point in coordinates), (
                axis,
                sign,
                coordinates,
            )

    # A new zoom reshapes only the axes; the plane's grid is not rebuilt.
    planes = builder.plane_rebuilds
    builder.set_axis_reach(500.0)
    assert builder.plane_rebuilds == planes
    coordinates = collect_coordinates(builder.axis_root)
    assert any(close_point(point, (500.0, 0.0, 0.0)) for point in coordinates)
    assert any(close_point(point, (0.0, -500.0, 0.0)) for point in coordinates)

    # Closed, the triad is the short marker again and only points out.
    builder.update(points=[(0, 0, 0)], segments=[], plane_size=100.0)
    coordinates = collect_coordinates(builder.axis_root)
    short = nodes.axis_length(100.0)
    assert max(abs(value) for point in coordinates for value in point) <= short + 1e-9
    assert all(value >= -1e-9 for point in coordinates for value in point)


def test_the_endless_axes_are_drawn_chosen_by_the_view():
    """The triad is the axes' projection across the view, at one depth."""
    builder = nodes.SketchNodes()
    builder.update(
        points=[(0, 0, 0)],
        segments=[],
        plane_size=100.0,
        editing=True,
        axis_reach=250.0,
        axis_view=(0.0, 0.0, 1.0),
    )
    coordinates = collect_coordinates(builder.axis_root)
    # Looking down Z, X and Y cross the view; Z is the line of sight, so only
    # its origin dot is left.
    assert any(close_point(point, (250.0, 0.0, 0.0)) for point in coordinates)
    assert any(close_point(point, (0.0, 250.0, 0.0)) for point in coordinates)
    assert not any(close_point(point, (0.0, 0.0, 250.0)) for point in coordinates)
    # One depth for the whole triad: a far zoom's narrow clipping slab cannot
    # cut the ends off.
    assert all(abs(point[2]) <= 1e-6 for point in coordinates)

    # From the side, Z is drawn again, and the triad turns with the view.
    builder.set_axis_reach(250.0, (1.0, 0.0, 0.0))
    coordinates = collect_coordinates(builder.axis_root)
    assert any(close_point(point, (0.0, 0.0, 250.0)) for point in coordinates)
    assert all(abs(point[0]) <= 1e-6 for point in coordinates)


def test_planes_only_show_while_the_sketch_is_open():
    """The planes are editing furniture: closed, the view keeps the geometry."""
    builder = nodes.SketchNodes()
    # Off the world planes, so there is a sketch plane of its own to hide.
    builder.update(points=[(0, 0, 0)], segments=[], plane_origin=(0, 0, 7))
    assert builder.global_root.getNumChildren() == 0, (
        builder.global_root.getNumChildren()
    )
    # Only the origin triad stays: no grid, no outline, no coloured planes.
    assert builder.plane_root.getNumChildren() == 0, builder.plane_root.getNumChildren()
    assert builder.axis_root.getNumChildren() == 1, builder.axis_root.getNumChildren()

    builder.update(
        points=[(0, 0, 0)], segments=[], plane_origin=(0, 0, 7), editing=True
    )
    assert builder.global_root.getNumChildren() == 6, (
        builder.global_root.getNumChildren()
    )
    assert builder.plane_root.getNumChildren() >= 2, builder.plane_root.getNumChildren()

    # Closing the panel again takes them away.
    builder.update(points=[(0, 0, 0)], segments=[], plane_origin=(0, 0, 7))
    assert builder.global_root.getNumChildren() == 0
    assert builder.plane_root.getNumChildren() == 0
    assert builder.axis_root.getNumChildren() == 1


def test_plane_is_drawn_without_an_opaque_face():
    """The working plane must be see-through: grid and border only."""
    import pivy.coin as coin

    builder = nodes.SketchNodes()
    # Off the world planes, so the sketch plane draws its own grid and outline.
    builder.update(
        points=[],
        segments=[],
        plane_size=80,
        grid_spacing=10,
        plane_origin=(0, 0, 7),
        editing=True,
    )

    def face_count(root):
        total = 0
        for index in range(root.getNumChildren()):
            child = root.getChild(index)
            if isinstance(child, (coin.SoIndexedFaceSet, coin.SoFaceSet)):
                total += 1
            elif hasattr(child, "getNumChildren"):
                total += face_count(child)
        return total

    assert face_count(builder.plane_root) == 0, face_count(builder.plane_root)
    assert builder.plane_root.getNumChildren() >= 2, builder.plane_root.getNumChildren()


def test_find_constraints_matches_the_kind_and_the_points():
    document = App.newDocument("find_constraints")
    sketch = core.create(document)
    core.set_auto_remove_redundants(sketch, False)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [first], "value": 4.0}
    )
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [first], "value": -4.0}
    )
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXZ", "refs": [first], "value": 2.0}
    )
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [second], "value": 7.0}
    )

    assert core.find_constraints(sketch, "PlaneDistanceXY", [first]) == [0, 1]
    assert core.find_constraints(sketch, "PlaneDistanceXY", [second]) == [3]
    assert core.find_constraints(sketch, "PlaneDistanceXZ", [second]) == []
    App.closeDocument(document.Name)


def test_set_plane_distance_keeps_one_and_reports_its_row():
    document = App.newDocument("set_plane_distance")
    sketch = core.create(document)
    core.set_auto_remove_redundants(sketch, False)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [first], "value": 5.0}
    )
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXZ", "refs": [first], "value": 3.0}
    )
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [first], "value": -5.0}
    )
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [second], "value": 9.0}
    )

    # The first row is kept, the duplicate beyond the XZ one goes, and the
    # other point's distance is not touched.  Tuple refs are refs too.
    assert core.set_plane_distance(sketch, "PlaneDistanceXY", (first,), 4.0) == 0
    assert core.constraints_of(sketch) == [
        {"type": "PlaneDistanceXY", "refs": [first], "value": 4.0},
        {"type": "PlaneDistanceXZ", "refs": [first], "value": 3.0},
        {"type": "PlaneDistanceXY", "refs": [second], "value": 9.0},
    ], core.constraints_of(sketch)
    App.closeDocument(document.Name)


def test_set_plane_distances_holds_every_point_at_one_value():
    document = App.newDocument("set_plane_distances")
    sketch = core.create(document)
    core.set_auto_remove_redundants(sketch, False)
    for position in ((0, 0, 0), (10, 0, 0), (0, 5, 5)):
        core.add_point(sketch, position)
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [0], "value": 5.0}
    )
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [0], "value": -5.0}
    )
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXZ", "refs": [2], "value": 2.0}
    )

    assert core.set_plane_distances(sketch, "PlaneDistanceXY", [0, 1, 2, 0, 99], 3.0) == 3
    assert core.set_plane_distances(sketch, "Bogus", [0, 1], 3.0) == 0
    constraints = core.constraints_of(sketch)
    assert constraints == [
        {"type": "PlaneDistanceXY", "refs": [0], "value": 3.0},
        {"type": "PlaneDistanceXZ", "refs": [2], "value": 2.0},
        {"type": "PlaneDistanceXY", "refs": [1], "value": 3.0},
        {"type": "PlaneDistanceXY", "refs": [2], "value": 3.0},
    ], constraints
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    for index in range(3):
        point = tuple(sketch.Points[index])
        assert abs(point[2] - 3.0) < 1e-6, (index, point)
    assert abs(tuple(sketch.Points[2])[1] - 2.0) < 1e-6, tuple(sketch.Points[2])
    App.closeDocument(document.Name)


def test_set_plane_distance_keeps_the_row_it_is_given():
    """The list editor keeps the row that was edited, wherever it sits."""
    document = App.newDocument("set_plane_distance_keep")
    sketch = core.create(document)
    core.set_auto_remove_redundants(sketch, False)
    first = core.add_point(sketch, (0, 0, 0))
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [first], "value": 5.0}
    )
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXZ", "refs": [first], "value": 3.0}
    )
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [first], "value": -5.0}
    )

    # Keeping row 2 drops row 0, so the kept constraint lands at 1.
    assert core.set_plane_distance(sketch, "PlaneDistanceXY", [first], 7.0, index=2) == 1
    constraints = core.constraints_of(sketch)
    assert constraints == [
        {"type": "PlaneDistanceXZ", "refs": [first], "value": 3.0},
        {"type": "PlaneDistanceXY", "refs": [first], "value": 7.0},
    ], constraints
    App.closeDocument(document.Name)


def test_set_plane_distance_refuses_a_missing_kind_or_a_bad_value():
    document = App.newDocument("set_plane_distance_edges")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    core.add_constraint(
        sketch, {"type": "PlaneDistanceXY", "refs": [first], "value": 5.0}
    )
    before = core.constraints_of(sketch)

    assert core.set_plane_distance(sketch, "PlaneDistanceXZ", [first], 3.0) is None
    assert core.set_plane_distance(sketch, "PlaneDistanceXY", [first], float("nan")) is None
    assert core.constraints_of(sketch) == before, core.constraints_of(sketch)
    App.closeDocument(document.Name)


def test_construction_geometry_leaves_the_shape_and_keeps_its_flags():
    """Scaffolding is solved and named by the panel, but is not in the shape."""
    document = App.newDocument("construction_shape")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    third = core.add_point(sketch, (10, 10, 0))
    fourth = core.add_point(sketch, (20, 10, 0))
    core.add_segment(sketch, first, second)
    core.add_segment(sketch, second, third)
    core.add_segment(sketch, third, fourth)
    document.recompute()

    assert core.construction(sketch, "Segment") == [False, False, False]
    assert core.construction(sketch, "Point") == [False, False, False, False]
    assert len(sketch.Shape.Edges) == 3, sketch.Shape.Edges

    # A construction segment is out of the shape, and has no Edge name.
    assert core.toggle_construction(sketch, segments=[1]) == (1, True)
    document.recompute()
    assert core.construction(sketch, "Segment") == [False, True, False]
    assert len(sketch.Shape.Edges) == 2, sketch.Shape.Edges
    assert core.segment_edge_name(sketch, 1) is None
    assert core.segment_edge_name(sketch, 2) == "Edge2", core.segment_edge_name(
        sketch, 2
    )
    assert sketch.getSubObjects()[:2] == ("Edge1", "Edge2"), sketch.getSubObjects()
    carrier = core.shape_carrier(sketch)
    assert carrier is not None and len(carrier.Shape.Edges) == 2, carrier

    # A construction point has no Vertex name, and no vertex in the shape.
    vertices = len(sketch.Shape.Vertexes)
    assert core.toggle_construction(sketch, points=[second]) == (1, True)
    document.recompute()
    assert core.vertex_name(sketch, second) is None, core.vertex_name(sketch, second)
    assert core.vertex_name(sketch, third) == "Vertex2", core.vertex_name(sketch, third)
    assert core.point_of_vertex(sketch, 1) == third
    assert len(sketch.Shape.Vertexes) == vertices - 1, len(sketch.Shape.Vertexes)

    # Asking again brings the edge back into the profile.
    assert core.toggle_construction(sketch, segments=[1]) == (1, False)
    document.recompute()
    assert len(sketch.Shape.Edges) == 3, sketch.Shape.Edges
    assert core.segment_edge_name(sketch, 1) == "Edge2", core.segment_edge_name(
        sketch, 1
    )

    App.closeDocument(document.Name)


def test_single_wire_joins_a_tangent_chain_and_its_binder():
    """SingleWire makes one wire, and a binder of the sketch follows it."""
    document = App.newDocument("single_wire_chain")
    sketch = core.create(document)
    points = [(0, 0, 0), (10, 0, 0), (20, 0, 0), (30, 0, 0)]
    indices = [core.add_point(sketch, point) for point in points]
    for first, second in zip(indices, indices[1:]):
        core.add_segment(sketch, first, second)
    document.recompute()

    # Off by default: the usual compound, one edge per segment.
    assert not sketch.SingleWire
    assert sketch.Shape.ShapeType == "Compound", sketch.Shape
    assert len(sketch.Shape.Edges) == 3, sketch.Shape.Edges

    sketch.SingleWire = True
    document.recompute()
    assert sketch.Shape.ShapeType == "Wire", sketch.Shape
    assert len(sketch.Shape.Edges) == 3, sketch.Shape.Edges
    assert len(sketch.Shape.Wires) == 1, sketch.Shape.Wires
    assert sketch.Shape.isValid()
    assert sketch.SingleWireStatus == "one wire (3 edges)", sketch.SingleWireStatus
    assert abs(float(sketch.SingleWireLength) - 30.0) < 1e-6, sketch.SingleWireLength
    assert sketch.getEditorMode("SingleWireLength") == ["ReadOnly"], (
        sketch.getEditorMode("SingleWireLength")
    )
    length_status = sketch.getPropertyStatus("SingleWireLength")
    assert "ReadOnly" in length_status and "NoRecompute" in length_status, (
        length_status
    )
    assert "Hidden" not in length_status, length_status

    # The mirror keeps element order, so Edge<n> names the same element there.
    carrier = core.shape_carrier(sketch)
    assert carrier is not None
    assert carrier.Shape.ShapeType == "Compound", carrier.Shape
    assert len(carrier.Shape.Edges) == 3, carrier.Shape.Edges

    if PartDesign is not None:
        binder = document.addObject("PartDesign::SubShapeBinder", "Binder")
        binder.Support = [(sketch, [])]
        document.recompute()
        assert binder.Shape.ShapeType == "Wire", binder.Shape
        assert len(binder.Shape.Edges) == 3, binder.Shape.Edges

        # Turning the option off puts the sketch's compound shape back.  A
        # binder already made keeps the wire FreeCAD gave it; make it again to
        # follow the compound.
        sketch.SingleWire = False
        document.recompute()
        assert sketch.Shape.ShapeType == "Compound", sketch.Shape
        assert sketch.SingleWireStatus == "", sketch.SingleWireStatus
        assert abs(float(sketch.SingleWireLength)) < 1e-9, sketch.SingleWireLength

    App.closeDocument(document.Name)


def test_a_saved_single_wire_fills_in_a_missing_length_property():
    """A file saved before SingleWireLength existed gets its wire length."""
    path = os.path.join(tempfile.gettempdir(), "sketch3d_single_wire_length.FCStd")
    if os.path.exists(path):
        os.remove(path)
    document = App.newDocument("single_wire_length_restore")
    sketch = core.create(document)
    for x in (0, 10, 20, 30):
        core.add_point(sketch, (x, 0, 0))
    for index in range(3):
        core.add_segment(sketch, index, index + 1)
    sketch.SingleWire = True
    document.recompute()
    assert abs(float(sketch.SingleWireLength) - 30.0) < 1e-6
    # Simulate a file saved before the length property was added.
    sketch.removeProperty("SingleWireLength")
    assert not hasattr(sketch, "SingleWireLength")
    document.saveAs(path)
    App.closeDocument(document.Name)

    reopened = App.openDocument(path)
    restored = reopened.getObject("Sketch3D")
    assert restored is not None
    assert restored.SingleWireStatus == "one wire (3 edges)", restored.SingleWireStatus
    assert abs(float(restored.SingleWireLength) - 30.0) < 1e-6, (
        restored.SingleWireLength
    )
    App.closeDocument(reopened.Name)
    os.remove(path)


def test_a_single_wire_is_one_sweep_path():
    """The whole mirror, picked in one step, sweeps along all of its edges."""
    document = App.newDocument("single_wire_sweep")
    sketch = core.create(document)
    for x in (0, 10, 20, 30):
        core.add_point(sketch, (x, 0, 0))
    for index in range(3):
        core.add_segment(sketch, index, index + 1)
    sketch.SingleWire = True
    document.recompute()
    assert sketch.Shape.ShapeType == "Wire", sketch.Shape

    profile = document.addObject("Part::Feature", "Profile")
    profile.Shape = Part.Wire(
        [Part.Circle(App.Vector(0, 0, 0), App.Vector(1, 0, 0), 2).toShape()]
    )
    sweep = document.addObject("Part::Sweep", "Sweep")
    sweep.Sections = [profile]
    sweep.Spine = core.shape_carrier(sketch)
    sweep.Solid = True
    document.recompute()

    # A 2 mm radius along a 30 mm path: all three edges are in the path.
    assert sweep.Shape.isValid(), sweep.Shape
    assert len(sweep.Shape.Solids) == 1, sweep.Shape
    assert abs(sweep.Shape.Volume - math.pi * 4 * 30) < 1e-6, sweep.Shape.Volume
    App.closeDocument(document.Name)


def test_a_single_wire_binder_is_one_additive_pipe_path():
    """A wire binder of the sketch is a whole path for PartDesign."""
    if PartDesign is None or Sketcher is None:
        return
    document = App.newDocument("single_wire_pipe")
    sketch = core.create(document)
    for x in (0, 10, 20, 30):
        core.add_point(sketch, (x, 0, 0))
    for index in range(3):
        core.add_segment(sketch, index, index + 1)
    sketch.SingleWire = True
    document.recompute()

    body = document.addObject("PartDesign::Body", "Body")
    profile = body.newObject("Sketcher::SketchObject", "Profile")
    profile.addGeometry(
        Part.Circle(App.Vector(0, 0, 0), App.Vector(1, 0, 0), 2), False
    )
    binder = body.newObject("PartDesign::SubShapeBinder", "Binder")
    binder.Support = [(sketch, [])]
    document.recompute()
    assert binder.Shape.ShapeType == "Wire", binder.Shape

    pipe = body.newObject("PartDesign::AdditivePipe", "Pipe")
    pipe.Profile = profile
    pipe.Spine = binder
    document.recompute()
    assert pipe.Shape.isValid(), pipe.Shape
    assert len(pipe.Shape.Solids) == 1, pipe.Shape
    assert abs(pipe.Shape.Volume - math.pi * 4 * 30) < 1e-6, pipe.Shape.Volume
    App.closeDocument(document.Name)


def test_single_wire_refuses_a_branch():
    """Three edges at one point are a branch, not a chain."""
    document = App.newDocument("single_wire_branch")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    middle = core.add_point(sketch, (10, 0, 0))
    last = core.add_point(sketch, (20, 0, 0))
    side = core.add_point(sketch, (10, 10, 0))
    core.add_segment(sketch, first, middle)
    core.add_segment(sketch, middle, last)
    core.add_segment(sketch, middle, side)
    sketch.SingleWire = True
    document.recompute()

    assert sketch.Shape.ShapeType == "Compound", sketch.Shape
    assert len(sketch.Shape.Edges) == 3, sketch.Shape.Edges
    assert sketch.SingleWireStatus.startswith("not one wire"), (
        sketch.SingleWireStatus
    )
    assert "branch" in sketch.SingleWireStatus, sketch.SingleWireStatus
    assert abs(float(sketch.SingleWireLength)) < 1e-9, sketch.SingleWireLength
    App.closeDocument(document.Name)


def test_single_wire_joins_a_corner_that_is_not_tangent():
    """A right angle is one joint, so the two edges make one wire."""
    document = App.newDocument("single_wire_corner")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    corner = core.add_point(sketch, (10, 0, 0))
    last = core.add_point(sketch, (10, 10, 0))
    core.add_segment(sketch, first, corner)
    core.add_segment(sketch, corner, last)
    sketch.SingleWire = True
    document.recompute()

    assert sketch.Shape.ShapeType == "Wire", sketch.Shape
    assert len(sketch.Shape.Edges) == 2, sketch.Shape.Edges
    assert sketch.Shape.isValid()
    assert not sketch.Shape.isClosed()
    assert sketch.SingleWireStatus == "one wire (2 edges)", sketch.SingleWireStatus
    assert abs(float(sketch.SingleWireLength) - 20.0) < 1e-6, sketch.SingleWireLength
    App.closeDocument(document.Name)


def test_single_wire_joins_a_non_tangent_arc_in_reverse_order():
    """Straight arms meet a reversed arc at sharp corners in one wire."""
    document = App.newDocument("single_wire_corner_arc")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    arc_start = core.add_point(sketch, (10, 0, 0))
    arc_middle = core.add_point(sketch, (15, 5, 0))
    arc_end = core.add_point(sketch, (20, 0, 0))
    after = core.add_point(sketch, (30, 0, 0))
    core.add_segment(sketch, start, arc_start)
    # Store the arc backwards so the chain has to reverse it at the joint.
    core.add_arc(sketch, arc_end, arc_middle, arc_start)
    core.add_segment(sketch, arc_end, after)
    sketch.SingleWire = True
    document.recompute()

    assert sketch.Shape.ShapeType == "Wire", sketch.Shape
    assert len(sketch.Shape.Edges) == 3, sketch.Shape.Edges
    assert any(
        isinstance(edge.Curve, Part.Circle) for edge in sketch.Shape.Edges
    ), sketch.Shape.Edges
    assert sketch.Shape.isValid()
    assert not sketch.Shape.isClosed()
    assert sketch.SingleWireStatus == "one wire (3 edges)", sketch.SingleWireStatus
    expected = 20.0 + math.pi * 5.0
    assert abs(float(sketch.SingleWireLength) - expected) < 1e-6, (
        sketch.SingleWireLength,
        expected,
    )
    App.closeDocument(document.Name)


def test_single_wire_closes_a_non_tangent_loop():
    """Four lines with sharp corners make one closed wire."""
    document = App.newDocument("single_wire_rectangle")
    sketch = core.create(document)
    corners = [
        core.add_point(sketch, point)
        for point in ((0, 0, 0), (10, 0, 0), (10, 5, 0), (0, 5, 0))
    ]
    for index in range(4):
        core.add_segment(sketch, corners[index], corners[(index + 1) % 4])
    sketch.SingleWire = True
    document.recompute()

    assert sketch.Shape.ShapeType == "Wire", sketch.Shape
    assert len(sketch.Shape.Edges) == 4, sketch.Shape.Edges
    assert sketch.Shape.isValid()
    assert sketch.Shape.isClosed()
    assert sketch.SingleWireStatus == "one wire (4 edges)", sketch.SingleWireStatus
    assert abs(float(sketch.SingleWireLength) - 30.0) < 1e-6, sketch.SingleWireLength
    App.closeDocument(document.Name)


def test_single_wire_orders_edges_drawn_out_of_order():
    """The chain is not the drawing order, and one segment runs backwards."""
    document = App.newDocument("single_wire_order")
    sketch = core.create(document)
    points = [(0, 0, 0), (10, 0, 0), (20, 0, 0), (30, 0, 0)]
    indices = [core.add_point(sketch, point) for point in points]
    core.add_segment(sketch, indices[3], indices[2])
    core.add_segment(sketch, indices[0], indices[1])
    core.add_segment(sketch, indices[1], indices[2])
    sketch.SingleWire = True
    document.recompute()

    assert sketch.Shape.ShapeType == "Wire", sketch.Shape
    assert len(sketch.Shape.Edges) == 3, sketch.Shape.Edges
    assert sketch.SingleWireStatus == "one wire (3 edges)", sketch.SingleWireStatus
    App.closeDocument(document.Name)


def test_single_wire_joins_a_tangent_arc():
    """A line, a tangent quarter arc and a tangent line make one wire."""
    document = App.newDocument("single_wire_arc")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    corner = core.add_point(sketch, (10, 0, 0))
    middle = core.add_point(
        sketch, (10 + 10 / math.sqrt(2), 10 - 10 / math.sqrt(2), 0)
    )
    end = core.add_point(sketch, (20, 10, 0))
    after = core.add_point(sketch, (20, 20, 0))
    core.add_segment(sketch, start, corner)
    core.add_arc(sketch, corner, middle, end)
    core.add_segment(sketch, end, after)
    sketch.SingleWire = True
    document.recompute()

    assert sketch.Shape.ShapeType == "Wire", sketch.Shape
    assert len(sketch.Shape.Edges) == 3, sketch.Shape.Edges
    assert any(
        isinstance(edge.Curve, Part.Circle) for edge in sketch.Shape.Edges
    ), sketch.Shape.Edges
    assert not sketch.Shape.isClosed()
    expected = 10.0 + math.pi * 10.0 / 2.0 + 10.0
    assert abs(float(sketch.SingleWireLength) - expected) < 1e-6, (
        sketch.SingleWireLength,
        expected,
    )
    App.closeDocument(document.Name)


def test_single_wire_closes_a_tangent_loop():
    """Two tangent semicircles make one closed wire."""
    document = App.newDocument("single_wire_loop")
    sketch = core.create(document)
    bottom = core.add_point(sketch, (0, 0, 0))
    top = core.add_point(sketch, (0, 10, 0))
    left = core.add_point(sketch, (-5, 5, 0))
    right = core.add_point(sketch, (5, 5, 0))
    core.add_arc(sketch, bottom, left, top)
    core.add_arc(sketch, top, right, bottom)
    sketch.SingleWire = True
    document.recompute()

    assert sketch.Shape.ShapeType == "Wire", sketch.Shape
    assert len(sketch.Shape.Edges) == 2, sketch.Shape.Edges
    assert sketch.Shape.isClosed()

    # FreeCAD makes a face of a closed binder by default; MakeFace turns that
    # off and leaves the one closed wire.
    if PartDesign is not None:
        binder = document.addObject("PartDesign::SubShapeBinder", "Binder")
        binder.Support = [(sketch, [])]
        document.recompute()
        assert binder.Shape.ShapeType == "Face", binder.Shape
        assert len(binder.Shape.Faces) == 1, binder.Shape.Faces

        assert hasattr(binder, "MakeFace")
        binder.MakeFace = False
        document.recompute()
        assert binder.Shape.ShapeType == "Compound", binder.Shape
        assert len(binder.Shape.Wires) == 1, binder.Shape.Wires
        assert binder.Shape.Wires[0].isClosed(), binder.Shape.Wires

    App.closeDocument(document.Name)


def test_single_wire_takes_one_circle_by_itself():
    """A circle is a closed chain, but it cannot join another edge."""
    document = App.newDocument("single_wire_circle")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (5, 0, 0))
    core.add_circle(sketch, centre, rim, (0, 0, 1))
    document.recompute()
    assert sketch.Shape.ShapeType == "Compound", sketch.Shape

    sketch.SingleWire = True
    document.recompute()
    assert sketch.Shape.ShapeType == "Wire", sketch.Shape
    assert len(sketch.Shape.Edges) == 1, sketch.Shape.Edges
    assert sketch.Shape.isClosed()
    assert abs(float(sketch.SingleWireLength) - 2.0 * math.pi * 5.0) < 1e-6, (
        sketch.SingleWireLength
    )

    # A second circle is a second closed chain, so the shape stays a compound.
    other_centre = core.add_point(sketch, (20, 0, 0))
    other_rim = core.add_point(sketch, (25, 0, 0))
    core.add_circle(sketch, other_centre, other_rim, (0, 0, 1))
    document.recompute()
    assert sketch.Shape.ShapeType == "Compound", sketch.Shape
    assert len(sketch.Shape.Edges) == 2, sketch.Shape.Edges
    assert abs(float(sketch.SingleWireLength)) < 1e-9, sketch.SingleWireLength
    App.closeDocument(document.Name)


def test_single_wire_refuses_two_separate_chains():
    """Two segments that do not meet are two wires, not one."""
    document = App.newDocument("single_wire_two_chains")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    third = core.add_point(sketch, (20, 0, 0))
    fourth = core.add_point(sketch, (30, 0, 0))
    core.add_segment(sketch, first, second)
    core.add_segment(sketch, third, fourth)
    sketch.SingleWire = True
    document.recompute()

    assert sketch.Shape.ShapeType == "Compound", sketch.Shape
    assert len(sketch.Shape.Edges) == 2, sketch.Shape.Edges
    App.closeDocument(document.Name)


def test_single_wire_joins_two_points_tied_by_coincident():
    """A joint may be two sketch points the solver holds together."""
    document = App.newDocument("single_wire_coincident")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    left_end = core.add_point(sketch, (10, 0, 0))
    right_end = core.add_point(sketch, (12, 0, 0))
    last = core.add_point(sketch, (20, 0, 0))
    core.add_segment(sketch, first, left_end)
    core.add_segment(sketch, right_end, last)
    core.add_constraint(
        sketch, {"type": "Coincident", "refs": [left_end, right_end]}
    )
    report = core.solve(sketch)
    assert report["ok"], report

    sketch.SingleWire = True
    document.recompute()
    assert sketch.Shape.ShapeType == "Wire", sketch.Shape
    assert len(sketch.Shape.Edges) == 2, sketch.Shape.Edges
    App.closeDocument(document.Name)


def test_single_wire_ignores_construction_edges():
    """Construction geometry is not part of the wire, and cannot branch it."""
    document = App.newDocument("single_wire_construction")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    middle = core.add_point(sketch, (10, 0, 0))
    last = core.add_point(sketch, (20, 0, 0))
    side = core.add_point(sketch, (10, 10, 0))
    core.add_segment(sketch, first, middle)
    core.add_segment(sketch, middle, last)
    core.add_segment(sketch, middle, side)
    core.toggle_construction(sketch, segments=[2])
    sketch.SingleWire = True
    document.recompute()

    assert sketch.Shape.ShapeType == "Wire", sketch.Shape
    assert len(sketch.Shape.Edges) == 2, sketch.Shape.Edges
    App.closeDocument(document.Name)


def test_toggling_construction_moves_the_whole_selection_together():
    document = App.newDocument("construction_toggle")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    middle = core.add_point(sketch, (5, 4, 0))
    core.add_segment(sketch, first, second)
    core._set_arcs(sketch, [(first, middle, second)])
    document.recompute()

    # A single element flips on its own.
    assert core.toggle_construction(sketch, points=[middle]) == (1, True)
    assert core.is_construction(sketch, "Point", middle)
    assert not core.is_construction(sketch, "Point", first)

    # A mixed selection all becomes construction in one press.
    assert core.toggle_construction(sketch, points=[first], segments=[0]) == (2, True)
    assert core.construction(sketch, "Segment") == [True]
    assert core.is_construction(sketch, "Point", first)
    assert core.toggle_construction(sketch, arcs=[0]) == (1, True)
    assert core.construction(sketch, "Arc") == [True]

    # Everything already construction goes back in one press.
    assert core.toggle_construction(
        sketch, points=[first, middle], segments=[0], arcs=[0]
    ) == (4, False)
    assert core.construction(sketch, "Point") == [False, False, False]
    assert core.construction(sketch, "Segment") == [False]
    assert core.construction(sketch, "Arc") == [False]

    # Nothing selected, and indices that are not there, change nothing.
    assert core.toggle_construction(sketch) == (0, False)
    assert core.toggle_construction(sketch, points=[99], arcs=[7]) == (0, False)
    assert core.construction(sketch, "Point") == [False, False, False]

    App.closeDocument(document.Name)


def test_construction_flags_follow_their_geometry_through_edits():
    """Deleting geometry must not leave the flags on their neighbours."""
    document = App.newDocument("construction_edits")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    third = core.add_point(sketch, (10, 10, 0))
    fourth = core.add_point(sketch, (20, 10, 0))
    core.add_segment(sketch, first, second)
    core.add_segment(sketch, second, third)
    core.add_segment(sketch, third, fourth)
    core.set_construction(sketch, "Point", third, True)
    core.toggle_construction(sketch, segments=[0, 2])
    assert core.construction(sketch, "Segment") == [True, False, True]

    # The segment between the two scaffolding ones goes: both flags stay put.
    assert core.delete_segment(sketch, 1)
    assert core.construction(sketch, "Segment") == [True, True]
    assert core.construction(sketch, "Point") == [False, False, True, False]
    # The last segment goes, and the two points only it used go with it.
    assert core.delete_segment(sketch, 1)
    assert core.construction(sketch, "Segment") == [True]
    assert core.construction(sketch, "Point") == [False, False]
    assert core.segments(sketch) == [(0, 1)], core.segments(sketch)

    # A point that goes takes its flag, and the segment it carried.
    core.set_construction(sketch, "Point", 1, True)
    assert core.delete_point(sketch, 1)
    assert core.construction(sketch, "Point") == [False]
    assert core.segments(sketch) == []
    assert core.construction(sketch, "Segment") == []

    # A fillet of two construction arms is construction too: scaffolding stays
    # scaffolding, so the rounded corner does not turn into profile.
    document2 = App.newDocument("construction_fillet_flags")
    rounded = core.create(document2)
    corner = core.add_point(rounded, (0, 0, 0))
    right = core.add_point(rounded, (10, 0, 0))
    up = core.add_point(rounded, (0, 10, 0))
    core.add_segment(rounded, corner, right)
    core.add_segment(rounded, corner, up)
    core.toggle_construction(rounded, segments=[0, 1])
    core.fillet_corner(rounded, 0, 1, 2.0)
    document2.recompute()
    assert core.construction(rounded, "Segment") == [True, True]
    assert core.construction(rounded, "Arc") == [True]
    assert len(rounded.Shape.Edges) == 0, rounded.Shape.Edges
    assert rounded.getSubObjects() == (
        "Vertex1",
        "Vertex2",
        "Vertex3",
        "Vertex4",
        "Vertex5",
    ), rounded.getSubObjects()

    App.closeDocument(document.Name)
    App.closeDocument(document2.Name)


def test_a_fillet_of_one_construction_arm_stays_in_the_profile():
    """Scaffolding is kept only when the whole corner was scaffolding."""
    document = App.newDocument("construction_fillet_mixed")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    right = core.add_point(sketch, (10, 0, 0))
    up = core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, right)
    core.add_segment(sketch, corner, up)
    core.set_construction(sketch, "Segment", 0, True)
    core.fillet_corner(sketch, 0, 1, 2.0)
    document.recompute()
    assert core.construction(sketch, "Segment") == [True, False], core.construction(
        sketch, "Segment"
    )
    assert core.construction(sketch, "Arc") == [False], core.construction(
        sketch, "Arc"
    )
    assert len(sketch.Shape.Edges) == 2, sketch.Shape.Edges
    App.closeDocument(document.Name)


def test_a_sketch_without_the_construction_properties_still_works():
    """A document made before construction geometry has no flags at all."""
    document = App.newDocument("construction_old")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, first, second)
    for kind in ("Point", "Segment", "Arc"):
        sketch.removeProperty(core.CONSTRUCTION_PROPERTIES[kind])
        assert not hasattr(sketch, core.CONSTRUCTION_PROPERTIES[kind])
    document.recompute()

    assert core.construction(sketch, "Segment") == [False], core.construction(
        sketch, "Segment"
    )
    assert len(sketch.Shape.Edges) == 1, sketch.Shape.Edges

    # The first write brings the property back, and the flag works from then on.
    assert core.toggle_construction(sketch, segments=[0]) == (1, True)
    assert hasattr(sketch, "ConstructionSegments")
    document.recompute()
    assert len(sketch.Shape.Edges) == 0, sketch.Shape.Edges
    App.closeDocument(document.Name)


def test_construction_flags_survive_a_save_and_reload():
    path = os.path.join(tempfile.gettempdir(), "sketch3d_construction.FCStd")
    if os.path.exists(path):
        os.remove(path)
    document = App.newDocument("construction_save")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    third = core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, first, second)
    core.add_segment(sketch, first, third)
    core.toggle_construction(sketch, segments=[0], points=[second])
    document.recompute()
    document.saveAs(path)
    App.closeDocument(document.Name)

    reopened = App.openDocument(path)
    restored = reopened.getObject("Sketch3D")
    assert restored is not None
    assert core.construction(restored, "Segment") == [True, False], core.construction(
        restored, "Segment"
    )
    assert core.construction(restored, "Point") == [False, True, False]
    assert len(restored.Shape.Edges) == 1, restored.Shape.Edges
    assert restored.getSubObjects() == (
        "Edge1",
        "Vertex1",
        "Vertex2",
    ), restored.getSubObjects()

    App.closeDocument(reopened.Name)
    os.remove(path)


def test_construction_geometry_is_drawn_blue_and_dashed():
    builder = nodes.SketchNodes()
    builder.update(
        points=[(0, 0, 0), (10, 0, 0), (0, 10, 0)],
        segments=[(0, 1), (0, 2)],
        construction_points=[1],
        construction_segments=[1],
        editing=True,
    )
    colours = collect_colors(builder.geometry_root)
    assert len(colours) == 4, colours
    assert close_color(colours[0], nodes.COLORS["line"]), colours
    assert close_color(colours[1], nodes.CONSTRUCTION_COLOR), colours
    assert close_color(colours[2], nodes.COLORS["point"]), colours
    assert close_color(colours[3], nodes.CONSTRUCTION_COLOR), colours
    assert collect_patterns(builder.geometry_root) == [0x3333], collect_patterns(
        builder.geometry_root
    )

    # Fixed profile geometry turns green.  Construction edges keep their plain
    # blue dashes even when fixed, with no green line along them; a fixed
    # construction point keeps a blue dot inside a larger green one.
    builder.update(
        points=[(0, 0, 0), (10, 0, 0), (0, 10, 0)],
        segments=[(0, 1), (0, 2)],
        construction_points=[1],
        construction_segments=[1],
        fixed_points=[0, 1, 2],
        fixed_segments=[0, 1],
        editing=True,
    )
    colours = collect_colors(builder.geometry_root)
    assert len(colours) == 5, colours
    assert close_color(colours[0], nodes.CONSTRAINED_COLOR), colours
    assert close_color(colours[1], nodes.CONSTRUCTION_COLOR), colours
    assert close_color(colours[2], nodes.CONSTRAINED_COLOR), colours
    assert close_color(colours[3], nodes.CONSTRAINED_COLOR), colours
    assert close_color(colours[4], nodes.CONSTRUCTION_COLOR), colours
    assert collect_patterns(builder.geometry_root) == [0x3333], collect_patterns(
        builder.geometry_root
    )
    sizes = collect_point_sizes(builder.geometry_root)
    assert nodes.DEFAULT_POINT_PIXELS in sizes, sizes
    assert nodes.DEFAULT_POINT_PIXELS + nodes.FIXED_MARK_POINTS in sizes, sizes

    # One free end leaves the construction edge plain blue and dashed, and its
    # fixed end point still gets the green ring behind the blue dot.
    builder.update(
        points=[(0, 0, 0), (10, 0, 0), (0, 10, 0)],
        segments=[(0, 1), (0, 2)],
        construction_points=[1],
        construction_segments=[1],
        fixed_points=[1],
        editing=True,
    )
    colours = collect_colors(builder.geometry_root)
    assert len(colours) == 5, colours
    assert close_color(colours[0], nodes.COLORS["line"]), colours
    assert close_color(colours[1], nodes.CONSTRUCTION_COLOR), colours
    assert close_color(colours[2], nodes.COLORS["point"]), colours
    assert close_color(colours[3], nodes.CONSTRAINED_COLOR), colours
    assert close_color(colours[4], nodes.CONSTRUCTION_COLOR), colours

    # Outside the task panel the sketch is its shape, and its shape has no
    # scaffolding: the ordinary geometry and points are all that is drawn.
    builder.update(
        points=[(0, 0, 0), (10, 0, 0), (0, 10, 0)],
        segments=[(0, 1), (0, 2)],
        construction_points=[1],
        construction_segments=[1],
    )
    assert builder.geometry_root.getNumChildren() == 2, (
        builder.geometry_root.getNumChildren()
    )
    assert collect_patterns(builder.geometry_root) == [], collect_patterns(
        builder.geometry_root
    )


def test_scene_graph():
    import pivy.coin as coin

    builder = nodes.SketchNodes()
    builder.update(
        points=[(0, 0, 0), (10, 0, 0), (10, 0, 5)],
        segments=[(0, 1), (1, 2)],
        plane_size=80,
        grid_spacing=10,
        plane_origin=(0, 0, 7),
        editing=True,
    )
    # The light, the two depth states and the seven scene layers, the axis and
    # snap ones among them.
    assert builder.root.getNumChildren() == 10, builder.root.getNumChildren()
    # Planes and axes draw without writing depth, then normal depth returns for
    # the geometry: that order is what keeps their lines from fighting.
    guide = builder.root.getChild(1)
    assert guide.getTypeId() == coin.SoDepthBuffer.getClassTypeId()
    assert bool(guide.getField("test").getValue()) is True
    assert bool(guide.getField("write").getValue()) is False
    assert builder.root.getChild(2).getNumChildren() == 6  # global planes
    assert builder.root.getChild(3).getNumChildren() == 2  # working plane
    assert builder.root.getChild(4).getNumChildren() == 1  # origin axes
    solid = builder.root.getChild(5)
    assert solid.getTypeId() == coin.SoDepthBuffer.getClassTypeId()
    assert bool(solid.getField("test").getValue()) is True
    assert bool(solid.getField("write").getValue()) is True
    assert builder.root.getChild(6).getNumChildren() == 2  # geometry
    assert builder.plane_root.getNumChildren() >= 2, builder.plane_root.getNumChildren()
    assert builder.geometry_root.getNumChildren() == 2, builder.geometry_root.getNumChildren()
    assert builder.highlight_root.getNumChildren() == 0

    builder.update(
        points=[(0, 0, 0), (10, 0, 0), (10, 0, 5)],
        segments=[(0, 1), (1, 2)],
        selected_points=[1],
        selected_segments=[1],
    )
    assert builder.highlight_root.getNumChildren() == 2, builder.highlight_root.getNumChildren()

    builder.update(points=[(0, 0, 0)], segments=[], show_plane=False, editing=True)
    assert builder.plane_root.getNumChildren() == 0
    assert builder.highlight_root.getNumChildren() == 0

    # The snap marker: a ring facing the view, plus the dot at its centre.
    builder.update(
        points=[(0, 0, 0)],
        segments=[],
        snap=((2.0, 3.0, 0.0), 4.0, (0.0, 0.0, 1.0)),
    )
    assert builder.snap_root.getNumChildren() == 2, (
        builder.snap_root.getNumChildren()
    )
    builder.update(points=[(0, 0, 0)], segments=[])
    assert builder.snap_root.getNumChildren() == 0, (
        builder.snap_root.getNumChildren()
    )


def test_an_arc_can_be_drawn_through_three_points():
    import math

    document = App.newDocument("sketch3d_add_arc")
    sketch = core.create(document)
    for position in ((-10, 0, 0), (0, 10, 0), (10, 0, 0)):
        core.add_point(sketch, position)
    index = core.add_arc(sketch, 0, 1, 2)
    assert index == 0, index
    assert core.arcs(sketch) == [(0, 1, 2)], core.arcs(sketch)
    document.recompute()

    edges = sketch.Shape.Edges
    assert len(edges) == 1, edges
    assert isinstance(edges[0].Curve, Part.Circle), edges[0].Curve
    # The half circle through the three points: radius 10, half a circle long.
    assert abs(edges[0].Curve.Radius - 10.0) < 1e-9, edges[0].Curve.Radius
    assert abs(edges[0].Length - math.pi * 10.0) < 1e-6, edges[0].Length

    # A construction arc is scaffolding: it leaves the sketch's shape.
    core.set_construction(sketch, "Arc", 0, True)
    document.recompute()
    assert len(sketch.Shape.Edges) == 0, sketch.Shape.Edges
    assert core.is_construction(sketch, "Arc", 0)

    # Deleting the arc takes the points only it used: nothing else is left.
    core.delete_arc(sketch, 0)
    assert core.arcs(sketch) == []
    assert len(sketch.Points) == 0, sketch.Points

    App.closeDocument(document.Name)


def test_a_symmetric_constraint_puts_the_third_point_between_the_others():
    doc = App.newDocument("sketch3d_symmetric")
    sketch = core.create(doc)
    first = core.add_point(sketch, (-10, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    middle = core.add_point(sketch, (2, 5, 1))
    index = core.add_constraint(
        sketch, {"type": "Symmetric", "refs": [first, second, middle]}
    )
    assert index == 0, index
    constraint = core.constraints_of(sketch)[0]
    assert core.constraint_text(constraint, sketch) == "Symmetric P1, P2 about P3", (
        core.constraint_text(constraint, sketch)
    )

    report = core.solve(sketch)
    assert report["ok"], report
    points = [tuple(point) for point in sketch.Points]
    for axis in range(3):
        assert (
            abs(points[first][axis] + points[second][axis] - 2.0 * points[middle][axis])
            < 1e-6
        ), points
    assert int(sketch.DoF) == 6, sketch.DoF
    assert "6 degree(s) of freedom left" in sketch.SolverMessage, sketch.SolverMessage

    # Held at both ends, only the middle point moves: exactly the midpoint, and
    # nothing is left free.
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [first], "value": [-10, 0, 0]}
    )
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [second], "value": [10, 0, 0]}
    )
    report = core.solve(sketch)
    assert report["ok"], report
    centre = tuple(sketch.Points[middle])
    assert (
        abs(centre[0]) < 1e-6 and abs(centre[1]) < 1e-6 and abs(centre[2]) < 1e-6
    ), centre
    assert int(sketch.DoF) == 0, sketch.DoF
    assert sketch.FullyConstrained, sketch.SolverMessage

    # Deleting a point the constraint uses takes the constraint with it.
    core.delete_point(sketch, first)
    kinds = [constraint.get("type") for constraint in core.constraints_of(sketch)]
    assert "Symmetric" not in kinds, kinds
    App.closeDocument(doc.Name)


def test_two_symmetries_on_one_pair_pull_both_centres_to_the_middle():
    """Two centres for the same pair are two constraints, not one repeated."""
    doc = App.newDocument("sketch3d_symmetric_centres")
    sketch = core.create(doc)
    first = core.add_point(sketch, (-30, 0, 0))
    second = core.add_point(sketch, (30, 0, 0))
    one = core.add_point(sketch, (0, 10, 0))
    other = core.add_point(sketch, (0, -10, 4))
    core.add_constraint(sketch, {"type": "Symmetric", "refs": [first, second, one]})
    core.add_constraint(sketch, {"type": "Symmetric", "refs": [second, first, other]})
    report = core.solve(sketch)
    assert report["ok"], report
    points = [tuple(point) for point in sketch.Points]
    for axis in range(3):
        assert abs(points[one][axis] - points[other][axis]) < 1e-6, points
        assert (
            abs(points[first][axis] + points[second][axis] - 2.0 * points[one][axis])
            < 1e-6
        ), points
    # Four points, two independent symmetries: six coordinates are still free.
    assert int(sketch.DoF) == 6, sketch.DoF
    App.closeDocument(doc.Name)


def test_a_symmetric_constraint_survives_a_save_and_reload():
    doc = App.newDocument("sketch3d_symmetric_save")
    sketch = core.create(doc)
    first = core.add_point(sketch, (-10, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    middle = core.add_point(sketch, (0, 5, 0))
    # Picked as the second point, the first, then the middle one: the order has
    # to come back the same, because the third reference is the point between.
    core.add_constraint(
        sketch, {"type": "Symmetric", "refs": [second, first, middle]}
    )
    core.solve(sketch)

    path = os.path.join(tempfile.gettempdir(), "sketch3d_symmetric.FCStd")
    if os.path.exists(path):
        os.remove(path)
    doc.saveAs(path)
    App.closeDocument(doc.Name)

    reopened = App.openDocument(path)
    restored = reopened.getObject("Sketch3D")
    assert restored is not None
    constraints = core.constraints_of(restored)
    assert len(constraints) == 1, constraints
    assert constraints[0]["type"] == "Symmetric", constraints[0]
    assert constraints[0]["refs"] == [second, first, middle], constraints[0]
    assert (
        core.constraint_text(constraints[0], restored) == "Symmetric P2, P1 about P3"
    ), core.constraint_text(constraints[0], restored)
    assert core.solve(restored)["ok"]

    App.closeDocument(reopened.Name)
    os.remove(path)


def test_a_symmetric_line_constraint_mirrors_two_points():
    """The pair is the mirror image across the segment's infinite line."""
    doc = App.newDocument("sketch3d_symmetric_line")
    sketch = core.create(doc)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    first = core.add_point(sketch, (-2, 3, 4))
    second = core.add_point(sketch, (5, 6, 7))
    line = core.add_segment(sketch, start, end)
    index = core.add_constraint(
        sketch,
        {"type": "SymmetricLine", "refs": [first, second], "line": line},
    )
    assert index == 0, index
    constraint = core.constraints_of(sketch)[0]
    assert core.constraint_text(constraint, sketch) == (
        "Symmetric P3, P4 about line S1"
    ), core.constraint_text(constraint, sketch)
    assert core.symmetric_line_exists(sketch, [second, first], line)

    # Held at the line and one point, the other lands on its mirror image.
    for point in (start, end, first):
        core.add_constraint(
            sketch,
            {
                "type": "Lock",
                "refs": [point],
                "value": list(map(float, sketch.Points[point])),
            },
        )
    report = core.solve(sketch)
    assert report["ok"], report
    points = [tuple(point) for point in sketch.Points]
    for axis, expected in enumerate((-2.0, -3.0, -4.0)):
        assert abs(points[second][axis] - expected) < 1e-6, (points, axis)
    assert int(sketch.DoF) == 0, sketch.DoF
    assert sketch.FullyConstrained, sketch.SolverMessage

    # Deleting one mirrored point takes the constraint with it, and the other
    # point is left where it was.
    core.delete_point(sketch, first)
    kinds = [constraint.get("type") for constraint in core.constraints_of(sketch)]
    assert "SymmetricLine" not in kinds, kinds
    assert len(sketch.Points) == 3, sketch.Points
    App.closeDocument(doc.Name)


def test_a_symmetric_line_constraint_survives_a_save_and_reload():
    doc = App.newDocument("sketch3d_symmetric_line_save")
    sketch = core.create(doc)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (0, 10, 10))
    first = core.add_point(sketch, (-3, 4, 1))
    second = core.add_point(sketch, (6, 2, 5))
    line = core.add_segment(sketch, start, end)
    core.add_constraint(
        sketch,
        {"type": "SymmetricLine", "refs": [second, first], "line": line},
    )
    core.solve(sketch)

    path = os.path.join(tempfile.gettempdir(), "sketch3d_symmetric_line.FCStd")
    if os.path.exists(path):
        os.remove(path)
    doc.saveAs(path)
    App.closeDocument(doc.Name)

    reopened = App.openDocument(path)
    restored = reopened.getObject("Sketch3D")
    assert restored is not None
    constraints = core.constraints_of(restored)
    assert len(constraints) == 1, constraints
    assert constraints[0]["type"] == "SymmetricLine", constraints[0]
    assert constraints[0]["refs"] == [second, first], constraints[0]
    assert constraints[0]["line"] == line, constraints[0]
    assert core.constraint_text(constraints[0], restored) == (
        "Symmetric P4, P3 about line S1"
    ), core.constraint_text(constraints[0], restored)
    assert core.solve(restored)["ok"]

    App.closeDocument(reopened.Name)
    os.remove(path)


def test_a_symmetric_line_constraint_follows_a_point_before_it():
    doc = App.newDocument("sketch3d_symmetric_line_point")
    sketch = core.create(doc)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    line = core.add_segment(sketch, start, end)
    spare = core.add_point(sketch, (0, 5, 0))
    first = core.add_point(sketch, (-2, 3, 4))
    second = core.add_point(sketch, (5, 6, 7))
    core.add_constraint(
        sketch,
        {"type": "SymmetricLine", "refs": [first, second], "line": line},
    )

    # A point that comes before the pair moves both refs down a place, while
    # the mirror line keeps its index.
    assert core.delete_point(sketch, spare)
    constraint = core.constraints_of(sketch)[0]
    assert constraint["line"] == line, constraint
    assert constraint["refs"] == [first - 1, second - 1], constraint
    assert core.constraint_text(constraint, sketch) == (
        "Symmetric P3, P4 about line S1"
    ), core.constraint_text(constraint, sketch)
    App.closeDocument(doc.Name)


def test_a_symmetric_line_constraint_follows_a_fillet():
    doc = App.newDocument("sketch3d_symmetric_line_fillet")
    sketch = core.create(doc)
    corner = core.add_point(sketch, (0, 0, 0))
    right = core.add_point(sketch, (10, 0, 0))
    up = core.add_point(sketch, (0, 10, 0))
    first_line = core.add_segment(sketch, corner, right)
    second_line = core.add_segment(sketch, corner, up)
    first = core.add_point(sketch, (-2, 3, 4))
    second = core.add_point(sketch, (-2, -3, -4))
    core.add_constraint(
        sketch,
        {"type": "SymmetricLine", "refs": [first, second], "line": first_line},
    )

    # The mirror line is one of the arms: the fillet shortens it but does not
    # remove it, so the row stays and follows the corner's removal.
    ok, message = core.fillet_corner(
        sketch, first_line, second_line, 2.0, keep_corner=False
    )
    assert ok, message
    constraint = core.constraints_of(sketch)[0]
    assert constraint["type"] == "SymmetricLine", constraint
    assert constraint["line"] == 0, constraint
    assert constraint["refs"] == [first - 1, second - 1], constraint
    assert core.constraint_text(constraint, sketch) == (
        "Symmetric P3, P4 about line S1"
    ), core.constraint_text(constraint, sketch)

    # If a mirrored point is the corner the fillet removes, the row goes with
    # it.
    doc2 = App.newDocument("sketch3d_symmetric_line_fillet_drop")
    sketch2 = core.create(doc2)
    corner2 = core.add_point(sketch2, (0, 0, 0))
    right2 = core.add_point(sketch2, (10, 0, 0))
    up2 = core.add_point(sketch2, (0, 10, 0))
    core.add_segment(sketch2, corner2, right2)
    core.add_segment(sketch2, corner2, up2)
    mirror_start = core.add_point(sketch2, (0, -10, 0))
    mirror_end = core.add_point(sketch2, (10, -10, 0))
    mirror = core.add_segment(sketch2, mirror_start, mirror_end)
    below = core.add_point(sketch2, (0, -20, 0))
    core.add_constraint(
        sketch2,
        {"type": "SymmetricLine", "refs": [corner2, below], "line": mirror},
    )
    ok, message = core.fillet_corner(sketch2, 0, 1, 2.0, keep_corner=False)
    assert ok, message
    assert [
        row for row in core.constraints_of(sketch2) if row["type"] == "SymmetricLine"
    ] == [], core.constraints_of(sketch2)
    App.closeDocument(doc2.Name)
    App.closeDocument(doc.Name)


def test_a_symmetric_line_constraint_tracks_deleted_segments():
    doc = App.newDocument("sketch3d_symmetric_line_delete")
    sketch = core.create(doc)
    spare_start = core.add_point(sketch, (0, 10, 0))
    spare_end = core.add_point(sketch, (0, 20, 0))
    spare = core.add_segment(sketch, spare_start, spare_end)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    line = core.add_segment(sketch, start, end)
    first = core.add_point(sketch, (-2, 3, 4))
    second = core.add_point(sketch, (5, 6, 7))
    core.add_constraint(
        sketch,
        {"type": "SymmetricLine", "refs": [first, second], "line": line},
    )

    # Deleting a segment before the mirror moves the row to the new index, and
    # the two spare points go with it, so the pair refs move down too.
    assert core.delete_segment(sketch, spare)
    constraint = core.constraints_of(sketch)[0]
    assert constraint["line"] == 0, constraint
    assert constraint["refs"] == [first - 2, second - 2], constraint
    assert core.constraint_text(constraint, sketch) == (
        "Symmetric P3, P4 about line S1"
    ), core.constraint_text(constraint, sketch)

    # Deleting the mirror segment itself takes the row.
    assert core.delete_segment(sketch, constraint["line"])
    assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    App.closeDocument(doc.Name)


def test_a_symmetric_axis_constraint_mirrors_two_points():
    """The pair is the mirror image across the selected global axis."""
    doc = App.newDocument("sketch3d_symmetric_axis")
    sketch = core.create(doc)
    first = core.add_point(sketch, (-2, 3, 4))
    second = core.add_point(sketch, (5, 6, 7))
    index = core.add_constraint(
        sketch,
        {"type": "SymmetricAxis", "refs": [first, second], "axis": 1},
    )
    assert index == 0, index
    constraint = core.constraints_of(sketch)[0]
    assert core.constraint_axis(constraint) == "Y"
    assert core.constraint_text(constraint, sketch) == (
        "Symmetric P1, P2 about the Y axis"
    ), core.constraint_text(constraint, sketch)
    assert core.symmetric_axis_exists(sketch, [second, first], 1)
    assert core.symmetric_axis_exists(sketch, [second, first], "Y")
    assert not core.symmetric_axis_exists(sketch, [second, first], 0)

    # Held at one point, the other lands on its mirror image across the Y axis.
    core.add_constraint(
        sketch,
        {
            "type": "Lock",
            "refs": [first],
            "value": list(map(float, sketch.Points[first])),
        },
    )
    report = core.solve(sketch)
    assert report["ok"], report
    points = [tuple(point) for point in sketch.Points]
    for axis, expected in enumerate((2.0, 3.0, -4.0)):
        assert abs(points[second][axis] - expected) < 1e-6, (points, axis)
    assert int(sketch.DoF) == 0, sketch.DoF
    assert sketch.FullyConstrained, sketch.SolverMessage

    # Deleting one mirrored point takes the constraint with it, and the other
    # point is left where it was.
    core.delete_point(sketch, first)
    kinds = [constraint.get("type") for constraint in core.constraints_of(sketch)]
    assert "SymmetricAxis" not in kinds, kinds
    assert len(sketch.Points) == 1, sketch.Points
    App.closeDocument(doc.Name)


def test_a_symmetric_axis_constraint_survives_a_save_and_reload():
    doc = App.newDocument("sketch3d_symmetric_axis_save")
    sketch = core.create(doc)
    first = core.add_point(sketch, (-3, 4, 1))
    second = core.add_point(sketch, (6, 2, 5))
    core.add_constraint(
        sketch,
        {"type": "SymmetricAxis", "refs": [second, first], "axis": 2},
    )
    core.solve(sketch)

    path = os.path.join(tempfile.gettempdir(), "sketch3d_symmetric_axis.FCStd")
    if os.path.exists(path):
        os.remove(path)
    doc.saveAs(path)
    App.closeDocument(doc.Name)

    reopened = App.openDocument(path)
    restored = reopened.getObject("Sketch3D")
    assert restored is not None
    constraints = core.constraints_of(restored)
    assert len(constraints) == 1, constraints
    assert constraints[0]["type"] == "SymmetricAxis", constraints[0]
    assert constraints[0]["refs"] == [second, first], constraints[0]
    assert core.constraint_axis(constraints[0]) == "Z"
    assert core.constraint_text(constraints[0], restored) == (
        "Symmetric P2, P1 about the Z axis"
    ), core.constraint_text(constraints[0], restored)
    assert core.solve(restored)["ok"]

    App.closeDocument(reopened.Name)
    os.remove(path)


def test_a_symmetric_axis_constraint_follows_point_changes():
    doc = App.newDocument("sketch3d_symmetric_axis_points")
    sketch = core.create(doc)
    spare = core.add_point(sketch, (0, 5, 0))
    first = core.add_point(sketch, (-2, 3, 4))
    second = core.add_point(sketch, (2, 3, -4))
    core.add_constraint(
        sketch,
        {"type": "SymmetricAxis", "refs": [first, second], "axis": 1},
    )

    # A point that comes before the pair moves both refs down a place, while
    # the axis stays the same.
    assert core.delete_point(sketch, spare)
    constraint = core.constraints_of(sketch)[0]
    assert constraint["type"] == "SymmetricAxis", constraint
    assert core.constraint_axis(constraint) == "Y"
    assert constraint["refs"] == [first - 1, second - 1], constraint
    assert core.constraint_text(constraint, sketch) == (
        "Symmetric P1, P2 about the Y axis"
    ), core.constraint_text(constraint, sketch)

    # A fillet that drops the corner point moves both refs down too; a row
    # naming the corner goes with it.
    doc2 = App.newDocument("sketch3d_symmetric_axis_fillet")
    sketch2 = core.create(doc2)
    corner = core.add_point(sketch2, (0, 0, 0))
    right = core.add_point(sketch2, (10, 0, 0))
    up = core.add_point(sketch2, (0, 10, 0))
    first_line = core.add_segment(sketch2, corner, right)
    second_line = core.add_segment(sketch2, corner, up)
    pair_first = core.add_point(sketch2, (-2, 3, 4))
    pair_second = core.add_point(sketch2, (2, 3, -4))
    core.add_constraint(
        sketch2,
        {"type": "SymmetricAxis", "refs": [pair_first, pair_second], "axis": 1},
    )
    ok, message = core.fillet_corner(
        sketch2, first_line, second_line, 2.0, keep_corner=False
    )
    assert ok, message
    axis_rows = [
        row
        for row in core.constraints_of(sketch2)
        if row["type"] == "SymmetricAxis"
    ]
    assert len(axis_rows) == 1, core.constraints_of(sketch2)
    assert axis_rows[0]["refs"] == [pair_first - 1, pair_second - 1], axis_rows[0]
    assert core.constraint_text(axis_rows[0], sketch2) == (
        "Symmetric P3, P4 about the Y axis"
    ), core.constraint_text(axis_rows[0], sketch2)
    App.closeDocument(doc2.Name)
    App.closeDocument(doc.Name)


# -- curve tests ---------------------------------------------------------------


def test_an_arc_through_the_same_three_points_is_refused():
    document = App.newDocument("sketch3d_add_arc_duplicate")
    sketch = core.create(document)
    for position in ((-10, 0, 0), (0, 10, 0), (10, 0, 0)):
        core.add_point(sketch, position)
    core.add_arc(sketch, 0, 1, 2)
    for arguments in ((0, 1, 2), (2, 1, 0)):
        try:
            core.add_arc(sketch, *arguments)
        except ValueError:
            pass
        else:
            raise AssertionError("add_arc accepted a duplicate {}".format(arguments))
    assert core.arcs(sketch) == [(0, 1, 2)], core.arcs(sketch)
    App.closeDocument(document.Name)


def test_an_arc_needs_three_different_points_of_the_sketch():
    document = App.newDocument("sketch3d_add_arc_guards")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    for arguments in ((0, 1, 0), (0, 0, 1), (0, 1, 7)):
        try:
            core.add_arc(sketch, *arguments)
        except ValueError:
            pass
        else:
            raise AssertionError("add_arc accepted {}".format(arguments))
    assert core.arcs(sketch) == [], core.arcs(sketch)
    App.closeDocument(document.Name)


def test_axis_constraints_read_and_follow_the_geometry():
    document = App.newDocument("axis_text")
    sketch = core.create(document)
    core.set_auto_remove_redundants(sketch, False)
    first = core.add_point(sketch, (2.0, 3.0, 4.0))
    second = core.add_point(sketch, (10.0, 0.0, 0.0))
    third = core.add_point(sketch, (20.0, 0.0, 0.0))
    segment = core.add_segment(sketch, first, second)
    core.add_segment(sketch, second, third)
    rows = [
        core.add_constraint(sketch, {"type": "OnAxis", "refs": [first], "axis": 0}),
        core.add_constraint(
            sketch,
            {"type": "AxisDistance", "refs": [second], "axis": 0, "value": 4.0},
        ),
        core.add_constraint(
            sketch, {"type": "ParallelAxis", "refs": [segment], "axis": 1}
        ),
        core.add_constraint(
            sketch,
            {"type": "AngleAxis", "refs": [segment], "axis": 2, "value": 30.0},
        ),
    ]
    texts = [core.constraint_text(row, sketch) for row in core.constraints_of(sketch)]
    assert texts == [
        "P1 on the X axis",
        "Distance P2 to the X axis = 4",
        "Parallel S1 to the Y axis",
        "Angle S1 to the Z axis = 30°",
    ], texts

    assert abs(core.point_axis_distance(sketch, first, 0) - 5.0) < 1e-9
    expected = math.degrees(math.acos(-4.0 / math.sqrt(89.0)))
    assert abs(core.segment_axis_angle(sketch, 0, 2) - expected) < 1e-9

    # The distance can be edited; a negative one is refused.
    assert core.set_constraint_value(sketch, rows[1], 6.0)
    assert float(core.constraints_of(sketch)[rows[1]]["value"]) == 6.0
    assert not core.set_constraint_value(sketch, rows[1], -1.0)

    # Deleting the segment takes its own axis constraints and its first point,
    # which nothing else used; the other end stays with the second segment, so
    # the distance on it moves down a place and keeps its value.
    assert core.delete_segment(sketch, segment)
    assert [row["type"] for row in core.constraints_of(sketch)] == [
        "AxisDistance"
    ], core.constraints_of(sketch)
    assert core.constraints_of(sketch)[0]["refs"] == [0]
    assert core.constraint_text(core.constraints_of(sketch)[0], sketch) == (
        "Distance P1 to the X axis = 6"
    )

    # The point the distance is on goes, and the distance goes with it.
    assert core.delete_point(sketch, 0)
    assert core.constraints_of(sketch) == []
    App.closeDocument(document.Name)


def test_a_selected_axis_is_drawn_in_the_highlight_colour():
    """A selected axis draws in the top selection layer and follows the camera."""
    builder = nodes.SketchNodes()
    builder.update(
        points=[], segments=[], editing=True, axis_reach=100.0, selected_axis=0
    )
    colours = collect_colors(builder.axis_highlight_root)
    assert any(close_color(colour, nodes.COLORS["highlight"]) for colour in colours), (
        colours
    )
    # The unselected axes stay in the axis layer, out of the selection colour.
    colours = collect_colors(builder.axis_root)
    assert not any(
        close_color(colour, nodes.COLORS["highlight"]) for colour in colours
    ), colours

    # The highlight follows a camera zoom with the axis it marks.
    builder.set_axis_reach(200.0)
    coordinates = collect_coordinates(builder.axis_highlight_root)
    assert any(close_point(point, (200.0, 0.0, 0.0)) for point in coordinates), (
        coordinates
    )

    builder.update(points=[], segments=[], editing=True, axis_reach=100.0)
    assert builder.axis_highlight_root.getNumChildren() == 0
    colours = collect_colors(builder.axis_root)
    assert not any(
        close_color(colour, nodes.COLORS["highlight"]) for colour in colours
    ), colours


def test_the_rubber_band_preview_has_its_own_colour():
    """The drawing preview is not a selection and does not use its colour."""
    builder = nodes.SketchNodes()
    builder.update(
        points=[(0, 0, 0), (10, 0, 0)], segments=[], trailing=(0, 1), editing=True
    )
    colours = collect_colors(builder.geometry_root)
    assert close_color(colours[0], nodes.COLORS["preview"]), colours
    assert not close_color(nodes.COLORS["preview"], nodes.COLORS["highlight"])
    builder.update(points=[(0, 0, 0), (10, 0, 0)], segments=[], trailing=None)
    assert not close_color(
        collect_colors(builder.geometry_root)[0], nodes.COLORS["preview"]
    )


def _point_close(actual, expected, tolerance=1e-7):
    return all(abs(float(a) - float(b)) <= tolerance for a, b in zip(actual, expected))


def test_group_scale_uses_anchor_modes_and_stays_one_rigid_body():
    """Scale a group about an anchor, uniformly and not, while it stays rigid."""
    document = App.newDocument("group_scale_core")
    try:
        sketch = core.create(document)
        for x, y in ((0, 0), (10, 0), (10, 5), (0, 5)):
            core.add_point(sketch, (x, y, 0))
        for start, end in ((0, 1), (1, 2), (2, 3), (3, 0)):
            core.add_segment(sketch, start, end)
        group_id = core.group_elements(sketch, segments=[0, 1, 2, 3])
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage

        info = core.group_scale_info(sketch, group_id)
        assert info["ok"] is True, info
        assert _point_close(info["anchor"], (5.0, 2.5, 0.0)), info["anchor"]
        axes = core.group_scale_axes(sketch, group_id, "group")
        for actual, wanted in zip(
            axes, ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
        ):
            assert _point_close(actual, wanted), axes

        before = [tuple(float(c) for c in point) for point in sketch.Points]
        preview = core.scale_group_preview(sketch, group_id, factors=2.0)
        assert [tuple(float(c) for c in point) for point in sketch.Points] == before
        assert _point_close(preview[0][0], (-5.0, -2.5, 0.0)), preview[0]
        assert any(len(entry) == 2 for entry in preview), preview

        summary = core.scale_group(
            sketch, group_id, anchor=(0, 0, 0), factors=2.0, axes="world"
        )
        assert summary["group"] == group_id and summary["ellipses"] == 0
        coords = [tuple(float(c) for c in point) for point in sketch.Points]
        for actual, wanted in zip(
            coords, ((0, 0, 0), (20, 0, 0), (20, 10, 0), (0, 10, 0))
        ):
            assert _point_close(actual, wanted), (actual, wanted)
        assert core.constraints_of(sketch) == []
        assert core.group_members(sketch, group_id)["segments"] == [0, 1, 2, 3]

        # The scaled group is still one rigid body: moving one point moves all.
        core.set_point(sketch, 0, (1, 2, 0))
        moved = [tuple(float(c) for c in point) for point in sketch.Points]
        for actual, wanted in zip(
            moved, ((1, 2, 0), (21, 2, 0), (21, 12, 0), (1, 12, 0))
        ):
            assert _point_close(actual, wanted, 1e-6), (actual, wanted)
        assert core.solve(sketch, recompute=False)["ok"]

        summary = core.scale_group(
            sketch,
            group_id,
            anchor=(1, 2, 0),
            factors=(1.5, 0.5, 1.0),
            axes="group",
        )
        assert summary["ellipses"] == 0
        coords = [tuple(float(c) for c in point) for point in sketch.Points]
        for actual, wanted in zip(
            coords, ((1, 2, 0), (31, 2, 0), (31, 7, 0), (1, 7, 0))
        ):
            assert _point_close(actual, wanted, 1e-6), (actual, wanted)

        saved = [tuple(float(c) for c in point) for point in sketch.Points]
        for bad_factors in (
            (0.0, 1.0, 1.0),
            (-1.0, 1.0, 1.0),
            (float("nan"), 1.0, 1.0),
            (1.0, 2.0),
        ):
            try:
                core.scale_group(sketch, group_id, factors=bad_factors)
            except ValueError:
                pass
            else:
                raise AssertionError("bad factors accepted: {!r}".format(bad_factors))
        for bad_axes in (
            "sideways",
            ((1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
        ):
            try:
                core.scale_group(sketch, group_id, axes=bad_axes)
            except ValueError:
                pass
            else:
                raise AssertionError("bad axes accepted: {!r}".format(bad_axes))
        try:
            core.scale_group(sketch, group_id, anchor=(1.0, 2.0), factors=1.0)
        except ValueError:
            pass
        else:
            raise AssertionError("bad anchor accepted")
        assert [tuple(float(c) for c in point) for point in sketch.Points] == saved
        assert core.group_scale_info(sketch, 99)["ok"] is False
    finally:
        App.closeDocument(document.Name)


def test_uniform_group_scale_keeps_circles_and_arcs_as_curves():
    """A uniform scale keeps circle and arc elements and their radii."""
    document = App.newDocument("group_scale_uniform_curves")
    try:
        sketch = core.create(document)
        centre = core.add_point(sketch, (0, 0, 0))
        rim = core.add_point(sketch, (4, 0, 0))
        circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
        start = core.add_point(sketch, (-3, 0, 0))
        middle = core.add_point(sketch, (0, 3, 0))
        end = core.add_point(sketch, (3, 0, 0))
        arc = core.add_arc(sketch, start, middle, end)
        core.solve(sketch, recompute=True)
        group_id = core.group_elements(sketch, arcs=[arc], circles=[circle])

        summary = core.scale_group(
            sketch, group_id, anchor=(0, 0, 0), factors=2.0, axes="world"
        )
        assert summary["ellipses"] == 0
        assert len(core.circles(sketch)) == 1, core.circles(sketch)
        assert core.arcs(sketch) == [(start, middle, end)], core.arcs(sketch)
        assert core.ellipses(sketch) == []
        assert _point_close(sketch.Points[rim], (8, 0, 0), 1e-6)
        assert _point_close(sketch.Points[start], (-6, 0, 0), 1e-6)
        assert _point_close(sketch.Points[middle], (0, 6, 0), 1e-6)
        assert _point_close(sketch.Points[end], (6, 0, 0), 1e-6)
        document.recompute()
        assert sketch.Shape.isValid()
        for edge in sketch.Shape.Edges:
            assert edge.Curve.TypeId == "Part::GeomCircle", edge.Curve.TypeId

        # A uniform scale along axes turned away from the world axes also
        # keeps the circle and arc round.
        turned = (
            (math.cos(0.4), math.sin(0.4), 0.0),
            (-math.sin(0.4), math.cos(0.4), 0.0),
            (0.0, 0.0, 1.0),
        )
        summary = core.scale_group(
            sketch, group_id, anchor=(0, 0, 0), factors=0.5, axes=turned
        )
        assert summary["ellipses"] == 0
        assert len(core.circles(sketch)) == 1 and len(core.arcs(sketch)) == 1
        assert _point_close(sketch.Points[rim], (4, 0, 0), 1e-6)
        assert _point_close(sketch.Points[start], (-3, 0, 0), 1e-6)
        assert core.ellipses(sketch) == []
    finally:
        App.closeDocument(document.Name)


def test_nonuniform_scale_turns_circle_and_arc_into_real_ellipses():
    """Stretching a group unevenly rebuilds circles and arcs as ellipses."""
    document = App.newDocument("group_scale_ellipses")
    try:
        sketch = core.create(document)
        centre = core.add_point(sketch, (0, 0, 0))
        rim = core.add_point(sketch, (4, 0, 0))
        circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
        start = core.add_point(sketch, (-6, 0, 0))
        middle = core.add_point(sketch, (0, 6, 0))
        end = core.add_point(sketch, (6, 0, 0))
        arc = core.add_arc(sketch, start, middle, end)
        core.solve(sketch, recompute=True)
        group_id = core.group_elements(sketch, arcs=[arc], circles=[circle])

        summary = core.scale_group(
            sketch,
            group_id,
            anchor=(0, 0, 0),
            factors=(2.0, 1.0, 1.0),
            axes="world",
        )
        assert summary["ellipses"] == 2, summary
        assert core.circles(sketch) == []
        assert core.arcs(sketch) == []
        entries = core.ellipses(sketch)
        assert len(entries) == 2, entries
        assert entries[0]["closed"] is True
        assert entries[1]["closed"] is False
        assert abs(abs(entries[1]["end"]) - math.pi) < 1e-6, entries[1]

        centre_1, major_1, minor_1 = core.ellipse_points(sketch, 0)
        assert _point_close(sketch.Points[centre_1], (0, 0, 0), 1e-6)
        assert _point_close(sketch.Points[major_1], (8, 0, 0), 1e-6)
        assert _point_close(sketch.Points[minor_1], (0, 4, 0), 1e-6)
        centre_2, major_2, minor_2 = core.ellipse_points(sketch, 1)
        assert _point_close(sketch.Points[centre_2], (0, 0, 0), 1e-6)
        assert _point_close(sketch.Points[major_2], (-12, 0, 0), 1e-6)
        assert _point_close(sketch.Points[minor_2], (0, 6, 0), 1e-6)
        # The two old arc points that no ellipse uses are gone, not leftovers.
        # The group's construction centre point stays and scales with it.
        assert len(sketch.Points) == 7, [tuple(p) for p in sketch.Points]
        assert len(core.group_members(sketch, group_id)["points"]) == 7
        centre_points = [
            index
            for index, flag in enumerate(core.construction(sketch, "Point"))
            if flag and core.point_group(sketch, index) == group_id
        ]
        assert len(centre_points) == 1, centre_points
        assert _point_close(sketch.Points[centre_points[0]], (0, 1, 0), 1e-6)
        for index in range(2):
            assert core.group_of_element(sketch, "Ellipse", index) == group_id
        for point_index in (minor_1, centre_2, minor_2):
            assert core.point_group(sketch, point_index) == group_id

        document.recompute()
        assert sketch.Shape.isValid()
        edge_types = [edge.Curve.TypeId for edge in sketch.Shape.Edges]
        assert edge_types.count("Part::GeomEllipse") == 2, edge_types
        assert "Part::GeomCircle" not in edge_types, edge_types
        for index in (0, 1):
            edge = core.ellipse_shape(sketch, index)
            assert edge is not None, index
            assert edge.Curve.TypeId == "Part::GeomEllipse", edge.Curve.TypeId
            assert edge.Length > 1.0, edge.Length
        arc_edge = core.ellipse_shape(sketch, 1)
        ends = sorted(
            (
                (round(arc_edge.valueAt(arc_edge.FirstParameter).x, 6),
                 round(arc_edge.valueAt(arc_edge.FirstParameter).y, 6)),
                (round(arc_edge.valueAt(arc_edge.LastParameter).x, 6),
                 round(arc_edge.valueAt(arc_edge.LastParameter).y, 6)),
            )
        )
        assert ends == [(-12.0, 0.0), (12.0, 0.0)], ends

        # Moving the converted group moves the ellipse points as one body.
        core.set_point(sketch, centre, (10, 0, 0))
        core.solve(sketch, recompute=False)
        assert _point_close(sketch.Points[centre], (10, 0, 0), 1e-6)
        assert _point_close(sketch.Points[major_1], (18, 0, 0), 1e-6)
        assert _point_close(sketch.Points[minor_1], (10, 4, 0), 1e-6)
    finally:
        App.closeDocument(document.Name)


def test_fixed_ellipse_is_detected_from_its_three_points():
    """An ellipse counts as fixed only when both radius points and centre are."""
    document = App.newDocument("fixed_ellipse")
    try:
        sketch = core.create(document)
        centre = core.add_point(sketch, (0, 0, 0))
        major = core.add_point(sketch, (5, 0, 0))
        minor = core.add_point(sketch, (0, 2, 0))
        core.add_ellipse(
            sketch,
            {
                "center": centre,
                "major": major,
                "minor": minor,
                "start": 0.0,
                "end": 2.0 * math.pi,
                "closed": True,
            },
        )
        for index in (centre, major, minor):
            core.add_constraint(
                sketch,
                {
                    "type": "Lock",
                    "refs": [index],
                    "value": [float(c) for c in sketch.Points[index]],
                },
            )
        core.solve(sketch, recompute=True)
        fixed = core.fixed_elements(sketch)
        assert len(fixed) == 6 and fixed[5] == {0}, fixed
        assert len(fixed[0]) == 3
    finally:
        App.closeDocument(document.Name)


def test_scale_preview_entries_reach_the_view_provider_and_nodes():
    """The scale preview channel takes point markers and open polylines."""
    from freecad.Sketch3D import viewprovider

    provider = SimpleNamespace(preview_silhouette=None)
    refreshes = []
    provider.refresh = lambda: refreshes.append(provider.preview_silhouette)
    loops = [
        ([(0, 0, 0)], True, "scale"),
        ([(0, 0, 0), (10, 0, 0), (5, 5, 0)], True, "scale"),
    ]
    viewprovider.ViewProviderSketch.set_preview_silhouette(provider, loops)
    wanted = (
        (((0.0, 0.0, 0.0),), True, "scale"),
        (((0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (5.0, 5.0, 0.0)), True, "scale"),
    )
    assert provider.preview_silhouette == wanted, provider.preview_silhouette
    assert len(refreshes) == 1

    builder = nodes.SketchNodes()
    builder.update(
        points=[],
        segments=[],
        preview_silhouette=provider.preview_silhouette,
        editing=True,
    )
    assert builder.geometry_root.getNumChildren() >= 2
    viewprovider.ViewProviderSketch.set_preview_silhouette(provider, None)
    assert provider.preview_silhouette is None and len(refreshes) == 2


def test_group_scale_refuses_member_constraints_and_imported_locks():
    """Constraints on a group or locked imported geometry stop the scale."""
    document = App.newDocument("group_scale_refused")
    try:
        sketch = core.create(document)
        for x, y in ((0, 0), (10, 0), (10, 5), (0, 5)):
            core.add_point(sketch, (x, y, 0))
        for start, end in ((0, 1), (1, 2), (2, 3), (3, 0)):
            core.add_segment(sketch, start, end)
        group_id = core.group_elements(sketch, segments=[0, 1, 2, 3])
        constraint = core.add_constraint(
            sketch, {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]}
        )
        assert constraint is not None
        core.solve(sketch, recompute=True)
        info = core.group_scale_info(sketch, group_id)
        assert info["ok"] is False and "constraints" in info["reason"].lower(), info
        before = [tuple(float(c) for c in point) for point in sketch.Points]
        try:
            core.scale_group(sketch, group_id, factors=2.0)
        except ValueError as error:
            assert "constraints" in str(error).lower(), error
        else:
            raise AssertionError("a constrained group was scaled")
        assert [tuple(float(c) for c in point) for point in sketch.Points] == before

        # A constraint on geometry outside the group does not block it, even
        # when its element index or axis number matches a group member index.
        assert core.remove_constraint(sketch, constraint) is True
        outside_centre = core.add_point(sketch, (30, 30, 0))
        outside_rim = core.add_point(sketch, (34, 30, 0))
        outside_circle = core.add_circle(
            sketch, outside_centre, outside_rim, (0, 0, 1)
        )
        core.add_constraint(
            sketch,
            {
                "type": "NormalAngleAxis",
                "refs": [outside_circle],
                "kinds": ["Circle"],
                "axis": 2,
                "value": 90.0,
            },
        )
        core.add_constraint(
            sketch,
            {
                "type": "Lock",
                "refs": [outside_centre],
                "value": [30.0, 30.0, 0.0],
            },
        )
        core.solve(sketch, recompute=True)
        assert core.group_scale_info(sketch, group_id)["ok"] is True
        summary = core.scale_group(
            sketch,
            group_id,
            anchor=(0, 0, 0),
            factors=1.5,
            axes="world",
        )
        assert summary["ellipses"] == 0
        assert _point_close(sketch.Points[1], (15, 0, 0), 1e-5)
    finally:
        App.closeDocument(document.Name)

    document = App.newDocument("group_scale_locked")
    try:
        sketch = core.create(document)
        line = Part.makeLine(App.Vector(0, 0, 0), App.Vector(10, 0, 0))
        core.import_external_geometry(sketch, [line])
        core.solve(sketch, recompute=True)
        group_id = core.group_elements(sketch, segments=[0])
        info = core.group_scale_info(sketch, group_id)
        assert info["ok"] is False and "locked" in info["reason"].lower(), info
        before = [tuple(float(c) for c in point) for point in sketch.Points]
        try:
            core.scale_group(sketch, group_id, factors=2.0)
        except ValueError as error:
            assert "locked" in str(error).lower(), error
        else:
            raise AssertionError("an imported locked group was scaled")
        assert [tuple(float(c) for c in point) for point in sketch.Points] == before
    finally:
        App.closeDocument(document.Name)


def test_scale_selection_scales_ungrouped_and_mixed_geometry():
    """Any selection scales; a touched rigid group still scales whole."""
    document = App.newDocument("selection_scale_mixed")
    try:
        sketch = core.create(document)
        for x, y in ((0, 0), (10, 0), (10, 5), (0, 5)):
            core.add_point(sketch, (x, y, 0))
        for start, end in ((0, 1), (1, 2), (2, 3), (3, 0)):
            core.add_segment(sketch, start, end)
        group_id = core.group_elements(sketch, segments=[0, 1, 2, 3])
        ungrouped_a = core.add_point(sketch, (20, 0, 0))
        ungrouped_b = core.add_point(sketch, (30, 0, 0))
        core.add_segment(sketch, ungrouped_a, ungrouped_b)
        other_a = core.add_point(sketch, (50, 0, 0))
        other_b = core.add_point(sketch, (60, 0, 0))
        core.add_segment(sketch, other_a, other_b)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage

        # One ungrouped segment scales by itself, and the preview moves nothing.
        info = core.selection_scale_info(sketch, segments=[4])
        assert info["ok"] is True and info["group"] == 0, info
        assert info["groups"] == [] and info["members"]["segments"] == [4], info
        assert _point_close(info["anchor"], (25.0, 0.0, 0.0)), info["anchor"]
        before = [tuple(float(c) for c in point) for point in sketch.Points]
        preview = core.selection_scale_preview(
            sketch,
            segments=[4],
            anchor=(20, 0, 0),
            factors=2.0,
            axes="world",
        )
        assert [tuple(float(c) for c in point) for point in sketch.Points] == before
        assert any(
            len(entry) == 1 and _point_close(entry[0], (20.0, 0.0, 0.0))
            for entry in preview
        ), preview
        assert any(
            len(entry) == 1 and _point_close(entry[0], (40.0, 0.0, 0.0))
            for entry in preview
        ), preview

        summary = core.scale_selection(
            sketch,
            segments=[4],
            anchor=(20, 0, 0),
            factors=2.0,
            axes="world",
        )
        assert summary["group"] == 0 and summary["groups"] == [], summary
        assert summary["ellipses"] == 0
        assert _point_close(sketch.Points[ungrouped_a], (20, 0, 0), 1e-6)
        assert _point_close(sketch.Points[ungrouped_b], (40, 0, 0), 1e-6)
        assert _point_close(sketch.Points[other_a], (50, 0, 0), 1e-6)
        assert _point_close(sketch.Points[other_b], (60, 0, 0), 1e-6)
        assert _point_close(sketch.Points[1], (10, 0, 0), 1e-6)

        # A mixed pick pulls in the whole touched group and keeps it rigid.
        info = core.selection_scale_info(sketch, segments=[0, 4])
        assert info["ok"] is True, info
        assert info["group"] == 0 and info["groups"] == [group_id], info
        assert info["members"]["segments"] == [0, 1, 2, 3, 4], info["members"]
        summary = core.scale_selection(
            sketch,
            segments=[0, 4],
            anchor=(0, 0, 0),
            factors=2.0,
            axes="world",
        )
        assert summary["group"] == 0 and summary["groups"] == [group_id], summary
        for actual, wanted in zip(
            [sketch.Points[index] for index in range(4)],
            ((0, 0, 0), (20, 0, 0), (20, 10, 0), (0, 10, 0)),
        ):
            assert _point_close(actual, wanted, 1e-6), (actual, wanted)
        assert _point_close(sketch.Points[4], (10, 5, 0), 1e-6)
        assert _point_close(sketch.Points[ungrouped_a], (40, 0, 0), 1e-6)
        assert _point_close(sketch.Points[ungrouped_b], (80, 0, 0), 1e-6)
        assert _point_close(sketch.Points[other_a], (50, 0, 0), 1e-6)
        assert _point_close(sketch.Points[other_b], (60, 0, 0), 1e-6)
        assert core.group_members(sketch, group_id)["segments"] == [0, 1, 2, 3]

        # The scaled group is still one rigid body.
        core.set_point(sketch, 0, (2, 3, 0))
        core.solve(sketch, recompute=False)
        for index, wanted in enumerate(
            ((2, 3, 0), (22, 3, 0), (22, 13, 0), (2, 13, 0), (12, 8, 0))
        ):
            assert _point_close(sketch.Points[index], wanted, 1e-5), (
                index,
                tuple(sketch.Points[index]),
            )
    finally:
        App.closeDocument(document.Name)


def test_scale_selection_pulls_in_a_group_through_a_shared_control_point():
    """An ungrouped element sharing a grouped point scales the group whole."""
    document = App.newDocument("selection_scale_shared_point")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (10, 0, 0))
        core.add_segment(sketch, first, second)
        group_id = core.group_elements(sketch, segments=[0])
        loose = core.add_point(sketch, (10, 10, 0))
        core.add_segment(sketch, second, loose)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage

        info = core.selection_scale_info(sketch, segments=[1])
        assert info["ok"] is True, info
        assert info["groups"] == [group_id], info
        assert info["members"]["segments"] == [0, 1], info["members"]
        assert core.group_members(sketch, group_id)["points"] == [0, 1, 2]

        summary = core.scale_selection(
            sketch,
            segments=[1],
            anchor=(10, 0, 0),
            factors=2.0,
            axes="world",
        )
        assert summary["groups"] == [group_id], summary
        assert _point_close(sketch.Points[first], (-10, 0, 0), 1e-6)
        assert _point_close(sketch.Points[second], (10, 0, 0), 1e-6)
        assert _point_close(sketch.Points[2], (0, 0, 0), 1e-6)
        assert _point_close(sketch.Points[loose], (10, 20, 0), 1e-6)
        assert core.group_members(sketch, group_id)["segments"] == [0]
        assert core.group_members(sketch, group_id)["points"] == [0, 1, 2]
    finally:
        App.closeDocument(document.Name)


def test_scale_selection_scales_two_groups_together():
    """One selection can scale every touched group and keep each rigid."""
    document = App.newDocument("selection_scale_two_groups")
    try:
        sketch = core.create(document)
        first_a = core.add_point(sketch, (0, 0, 0))
        first_b = core.add_point(sketch, (10, 0, 0))
        core.add_segment(sketch, first_a, first_b)
        group_a = core.group_elements(sketch, segments=[0])
        second_a = core.add_point(sketch, (0, 10, 0))
        second_b = core.add_point(sketch, (4, 10, 0))
        core.add_segment(sketch, second_a, second_b)
        group_b = core.group_elements(sketch, segments=[1])
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage

        info = core.selection_scale_info(sketch, segments=[0, 1])
        assert info["ok"] is True, info
        assert info["group"] == 0 and info["groups"] == [group_a, group_b], info
        assert info["members"]["segments"] == [0, 1], info["members"]
        summary = core.scale_selection(
            sketch,
            segments=[0, 1],
            anchor=(0, 0, 0),
            factors=2.0,
            axes="world",
        )
        assert summary["groups"] == [group_a, group_b], summary
        for actual, wanted in (
            (sketch.Points[first_a], (0, 0, 0)),
            (sketch.Points[first_b], (20, 0, 0)),
            (sketch.Points[2], (10, 0, 0)),
            (sketch.Points[second_a], (0, 20, 0)),
            (sketch.Points[second_b], (8, 20, 0)),
            (sketch.Points[5], (4, 20, 0)),
        ):
            assert _point_close(actual, wanted, 1e-6), (actual, wanted)
        assert core.group_members(sketch, group_a)["segments"] == [0]
        assert core.group_members(sketch, group_b)["segments"] == [1]
        assert len(core.group_members(sketch, group_a)["points"]) == 3
        assert len(core.group_members(sketch, group_b)["points"]) == 3
    finally:
        App.closeDocument(document.Name)


def test_scale_selection_scales_a_path_helix_with_preview():
    """A selected path helix scales its mother line and helpers, with preview."""
    document = App.newDocument("selection_scale_helix")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (100, 0, 0))
        segment = core.add_segment(sketch, first, second)
        index, message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Segment", segment, False]],
                "hand": "Right",
                "pitch": 20.0,
                "start_radius": 10.0,
                "end_radius": 10.0,
            },
        )
        assert index == 0 and message == "", (index, message)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        entry = core.helices(sketch)[0]

        info = core.selection_scale_info(sketch, helices=[0])
        assert info["ok"] is True, info
        assert info["group"] == 0 and info["groups"] == [], info
        assert info["members"]["helices"] == [0], info["members"]
        assert segment in info["members"]["segments"], info["members"]
        assert entry["start_point"] in info["members"]["points"], info["members"]
        assert _point_close(info["anchor"], (50.0, 0.0, 0.0), 1e-6), info["anchor"]

        before_points = [tuple(float(c) for c in point) for point in sketch.Points]
        before_curve = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(sketch, 0)
        ]
        anchor = (50.0, 0.0, 0.0)
        preview = core.selection_scale_preview(
            sketch,
            helices=[0],
            anchor=anchor,
            factors=2.0,
            axes="world",
        )
        assert [tuple(float(c) for c in point) for point in sketch.Points] == before_points
        helix_preview = [row for row in preview if len(row) == len(before_curve)]
        assert helix_preview, [len(row) for row in preview]
        for actual, old in zip(helix_preview[0], before_curve):
            wanted = tuple(
                anchor[axis] + 2.0 * (old[axis] - anchor[axis])
                for axis in range(3)
            )
            assert _point_close(actual, wanted, 1e-6), (actual, wanted)

        summary = core.scale_selection(
            sketch,
            helices=[0],
            anchor=anchor,
            factors=2.0,
            axes="world",
        )
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        assert summary["helices"] == 1 and summary["ellipses"] == 0, summary
        after_points = [tuple(float(c) for c in point) for point in sketch.Points]
        for actual, old in zip(after_points, before_points):
            wanted = tuple(
                anchor[axis] + 2.0 * (old[axis] - anchor[axis])
                for axis in range(3)
            )
            assert _point_close(actual, wanted, 1e-6), (actual, wanted)
        after_curve = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(sketch, 0)
        ]
        assert len(after_curve) == len(before_curve)
        for actual, old in zip(after_curve, before_curve):
            wanted = tuple(
                anchor[axis] + 2.0 * (old[axis] - anchor[axis])
                for axis in range(3)
            )
            assert _point_close(actual, wanted, 1e-5), (actual, wanted)
        params = core.helix_parameters(sketch, 0)
        assert abs(params["start_radius"] - 20.0) < 1e-5, params
        assert abs(params["end_radius"] - 20.0) < 1e-5, params
        assert abs(params["pitch"] - 40.0) < 1e-4, params
        rows = core.constraints_of(sketch)
        assert [row["type"] for row in rows] == ["ClockAngle", "ClockAngle"], rows
    finally:
        App.closeDocument(document.Name)


def test_scale_selection_scales_a_flat_spiral_and_turns_its_plane():
    """A selected spiral scales its centre, helpers, radii and plane normal."""
    document = App.newDocument("selection_scale_spiral")
    try:
        sketch = core.create(document)
        centre = core.add_point(sketch, (10, 20, 30))
        index, message = core.add_helix(
            sketch,
            {
                "kind": "spiral",
                "centre": centre,
                "normal": [0.0, 0.0, 1.0],
                "reference": [0.0, 1.0, 0.0],
                "hand": "Right",
                "pitch": 5.0,
                "start_radius": 5.0,
                "end_radius": 25.0,
            },
        )
        assert index == 0 and message == "", (index, message)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        before_points = [tuple(float(c) for c in point) for point in sketch.Points]
        before_curve = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(sketch, 0)
        ]
        info = core.selection_scale_info(sketch, helices=[0])
        assert info["ok"] is True, info
        assert info["members"]["helices"] == [0], info["members"]
        assert centre in info["members"]["points"], info["members"]

        anchor = (10.0, 20.0, 30.0)
        preview = core.selection_scale_preview(
            sketch, helices=[0], anchor=anchor, factors=2.0, axes="world"
        )
        assert [tuple(float(c) for c in point) for point in sketch.Points] == before_points
        helix_preview = [row for row in preview if len(row) == len(before_curve)]
        assert helix_preview, [len(row) for row in preview]
        for actual, old in zip(helix_preview[0], before_curve):
            wanted = tuple(
                anchor[axis] + 2.0 * (old[axis] - anchor[axis])
                for axis in range(3)
            )
            assert _point_close(actual, wanted, 1e-6), (actual, wanted)
        summary = core.scale_selection(
            sketch, helices=[0], anchor=anchor, factors=2.0, axes="world"
        )
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        assert summary["helices"] == 1, summary
        after_points = [tuple(float(c) for c in point) for point in sketch.Points]
        for actual, old in zip(after_points, before_points):
            wanted = tuple(
                anchor[axis] + 2.0 * (old[axis] - anchor[axis])
                for axis in range(3)
            )
            assert _point_close(actual, wanted, 1e-6), (actual, wanted)
        after_curve = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(sketch, 0)
        ]
        assert len(after_curve) == len(before_curve)
        for actual, old in zip(after_curve, before_curve):
            wanted = tuple(
                anchor[axis] + 2.0 * (old[axis] - anchor[axis])
                for axis in range(3)
            )
            assert _point_close(actual, wanted, 1e-5), (actual, wanted)
        params = core.helix_parameters(sketch, 0)
        assert abs(params["start_radius"] - 10.0) < 1e-5, params
        assert abs(params["end_radius"] - 50.0) < 1e-5, params
        assert abs(params["pitch"] - 10.0) < 1e-4, params

        tilted = core.create(document, name="TiltedSpiral")
        root = 2.0 ** -0.5
        index, message = core.add_helix(
            tilted,
            {
                "kind": "spiral",
                "centre": None,
                "normal": [root, root, 0.0],
                "reference": [0.0, 0.0, 1.0],
                "hand": "Right",
                "pitch": 4.0,
                "start_radius": 5.0,
                "end_radius": 15.0,
            },
        )
        assert index == 0 and message == "", (index, message)
        core.solve(tilted, recompute=True)
        before_tilted = [tuple(float(c) for c in point) for point in tilted.Points]
        assert core.selection_scale_info(tilted, helices=[0])["ok"] is True
        core.scale_selection(
            tilted,
            helices=[0],
            anchor=(0.0, 0.0, 0.0),
            factors=(2.0, 1.0, 1.0),
            axes="world",
        )
        core.solve(tilted, recompute=True)
        assert tilted.SolvedOK, tilted.SolverMessage
        entry = core.helices(tilted)[0]
        normal = entry["normal"]
        wanted_normal = core.geometry.unit((0.5, 1.0, 0.0))
        assert _point_close(normal, wanted_normal, 1e-5), (normal, wanted_normal)
        for actual, old in zip(
            [tuple(float(c) for c in point) for point in tilted.Points],
            before_tilted,
        ):
            wanted = (old[0] * 2.0, old[1], old[2])
            assert _point_close(actual, wanted, 1e-5), (actual, wanted)
        assert core.helix_curve_points(tilted, 0)
    finally:
        App.closeDocument(document.Name)


def test_scale_selection_refuses_constrained_helices_and_spirals():
    """Mother line, helper and spiral centre constraints refuse the scale."""
    document = App.newDocument("selection_scale_helix_constraints")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (100, 0, 0))
        segment = core.add_segment(sketch, first, second)
        index, message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Segment", segment, False]],
                "hand": "Right",
                "pitch": 20.0,
                "start_radius": 10.0,
                "end_radius": 10.0,
            },
        )
        assert index == 0 and message == "", (index, message)
        core.solve(sketch, recompute=True)
        before = [tuple(float(c) for c in point) for point in sketch.Points]

        # A length constraint on the mother line blocks the scale.
        core.add_constraint(
            sketch, {"type": "Distance", "refs": [segment], "value": 100.0}
        )
        core.solve(sketch, recompute=True)
        info = core.selection_scale_info(sketch, helices=[0])
        assert info["ok"] is False, info
        assert "constraints" in info["reason"].lower(), info["reason"]
        assert "mother" in info["reason"].lower(), info["reason"]
        try:
            core.scale_selection(sketch, helices=[0], factors=2.0)
        except ValueError as error:
            assert "constraint" in str(error).lower(), error
        else:
            raise AssertionError("a constrained mother line was scaled")
        assert [tuple(float(c) for c in point) for point in sketch.Points] == before
        core.remove_constraint(sketch, len(core.constraints_of(sketch)) - 1)
        core.solve(sketch, recompute=True)

        # A lock on a mother line end blocks it too.
        core.add_constraint(
            sketch, {"type": "Lock", "refs": [first], "value": [0.0, 0.0, 0.0]}
        )
        core.solve(sketch, recompute=True)
        info = core.selection_scale_info(sketch, helices=[0])
        assert info["ok"] is False and "constraint" in info["reason"].lower(), info
        core.remove_constraint(sketch, len(core.constraints_of(sketch)) - 1)
        core.solve(sketch, recompute=True)

        # A user constraint on a helper point blocks the scale.
        entry = core.helices(sketch)[0]
        helper = entry["start_point"]
        core.add_constraint(
            sketch, {"type": "Distance", "refs": [first, helper], "value": 10.0}
        )
        core.solve(sketch, recompute=True)
        info = core.selection_scale_info(sketch, helices=[0])
        assert info["ok"] is False and "constraint" in info["reason"].lower(), info
        core.remove_constraint(sketch, len(core.constraints_of(sketch)) - 1)
        core.solve(sketch, recompute=True)

        # With only the automatic clock rows left, the helix scales.
        info = core.selection_scale_info(sketch, helices=[0])
        assert info["ok"] is True, info
        summary = core.scale_selection(
            sketch, helices=[0], anchor=(0, 0, 0), factors=2.0, axes="world"
        )
        assert summary["helices"] == 1, summary

        spiral = core.create(document, name="ConstrainedSpiral")
        centre = core.add_point(spiral, (10, 20, 30))
        index, message = core.add_helix(
            spiral,
            {
                "kind": "spiral",
                "centre": centre,
                "normal": [0.0, 0.0, 1.0],
                "reference": [0.0, 1.0, 0.0],
                "hand": "Right",
                "pitch": 5.0,
                "start_radius": 5.0,
                "end_radius": 25.0,
            },
        )
        assert index == 0 and message == "", (index, message)
        core.add_constraint(
            spiral,
            {"type": "Lock", "refs": [centre], "value": [10.0, 20.0, 30.0]},
        )
        core.solve(spiral, recompute=True)
        info = core.selection_scale_info(spiral, helices=[0])
        assert info["ok"] is False and "constraint" in info["reason"].lower(), info
    finally:
        App.closeDocument(document.Name)


def test_scale_selection_refuses_constraints_and_locks_on_selected_geometry():
    """Selected geometry obeys the same constraint and lock rules as groups."""
    document = App.newDocument("selection_scale_refused")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (10, 0, 0))
        core.add_segment(sketch, first, second)
        other_a = core.add_point(sketch, (0, 10, 0))
        other_b = core.add_point(sketch, (5, 10, 0))
        core.add_segment(sketch, other_a, other_b)
        lock = core.add_constraint(
            sketch, {"type": "Lock", "refs": [first], "value": [0.0, 0.0, 0.0]}
        )
        core.solve(sketch, recompute=True)
        info = core.selection_scale_info(sketch, segments=[0])
        assert info["ok"] is False and "constraints" in info["reason"].lower(), info
        before = [tuple(float(c) for c in point) for point in sketch.Points]
        try:
            core.scale_selection(sketch, segments=[0], factors=2.0)
        except ValueError as error:
            assert "constraints" in str(error).lower(), error
        else:
            raise AssertionError("a constrained selection was scaled")
        assert [tuple(float(c) for c in point) for point in sketch.Points] == before

        # A constraint on unselected geometry does not block the scale.
        assert core.remove_constraint(sketch, lock) is True
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [other_a], "value": [0.0, 10.0, 0.0]},
        )
        core.solve(sketch, recompute=True)
        info = core.selection_scale_info(sketch, segments=[0])
        assert info["ok"] is True, info
        summary = core.scale_selection(
            sketch, segments=[0], anchor=(0, 0, 0), factors=1.5, axes="world"
        )
        assert summary["group"] == 0 and summary["ellipses"] == 0
        assert _point_close(sketch.Points[second], (15, 0, 0), 1e-5)
        assert _point_close(sketch.Points[other_b], (5, 10, 0), 1e-5)
    finally:
        App.closeDocument(document.Name)

    document = App.newDocument("selection_scale_locked")
    try:
        sketch = core.create(document)
        line = Part.makeLine(App.Vector(0, 0, 0), App.Vector(10, 0, 0))
        core.import_external_geometry(sketch, [line])
        core.solve(sketch, recompute=True)
        info = core.selection_scale_info(sketch, segments=[0])
        assert info["ok"] is False and "locked" in info["reason"].lower(), info
        before = [tuple(float(c) for c in point) for point in sketch.Points]
        try:
            core.scale_selection(sketch, segments=[0], factors=2.0)
        except ValueError as error:
            assert "locked" in str(error).lower(), error
        else:
            raise AssertionError("an imported locked selection was scaled")
        assert [tuple(float(c) for c in point) for point in sketch.Points] == before
    finally:
        App.closeDocument(document.Name)


def test_scale_selection_nonuniform_turns_ungrouped_circle_into_ellipse():
    """An ungrouped circle scales to an ungrouped ellipse with an ungrouped point."""
    document = App.newDocument("selection_scale_ellipse")
    try:
        sketch = core.create(document)
        centre = core.add_point(sketch, (0, 0, 0))
        rim = core.add_point(sketch, (4, 0, 0))
        core.add_circle(sketch, centre, rim, (0, 0, 1))
        core.solve(sketch, recompute=True)
        summary = core.scale_selection(
            sketch,
            circles=[0],
            anchor=(0, 0, 0),
            factors=(2.0, 1.0, 1.0),
            axes="world",
        )
        assert summary["group"] == 0 and summary["ellipses"] == 1, summary
        assert core.circles(sketch) == []
        entries = core.ellipses(sketch)
        assert len(entries) == 1 and entries[0]["closed"] is True, entries
        ellipse_centre, major, minor = core.ellipse_points(sketch, 0)
        assert _point_close(sketch.Points[ellipse_centre], (0, 0, 0), 1e-6)
        assert _point_close(sketch.Points[major], (8, 0, 0), 1e-6)
        assert _point_close(sketch.Points[minor], (0, 4, 0), 1e-6)
        assert core.group_of_element(sketch, "Ellipse", 0) == 0
        assert core.group_membership(sketch, "Point") == [0, 0, 0]
        document.recompute()
        assert sketch.Shape.isValid()
        assert [edge.Curve.TypeId for edge in sketch.Shape.Edges] == [
            "Part::GeomEllipse"
        ]
    finally:
        App.closeDocument(document.Name)


def test_group_elements_adds_center_construction_point_that_moves_with_group():
    """A new group gets a construction point at its bounding-box centre."""
    document = App.newDocument("group_center_point")
    try:
        sketch = core.create(document)
        for x, y in ((0, 0), (10, 0), (10, 5), (0, 5)):
            core.add_point(sketch, (x, y, 0))
        for start, end in ((0, 1), (1, 2), (2, 3), (3, 0)):
            core.add_segment(sketch, start, end)
        group_id = core.group_elements(sketch, segments=[0, 1, 2, 3])
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        assert len(sketch.Points) == 5, [tuple(p) for p in sketch.Points]
        centre = 4
        assert _point_close(sketch.Points[centre], (5, 2.5, 0), 1e-9)
        assert core.construction(sketch, "Point") == [
            False,
            False,
            False,
            False,
            True,
        ]
        assert core.point_group(sketch, centre) == group_id
        assert core.group_members(sketch, group_id)["points"] == [0, 1, 2, 3, 4]
        assert sketch.DoF == 6, (sketch.DoF, sketch.SolverMessage)

        # Moving the centre point moves the whole group by the same offset.
        core.set_point(sketch, centre, (15, 20, 0))
        core.solve(sketch, recompute=False)
        assert sketch.SolvedOK, sketch.SolverMessage
        for index, wanted in enumerate(
            ((10, 17.5, 0), (20, 17.5, 0), (20, 22.5, 0), (10, 22.5, 0), (15, 20, 0))
        ):
            assert _point_close(sketch.Points[index], wanted, 1e-6), (
                index,
                tuple(sketch.Points[index]),
            )
        assert sketch.DoF == 6

        # Moving another member carries the centre point with the group.
        core.set_point(sketch, 0, (0, 0, 0))
        core.solve(sketch, recompute=False)
        assert _point_close(sketch.Points[centre], (5, 2.5, 0), 1e-6)
        assert _point_close(sketch.Points[2], (10, 5, 0), 1e-6)

        # Scaling moves the centre point with the group too.
        core.scale_group(sketch, group_id, anchor=(0, 0, 0), factors=2.0, axes="world")
        assert _point_close(sketch.Points[centre], (10, 5, 0), 1e-6)
        core.scale_group(
            sketch,
            group_id,
            factors=(1.0, 2.0, 1.0),
            axes="world",
        )
        assert _point_close(sketch.Points[centre], (10, 5, 0), 1e-6)
        assert _point_close(sketch.Points[1], (20, -5, 0), 1e-6)
        assert _point_close(sketch.Points[2], (20, 15, 0), 1e-6)
        assert core.point_group(sketch, centre) == group_id
        assert core.construction(sketch, "Point")[centre] is True
    finally:
        App.closeDocument(document.Name)


def test_group_center_point_works_as_a_symmetry_center():
    """The selectable group centre can serve as the centre of Symmetry."""
    document = App.newDocument("group_center_symmetry")
    try:
        sketch = core.create(document)
        for x, y in ((0, 0), (10, 0), (10, 5), (0, 5)):
            core.add_point(sketch, (x, y, 0))
        for start, end in ((0, 1), (1, 2), (2, 3), (3, 0)):
            core.add_segment(sketch, start, end)
        group_id = core.group_elements(sketch, segments=[0, 1, 2, 3])
        centre = 4
        left = core.add_point(sketch, (-5, 0, 0))
        right = core.add_point(sketch, (15, 0, 0))
        core.add_constraint(
            sketch, {"type": "Lock", "refs": [left], "value": [-5.0, 0.0, 0.0]}
        )
        core.add_constraint(
            sketch, {"type": "Lock", "refs": [right], "value": [15.0, 0.0, 0.0]}
        )
        assert core.add_constraint(
            sketch, {"type": "Symmetric", "refs": [left, right, centre]}
        ) is not None
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        # The centre lands on the midpoint of the two locked points; the
        # group is still free to turn about its centre, so only check that it
        # moved as one rigid body.
        assert _point_close(sketch.Points[centre], (5, 0, 0), 1e-5)
        assert _point_close(sketch.Points[left], (-5, 0, 0), 1e-5)
        assert _point_close(sketch.Points[right], (15, 0, 0), 1e-5)
        before_distances = []
        original = ((0, 0, 0), (10, 0, 0), (10, 5, 0), (0, 5, 0))
        for first in range(4):
            for second in range(first + 1, 4):
                before_distances.append(
                    sum(
                        (original[first][axis] - original[second][axis]) ** 2
                        for axis in range(3)
                    )
                )
        after_distances = []
        for first in range(4):
            for second in range(first + 1, 4):
                after_distances.append(
                    sum(
                        (float(sketch.Points[first][axis]) - float(sketch.Points[second][axis])) ** 2
                        for axis in range(3)
                    )
                )
        assert all(
            abs(one - two) < 1e-5 for one, two in zip(before_distances, after_distances)
        ), (before_distances, after_distances)
        assert core.point_group(sketch, centre) == group_id
        assert sketch.DoF == 3, (sketch.DoF, sketch.SolverMessage)
    finally:
        App.closeDocument(document.Name)


def test_helix_and_spiral_groups_include_helpers_and_mother_geometry():
    """A grouped helix or spiral holds its helpers and mother path or centre."""
    document = App.newDocument("helix_spiral_group")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (60, 0, 0))
        line = core.add_segment(sketch, first, second)
        middle = core.add_point(sketch, (70, 10, 0))
        last = core.add_point(sketch, (80, 0, 0))
        arc = core.add_arc(sketch, second, middle, last)
        index, message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Segment", line, False], ["Arc", arc, False]],
                "hand": "Right",
                "pitch": 20.0,
                "start_radius": 8.0,
                "end_radius": 8.0,
            },
        )
        assert index == 0 and message == "", (index, message)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        entry = core.helices(sketch)[0]
        group_id = core.group_elements(sketch, helices=[0])
        assert group_id == 1
        members = core.group_members(sketch, group_id)
        assert members["helices"] == [0], members
        assert line in members["segments"] and arc in members["arcs"], members
        assert entry["start_line"] in members["segments"], members
        assert entry["end_line"] in members["segments"], members
        for point in (
            first,
            second,
            middle,
            last,
            entry["start_point"],
            entry["end_point"],
        ):
            assert point in members["points"], (point, members)
        assert len(members["points"]) == len(set(members["points"])), members
        assert core.group_membership(sketch, "Helix") == [1]
        assert sketch.SolvedOK and sketch.DoF == 6, (
            sketch.DoF,
            sketch.SolverMessage,
        )

        # Moving one member moves every point and the helix curve rigidly.
        before = [tuple(float(c) for c in point) for point in sketch.Points]
        curve_before = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(sketch, 0)
        ]
        core.set_point(sketch, first, (10, 20, 30))
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        after = [tuple(float(c) for c in point) for point in sketch.Points]
        shift = tuple(after[first][axis] - before[first][axis] for axis in range(3))
        for old, new in zip(before, after):
            assert _point_close(new, tuple(old[axis] + shift[axis] for axis in range(3)), 1e-5), (old, new)
        curve_after = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(sketch, 0)
        ]
        for old, new in zip(curve_before, curve_after):
            assert _point_close(new, tuple(old[axis] + shift[axis] for axis in range(3)), 1e-4), (old, new)

        # The whole group also scales with its helix and helpers.
        anchor = tuple(float(c) for c in sketch.Points[core.group_members(sketch, group_id)["points"][-1]])
        core.scale_group(sketch, group_id, anchor=anchor, factors=2.0, axes="world")
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        params = core.helix_parameters(sketch, 0)
        assert abs(params["start_radius"] - 16.0) < 1e-4, params
        assert abs(params["pitch"] - 40.0) < 1e-3, params

        # Grouping the same helix again, or a grouped mother line, is refused.
        try:
            core.group_elements(sketch, helices=[0])
        except ValueError as error:
            assert "already in Group 1" in str(error), error
        else:
            raise AssertionError("a grouped helix was grouped again")
        assert core.ungroup_elements(sketch, helices=[0]) == 1
        assert core.groups(sketch) == []
        assert core.group_membership(sketch, "Helix") == [0]
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage

        clash = core.create(document, name="GroupedMotherClash")
        a = core.add_point(clash, (0, 0, 0))
        b = core.add_point(clash, (100, 0, 0))
        mother = core.add_segment(clash, a, b)
        core.add_helix(
            clash,
            {
                "kind": "path",
                "path": [["Segment", mother, False]],
                "hand": "Right",
                "pitch": 20.0,
                "start_radius": 10.0,
                "end_radius": 10.0,
            },
        )
        core.solve(clash, recompute=True)
        core.group_elements(clash, segments=[mother])
        try:
            core.group_elements(clash, helices=[0])
        except ValueError as error:
            assert "already in Group 1" in str(error), error
        else:
            raise AssertionError("a helix over a grouped mother line was grouped")
        assert core.group_membership(clash, "Helix") == [0]

        # A flat spiral brings its centre and radial lines, can tilt in 3D,
        # and its clock frame follows the group turn.
        spiral_sketch = core.create(document, name="SpiralGroup")
        centre = core.add_point(spiral_sketch, (10, 20, 0))
        index, message = core.add_helix(
            spiral_sketch,
            {
                "kind": "spiral",
                "centre": centre,
                "normal": [0.0, 0.0, 1.0],
                "reference": [0.0, 1.0, 0.0],
                "hand": "Right",
                "pitch": 5.0,
                "start_radius": 5.0,
                "end_radius": 25.0,
            },
        )
        assert index == 0 and message == "", (index, message)
        core.solve(spiral_sketch, recompute=True)
        assert spiral_sketch.SolvedOK, spiral_sketch.SolverMessage
        spiral = core.helices(spiral_sketch)[0]
        spiral_group = core.group_elements(spiral_sketch, helices=[0])
        spiral_members = core.group_members(spiral_sketch, spiral_group)
        assert spiral_members["helices"] == [0], spiral_members
        assert centre in spiral_members["points"], spiral_members
        for key in ("start_point", "end_point"):
            assert spiral[key] in spiral_members["points"], (key, spiral_members)
        for key in ("start_line", "end_line"):
            assert spiral[key] in spiral_members["segments"], (key, spiral_members)
        assert spiral_sketch.SolvedOK and spiral_sketch.DoF == 6, (
            spiral_sketch.DoF,
            spiral_sketch.SolverMessage,
        )

        curve_before = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(spiral_sketch, 0)
        ]
        assert core.add_constraint(
            spiral_sketch,
            {"type": "Lock", "refs": [centre], "value": [10.0, 20.0, 0.0]},
        ) is not None
        assert core.add_constraint(
            spiral_sketch,
            {
                "type": "AngleAxis",
                "refs": [spiral["start_line"]],
                "axis": 2,
                "value": 60.0,
            },
        ) is not None
        core.solve(spiral_sketch, recompute=True)
        assert spiral_sketch.SolvedOK, spiral_sketch.SolverMessage
        tilted = core.helices(spiral_sketch)[0]
        normal = tuple(float(c) for c in tilted["normal"])
        assert abs(abs(normal[2]) - 1.0) > 0.1, normal
        reference = tuple(float(c) for c in tilted["reference"])
        for row in core.constraints_of(spiral_sketch):
            if row.get("type") == "ClockAngle":
                assert _point_close(row["normal"], normal, 1e-6), row
                assert _point_close(row["reference"], reference, 1e-6), row
        curve_after = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(spiral_sketch, 0)
        ]
        assert len(curve_after) == len(curve_before)
        for first_index, second_index in (
            (0, len(curve_before) // 2),
            (0, len(curve_before) - 1),
            (len(curve_before) // 2, len(curve_before) - 1),
        ):
            assert abs(
                math.dist(curve_before[first_index], curve_before[second_index])
                - math.dist(curve_after[first_index], curve_after[second_index])
            ) < 1e-4
        points_after = [tuple(float(c) for c in point) for point in spiral_sketch.Points]
        assert _point_close(curve_after[0], points_after[tilted["start_point"]], 1e-4)
        assert _point_close(curve_after[-1], points_after[tilted["end_point"]], 1e-4)
        steady = [tuple(float(c) for c in point) for point in spiral_sketch.Points]
        core.solve(spiral_sketch, recompute=True)
        assert spiral_sketch.SolvedOK, spiral_sketch.SolverMessage
        assert all(
            _point_close(new, old, 1e-5)
            for new, old in zip(
                [tuple(float(c) for c in point) for point in spiral_sketch.Points],
                steady,
            )
        )
        assert core.ungroup_group(spiral_sketch, spiral_group) == 1
        assert core.groups(spiral_sketch) == []
        core.solve(spiral_sketch, recompute=True)
        assert spiral_sketch.SolvedOK, spiral_sketch.SolverMessage
    finally:
        App.closeDocument(document.Name)


def test_grouped_helix_flags_shift_when_an_earlier_helix_is_deleted():
    """GroupHelices follows helix indices when a helix is removed."""
    document = App.newDocument("helix_group_reindex")
    try:
        sketch = core.create(document)
        for offset in (0.0, 50.0):
            a = core.add_point(sketch, (0, offset, 0))
            b = core.add_point(sketch, (100, offset, 0))
            line = core.add_segment(sketch, a, b)
            core.add_helix(
                sketch,
                {
                    "kind": "path",
                    "path": [["Segment", line, False]],
                    "hand": "Right",
                    "pitch": 20.0,
                    "start_radius": 8.0,
                    "end_radius": 8.0,
                },
            )
        core.solve(sketch, recompute=True)
        assert core.group_elements(sketch, helices=[0]) == 1
        assert core.group_elements(sketch, helices=[1]) == 2
        assert core.group_membership(sketch, "Helix") == [1, 2]
        assert core.delete_helix(sketch, 0) is True
        assert core.group_membership(sketch, "Helix") == [2]
        remaining = core.group_members(sketch, 2)
        assert remaining["helices"] == [0], remaining
        assert core.group_members(sketch, 1)["helices"] == [], core.groups(sketch)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
    finally:
        App.closeDocument(document.Name)


def main():
    failures = []
    for name, function in sorted(globals().items()):
        if name.startswith("test_") and callable(function):
            core.forget_last_values()
            try:
                function()
            except AssertionError as error:
                failures.append("{}: {}".format(name, error))
                print("FAIL {}".format(name), flush=True)
            except Exception as error:  # noqa: BLE001 - report, do not stop
                failures.append("{}: {}: {}".format(name, type(error).__name__, error))
                print("FAIL {} (error)".format(name), flush=True)
            else:
                print("ok   {}".format(name), flush=True)
    if failures:
        for failure in failures:
            print("  " + failure, flush=True)
        print("\n{} failure(s)".format(len(failures)), flush=True)
        return 1
    print("\nall checks passed", flush=True)
    return 0


def test_segments_are_addressable_as_sub_elements():
    """Other workbenches resolve ``Sketch3D.Edge<n>`` through the proxy."""
    document = App.newDocument("sub_elements")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (10, 5, 0))
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 1, 2)
    document.recompute()

    assert sketch.getSubObjects() == (
        "Edge1",
        "Edge2",
        "Vertex1",
        "Vertex2",
        "Vertex3",
    ), sketch.getSubObjects()
    # Part.getShape is what the rest of FreeCAD calls to resolve a reference.
    first = Part.getShape(sketch, "Edge1", needSubElement=True)
    second = Part.getShape(sketch, "Edge2", needSubElement=True)
    assert abs(first.Length - 10.0) < 1e-6, first.Length
    assert abs(second.Length - 5.0) < 1e-6, second.Length
    # The points are sub-elements too.
    vertex = Part.getShape(sketch, "Vertex2", needSubElement=True)
    assert vertex.ShapeType == "Vertex", vertex.ShapeType
    assert abs(vertex.Point.x - 10.0) < 1e-6, vertex.Point.x
    assert abs(vertex.Point.y - 0.0) < 1e-6, vertex.Point.y
    assert sketch.getSubObject("Vertex9") is None
    # The shape numbers its vertices in the same order as the points, so a
    # workbench that resolves Vertex by name gets the right sketch point.
    resolved = sketch.Shape.getElement("Vertex3")
    assert resolved.ShapeType == "Vertex", resolved.ShapeType
    assert abs(resolved.Point.x - 10.0) < 1e-6, resolved.Point.x
    assert abs(resolved.Point.y - 5.0) < 1e-6, resolved.Point.y
    assert abs(sketch.Shape.getElement("Edge1").Length - 10.0) < 1e-6
    # The empty sub-element name is the whole sketch.
    whole = Part.getShape(sketch, "", needSubElement=True)
    assert abs(whole.Length - 15.0) < 1e-6, whole.Length
    # A name that is not there resolves to nothing instead of raising.
    assert sketch.getSubObject("Edge9") is None
    assert sketch.getSubObject("Edge0") is None
    assert sketch.getSubObject("Edge2") is not None

    App.closeDocument(document.Name)


def test_a_constraint_value_can_be_edited():
    """Changing a value keeps the points it was put between."""
    document = App.newDocument("sketch3d_edit_constraint")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, start, end)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [start], "value": [0.0, 0.0, 0.0]}
    )
    index = core.add_constraint(
        sketch, {"type": "Distance", "refs": [start, end], "value": 10.0}
    )
    core.solve(sketch, recompute=True)

    assert core.set_constraint_value(sketch, index, 25.0)
    constraint = core.constraints_of(sketch)[index]
    assert constraint["value"] == 25.0, constraint
    assert constraint["type"] == "Distance", constraint
    assert constraint["refs"] == [start, end], constraint

    core.solve(sketch, recompute=True)
    length = (App.Vector(*sketch.Points[end]) - App.Vector(*sketch.Points[start])).Length
    assert abs(length - 25.0) < 1e-6, length

    # The rest of the list is untouched, and a missing constraint changes nothing.
    remaining = core.constraints_of(sketch)
    assert len(remaining) == 2, remaining
    assert remaining[0]["type"] == "Lock", remaining
    assert remaining[0]["value"] == [0.0, 0.0, 0.0], remaining
    # Only a constraint that keeps one number takes a new value.
    assert not core.set_constraint_value(sketch, 0, 1.0), "a Lock has no value"
    assert not core.set_constraint_value(sketch, 99, 1.0), "no such constraint"
    # A distance has to be a real number that is not below zero.
    for bad in (float("nan"), float("inf"), -1.0):
        assert not core.set_constraint_value(sketch, index, bad), bad
    assert core.constraints_of(sketch)[index]["value"] == 25.0
    assert len(core.constraints_of(sketch)) == 2

    App.closeDocument(document.Name)


def test_a_sketch_with_no_degrees_of_freedom_is_fully_constrained():
    """The solve says how much is left to constrain, and when nothing is."""
    document = App.newDocument("sketch3d_dof")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, first, second)

    core.solve(sketch, recompute=True)
    assert sketch.DoF == 6, sketch.DoF
    assert not sketch.FullyConstrained

    core.add_constraint(
        sketch, {"type": "Distance", "refs": [first, second], "value": 10.0}
    )
    core.solve(sketch, recompute=True)
    assert sketch.DoF == 5, sketch.DoF
    assert not sketch.FullyConstrained, sketch.SolverMessage
    assert "5 degree(s) of freedom left" in sketch.SolverMessage, sketch.SolverMessage

    core.add_constraint(
        sketch, {"type": "Lock", "refs": [first], "value": [0.0, 0.0, 0.0]}
    )
    core.solve(sketch, recompute=True)
    assert sketch.DoF == 2, sketch.DoF
    assert not sketch.FullyConstrained

    core.add_constraint(
        sketch, {"type": "Lock", "refs": [second], "value": [10.0, 0.0, 0.0]}
    )
    core.solve(sketch, recompute=True)
    assert sketch.DoF == 0, sketch.DoF
    assert sketch.FullyConstrained, sketch.SolverMessage
    assert "fully constrained" in sketch.SolverMessage, sketch.SolverMessage

    App.closeDocument(document.Name)


def test_fixed_points_report_what_no_constraint_leaves_free():
    """core.fixed_points names points held in every direction, and only those."""
    document = App.newDocument("sketch3d_fixed_points")
    sketch = core.create(document)
    anchor = core.add_point(sketch, (0, 0, 0))
    linked = core.add_point(sketch, (10, 0, 0))
    free = core.add_point(sketch, (20, 0, 0))
    assert core.fixed_points(sketch) == set()
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [anchor], "value": [0.0, 0.0, 0.0]}
    )
    core.add_constraint(sketch, {"type": "Coincident", "refs": [linked, anchor]})
    core.solve(sketch, recompute=True)
    assert not sketch.FullyConstrained
    assert core.fixed_points(sketch) == {anchor, linked}
    assert core.fixed_points(sketch, [linked]) == {linked}
    assert core.fixed_points(sketch, [free]) == set()
    assert core.fixed_points(sketch, []) == set()
    App.closeDocument(document.Name)

    # A circle locked by its centre and rim is fixed; a point held on its rim
    # by OnCircle can still slide round, so it is not.
    document = App.newDocument("sketch3d_fixed_circle")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (20, 0, 0))
    extra = core.add_point(sketch, (0, 20, 0))
    core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_on_circle(sketch, extra, 0)
    core.add_constraint(
        sketch,
        {
            "type": "Lock",
            "refs": [centre, rim],
            "value": [0.0, 0.0, 0.0, 20.0, 0.0, 0.0],
        },
    )
    core.solve(sketch, recompute=True)
    assert core.fixed_points(sketch) == {centre, rim}
    App.closeDocument(document.Name)


def test_fixed_elements_are_built_from_their_defining_points():
    """Segments, arcs and circles count as fixed only by their own points."""
    document = App.newDocument("sketch3d_fixed_elements")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    loose = core.add_point(sketch, (20, 0, 0))
    core.add_segment(sketch, first, second)
    core.add_segment(sketch, second, loose)
    start = core.add_point(sketch, (0, 20, 0))
    middle = core.add_point(sketch, (10, 30, 0))
    end = core.add_point(sketch, (20, 20, 0))
    core.add_arc(sketch, start, middle, end)
    centre = core.add_point(sketch, (40, 0, 0))
    rim = core.add_point(sketch, (50, 0, 0))
    rider = core.add_point(sketch, (40, 10, 0))
    core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_on_circle(sketch, rider, 0)
    for index in (first, second, start, middle, centre, rim):
        core.add_constraint(
            sketch,
            {
                "type": "Lock",
                "refs": [index],
                "value": [float(c) for c in sketch.Points[index]],
            },
        )
    core.solve(sketch, recompute=True)
    fixed = core.fixed_elements(sketch)
    assert fixed == (
        {first, second, start, middle, centre, rim},
        {0},
        set(),
        {0},
        set(),
        set(),
    ), fixed

    # Locking the arc's last point fixes the whole arc.
    core.add_constraint(
        sketch,
        {
            "type": "Lock",
            "refs": [end],
            "value": [float(c) for c in sketch.Points[end]],
        },
    )
    core.solve(sketch, recompute=True)
    fixed = core.fixed_elements(sketch)
    assert fixed == (
        {first, second, start, middle, end, centre, rim},
        {0},
        {0},
        {0},
        set(),
        set(),
    ), fixed
    App.closeDocument(document.Name)


def test_a_zero_distance_counts_as_a_tie():
    """A distance of zero holds the two points together, not just their gap."""
    document = App.newDocument("sketch3d_zero_distance")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, first, second)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [first], "value": [0.0, 0.0, 0.0]}
    )
    core.add_constraint(
        sketch, {"type": "Distance", "refs": [first, second], "value": 0.0}
    )
    core.solve(sketch, recompute=True)
    assert sketch.DoF == 0, sketch.DoF
    assert sketch.FullyConstrained, sketch.SolverMessage
    position = tuple(float(c) for c in sketch.Points[second])
    assert max(abs(c) for c in position) < 1e-6, position

    App.closeDocument(document.Name)


def test_a_tied_distance_grows_again():
    """A distance of zero can be edited up to a real length."""
    document = App.newDocument("sketch3d_grow_distance")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (0, 0, 0))
    core.add_segment(sketch, first, second)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [first], "value": [0.0, 0.0, 0.0]}
    )
    core.add_constraint(
        sketch, {"type": "Distance", "refs": [first, second], "value": 25.0}
    )
    report = core.solve(sketch, recompute=True)
    assert report["ok"], report
    offset = App.Vector(*sketch.Points[second]) - App.Vector(*sketch.Points[first])
    assert abs(offset.Length - 25.0) < 1e-6, offset.Length
    # The point is back on its circle: the length is held, the direction is not.
    assert sketch.DoF == 2, sketch.DoF
    assert not sketch.FullyConstrained, sketch.SolverMessage

    App.closeDocument(document.Name)


def test_a_collapsed_segment_has_no_edge_name():
    """A segment whose points meet gets no Edge name, so nothing names a gap."""
    document = App.newDocument("sketch3d_collapsed_segment")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (0, 0, 0))
    third = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, first, second)
    core.add_segment(sketch, first, third)
    document.recompute()
    assert len(sketch.Shape.Edges) == 1, sketch.Shape.Edges
    assert tuple(sketch.getSubObjects()) == (
        "Edge1",
        "Vertex1",
        "Vertex2",
        "Vertex3",
    ), sketch.getSubObjects()
    assert core.segment_edge_name(sketch, 0) is None, core.segment_edge_name(sketch, 0)
    assert core.segment_edge_name(sketch, 1) == "Edge1", core.segment_edge_name(
        sketch, 1
    )
    assert core.segment_of_edge(sketch, 0) == 1, core.segment_of_edge(sketch, 0)
    assert core.segment_of_edge(sketch, 1) is None
    assert sketch.getSubObject("Edge1") is not None
    assert sketch.getSubObject("Edge2") is None

    App.closeDocument(document.Name)


def test_fixed_geometry_is_drawn_green():
    """Fixed points and elements turn green; mobile ones keep the sketch colour."""
    builder = nodes.SketchNodes()
    builder.update(points=[(0, 0, 0), (10, 0, 0)], segments=[(0, 1)])
    free = collect_colors(builder.geometry_root)
    assert free and close_color(free[0], nodes.COLORS["line"]), free
    assert len(free) == 2 and close_color(free[1], nodes.COLORS["point"]), free

    # One fixed point: its dot turns green, while the segment stays mobile
    # until both of its ends are fixed.
    builder.update(
        points=[(0, 0, 0), (10, 0, 0)],
        segments=[(0, 1)],
        fixed_points=[0],
    )
    partly = collect_colors(builder.geometry_root)
    assert len(partly) == 3, partly
    assert close_color(partly[0], nodes.COLORS["line"]), partly
    assert close_color(partly[1], nodes.COLORS["point"]), partly
    assert close_color(partly[2], nodes.CONSTRAINED_COLOR), partly

    # Both points and the segment fixed: the line and the dots turn green.
    builder.update(
        points=[(0, 0, 0), (10, 0, 0)],
        segments=[(0, 1)],
        fixed_points=[0, 1],
        fixed_segments=[0],
    )
    finished = collect_colors(builder.geometry_root)
    assert len(finished) == 2, finished
    assert close_color(finished[0], nodes.CONSTRAINED_COLOR), finished
    assert close_color(finished[1], nodes.CONSTRAINED_COLOR), finished
    assert not close_color(free[0], nodes.CONSTRAINED_COLOR), free


def test_fixed_arcs_and_circles_are_drawn_green():
    """Arcs and circles take the fixed colour too, beside a mobile profile."""
    builder = nodes.SketchNodes()
    builder.update(
        points=[
            (0, 0, 0),
            (10, 0, 0),
            (0, 10, 0),
            (40, 0, 0),
            (50, 0, 0),
        ],
        segments=[(0, 1)],
        arcs=[(0, 1, 2)],
        circles=[((40, 0, 0), (0, 0, 1), 10.0)],
        fixed_arcs=[0],
        fixed_circles=[0],
    )
    colours = collect_colors(builder.geometry_root)
    # The mobile segment, the fixed arc and circle, and the mobile points.
    assert len(colours) == 3, colours
    assert close_color(colours[0], nodes.COLORS["line"]), colours
    assert close_color(colours[1], nodes.CONSTRAINED_COLOR), colours
    assert close_color(colours[2], nodes.COLORS["point"]), colours
    assert collect_patterns(builder.geometry_root) == [], collect_patterns(
        builder.geometry_root
    )


def test_fixed_construction_arcs_and_circles_keep_blue_dashes_while_open():
    """Fixed construction curves stay blue and dashed, with no green line."""
    builder = nodes.SketchNodes()
    points = [
        (0, 0, 0),
        (10, 0, 0),
        (0, 10, 0),
        (40, 0, 0),
        (50, 0, 0),
    ]
    builder.update(
        points=points,
        segments=[],
        arcs=[(0, 1, 2)],
        circles=[((40, 0, 0), (0, 0, 1), 10.0)],
        construction_arcs=[True],
        construction_circles=[True],
        fixed_points=[0, 1, 2, 3, 4],
        fixed_arcs=[0],
        fixed_circles=[0],
        editing=True,
    )
    colours = collect_colors(builder.geometry_root)
    # The blue dashed arc and circle, then their fixed profile points.  No
    # green line is drawn along a fixed construction curve.
    assert len(colours) == 2, colours
    assert close_color(colours[0], nodes.CONSTRUCTION_COLOR), colours
    assert close_color(colours[1], nodes.CONSTRAINED_COLOR), colours
    assert collect_patterns(builder.geometry_root) == [0x3333], collect_patterns(
        builder.geometry_root
    )

    # With the panel closed construction is hidden entirely, green marks
    # included.
    builder.update(
        points=points,
        segments=[],
        arcs=[(0, 1, 2)],
        circles=[((40, 0, 0), (0, 0, 1), 10.0)],
        construction_arcs=[True],
        construction_circles=[True],
        fixed_points=[0, 1, 2, 3, 4],
        fixed_arcs=[0],
        fixed_circles=[0],
        editing=False,
    )
    colours = collect_colors(builder.geometry_root)
    assert len(colours) == 1, colours
    assert close_color(colours[0], nodes.CONSTRAINED_COLOR), colours
    assert collect_patterns(builder.geometry_root) == [], collect_patterns(
        builder.geometry_root
    )


def test_a_selected_construction_line_stands_apart_from_fixed_geometry():
    """Selection is a wider hot-pink line drawn over the geometry."""
    import pivy.coin as coin

    builder = nodes.SketchNodes()
    builder.update(
        points=[(0, 0, 0), (10, 0, 0)],
        segments=[(0, 1)],
        construction_points=[True, True],
        construction_segments=[True],
        fixed_points=[0, 1],
        fixed_segments=[0],
        selected_points=[0, 1],
        selected_segments=[0],
        editing=True,
    )
    # The fixed construction line stays blue and dashed, with green rings round
    # its fixed points; no green line runs along it.
    geometry_colours = collect_colors(builder.geometry_root)
    assert len(geometry_colours) == 3, geometry_colours
    assert close_color(geometry_colours[0], nodes.CONSTRUCTION_COLOR), geometry_colours
    assert close_color(geometry_colours[1], nodes.CONSTRAINED_COLOR), geometry_colours
    assert close_color(geometry_colours[2], nodes.CONSTRUCTION_COLOR), geometry_colours
    assert collect_patterns(builder.geometry_root) == [0x3333], collect_patterns(
        builder.geometry_root
    )

    # The selection has its own colour, far from the geometry and fixed colours.
    highlight = nodes.COLORS["highlight"]
    for other in (
        nodes.COLORS["line"],
        nodes.CONSTRAINED_COLOR,
        nodes.CONSTRUCTION_COLOR,
    ):
        assert max(abs(a - b) for a, b in zip(highlight, other)) > 0.3, (
            highlight,
            other,
        )
    assert builder.highlight_root.getNumChildren() == 2
    selection_colours = collect_colors(builder.highlight_root)
    assert len(selection_colours) == 2, selection_colours
    assert all(close_color(colour, highlight) for colour in selection_colours)

    # The selection is heavier than both the geometry and the fixed point ring.
    point_style = builder.highlight_root.getChild(0).getChild(1)
    line_style = builder.highlight_root.getChild(1).getChild(1)
    assert isinstance(point_style, coin.SoDrawStyle)
    assert isinstance(line_style, coin.SoDrawStyle)
    point_size = point_style.pointSize.getValue()
    line_width = line_style.lineWidth.getValue()
    assert point_size > nodes.DEFAULT_POINT_PIXELS + nodes.FIXED_MARK_POINTS, point_size
    assert line_width > 2.0, line_width
    assert abs(point_size - (nodes.DEFAULT_POINT_PIXELS + nodes.HIGHLIGHT_POINT_EXTRA)) < 1e-5
    assert abs(line_width - (2.0 + nodes.HIGHLIGHT_WIDTH_EXTRA)) < 1e-5

    # The selection layer draws over the geometry: no depth test, no depth
    # writes, so it cannot lose to the lines it covers.
    depth = builder.highlight_layer.getChild(0)
    assert isinstance(depth, coin.SoDepthBuffer)
    assert not depth.getField("test").getValue()
    assert not depth.getField("write").getValue()


def test_a_segment_distance_measures_its_length():
    """Distance on a line is the length between its two ends."""
    document = App.newDocument("sketch3d_segment_distance")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (3, 4, 0))
    core.add_segment(sketch, start, end)

    core.add_constraint(sketch, {"type": "Distance", "refs": [start, end], "value": 20.0})
    report = core.solve(sketch)
    assert report["ok"], report
    length = (App.Vector(*sketch.Points[1]) - App.Vector(*sketch.Points[0])).Length
    assert abs(length - 20.0) < 1e-6, length

    App.closeDocument(document.Name)


def test_angle_constraint_between_two_arms():
    doc = App.newDocument("sketch3d_angle")
    sketch = core.create(doc)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    tilted = core.add_point(sketch, (10, 0, 10))  # 45 degrees up, in the XZ plane
    core.add_segment(sketch, corner, along_x)
    core.add_segment(sketch, corner, tilted)

    angle = core.segment_angle(sketch, 0, 1)
    assert angle is not None, "the two arms share the corner"
    assert abs(angle[0] - 45.0) < 1e-9, angle
    assert angle[1] == corner, angle

    core.add_constraint(sketch, {"type": "Lock", "refs": [corner], "value": [0, 0, 0]})
    core.add_constraint(sketch, {"type": "Lock", "refs": [along_x], "value": [10, 0, 0]})
    core.add_constraint(sketch, {"type": "Angle", "refs": [0, 1], "value": 90.0})

    report = core.solve(sketch)
    assert report["ok"], report
    assert sketch.SolvedOK, sketch.SolverMessage
    assert abs(core.segment_angle(sketch, 0, 1)[0] - 90.0) < 1e-6
    assert (
        core.constraint_text(core.constraints_of(sketch)[-1], sketch)
        == "Angle S1, S2 = 90°"
    )
    # Turning the arm did not stretch it: only its direction changed.
    arm = App.Vector(*sketch.Points[tilted]) - App.Vector(*sketch.Points[corner])
    assert abs(arm.Length - 200 ** 0.5) < 1e-4, arm.Length

    # A single segment has no corner to measure.
    assert core.segment_angle(sketch, 0, 0) is None
    App.closeDocument(doc.Name)


def test_separate_lines_are_solved_to_a_common_point():
    doc = App.newDocument("sketch3d_aim")
    sketch = core.create(doc)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    third = core.add_point(sketch, (0, 5, 5))
    fourth = core.add_point(sketch, (10, 5, 1))
    core.add_segment(sketch, first, second)
    core.add_segment(sketch, third, fourth)
    core.add_constraint(sketch, {"type": "Angle", "refs": [0, 1], "value": 60.0})

    report = core.solve(sketch)
    assert report["ok"], report
    assert sketch.SolvedOK, sketch.SolverMessage
    points = [tuple(point) for point in sketch.Points]
    direction_a = geometry.sub(points[second], points[first])
    direction_b = geometry.sub(points[fourth], points[third])
    measured = math.degrees(geometry.angle_between(direction_a, direction_b))
    assert abs(measured - 60.0) < 1e-5, measured
    normal = geometry.unit(
        geometry.cross(geometry.unit(direction_a), geometry.unit(direction_b))
    )
    gap = abs(
        geometry.dot(geometry.sub(points[third], points[first]), normal)
    )
    assert gap < 1e-6, gap
    # The two lines meet, but the ends they were drawn with stay apart.
    assert core.segment_angle(sketch, 0, 1) is None
    assert (
        core.constraint_text(core.constraints_of(sketch)[-1], sketch)
        == "Angle S1, S2 = 60°"
    )
    App.closeDocument(doc.Name)


def test_an_aimed_angle_survives_a_save_and_reload():
    doc = App.newDocument("angle_meet_save")
    sketch = core.create(doc)
    for position in ((0, 0, 0), (10, 0, 0), (0, 5, 5), (10, 5, 1)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    core.add_constraint(sketch, {"type": "Angle", "refs": [0, 1], "value": 60.0})
    core.solve(sketch)

    path = os.path.join(tempfile.gettempdir(), "sketch3d_meet.FCStd")
    if os.path.exists(path):
        os.remove(path)
    doc.saveAs(path)
    App.closeDocument(doc.Name)

    reopened = App.openDocument(path)
    restored = reopened.getObject("Sketch3D")
    assert restored is not None
    assert core.constraints_of(restored)[0].get("meet") is True
    assert core.solve(restored)["ok"]
    points = [tuple(point) for point in restored.Points]
    direction_a = geometry.sub(points[1], points[0])
    direction_b = geometry.sub(points[3], points[2])
    normal = geometry.unit(
        geometry.cross(geometry.unit(direction_a), geometry.unit(direction_b))
    )
    gap = abs(geometry.dot(geometry.sub(points[2], points[0]), normal))
    assert gap < 1e-6, gap

    App.closeDocument(reopened.Name)
    os.remove(path)


def test_deleting_geometry_updates_angle_constraints():
    doc = App.newDocument("sketch3d_angle_delete")
    sketch = core.create(doc)
    for position in ((0, 0, 0), (10, 0, 0), (0, 10, 0), (-20, 0, 0), (-30, 0, 0)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 3, 4)  # segment 0, before the two arms
    core.add_segment(sketch, 0, 1)  # segment 1
    core.add_segment(sketch, 0, 2)  # segment 2
    core.add_constraint(sketch, {"type": "Angle", "refs": [1, 2], "value": 60.0})

    # Deleting a point the constraint does not use renumbers its segments.
    assert core.delete_point(sketch, 3)
    assert core.segments(sketch) == [(0, 1), (0, 2)], core.segments(sketch)
    constraints = core.constraints_of(sketch)
    assert len(constraints) == 1, constraints
    assert constraints[0]["refs"] == [0, 1], constraints
    assert core.segment_angle(sketch, 0, 1) is not None

    # Removing one of its arms takes the angle with it.
    assert core.delete_segment(sketch, 1)
    assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    App.closeDocument(doc.Name)

    # Deleting a point that carries an arm does the same.
    other = App.newDocument("sketch3d_angle_delete_point")
    second = core.create(other)
    for position in ((0, 0, 0), (10, 0, 0), (0, 10, 0)):
        core.add_point(second, position)
    core.add_segment(second, 0, 1)
    core.add_segment(second, 0, 2)
    core.add_constraint(second, {"type": "Angle", "refs": [0, 1], "value": 90.0})

    assert core.delete_point(second, 1)  # the far end of the first arm
    assert core.constraints_of(second) == [], core.constraints_of(second)
    assert core.segments(second) == [(0, 1)], core.segments(second)
    App.closeDocument(other.Name)


def test_fillet_removes_the_angle_at_the_corner():
    doc = App.newDocument("sketch3d_angle_fillet")
    sketch = core.create(doc)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (20, 0, 0))
    core.add_point(sketch, (0, 20, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    core.add_constraint(sketch, {"type": "Angle", "refs": [0, 1], "value": 90.0})

    ok, message = core.fillet_corner(sketch, 0, 1, 3.0, keep_corner=False)
    assert ok, message
    # The corner is gone, so the angle measured at it cannot stay.  A Radius
    # row and two Tangent rows take its place: they hold the new arc at the
    # size that was asked for and tangent to both arms.
    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows] == [
        "Radius",
        "Tangent",
        "Tangent",
        "ArcMid",
    ], rows
    assert rows[0]["refs"] == [0] and rows[0]["value"] == 3.0, rows[0]
    for row, arm in zip(rows[1:3], (0, 1)):
        assert row["refs"] == [arm, 0], row
        assert row["kinds"] == ["Segment", "Arc"], row
    assert rows[3]["refs"] == [0] and rows[3]["kinds"] == ["Arc"], rows[3]
    assert core.constraint_text(rows[3], sketch) == "Arc middle A1", rows[3]
    assert "constraint" in message, message
    App.closeDocument(doc.Name)


def test_a_fillet_keeps_its_own_rows_when_auto_remove_would_drop_them():
    """The new arc's rows cannot repeat an older row, so none is dropped."""
    document = App.newDocument("sketch3d_fillet_rows")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (10, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    for index in range(3):
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [index], "value": list(sketch.Points[index])},
        )
    core.set_auto_remove_redundants(sketch, True)

    # Make the auto-remove check claim that the fillet's four new rows repeat
    # older ones.  A reader that trusts it would drop them all and leave the
    # arc free; the fillet must keep its own rows anyway.
    original = core.solver.redundant_constraints

    def repeats_the_new_rows(points, segments, constraints, **kwargs):
        return list(range(len(constraints) - 4, len(constraints)))

    core.solver.redundant_constraints = repeats_the_new_rows
    try:
        ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=True)
    finally:
        core.solver.redundant_constraints = original

    assert ok, message
    kinds = [row["type"] for row in core.constraints_of(sketch)]
    assert kinds.count("Radius") == 1, kinds
    assert kinds.count("Tangent") == 2, kinds
    assert kinds.count("ArcMid") == 1, kinds
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    assert sketch.FullyConstrained, sketch.SolverMessage
    App.closeDocument(document.Name)


def test_a_fillet_can_keep_the_corner_and_its_constraints():
    """The kept corner stays where the legs meet, with its rows on it."""
    document = App.newDocument("sketch3d_fillet_keep_corner")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    for index in range(3):
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [index], "value": list(sketch.Points[index])},
        )

    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=True)
    assert ok, message
    assert "construction point" in message, message

    points = [tuple(float(c) for c in point) for point in sketch.Points]
    assert len(points) == 6, points
    # The corner is still there at the same spot, and it is construction now.
    assert max(abs(value) for value in points[corner]) < 1e-12, points[corner]
    assert core.is_construction(sketch, "Point", corner), core.construction(
        sketch, "Point"
    )
    # Both arms are cut away from it: neither segment ends on it any more.
    assert all(corner not in pair for pair in core.segments(sketch)), core.segments(
        sketch
    )

    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows] == [
        "Lock",
        "Lock",
        "Lock",
        "OnSegment",
        "OnSegment",
        "Radius",
        "Tangent",
        "Tangent",
        "ArcMid",
    ], rows
    # The corner's Lock stayed on the corner, and so did the two far ones.
    assert [row["refs"] for row in rows[:3]] == [[0], [1], [2]], rows[:3]
    # The two new rows hold the kept corner on both leg lines.
    assert [row["refs"] for row in rows[3:5]] == [[0, 0], [0, 1]], rows[3:5]
    assert all(row["kinds"] == ["Point", "Segment"] for row in rows[3:5]), rows[3:5]
    assert core.constraint_text(rows[3], sketch) == "P1 on line S1"
    # The fillet's own rows are unchanged.
    assert rows[5]["refs"] == [0] and rows[5]["value"] == 2.0, rows[5]
    for row, arm in zip(rows[6:8], (0, 1)):
        assert row["refs"] == [arm, 0], row
    assert rows[8]["type"] == "ArcMid" and rows[8]["refs"] == [0], rows[8]

    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    after = [tuple(float(c) for c in point) for point in sketch.Points]
    assert max(abs(value) for value in after[corner]) < 1e-9, after[corner]
    start, middle, end = core.arcs(sketch)[0]
    circle = Part.Circle(
        App.Vector(*after[start]),
        App.Vector(*after[middle]),
        App.Vector(*after[end]),
    )
    assert abs(circle.Radius - 2.0) < 1e-6, circle.Radius
    # The tangent points sit two units from the kept corner, one per leg.
    assert abs(after[start][0] - 2.0) < 1e-6 and abs(after[start][1]) < 1e-6, after[
        start
    ]
    assert abs(after[end][0]) < 1e-6 and abs(after[end][1] - 2.0) < 1e-6, after[end]
    document.recompute()
    assert len(sketch.Shape.Edges) == 3, sketch.Shape.Edges
    App.closeDocument(document.Name)


def test_a_fillet_without_the_option_still_deletes_the_corner():
    """The old behavior stays: the corner and the rows on it go."""
    document = App.newDocument("sketch3d_fillet_keep_off")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    for index in range(3):
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [index], "value": list(sketch.Points[index])},
        )

    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=False)
    assert ok, message
    assert len(sketch.Points) == 5, len(sketch.Points)
    assert not any(
        core.is_construction(sketch, "Point", index)
        for index in range(len(sketch.Points))
    )
    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows] == [
        "Lock",
        "Lock",
        "Radius",
        "Tangent",
        "Tangent",
        "ArcMid",
    ], rows
    # The two far Locks followed the corner's removal down a place.
    assert [row["refs"] for row in rows[:2]] == [[0], [1]], rows[:2]
    App.closeDocument(document.Name)


def test_a_new_sketch_keeps_the_corner_by_default():
    """A new sketch keeps the corner for both a fillet and a chamfer."""
    for operation in ("fillet", "chamfer"):
        document = App.newDocument("sketch3d_keep_default_" + operation)
        sketch = core.create(document)
        assert core.keep_corner_option(sketch)
        assert sketch.KeepFilletCorner
        corner = core.add_point(sketch, (0, 0, 0))
        core.add_point(sketch, (10, 0, 0))
        core.add_point(sketch, (0, 10, 0))
        core.add_segment(sketch, corner, 1)
        core.add_segment(sketch, corner, 2)
        if operation == "fillet":
            ok, message = core.fillet_corner(sketch, 0, 1, 2.0)
        else:
            ok, message = core.chamfer_corner(sketch, 0, 1, 2.0)
        assert ok, message
        assert core.is_construction(sketch, "Point", corner), core.construction(
            sketch, "Point"
        )
        assert "construction point" in message, message
        core.set_keep_corner_option(sketch, False)
        assert not core.keep_corner_option(sketch)
        App.closeDocument(document.Name)


def test_a_fully_constrained_locked_corner_is_kept_in_place():
    """Deleting the corner would free its points, so it is kept instead."""
    document = App.newDocument("sketch3d_fillet_auto_keep")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    for index in range(3):
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [index], "value": list(sketch.Points[index])},
        )
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    assert sketch.FullyConstrained, sketch.SolverMessage
    before = [tuple(float(c) for c in point) for point in sketch.Points]

    # Turn the option off to check the automatic keep on a fully constrained
    # sketch: the corner carries the only locks that hold the arms, so the
    # fillet keeps it as construction rather than free the sketch.
    core.set_keep_corner_option(sketch, False)
    assert not core.keep_fillet_corner(sketch)
    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=None)
    assert ok, message
    assert "so the sketch stays fully constrained" in message, message
    assert core.is_construction(sketch, "Point", corner), core.construction(
        sketch, "Point"
    )
    assert sketch.SolvedOK and sketch.FullyConstrained, sketch.SolverMessage
    assert int(sketch.DoF) == 0, (sketch.DoF, sketch.SolverMessage)
    after = [tuple(float(c) for c in point) for point in sketch.Points]
    for index, position in enumerate(before):
        assert geometry.length(geometry.sub(position, after[index])) < 1e-12, (
            index,
            position,
            after[index],
        )
    App.closeDocument(document.Name)


def test_a_kept_corner_keeps_its_dimension():
    """A distance to the old corner still measures the kept point."""
    document = App.newDocument("sketch3d_fillet_keep_dimension")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    core.add_constraint(
        sketch, {"type": "Distance", "refs": [corner, 2], "value": 10.0}
    )

    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=True)
    assert ok, message
    rows = core.constraints_of(sketch)
    distances = [row for row in rows if row["type"] == "Distance"]
    assert len(distances) == 1, rows
    assert distances[0]["refs"] == [corner, 2], distances[0]

    # The row is still live: a new value moves the geometry, and the fillet
    # follows it instead of the row being gone.
    index = rows.index(distances[0])
    assert core.set_constraint_value(sketch, index, 12.0)
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    points = [tuple(float(c) for c in point) for point in sketch.Points]
    length = geometry.length(geometry.sub(points[corner], points[2]))
    assert abs(length - 12.0) < 1e-6, length
    App.closeDocument(document.Name)


def test_a_stale_arc_row_does_not_bind_to_the_new_fillet_arc():
    """A row for an arc that is not there anymore stays gone."""
    document = App.newDocument("sketch3d_fillet_keep_stale_arc")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    # No arc exists, so this row names nothing.  The fillet's new arc takes
    # index 0; the row must not come back to life on it.
    core.add_constraint(
        sketch,
        {"type": "Radius", "refs": [0], "kinds": ["Arc"], "value": 9.9},
    )

    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=True)
    assert ok, message
    rows = [row for row in core.constraints_of(sketch) if row["type"] == "Radius"]
    assert len(rows) == 1, rows
    assert rows[0]["refs"] == [0], rows[0]
    assert rows[0]["value"] == 2.0, rows[0]
    App.closeDocument(document.Name)


def test_a_kept_corner_stays_on_the_legs_when_an_arm_moves():
    """The On-line rows hold the kept corner where the legs meet."""
    document = App.newDocument("sketch3d_fillet_keep_move")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    right = core.add_point(sketch, (10, 0, 0))
    # A skew corner, so the legs and the fillet are not in a world plane.
    core.add_point(sketch, (0, 10, 5))
    core.add_segment(sketch, corner, right)
    core.add_segment(sketch, corner, 2)
    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=True)
    assert ok, message

    # Move one far end off the old line: the next solve has to put the corner
    # back where the legs meet without bending the fillet.
    core.set_point(sketch, right, (12, 1, 0))
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage

    points = [tuple(float(c) for c in point) for point in sketch.Points]
    start, middle, end = core.arcs(sketch)[0]
    pairs = core.segments(sketch)
    circle = Part.Circle(
        App.Vector(*points[start]),
        App.Vector(*points[middle]),
        App.Vector(*points[end]),
    )
    assert abs(circle.Radius - 2.0) < 1e-6, circle.Radius
    centre = tuple(circle.Center)
    normal = geometry.unit(
        geometry.cross(
            geometry.sub(points[middle], points[start]),
            geometry.sub(points[end], points[start]),
        )
    )

    # The corner sits on the endless line of each arm, past its trimmed end.
    for arm, joint in ((0, start), (1, end)):
        other = [index for index in pairs[arm] if index != joint][0]
        line = geometry.unit(geometry.sub(points[other], points[joint]))
        offset = geometry.sub(points[corner], points[joint])
        across = geometry.sub(
            offset, geometry.scale(line, geometry.dot(offset, line))
        )
        assert geometry.length(across) < 1e-6, (arm, across)

    # And the arc is still tangent at both joints, at the radius asked for.
    for arm, joint in ((0, start), (1, end)):
        other = [index for index in pairs[arm] if index != joint][0]
        along_arm = geometry.unit(geometry.sub(points[other], points[joint]))
        along_arc = geometry.unit(
            geometry.cross(normal, geometry.sub(points[joint], centre))
        )
        assert abs(geometry.dot(along_arm, along_arc)) > 1.0 - 1e-6, (arm, joint)
    App.closeDocument(document.Name)


def test_a_kept_corner_comes_back_to_the_legs_when_it_is_moved():
    """The corner is not a free handle: a solve puts it back on both arms."""
    document = App.newDocument("sketch3d_fillet_keep_move_corner")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    right = core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 5))
    core.add_segment(sketch, corner, right)
    core.add_segment(sketch, corner, 2)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [right], "value": [10.0, 0.0, 0.0]}
    )
    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=True)
    assert ok, message

    # Take the kept corner off both legs, as a drag would ask.
    core.set_point(sketch, corner, (4, 6, 3))
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage

    points = [tuple(float(c) for c in point) for point in sketch.Points]
    for start, end in core.segments(sketch):
        line = geometry.unit(geometry.sub(points[end], points[start]))
        offset = geometry.sub(points[corner], points[start])
        across = geometry.sub(
            offset, geometry.scale(line, geometry.dot(offset, line))
        )
        assert geometry.length(across) < 1e-6, across
    App.closeDocument(document.Name)


def test_an_axis_row_on_a_pinned_point_leaves_the_fillet_corner_alone():
    """The user's case: a conflicting axis row must not move the kept corner."""
    document = App.newDocument("sketch3d_fillet_axis_conflict")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    corner = core.add_point(sketch, (10, 0, 0))
    end = core.add_point(sketch, (10, 10, 0))
    first = core.add_segment(sketch, start, corner)
    second = core.add_segment(sketch, corner, end)
    for index in (start, end):
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [index], "value": list(sketch.Points[index])},
        )
    core.set_auto_remove_redundants(sketch, True)
    ok, message = core.fillet_corner(sketch, first, second, 2.0, keep_corner=True)
    assert ok, message
    assert core.solve(sketch)["ok"], sketch.SolverMessage

    # The Y axis asks the locked end point to leave x=10 and z=0.  With auto
    # remove on, the row adds no direction the Lock does not hold, so it is the
    # row that gives way and the sketch stays as it is.
    axis_row = {"type": "OnAxis", "refs": [end], "axis": 1}
    assert core.add_constraint(sketch, axis_row) is None
    assert core.solve(sketch)["ok"], sketch.SolverMessage

    # With auto remove off the row stays.  The solve reports the conflict, but
    # no point moves: the corner is still where the two legs meet.
    core.set_auto_remove_redundants(sketch, False)
    before = [tuple(float(c) for c in point) for point in sketch.Points]
    assert core.add_constraint(sketch, axis_row) is not None
    report = core.solve(sketch)
    assert not report["ok"], report
    assert "OnAxis" in sketch.SolverMessage, sketch.SolverMessage
    after = [tuple(float(c) for c in point) for point in sketch.Points]
    for moved, original in zip(after, before):
        for axis in range(3):
            assert abs(moved[axis] - original[axis]) < 1e-9, (moved, original)
    for line_start, line_end in core.segments(sketch):
        line = geometry.unit(
            geometry.sub(after[line_end], after[line_start])
        )
        offset = geometry.sub(after[corner], after[line_start])
        across = geometry.sub(
            offset, geometry.scale(line, geometry.dot(offset, line))
        )
        assert geometry.length(across) < 1e-6, across
    App.closeDocument(document.Name)


def test_a_kept_corner_leaves_the_arcs_through_it_alone():
    """An arc through the corner keeps the point and the row on the arc."""
    document = App.newDocument("sketch3d_fillet_keep_arc")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    near = core.add_point(sketch, (-5, -5, 0))
    far = core.add_point(sketch, (-10, 0, 0))
    old = core.add_arc(sketch, corner, near, far)
    core.add_constraint(
        sketch,
        {"type": "Radius", "refs": [old], "kinds": ["Arc"], "value": 5.0},
    )

    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=True)
    assert ok, message
    # The old arc still runs through the kept corner, at its own index.
    assert core.arcs(sketch)[0] == (corner, near, far), core.arcs(sketch)
    rows = [row for row in core.constraints_of(sketch) if row["type"] == "Radius"]
    assert len(rows) == 2, rows
    assert rows[0]["refs"] == [0] and rows[0]["value"] == 5.0, rows[0]
    assert rows[1]["refs"] == [1] and rows[1]["value"] == 2.0, rows[1]
    App.closeDocument(document.Name)


def test_a_kept_corner_keeps_the_angle_between_the_arms():
    """The angle row still measures the angle at the kept corner."""
    import math

    document = App.newDocument("sketch3d_fillet_keep_angle")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (10, 10, 0))  # a 45 degree corner
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    core.add_constraint(sketch, {"type": "Angle", "refs": [0, 1], "value": 45.0})

    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=True)
    assert ok, message
    angles = [row for row in core.constraints_of(sketch) if row["type"] == "Angle"]
    assert len(angles) == 1, core.constraints_of(sketch)
    assert angles[0]["refs"] == [0, 1], angles[0]
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage

    # The arms no longer share a point, so read the angle the row holds from
    # the kept corner out along each leg.
    points = [tuple(float(c) for c in point) for point in sketch.Points]
    pairs = core.segments(sketch)
    start, middle, end = core.arcs(sketch)[0]
    far_a = [index for index in pairs[0] if index != start][0]
    far_b = [index for index in pairs[1] if index != end][0]
    away_a = geometry.unit(geometry.sub(points[far_a], points[corner]))
    away_b = geometry.unit(geometry.sub(points[far_b], points[corner]))
    angle = math.degrees(geometry.angle_between(away_a, away_b))
    assert abs(angle - 45.0) < 1e-6, angle
    App.closeDocument(document.Name)


def test_a_solve_puts_a_fillet_arc_back_on_the_short_way():
    """The middle can slip to the far midpoint; a solve puts it back."""
    document = App.newDocument("sketch3d_fillet_short_way")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=True)
    assert ok, message

    start, middle, end = core.arcs(sketch)[0]
    points = list(sketch.Points)
    circle = Part.Circle(
        App.Vector(*points[start]),
        App.Vector(*points[middle]),
        App.Vector(*points[end]),
    )
    centre = tuple(circle.Center)
    # Put the middle on the far side of the same circle: the Radius and Tangent
    # rows are still satisfied, but the arc draws the long way round.
    points[middle] = App.Vector(
        *[
            2.0 * centre[axis] - float(points[middle][axis])
            for axis in range(3)
        ]
    )
    sketch.Points = points
    document.recompute()
    wrong = [
        edge for edge in sketch.Shape.Edges if isinstance(edge.Curve, Part.Circle)
    ]
    assert abs(wrong[0].Length - 1.5 * math.pi * 2.0) < 1e-6, wrong[0].Length

    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    settled = [tuple(float(c) for c in point) for point in sketch.Points]
    start, middle, end = core.arcs(sketch)[0]
    circle = Part.Circle(
        App.Vector(*settled[start]),
        App.Vector(*settled[middle]),
        App.Vector(*settled[end]),
    )
    centre = tuple(circle.Center)
    near = geometry.add(
        geometry.sub(settled[start], centre), geometry.sub(settled[end], centre)
    )
    assert geometry.dot(geometry.sub(settled[middle], centre), near) > 0.0, settled[
        middle
    ]
    assert abs(circle.Radius - 2.0) < 1e-6, circle.Radius
    document.recompute()
    right = [
        edge for edge in sketch.Shape.Edges if isinstance(edge.Curve, Part.Circle)
    ]
    assert abs(right[0].Length - 0.5 * math.pi * 2.0) < 1e-6, right[0].Length
    App.closeDocument(document.Name)


def test_a_solve_puts_a_one_ended_fillet_arc_back_on_the_short_way():
    """The same holds when one arm is used up and one Tangent is left."""
    document = App.newDocument("sketch3d_fillet_short_way_one_arm")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 4, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    # The largest radius uses the short arm up; ask just under it for rounding.
    limit, _problem = core.fillet_limit(sketch, 0, 1)
    radius = limit * (1.0 - 1e-12)
    ok, message = core.fillet_corner(sketch, 0, 1, radius, keep_corner=True)
    assert ok, message
    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows].count("Tangent") == 1, rows

    start, middle, end = core.arcs(sketch)[0]
    points = list(sketch.Points)
    circle = Part.Circle(
        App.Vector(*points[start]),
        App.Vector(*points[middle]),
        App.Vector(*points[end]),
    )
    centre = tuple(circle.Center)
    points[middle] = App.Vector(
        *[
            2.0 * centre[axis] - float(points[middle][axis])
            for axis in range(3)
        ]
    )
    sketch.Points = points

    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    settled = [tuple(float(c) for c in point) for point in sketch.Points]
    start, middle, end = core.arcs(sketch)[0]
    circle = Part.Circle(
        App.Vector(*settled[start]),
        App.Vector(*settled[middle]),
        App.Vector(*settled[end]),
    )
    centre = tuple(circle.Center)
    near = geometry.add(
        geometry.sub(settled[start], centre), geometry.sub(settled[end], centre)
    )
    assert geometry.dot(geometry.sub(settled[middle], centre), near) > 0.0, settled[
        middle
    ]
    assert abs(circle.Radius - radius) < 1e-6, circle.Radius
    document.recompute()
    right = [
        edge for edge in sketch.Shape.Edges if isinstance(edge.Curve, Part.Circle)
    ]
    assert abs(right[0].Length - 0.5 * math.pi * radius) < 1e-6, right[0].Length
    App.closeDocument(document.Name)


def test_editing_a_fillet_radius_keeps_the_arc_on_the_short_way():
    """A bigger radius is solved, and the arc still takes the short way."""
    document = App.newDocument("sketch3d_fillet_radius_short_way")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=True)
    assert ok, message
    row = [
        index
        for index, constraint in enumerate(core.constraints_of(sketch))
        if constraint["type"] == "Radius"
    ][0]
    assert core.set_constraint_value(sketch, row, 4.0)
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage

    points = [tuple(float(c) for c in point) for point in sketch.Points]
    start, middle, end = core.arcs(sketch)[0]
    circle = Part.Circle(
        App.Vector(*points[start]),
        App.Vector(*points[middle]),
        App.Vector(*points[end]),
    )
    centre = tuple(circle.Center)
    near = geometry.add(
        geometry.sub(points[start], centre), geometry.sub(points[end], centre)
    )
    assert geometry.dot(geometry.sub(points[middle], centre), near) > 0.0, points[
        middle
    ]
    assert abs(circle.Radius - 4.0) < 1e-6, circle.Radius
    App.closeDocument(document.Name)


def test_a_kept_corner_does_not_turn_an_arm_around():
    """Each trimmed arm keeps its stored direction; the angle row still holds."""
    document = App.newDocument("sketch3d_fillet_keep_direction")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (10, 10, 0))
    first = core.add_segment(sketch, corner, 1)
    second = core.add_segment(sketch, 2, corner)  # stored toward the corner

    def directions():
        return [
            geometry.unit(
                geometry.sub(tuple(sketch.Points[end]), tuple(sketch.Points[start]))
            )
            for start, end in core.segments(sketch)
        ]

    before = directions()
    # The row holds the angle at the corner, which is what an Angle between
    # two segments that meet means.  Their stored directions read 135: the
    # supplement, since one arm is stored toward the corner.
    angle = core.segment_angle(sketch, first, second)[0]
    assert abs(angle - 45.0) < 1e-9, angle
    core.add_constraint(
        sketch, {"type": "Angle", "refs": [first, second], "value": angle}
    )

    ok, message = core.fillet_corner(sketch, first, second, 2.0, keep_corner=True)
    assert ok, message
    after = directions()
    for index in (0, 1):
        assert geometry.dot(before[index], after[index]) > 1.0 - 1e-9, (
            index,
            before[index],
            after[index],
        )

    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    points = [tuple(float(c) for c in point) for point in sketch.Points]
    pairs = core.segments(sketch)
    start, middle, end = core.arcs(sketch)[0]
    far_a = [index for index in pairs[first] if index != start][0]
    far_b = [index for index in pairs[second] if index != end][0]
    measured = math.degrees(
        geometry.angle_between(
            geometry.sub(points[far_a], points[corner]),
            geometry.sub(points[far_b], points[corner]),
        )
    )
    assert abs(measured - 45.0) < 1e-6, measured
    App.closeDocument(document.Name)


def test_a_kept_corner_keeps_a_fully_constrained_sketch_solved():
    """The user's case: a chain's arm stored toward the corner.

    The row between the two arms held the angle at the corner before the
    fillet.  After the trim the arms no longer share that point, so without the
    corner it would read the supplement - 45 instead of 135 - and the solve
    would report the sketch as over-constrained.  The row keeps the corner it
    is measured at, so the sketch stays fully constrained and solves at once.
    """
    document = App.newDocument("sketch3d_fillet_kept_angle_into_corner")
    sketch = core.create(document)
    core.set_auto_remove_redundants(sketch, False)
    start = core.add_point(sketch, (-20, 0, 0))
    corner = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 10, 0))
    first = core.add_segment(sketch, start, corner)  # stored into the corner
    second = core.add_segment(sketch, corner, end)  # stored away from it
    for index in (start, corner, end):
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [index], "value": list(sketch.Points[index])},
        )
    core.add_constraint(
        sketch, {"type": "Angle", "refs": [first, second], "value": 135.0}
    )
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    assert sketch.FullyConstrained, sketch.SolverMessage

    # Turn auto-remove on for the fillet: a new row the sketch already holds
    # is removed.
    core.set_auto_remove_redundants(sketch, True)
    ok, message = core.fillet_corner(sketch, first, second, 2.0, keep_corner=True)
    assert ok, message
    rows = core.constraints_of(sketch)
    kinds = [row["type"] for row in rows]
    assert kinds.count("Radius") == 1 and kinds.count("ArcMid") == 1, rows
    assert kinds.count("Tangent") == 2, rows
    angles = [row for row in rows if row["type"] == "Angle"]
    assert len(angles) == 1, rows
    assert angles[0]["value"] == 135.0, angles[0]
    assert angles[0].get("corner") == corner, angles[0]

    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    assert sketch.FullyConstrained, sketch.SolverMessage
    assert int(sketch.DoF) == 0, (sketch.DoF, sketch.SolverMessage)
    assert report["iterations"] < 20, report["iterations"]

    # The kept corner is still where the two leg lines meet, at 135 degrees.
    points = [tuple(float(c) for c in point) for point in sketch.Points]
    pairs = core.segments(sketch)
    start_index, middle, end_index = core.arcs(sketch)[0]
    far_a = [index for index in pairs[first] if index != start_index][0]
    far_b = [index for index in pairs[second] if index != end_index][0]
    measured = math.degrees(
        geometry.angle_between(
            geometry.sub(points[far_a], points[corner]),
            geometry.sub(points[far_b], points[corner]),
        )
    )
    assert abs(measured - 135.0) < 1e-6, measured

    # A file saved by the version that did not store the corner carries the
    # old row and the stale "over-constrained" state.  Opening it repairs and
    # solves the sketch, so it does not come back looking broken.
    angle_index = [
        index for index, row in enumerate(rows) if row["type"] == "Angle"
    ][0]
    older = [dict(row) for row in rows]
    older[angle_index].pop("corner")
    sketch.Constraints = older
    sketch.SolvedOK = False
    sketch.FullyConstrained = False
    sketch.SolverMessage = (
        "Cannot satisfy: Angle #3 - the sketch is over-constrained."
    )
    path = os.path.join(
        tempfile.gettempdir(), "sketch3d_fillet_kept_corner.FCStd"
    )
    if os.path.exists(path):
        os.remove(path)
    document.saveAs(path)
    App.closeDocument(document.Name)

    document = App.openDocument(path)
    sketch = document.getObject("Sketch3D")
    repaired = core.constraints_of(sketch)[angle_index]
    assert repaired.get("corner") == corner, repaired
    assert sketch.SolvedOK and sketch.FullyConstrained, sketch.SolverMessage
    assert core.solve(sketch)["ok"], sketch.SolverMessage

    # Deleting the point the row is measured at takes the row with it.
    core.delete_point(sketch, corner)
    assert not [
        row for row in core.constraints_of(sketch) if row["type"] == "Angle"
    ]
    App.closeDocument(document.Name)
    os.remove(path)


def test_an_angle_row_that_names_the_directions_keeps_them():
    """A direction row is not taken for the kept corner by the repair."""
    document = App.newDocument("sketch3d_fillet_direction_row")
    sketch = core.create(document)
    core.set_auto_remove_redundants(sketch, False)
    start = core.add_point(sketch, (-20, 0, 0))
    corner = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 10, 0))
    first = core.add_segment(sketch, start, corner)
    second = core.add_segment(sketch, corner, end)
    for index in (start, corner, end):
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [index], "value": list(sketch.Points[index])},
        )
    core.add_constraint(
        sketch, {"type": "Angle", "refs": [first, second], "value": 135.0}
    )
    core.solve(sketch)
    ok, message = core.fillet_corner(sketch, first, second, 2.0, keep_corner=True)
    assert ok, message
    rows = core.constraints_of(sketch)
    index = [
        position for position, row in enumerate(rows) if row["type"] == "Angle"
    ][0]
    assert rows[index].get("corner") == corner, rows[index]

    # Write the row the way two lines that do not meet are measured: between
    # their stored directions, which is 45 degrees here, not the corner's 135.
    rewritten = [dict(row) for row in rows]
    rewritten[index]["value"] = 45.0
    rewritten[index].pop("corner")
    sketch.Constraints = rewritten
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    kept = core.constraints_of(sketch)[index]
    assert kept["value"] == 45.0 and "corner" not in kept, kept
    App.closeDocument(document.Name)


def test_a_fillet_keeps_an_angle_row_on_an_arm():
    """The default fillet keeps each arm's direction, so its Angle row holds."""
    document = App.newDocument("sketch3d_fillet_angle_arm")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    guide_a = core.add_point(sketch, (10, 20, 0))
    guide_b = core.add_point(sketch, (20, 30, 0))
    first = core.add_segment(sketch, corner, 1)
    second = core.add_segment(sketch, corner, 2)
    guide = core.add_segment(sketch, guide_a, guide_b)
    # The first arm runs along +X and the guide runs at 45 degrees, so the row
    # is satisfied before the fillet.  Every old point is held still.
    for index in (corner, 1, 2, guide_a, guide_b):
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [index], "value": list(sketch.Points[index])},
        )
    core.add_constraint(
        sketch, {"type": "Angle", "refs": [first, guide], "value": 45.0}
    )
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage

    ok, message = core.fillet_corner(sketch, first, second, 2.0)
    assert ok, message

    def direction(pair):
        return geometry.unit(
            geometry.sub(
                tuple(sketch.Points[pair[1]]), tuple(sketch.Points[pair[0]])
            )
        )

    pairs = core.segments(sketch)
    measured = math.degrees(
        geometry.angle_between(direction(pairs[first]), direction(pairs[guide]))
    )
    # A reversed arm would read 135 degrees here, and the next solve would turn
    # the locked geometry to suit that wrong number.
    assert abs(measured - 45.0) < 1e-6, measured
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    settled = [tuple(float(c) for c in point) for point in sketch.Points]
    for expected in ((10.0, 0.0, 0.0), (0.0, 10.0, 0.0)):
        assert any(
            geometry.length(geometry.sub(position, expected)) < 1e-9
            for position in settled
        ), (expected, settled)
    App.closeDocument(document.Name)


def test_a_fully_constrained_sketch_stays_fully_constrained_after_a_fillet():
    """The fillet holds its arc, so a fully constrained sketch stays solved."""
    document = App.newDocument("sketch3d_fillet_state")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    for index in range(3):
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [index], "value": list(sketch.Points[index])},
        )
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    assert sketch.FullyConstrained, sketch.SolverMessage
    before = [tuple(float(c) for c in point) for point in sketch.Points]

    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=True)
    assert ok, message
    # The fillet solved itself, and its own rows leave no free point: the arc
    # is tangent at both ends, at the radius asked for, and its middle is held.
    assert "still fully constrained" in message, message
    assert sketch.SolvedOK, sketch.SolverMessage
    assert sketch.FullyConstrained, sketch.SolverMessage
    assert int(sketch.DoF) == 0, sketch.DoF
    kinds = [row["type"] for row in core.constraints_of(sketch)]
    assert kinds.count("Tangent") == 2, kinds
    assert kinds.count("Radius") == 1, kinds
    assert kinds.count("ArcMid") == 1, kinds

    # The fillet moved none of the points that were already there.
    after = [tuple(float(c) for c in point) for point in sketch.Points]
    for index, position in enumerate(before):
        assert geometry.length(geometry.sub(position, after[index])) < 1e-12, (
            index,
            position,
            after[index],
        )

    # The middle cannot be dragged off the arc: the solve puts it back, and
    # the radius and tangency hold.
    start, middle, end = core.arcs(sketch)[0]
    points = list(sketch.Points)
    points[middle] = App.Vector(
        float(points[middle][0]) + 3.0,
        float(points[middle][1]) + 3.0,
        float(points[middle][2]) + 3.0,
    )
    sketch.Points = points
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    assert sketch.FullyConstrained, sketch.SolverMessage
    settled = [tuple(float(c) for c in point) for point in sketch.Points]
    circle = Part.Circle(
        App.Vector(*settled[start]),
        App.Vector(*settled[middle]),
        App.Vector(*settled[end]),
    )
    assert abs(circle.Radius - 2.0) < 1e-6, circle.Radius
    App.closeDocument(document.Name)


def test_a_fillet_keeps_a_fully_constrained_sketch_fully_constrained():
    """The user's case: an equal-length row on a trimmed arm keeps its length.

    The guide segment is pinned only by the equality with the arm the fillet
    trims.  The equality cannot hold any more, so the fillet changes it to a
    Distance on the guide at the length it already has.  The guide stays put
    and the sketch keeps its zero degrees of freedom.
    """
    document = App.newDocument("sketch3d_fillet_full_sketch")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    guide_start = core.add_point(sketch, (0, 20, 0))
    guide_end = core.add_point(sketch, (10, 20, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    guide = core.add_segment(sketch, guide_start, guide_end)
    # The arms keep their directions after the corner goes, as in the user's
    # sketch: the fillet does not have to hold the whole V by itself.
    core.add_constraint(sketch, {"type": "ParallelAxis", "refs": [first], "axis": 0})
    core.add_constraint(sketch, {"type": "ParallelAxis", "refs": [second], "axis": 1})
    for index in (corner, along_x, along_y, guide_start):
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [index], "value": list(sketch.Points[index])},
        )
    core.add_constraint(
        sketch, {"type": "AlignY", "refs": [guide_start, guide_end]}
    )
    core.add_constraint(sketch, {"type": "OnPlane", "refs": [guide_end]})
    # The equality is what fixes the guide's free end at ten units out.
    core.add_constraint(
        sketch, {"type": "EqualLength", "refs": [first, guide]}
    )
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    assert sketch.FullyConstrained, sketch.SolverMessage
    before = [tuple(float(c) for c in point) for point in sketch.Points]

    # Ask for deletion explicitly: the panel would keep the corner by itself
    # on a fully constrained sketch, but this test is about the deleted case.
    ok, message = core.fillet_corner(sketch, first, second, 2.0, keep_corner=False)
    assert ok, message
    assert "still fully constrained" in message, message
    assert "equal-length constraint" in message, message
    assert sketch.FullyConstrained and int(sketch.DoF) == 0, (
        sketch.DoF,
        sketch.SolverMessage,
    )

    # The guide did not move: the equality became a length on it.  The
    # corner point went, so each guide point is one index lower.
    after = [tuple(float(c) for c in point) for point in sketch.Points]
    for old in (guide_start, guide_end):
        moved = geometry.length(geometry.sub(before[old], after[old - 1]))
        assert moved < 1e-12, (old, before[old], after[old - 1])
    rows = core.constraints_of(sketch)
    assert not any(
        row.get("type") == "EqualLength" and guide in row.get("refs", [])
        for row in rows
    ), rows
    lengths = [
        row
        for row in rows
        if row.get("type") == "Distance"
        and {int(row["refs"][0]), int(row["refs"][1])}
        == {guide_start - 1, guide_end - 1}
    ]
    assert len(lengths) == 1, rows
    assert abs(lengths[0]["value"] - 10.0) < 1e-9, lengths[0]
    assert "Arc middle A1" in [
        core.constraint_text(row, sketch) for row in rows
    ], [core.constraint_text(row, sketch) for row in rows]
    App.closeDocument(document.Name)


def test_deleting_an_element_of_a_large_equal_row_keeps_the_rest_equal():
    """One element going drops its reference; the remaining ones stay equal."""
    document = App.newDocument("sketch3d_large_equal_delete_segments")
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (0, 5, 0),
        (4, 5, 0),
        (0, 10, 0),
        (7, 10, 0),
    ):
        core.add_point(sketch, position)
    for first, second in ((0, 1), (2, 3), (4, 5)):
        core.add_segment(sketch, first, second)
    core.add_constraint(sketch, {"type": "EqualLength", "refs": [0, 1, 2]})

    assert core.delete_segment(sketch, 1)
    rows = core.constraints_of(sketch)
    assert len(rows) == 1, rows
    assert rows[0]["type"] == "EqualLength", rows[0]
    assert rows[0]["refs"] == [0, 1], rows[0]
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    lengths = [core.segment_length(sketch, index) for index in range(2)]
    assert all(length is not None for length in lengths), lengths
    assert abs(lengths[0] - lengths[1]) < 1e-6, lengths
    App.closeDocument(document.Name)

    document = App.newDocument("sketch3d_large_equal_delete_circles")
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (50, 0, 0),
        (70, 0, 0),
        (100, 0, 0),
        (104, 0, 0),
    ):
        core.add_point(sketch, position)
    for centre, rim in ((0, 1), (2, 3), (4, 5)):
        core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_constraint(
        sketch,
        {
            "type": "EqualRadius",
            "refs": [0, 1, 2],
            "kinds": ["Circle", "Circle", "Circle"],
        },
    )

    assert core.delete_circle(sketch, 0)
    rows = core.constraints_of(sketch)
    assert len(rows) == 1, rows
    assert rows[0]["type"] == "EqualRadius", rows[0]
    assert rows[0]["refs"] == [0, 1], rows[0]
    assert rows[0]["kinds"] == ["Circle", "Circle"], rows[0]
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    radii = [core.element_radius(sketch, "Circle", index) for index in range(2)]
    assert all(radius is not None for radius in radii), radii
    assert abs(radii[0] - radii[1]) < 1e-6, radii
    App.closeDocument(document.Name)


def test_a_saved_equal_length_row_with_a_zero_length_segment_is_reported():
    document = App.newDocument("sketch3d_large_equal_zero")
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (0, 5, 0),
        (0, 5, 0),
        (0, 10, 0),
        (7, 10, 0),
    ):
        core.add_point(sketch, position)
    for first, second in ((0, 1), (2, 3), (4, 5)):
        core.add_segment(sketch, first, second)
    core.add_constraint(sketch, {"type": "EqualLength", "refs": [0, 1, 2]})

    report = core.solve(sketch)
    assert not report["ok"], report
    assert not sketch.SolvedOK, sketch.SolverMessage
    assert "no length to compare" in sketch.SolverMessage, sketch.SolverMessage
    # The other lines were left as drawn rather than pulled to zero.
    first_length = core.segment_length(sketch, 0)
    third_length = core.segment_length(sketch, 2)
    assert first_length is not None and third_length is not None
    assert abs(first_length - 10.0) < 1e-9, first_length
    assert abs(third_length - 7.0) < 1e-9, third_length
    App.closeDocument(document.Name)


def test_deleting_an_element_of_a_mixed_equal_row_keeps_the_rest_equal():
    """A mixed EqualLength row keeps the elements that stayed, with kinds."""
    document = App.newDocument("sketch3d_mixed_equal_delete_segment")
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (0, 5, 0),
        (1, 6, 0),
        (2, 5, 0),
        (20, 0, 0),
        (21, 0, 0),
    ):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 2, 3, 4)
    core.add_circle(sketch, 5, 6, (0, 0, 1))
    core.add_constraint(
        sketch,
        {
            "type": "EqualLength",
            "refs": [0, 0, 0],
            "kinds": ["Segment", "Arc", "Circle"],
        },
    )

    assert core.delete_segment(sketch, 0)
    rows = core.constraints_of(sketch)
    assert len(rows) == 1, rows
    assert rows[0]["type"] == "EqualLength", rows[0]
    assert rows[0]["refs"] == [0, 0], rows[0]
    assert rows[0]["kinds"] == ["Arc", "Circle"], rows[0]
    assert core.constraint_text(rows[0], sketch) == "Equal length A1, C1"
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    arc = core.element_length(sketch, "Arc", 0)
    circle = core.element_length(sketch, "Circle", 0)
    assert arc is not None and circle is not None, (arc, circle)
    assert abs(arc - circle) < 1e-6, (arc, circle)
    App.closeDocument(document.Name)

    document = App.newDocument("sketch3d_mixed_equal_delete_arc")
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (0, 5, 0),
        (1, 6, 0),
        (2, 5, 0),
        (20, 0, 0),
        (21, 0, 0),
    ):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 2, 3, 4)
    core.add_circle(sketch, 5, 6, (0, 0, 1))
    core.add_constraint(
        sketch,
        {
            "type": "EqualLength",
            "refs": [0, 0, 0],
            "kinds": ["Segment", "Arc", "Circle"],
        },
    )

    assert core.delete_arc(sketch, 0)
    rows = core.constraints_of(sketch)
    assert len(rows) == 1, rows
    assert rows[0]["type"] == "EqualLength", rows[0]
    assert rows[0]["refs"] == [0, 0], rows[0]
    assert rows[0]["kinds"] == ["Segment", "Circle"], rows[0]
    assert core.constraint_text(rows[0], sketch) == "Equal length S1, C1"
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    line = core.element_length(sketch, "Segment", 0)
    circle = core.element_length(sketch, "Circle", 0)
    assert line is not None and circle is not None, (line, circle)
    assert abs(line - circle) < 1e-6, (line, circle)
    App.closeDocument(document.Name)


def test_a_saved_mixed_equal_length_row_with_a_flat_arc_is_reported():
    document = App.newDocument("sketch3d_mixed_equal_zero")
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (0, 5, 0),
        (1, 5, 0),
        (2, 5, 0),
    ):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 2, 3, 4)
    core.add_constraint(
        sketch,
        {
            "type": "EqualLength",
            "refs": [0, 0],
            "kinds": ["Segment", "Arc"],
        },
    )

    report = core.solve(sketch)
    assert not report["ok"], report
    assert not sketch.SolvedOK, sketch.SolverMessage
    assert "no length to compare" in sketch.SolverMessage, sketch.SolverMessage
    line = core.segment_length(sketch, 0)
    assert line is not None and abs(line - 10.0) < 1e-9, line
    App.closeDocument(document.Name)


def test_a_locked_impossible_mixed_equal_row_names_the_equal_length():
    document = App.newDocument("sketch3d_mixed_equal_locked_conflict")
    sketch = core.create(document)
    core.set_auto_remove_redundants(sketch, False)
    for position in (
        (0, 0, 0),
        (2, 0, 0),
        (0, 5, 0),
        (2.5, 8, 0),
        (5, 5, 0),
    ):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 2, 3, 4)
    for index in range(5):
        core.add_constraint(
            sketch,
            {
                "type": "Lock",
                "refs": [index],
                "value": list(sketch.Points[index]),
            },
        )
    core.add_constraint(
        sketch,
        {
            "type": "EqualLength",
            "refs": [0, 0],
            "kinds": ["Segment", "Arc"],
        },
    )

    report = core.solve(sketch)
    assert not report["ok"], report
    assert "Cannot satisfy" in sketch.SolverMessage, sketch.SolverMessage
    assert "EqualLength" in sketch.SolverMessage, sketch.SolverMessage
    App.closeDocument(document.Name)


def test_a_fillet_keeps_a_mixed_equal_row_and_adds_a_distance():
    """Trimming both arms leaves the arc and circle equal, plus a distance."""
    document = App.newDocument("sketch3d_fillet_mixed_equal")
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (0, 10, 0),
        (0, 20, 0),
        (1, 21, 0),
        (2, 20, 0),
        (10, 20, 0),
        (11, 20, 0),
    ):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 0, 2)
    core.add_arc(sketch, 3, 4, 5)
    core.add_circle(sketch, 6, 7, (0, 0, 1))
    core.add_constraint(
        sketch,
        {
            "type": "EqualLength",
            "refs": [0, 1, 0, 0],
            "kinds": ["Segment", "Segment", "Arc", "Circle"],
        },
    )

    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=False)
    assert ok, message
    rows = core.constraints_of(sketch)
    equal_rows = [row for row in rows if row.get("type") == "EqualLength"]
    assert len(equal_rows) == 1, rows
    assert equal_rows[0]["kinds"] == ["Arc", "Circle"], equal_rows[0]
    assert len(equal_rows[0]["refs"]) == 2, equal_rows[0]
    distances = [row for row in rows if row.get("type") == "Distance"]
    assert len(distances) == 1, rows
    assert abs(distances[0]["value"] - 8.0) < 1e-6, distances[0]
    App.closeDocument(document.Name)


def test_a_fillet_keeps_a_large_equal_row_fully_constrained():
    """One arm trimmed from a three-segment equal row leaves the guides equal."""
    document = App.newDocument("sketch3d_fillet_large_equal")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    guide_a_start = core.add_point(sketch, (0, 20, 0))
    guide_a_end = core.add_point(sketch, (10, 20, 0))
    guide_b_start = core.add_point(sketch, (0, 30, 0))
    guide_b_end = core.add_point(sketch, (10, 30, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    guide_a = core.add_segment(sketch, guide_a_start, guide_a_end)
    guide_b = core.add_segment(sketch, guide_b_start, guide_b_end)
    core.add_constraint(sketch, {"type": "ParallelAxis", "refs": [first], "axis": 0})
    core.add_constraint(sketch, {"type": "ParallelAxis", "refs": [second], "axis": 1})
    for index in (corner, along_x, along_y, guide_a_start, guide_b_start):
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [index], "value": list(sketch.Points[index])},
        )
    for start, end in ((guide_a_start, guide_a_end), (guide_b_start, guide_b_end)):
        core.add_constraint(sketch, {"type": "AlignY", "refs": [start, end]})
        core.add_constraint(sketch, {"type": "OnPlane", "refs": [end]})
    core.add_constraint(
        sketch, {"type": "EqualLength", "refs": [first, guide_a, guide_b]}
    )
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    assert sketch.FullyConstrained, sketch.SolverMessage

    ok, message = core.fillet_corner(sketch, first, second, 2.0, keep_corner=False)
    assert ok, message
    assert "equal-length constraint" in message, message
    assert sketch.FullyConstrained and int(sketch.DoF) == 0, (
        sketch.DoF,
        sketch.SolverMessage,
    )
    rows = core.constraints_of(sketch)
    equal_rows = [row for row in rows if row.get("type") == "EqualLength"]
    assert len(equal_rows) == 1, rows
    assert set(equal_rows[0]["refs"]) == {guide_a, guide_b}, equal_rows[0]
    lengths = [
        core.segment_length(sketch, guide_a),
        core.segment_length(sketch, guide_b),
    ]
    assert all(length is not None for length in lengths), lengths
    assert abs(lengths[0] - 10.0) < 1e-9, lengths
    assert abs(lengths[1] - 10.0) < 1e-9, lengths
    App.closeDocument(document.Name)


def test_a_solve_puts_a_two_armed_limit_fillet_back_on_the_short_way():
    """Both arms used up: the Radius row marks the arc with no Tangent left."""
    document = App.newDocument("sketch3d_fillet_limit_short_way")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    limit, problem = core.fillet_limit(sketch, 0, 1)
    assert problem == "", problem
    ok, message = core.fillet_corner(sketch, 0, 1, limit, keep_corner=True)
    assert ok, message
    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows] == ["Radius", "ArcMid"], rows
    assert rows[0].get("fillet") is True, rows[0]

    start, middle, end = core.arcs(sketch)[0]
    points = list(sketch.Points)
    circle = Part.Circle(
        App.Vector(*points[start]),
        App.Vector(*points[middle]),
        App.Vector(*points[end]),
    )
    centre = tuple(circle.Center)
    points[middle] = App.Vector(
        *[
            2.0 * centre[axis] - float(points[middle][axis])
            for axis in range(3)
        ]
    )
    sketch.Points = points

    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    settled = [tuple(float(c) for c in point) for point in sketch.Points]
    start, middle, end = core.arcs(sketch)[0]
    circle = Part.Circle(
        App.Vector(*settled[start]),
        App.Vector(*settled[middle]),
        App.Vector(*settled[end]),
    )
    centre = tuple(circle.Center)
    near = geometry.add(
        geometry.sub(settled[start], centre), geometry.sub(settled[end], centre)
    )
    assert geometry.dot(geometry.sub(settled[middle], centre), near) > 0.0, settled[
        middle
    ]
    document.recompute()
    arcs = [
        edge for edge in sketch.Shape.Edges if isinstance(edge.Curve, Part.Circle)
    ]
    assert abs(arcs[0].Length - 0.5 * math.pi * limit) < 1e-6, arcs[0].Length
    App.closeDocument(document.Name)


def test_a_fillet_stays_tangent_when_a_constraint_moves_an_arm():
    """A later solve must not bend the fillet off the arms it was cut into."""
    document = App.newDocument("sketch3d_fillet_constrained")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, 1)
    second = core.add_segment(sketch, corner, 2)

    # A pinned guide of the same length: the trim makes the arm unequal to it,
    # so the next solve has to move the fillet.  This is the state a fully
    # constrained sketch is in when it pushes against a fillet.
    core.add_point(sketch, (0, 20, 0))
    core.add_point(sketch, (10, 20, 0))
    guide = core.add_segment(sketch, 3, 4)
    for index in range(5):
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [index], "value": list(sketch.Points[index])},
        )
    core.add_constraint(sketch, {"type": "EqualLength", "refs": [first, guide]})

    ok, message = core.fillet_corner(sketch, first, second, 2.0)
    assert ok, message
    core.solve(sketch)
    assert sketch.SolvedOK, sketch.SolverMessage

    points = [tuple(float(c) for c in point) for point in sketch.Points]
    start, middle, end = core.arcs(sketch)[0]
    circle = Part.Circle(
        App.Vector(*points[start]),
        App.Vector(*points[middle]),
        App.Vector(*points[end]),
    )
    centre = tuple(circle.Center)
    normal = geometry.unit(
        geometry.cross(
            geometry.sub(points[middle], points[start]),
            geometry.sub(points[end], points[start]),
        )
    )
    # The fillet lies in the arms' plane, so the arc's normal is the sketch's.
    assert abs(abs(geometry.dot(normal, (0.0, 0.0, 1.0))) - 1.0) < 1e-6, normal
    # A length that the trim made wrong can turn the arms, but it must not
    # change the radius that was asked for.
    assert abs(circle.Radius - 2.0) < 1e-6, circle.Radius

    # Each end of the arc runs along the arm it meets, so the fillet is tangent
    # at both joints; without the two rows the solve leaves it bent instead.
    pairs = core.segments(sketch)
    for joint, arm in ((start, 0), (end, 1)):
        other = [index for index in pairs[arm] if index != joint][0]
        along_arm = geometry.unit(geometry.sub(points[other], points[joint]))
        along_arc = geometry.unit(
            geometry.cross(normal, geometry.sub(points[joint], centre))
        )
        assert abs(geometry.dot(along_arm, along_arc)) > 1.0 - 1e-6, (joint, arm)

    # The Radius row and the two Tangent rows are what hold it.
    kinds = [row["type"] for row in core.constraints_of(sketch)]
    assert kinds.count("Tangent") == 2, kinds
    assert kinds.count("Radius") == 1, kinds
    assert "Angle" not in kinds, kinds

    App.closeDocument(document.Name)


def test_the_angle_arc_is_drawn():
    builder = nodes.SketchNodes()
    builder.update(
        points=[(0, 0, 0), (10, 0, 0), (0, 10, 0)],
        segments=[],
        angles=[((0, 0, 0), (10, 0, 0), (0, 10, 0), 90.0)],
    )
    # The arc and its value.
    assert builder.constraints_root.getNumChildren() == 2, (
        builder.constraints_root.getNumChildren()
    )
    assert collect_texts(builder.constraints_root) == ["90°"], collect_texts(
        builder.constraints_root
    )

    # A straight joint has no plane to draw an arc in, but keeps its value.
    builder.update(
        points=[(0, 0, 0), (10, 0, 0)],
        segments=[],
        angles=[((0, 0, 0), (10, 0, 0), (-10, 0, 0), 180.0)],
    )
    assert builder.constraints_root.getNumChildren() == 1, (
        builder.constraints_root.getNumChildren()
    )
    assert collect_texts(builder.constraints_root) == ["180°"], collect_texts(
        builder.constraints_root
    )

    # Arms on top of each other have no corner to mark.
    builder.update(
        points=[(0, 0, 0), (10, 0, 0)],
        segments=[],
        angles=[((0, 0, 0), (10, 0, 0), (20, 0, 0), 0.0)],
    )
    assert builder.constraints_root.getNumChildren() == 0, (
        builder.constraints_root.getNumChildren()
    )


def test_fillet_rounds_a_corner():
    import math

    document = App.newDocument("sketch3d_fillet")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)

    limit, problem = core.fillet_limit(sketch, first, second)
    assert problem == "", problem
    assert abs(limit - 10.0) < 1e-9, limit  # a right angle: the whole arm

    ok, message = core.fillet_corner(sketch, first, second, 2.0, keep_corner=False)
    assert ok, message
    assert "arc" in message, message

    points = [tuple(float(c) for c in point) for point in sketch.Points]
    # Two far ends, two tangent points and the arc's middle; no point sits on
    # the corner the fillet cut off any more.
    assert len(points) == 5, points
    assert all(math.hypot(p[0], p[1]) > 1e-6 for p in points), points

    # The arc is one entry, through the tangent points and a middle point that
    # sits on the circle of radius 2 around (2, 2, 0).
    arcs = core.arcs(sketch)
    assert len(arcs) == 1, arcs
    start, middle, end = arcs[0]
    for index in (start, middle, end):
        point = points[index]
        assert abs(math.hypot(point[0] - 2.0, point[1] - 2.0) - 2.0) < 1e-9, point
    assert abs(points[start][0] - 2.0) < 1e-9, points[start]
    assert abs(points[start][1]) < 1e-9, points[start]
    assert abs(points[end][1] - 2.0) < 1e-9, points[end]
    assert abs(points[end][0]) < 1e-9, points[end]
    assert abs(points[middle][0] - points[middle][1]) < 1e-9, points[middle]
    assert abs(points[middle][0] - (2.0 - 2 ** 0.5)) < 1e-9, points[middle]

    # Two trimmed arms, and no chain of short segments around the arc.
    pairs = core.segments(sketch)
    far_x = points.index((10.0, 0.0, 0.0))
    far_y = points.index((0.0, 10.0, 0.0))
    assert len(pairs) == 2, pairs
    assert {tuple(sorted(pair)) for pair in pairs} == {
        tuple(sorted((far_x, start))),
        tuple(sorted((far_y, end))),
    }, pairs

    App.closeDocument(document.Name)


def test_the_fillet_is_a_real_arc_in_the_shape():
    import math

    document = App.newDocument("sketch3d_fillet_shape")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, 1)
    second = core.add_segment(sketch, corner, 2)
    ok, message = core.fillet_corner(sketch, first, second, 2.0)
    assert ok, message
    document.recompute()

    # Two straight edges and one real arc: a quarter circle of radius 2, so its
    # length is a quarter of the circle - not a chain of little chords.
    edges = sketch.Shape.Edges
    assert len(edges) == 3, edges
    arcs = [edge for edge in edges if isinstance(edge.Curve, Part.Circle)]
    assert len(arcs) == 1, edges
    assert abs(arcs[0].Curve.Radius - 2.0) < 1e-9, arcs[0].Curve.Radius
    assert abs(arcs[0].Length - math.pi) < 1e-6, arcs[0].Length
    assert abs(arcs[0].Curve.Center.x - 2.0) < 1e-9, arcs[0].Curve.Center
    assert abs(arcs[0].Curve.Center.y - 2.0) < 1e-9, arcs[0].Curve.Center

    # The arcs follow the segments in the shape's edges, and resolve by name.
    assert isinstance(edges[2].Curve, Part.Circle), edges[2].Curve
    assert sketch.getSubObjects()[:3] == ("Edge1", "Edge2", "Edge3")
    third = Part.getShape(sketch, "Edge3", needSubElement=True)
    assert isinstance(third.Curve, Part.Circle), third.Curve
    assert abs(third.Length - math.pi) < 1e-6, third.Length

    # The hidden mirror other workbenches take the geometry from has it too.
    carrier = core.shape_carrier(sketch)
    assert carrier is not None
    assert len(carrier.Shape.Edges) == 3, carrier.Shape.Edges

    App.closeDocument(document.Name)


def test_an_arc_follows_the_points_it_runs_through():
    """An arc is three points, so moving one moves the arc with it."""
    import math

    document = App.newDocument("sketch3d_arc_points")
    sketch = core.create(document)
    core.add_point(sketch, (2, 0, 0))
    core.add_point(sketch, (2 - 2 ** 0.5, 2 - 2 ** 0.5, 0))
    core.add_point(sketch, (0, 2, 0))
    core.add_arc(sketch, 0, 1, 2)
    document.recompute()

    middle = core.arcs(sketch)[0][1]
    core.set_point(sketch, middle, (1.5, 1.5, 0))
    document.recompute()

    arcs = [edge for edge in sketch.Shape.Edges if isinstance(edge.Curve, Part.Circle)]
    assert len(arcs) == 1, sketch.Shape.Edges
    circle = arcs[0].Curve
    # The circle through (2, 0), (1.5, 1.5) and (0, 2): still an arc, bulging
    # differently because its middle point moved.
    assert abs(circle.Radius - 1.767767) < 1e-4, circle.Radius
    for index in core.arcs(sketch)[0]:
        offset = App.Vector(*sketch.Points[index]) - circle.Center
        assert abs(offset.Length - circle.Radius) < 1e-6, (index, offset.Length)
    assert abs(arcs[0].Length - math.pi) > 1e-3, arcs[0].Length

    App.closeDocument(document.Name)


def test_the_arc_is_drawn_as_a_smooth_curve():
    import math

    builder = nodes.SketchNodes()
    builder.update(
        points=[(2, 0, 0), (2 - 2 ** 0.5, 2 - 2 ** 0.5, 0), (0, 2, 0)],
        segments=[],
        arcs=[(0, 1, 2)],
    )
    coordinates = collect_coordinates(builder.geometry_root)
    # The view samples the true arc: the three points plus a fine polyline.
    assert len(coordinates) > 20, len(coordinates)
    # Coin stores coordinates as 32 bit floats, so the tolerance is loose.
    on_circle = [
        point
        for point in coordinates
        if abs(math.hypot(point[0] - 2.0, point[1] - 2.0) - 2.0) < 1e-6
    ]
    assert len(on_circle) > 30, on_circle
    for point in on_circle:
        assert point[0] <= 2.0 + 1e-6 and point[1] <= 2.0 + 1e-6, point

    # A selected arc highlights along the same curve.
    builder.update(
        points=[(2, 0, 0), (2 - 2 ** 0.5, 2 - 2 ** 0.5, 0), (0, 2, 0)],
        segments=[],
        arcs=[(0, 1, 2)],
        selected_arcs=[0],
    )
    assert builder.highlight_root.getNumChildren() == 1, (
        builder.highlight_root.getNumChildren()
    )


def test_fillet_arcs_survive_a_save_and_reload():
    import math

    document = App.newDocument("sketch3d_arc_save")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, 1)
    second = core.add_segment(sketch, corner, 2)
    core.fillet_corner(sketch, first, second, 2.0)
    document.recompute()
    arcs = core.arcs(sketch)

    path = os.path.join(tempfile.gettempdir(), "sketch3d_arc_roundtrip.FCStd")
    if os.path.exists(path):
        os.remove(path)
    document.saveAs(path)
    App.closeDocument(document.Name)

    reopened = App.openDocument(path)
    restored = reopened.getObject("Sketch3D")
    assert core.arcs(restored) == arcs, (core.arcs(restored), arcs)
    reopened.recompute()
    edges = [edge for edge in restored.Shape.Edges if isinstance(edge.Curve, Part.Circle)]
    assert len(edges) == 1, restored.Shape.Edges
    assert abs(edges[0].Curve.Radius - 2.0) < 1e-9, edges[0].Curve.Radius
    assert abs(edges[0].Length - math.pi) < 1e-6, edges[0].Length

    App.closeDocument(reopened.Name)
    os.remove(path)


def test_deleting_an_arc_point_drops_the_arc():
    document = App.newDocument("sketch3d_arc_delete")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, 1)
    second = core.add_segment(sketch, corner, 2)
    core.fillet_corner(sketch, first, second, 2.0)
    middle = core.arcs(sketch)[0][1]

    assert core.delete_point(sketch, middle)
    assert core.arcs(sketch) == [], core.arcs(sketch)
    assert len(core.segments(sketch)) == 2, core.segments(sketch)
    document.recompute()
    assert not any(
        isinstance(edge.Curve, Part.Circle) for edge in sketch.Shape.Edges
    ), sketch.Shape.Edges

    App.closeDocument(document.Name)


def test_deleting_a_point_before_the_arc_moves_its_indices():
    document = App.newDocument("sketch3d_arc_shift")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))  # the corner
    core.add_point(sketch, (10, 0, 0))  # the far end of the first arm
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 0, 2)
    core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=False)
    assert core.arcs(sketch) == [(2, 3, 4)], core.arcs(sketch)

    # The far end of the first arm goes, taking that arm with it; the arc keeps
    # its three points, one index lower each.
    assert core.delete_point(sketch, 0)
    assert core.arcs(sketch) == [(1, 2, 3)], core.arcs(sketch)
    assert core.segments(sketch) == [(3, 0)], core.segments(sketch)
    document.recompute()
    assert any(isinstance(edge.Curve, Part.Circle) for edge in sketch.Shape.Edges)

    App.closeDocument(document.Name)


def test_deleting_the_arc_leaves_the_two_arms():
    document = App.newDocument("sketch3d_delete_arc")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, 1)
    second = core.add_segment(sketch, corner, 2)
    core.fillet_corner(sketch, first, second, 2.0)

    assert core.delete_arc(sketch, 0)
    assert core.arcs(sketch) == [], core.arcs(sketch)
    assert len(core.segments(sketch)) == 2, core.segments(sketch)
    document.recompute()
    assert len(sketch.Shape.Edges) == 2, sketch.Shape.Edges
    assert not core.delete_arc(sketch, 0)

    App.closeDocument(document.Name)


def test_a_collapsed_arc_keeps_its_edge_and_its_name():
    """Three points in one line: the arc becomes the line through them."""
    document = App.newDocument("sketch3d_arc_collapse")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, 1)
    second = core.add_segment(sketch, corner, 2)
    core.fillet_corner(sketch, first, second, 2.0)

    start, middle, end = core.arcs(sketch)[0]
    points = list(sketch.Points)
    points[middle] = (App.Vector(*points[start]) + App.Vector(*points[end])) * 0.5
    sketch.Points = points
    document.recompute()

    assert len(sketch.Shape.Edges) == 3, sketch.Shape.Edges
    assert sketch.getSubObjects()[:3] == ("Edge1", "Edge2", "Edge3")
    third = Part.getShape(sketch, "Edge3", needSubElement=True)
    assert third.ShapeType == "Edge", third.ShapeType
    assert not isinstance(third.Curve, Part.Circle), third.Curve
    length = (App.Vector(*points[end]) - App.Vector(*points[start])).Length
    assert abs(third.Length - length) < 1e-6, (third.Length, length)

    # Two touching ends have no arc and no edge, so no name is promised for one.
    points[start] = (2.0, 0.0, 0.0)
    points[end] = (2.0, 0.0, 0.0)
    sketch.Points = points
    document.recompute()
    assert "Edge3" not in tuple(sketch.getSubObjects()), sketch.getSubObjects()
    assert len(sketch.Shape.Edges) == 2, sketch.Shape.Edges

    App.closeDocument(document.Name)


def test_a_sketch_without_the_arcs_property_can_still_be_filleted():
    """A file made before arcs existed has no Arcs property to write."""
    document = App.newDocument("sketch3d_no_arcs")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 0, 2)
    sketch.removeProperty("Arcs")
    assert not hasattr(sketch, "Arcs")

    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=False)
    assert ok, message
    assert core.arcs(sketch) == [(2, 3, 4)], core.arcs(sketch)
    document.recompute()
    assert any(isinstance(edge.Curve, Part.Circle) for edge in sketch.Shape.Edges)

    # Deleting a point writes it too, even when there is no arc left.
    other = core.create(document)
    only = core.add_point(other, (30, 0, 0))
    other.removeProperty("Arcs")
    assert core.delete_point(other, only)
    assert hasattr(other, "Arcs"), "deleting a point must put the property back"
    assert core.arcs(other) == [], core.arcs(other)

    App.closeDocument(document.Name)


def test_a_document_saved_before_arcs_gets_the_property_back():
    document = App.newDocument("sketch3d_old_file")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 0, 2)
    sketch.removeProperty("Arcs")

    path = os.path.join(tempfile.gettempdir(), "sketch3d_old_arcs.FCStd")
    if os.path.exists(path):
        os.remove(path)
    document.saveAs(path)
    App.closeDocument(document.Name)

    reopened = App.openDocument(path)
    restored = reopened.getObject("Sketch3D")
    assert hasattr(restored, "Arcs"), "restoring must add the missing property"
    assert core.arcs(restored) == [], core.arcs(restored)
    ok, message = core.fillet_corner(restored, 0, 1, 2.0)
    assert ok, message
    assert len(core.arcs(restored)) == 1, core.arcs(restored)
    reopened.recompute()
    assert any(
        isinstance(edge.Curve, Part.Circle) for edge in restored.Shape.Edges
    ), restored.Shape.Edges

    App.closeDocument(reopened.Name)
    os.remove(path)


def test_deleting_a_segment_needs_no_constraints():
    """The segment list is written even when there is nothing to filter."""
    document = App.newDocument("sketch3d_delete_segment")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (20, 0, 0))
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 1, 2)

    assert core.delete_segment(sketch, 0)
    # The free end goes, and the other end follows the segment that stays.
    assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
    assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
    document.recompute()
    assert len(sketch.Shape.Edges) == 1, sketch.Shape.Edges

    App.closeDocument(document.Name)


def test_deleting_an_element_keeps_only_points_that_still_have_work():
    """A Lock or a length does not keep a dot; a surviving element does."""
    document = App.newDocument("sketch3d_delete_keeps")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (20, 0, 0)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 1, 2)
    core.add_constraint(
        sketch,
        {"type": "Lock", "refs": [1], "value": [10.0, 0.0, 0.0]},
    )
    core.add_constraint(
        sketch, {"type": "Distance", "refs": [0, 1], "value": 10.0}
    )

    # The first segment goes.  Its outer end is used by nothing else, so it
    # goes too, and the length between the two ends goes with it.  The shared
    # end stays because the other segment still runs through it.
    assert core.delete_segment(sketch, 0)
    assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
    assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
    assert [
        row["type"] for row in core.constraints_of(sketch)
    ] == ["Lock"], core.constraints_of(sketch)
    assert core.constraints_of(sketch)[0]["refs"] == [0]

    # The second segment goes as well.  Its Locked end is used by no geometry
    # and by no relation to a point that stays, so the point and its Lock go.
    assert core.delete_segment(sketch, 0)
    assert len(sketch.Points) == 0, [tuple(p) for p in sketch.Points]
    assert core.segments(sketch) == []
    assert core.constraints_of(sketch) == []

    App.closeDocument(document.Name)


def test_deleting_an_element_keeps_a_point_that_a_circle_still_holds():
    """An OnCircle row of a circle that stays is a use, not a leftover dot."""
    document = App.newDocument("sketch3d_delete_on_circle")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (30, 0, 0), (40, 0, 0)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    circle = core.add_circle(sketch, 2, 3, (0, 0, 1))
    core.add_on_circle(sketch, 1, circle)

    # Point 0 goes with the segment.  Point 1 has no segment left, but the
    # surviving circle still holds it on its rim, so it stays.
    assert core.delete_segment(sketch, 0)
    assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
    assert tuple(sketch.Points[0]) == (10.0, 0.0, 0.0)
    assert core.circles(sketch) == [(1, 2)], core.circles(sketch)
    assert core.circle_points(sketch, 0) == [0], core.circle_points(sketch, 0)
    assert core.constraints_of(sketch)[0]["refs"] == [0, 0]

    App.closeDocument(document.Name)


def test_deleting_a_circle_takes_its_free_rim_points():
    document = App.newDocument("sketch3d_circle_cleanup")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (10, 0, 0))
    second = core.add_point(sketch, (0, 10, 0))
    third = core.add_point(sketch, (-10, 0, 0))
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_on_circle(sketch, second, circle)
    core.add_on_circle(sketch, third, circle)
    # A segment keeps the two extra rim points alive.
    core.add_segment(sketch, second, third)

    core.delete_circle(sketch, circle)
    # The centre and the rim go, and so do their OnCircle rows; the two points
    # the segment still uses stay and move down with it.
    assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
    assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
    assert tuple(sketch.Points[0]) == (0.0, 10.0, 0.0)
    assert tuple(sketch.Points[1]) == (-10.0, 0.0, 0.0)

    # With nothing else to hold them, all four points go with the circle.
    plain = core.create(document)
    plain_centre = core.add_point(plain, (30, 0, 0))
    plain_rim = core.add_point(plain, (40, 0, 0))
    plain_extra = core.add_point(plain, (30, 10, 0))
    plain_circle = core.add_circle(plain, plain_centre, plain_rim, (0, 0, 1))
    core.add_on_circle(plain, plain_extra, plain_circle)
    core.delete_circle(plain, plain_circle)
    assert len(plain.Points) == 0, [tuple(p) for p in plain.Points]

    App.closeDocument(document.Name)


def test_delete_elements_cleans_the_points_only_the_selection_used():
    document = App.newDocument("delete_elements_cleanup")
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (20, 0, 0),
        (0, 10, 0),
        (10, 10, 0),
    ):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 1, 2)
    core.add_arc(sketch, 0, 3, 4)

    # The two segments go in one press.  The point they shared and the far end
    # are used by nothing that stays, but the arc still needs point 0.
    removed = core.delete_elements(sketch, segment_indices=[0, 1])
    assert removed == 4, removed  # the two segments and the two free points
    assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
    assert core.segments(sketch) == []
    assert core.arcs(sketch) == [(0, 1, 2)], core.arcs(sketch)

    App.closeDocument(document.Name)


def test_arc_edge_names_follow_the_edges_that_exist():
    """A collapsed arc has no edge, and the names after it do not shift."""
    document = App.newDocument("sketch3d_arc_numbers")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 0, 2)
    core.fillet_corner(sketch, 0, 1, 2.0)

    corner = core.add_point(sketch, (30, 0, 0))
    up = core.add_point(sketch, (30, 10, 0))
    right = core.add_point(sketch, (40, 0, 0))
    core.add_segment(sketch, corner, up)
    core.add_segment(sketch, corner, right)
    core.fillet_corner(sketch, 2, 3, 2.0)
    assert len(core.arcs(sketch)) == 2, core.arcs(sketch)

    # Collapse the first arc: its two ends touch, so it has no edge at all.
    start, _middle, end = core.arcs(sketch)[0]
    points = list(sketch.Points)
    points[end] = points[start]
    sketch.Points = points
    document.recompute()

    assert len(sketch.Shape.Edges) == 5, sketch.Shape.Edges
    assert sketch.getSubObjects()[:5] == (
        "Edge1",
        "Edge2",
        "Edge3",
        "Edge4",
        "Edge5",
    ), sketch.getSubObjects()
    assert core.arc_edge_name(sketch, 0) is None, core.arc_edge_name(sketch, 0)
    assert core.arc_edge_name(sketch, 1) == "Edge5", core.arc_edge_name(sketch, 1)
    assert core.arc_of_edge(sketch, 4) == 1, core.arc_of_edge(sketch, 4)
    assert core.arc_of_edge(sketch, 0) is None
    assert Part.getShape(sketch, "Edge5", needSubElement=True).ShapeType == "Edge"

    App.closeDocument(document.Name)


def test_fillet_refuses_what_it_cannot_round():
    document = App.newDocument("sketch3d_fillet_refused")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    far_a = core.add_point(sketch, (20, 20, 0))
    far_b = core.add_point(sketch, (30, 20, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    third = core.add_segment(sketch, far_a, far_b)

    ok, message = core.fillet_corner(sketch, first, second, 20.0)
    assert not ok and "too big" in message, message

    ok, message = core.fillet_corner(sketch, first, third, 2.0)
    assert not ok and "meet" in message, message

    ok, message = core.fillet_corner(sketch, first, first, 2.0)
    assert not ok, message

    ok, message = core.fillet_corner(sketch, first, second, 0.0)
    assert not ok, message

    # Every refusal left the sketch as it was.
    assert len(core.segments(sketch)) == 3, core.segments(sketch)
    assert len(sketch.Points) == 5, sketch.Points

    App.closeDocument(document.Name)


def test_chamfer_cuts_a_corner():
    import math

    document = App.newDocument("sketch3d_chamfer")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)

    limit, problem = core.chamfer_limit(sketch, first, second)
    assert problem == "", problem
    assert abs(limit - 10.0) < 1e-9, limit  # a right angle: the shorter arm

    ok, message = core.chamfer_corner(sketch, first, second, 3.0, keep_corner=False)
    assert ok, message

    points = [tuple(float(c) for c in point) for point in sketch.Points]
    assert len(points) == 4, points  # two far ends and the two cut points
    # The corner itself is gone and the cut points sit 3 mm along each arm.
    assert all(math.hypot(p[0], p[1]) > 1e-6 for p in points), points

    def index_of(position):
        for index, point in enumerate(points):
            if math.dist(point, position) < 1e-9:
                return index
        raise AssertionError(position)

    cut_a = index_of((3.0, 0.0, 0.0))
    cut_b = index_of((0.0, 3.0, 0.0))
    far_x = index_of((10.0, 0.0, 0.0))
    far_y = index_of((0.0, 10.0, 0.0))

    # Two trimmed arms and one straight edge joining the cut points.
    pairs = core.segments(sketch)
    assert len(pairs) == 3, pairs
    assert (cut_a, cut_b) in pairs or (cut_b, cut_a) in pairs, pairs
    assert (far_x, cut_a) in pairs or (cut_a, far_x) in pairs, pairs
    assert (far_y, cut_b) in pairs or (cut_b, far_y) in pairs, pairs

    App.closeDocument(document.Name)


def test_chamfer_removes_constraints_that_used_the_corner():
    document = App.newDocument("sketch3d_chamfer_constraints")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    core.add_constraint(sketch, {"type": "Lock", "refs": [corner], "value": [0, 0, 0]})
    core.add_constraint(sketch, {"type": "Angle", "refs": [first, second], "value": 90.0})
    core.add_constraint(
        sketch, {"type": "Distance", "refs": [along_x, along_y], "value": 14.0}
    )

    ok, message = core.chamfer_corner(sketch, first, second, 2.0, keep_corner=False)
    assert ok, message
    assert "constraint" in message, message

    remaining = core.constraints_of(sketch)
    assert [constraint["type"] for constraint in remaining] == ["Distance"], remaining
    # The distance still names the same two far ends after the index shift.
    positions = sorted(
        tuple(round(c, 9) for c in sketch.Points[index])
        for index in remaining[0]["refs"]
    )
    assert positions == [(0.0, 10.0, 0.0), (10.0, 0.0, 0.0)], positions

    App.closeDocument(document.Name)


def test_chamfer_refuses_what_it_cannot_cut():
    document = App.newDocument("sketch3d_chamfer_refused")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    far_a = core.add_point(sketch, (20, 20, 0))
    far_b = core.add_point(sketch, (30, 20, 0))
    first = core.add_segment(sketch, corner, along_x)
    second = core.add_segment(sketch, corner, along_y)
    third = core.add_segment(sketch, far_a, far_b)

    ok, message = core.chamfer_corner(sketch, first, second, 20.0)
    assert not ok and "too big" in message, message

    ok, message = core.chamfer_corner(sketch, first, third, 2.0)
    assert not ok and "meet" in message, message

    ok, message = core.chamfer_corner(sketch, first, first, 2.0)
    assert not ok, message

    ok, message = core.chamfer_corner(sketch, first, second, 0.0)
    assert not ok, message

    # Every refusal left the sketch as it was.
    assert len(core.segments(sketch)) == 3, core.segments(sketch)
    assert len(sketch.Points) == 5, sketch.Points

    App.closeDocument(document.Name)


def test_chamfer_at_the_limit_uses_the_arm_up():
    document = App.newDocument("sketch3d_chamfer_limit")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, 0, 1)
    second = core.add_segment(sketch, 0, 2)

    limit, problem = core.chamfer_limit(sketch, first, second)
    assert problem == "", problem
    ok, message = core.chamfer_corner(sketch, first, second, limit)
    assert ok, message

    # Both arms are used up, so only the cut is left: one edge from far end to
    # far end, and no segment without a length.
    pairs = core.segments(sketch)
    assert len(pairs) == 1, pairs
    points = [tuple(float(c) for c in point) for point in sketch.Points]
    assert len(points) == 2, points
    ends = sorted([points[pairs[0][0]], points[pairs[0][1]]])
    assert ends == [(0.0, 10.0, 0.0), (10.0, 0.0, 0.0)], ends

    App.closeDocument(document.Name)


def test_a_chamfer_can_keep_the_corner_and_its_constraints():
    """A kept chamfer corner stays construction and its rows stay attached."""
    document = App.newDocument("sketch3d_chamfer_keep_corner")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    along_x = core.add_point(sketch, (10, 0, 0))
    along_y = core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, along_x)
    core.add_segment(sketch, corner, along_y)
    for index in range(3):
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [index], "value": list(sketch.Points[index])},
        )

    ok, message = core.chamfer_corner(sketch, 0, 1, 3.0, keep_corner=True)
    assert ok, message
    assert "construction point" in message, message

    points = [tuple(float(c) for c in point) for point in sketch.Points]
    assert len(points) == 5, points
    # The corner is still there at the same spot, and it is construction now.
    assert max(abs(value) for value in points[corner]) < 1e-12, points[corner]
    assert core.is_construction(sketch, "Point", corner), core.construction(
        sketch, "Point"
    )
    # Both arms are cut away from it, and one straight segment joins the cuts.
    pairs = core.segments(sketch)
    assert len(pairs) == 3, pairs
    assert all(corner not in pair for pair in pairs), pairs
    assert any(math.dist(point, (3.0, 0.0, 0.0)) < 1e-9 for point in points), points
    assert any(math.dist(point, (0.0, 3.0, 0.0)) < 1e-9 for point in points), points

    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows] == [
        "Lock",
        "Lock",
        "Lock",
        "OnSegment",
        "OnSegment",
        "Distance",
        "Distance",
    ], rows
    assert [row["refs"] for row in rows[:3]] == [[0], [1], [2]], rows[:3]
    assert [row["refs"] for row in rows[3:5]] == [[0, 0], [0, 1]], rows[3:5]
    assert all(row["kinds"] == ["Point", "Segment"] for row in rows[3:5]), rows[3:5]
    assert core.constraint_text(rows[3], sketch) == "P1 on line S1"
    assert all(abs(row["value"] - 3.0) < 1e-12 for row in rows[5:]), rows[5:]

    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    after = [tuple(float(c) for c in point) for point in sketch.Points]
    # The kept corner still lies on the endless line of each trimmed arm.
    for start, end in core.segments(sketch)[:2]:
        line = geometry.unit(geometry.sub(after[end], after[start]))
        offset = geometry.sub(after[corner], after[start])
        across = geometry.sub(
            offset, geometry.scale(line, geometry.dot(offset, line))
        )
        assert geometry.length(across) < 1e-6, across
    document.recompute()
    assert len(sketch.Shape.Edges) == 3, sketch.Shape.Edges
    App.closeDocument(document.Name)


def test_a_kept_chamfer_corner_keeps_its_dimension():
    """A distance to the old corner still measures the kept point."""
    document = App.newDocument("sketch3d_chamfer_keep_dimension")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    core.add_constraint(
        sketch, {"type": "Distance", "refs": [corner, 2], "value": 10.0}
    )

    ok, message = core.chamfer_corner(sketch, 0, 1, 2.0, keep_corner=True)
    assert ok, message
    rows = core.constraints_of(sketch)
    distances = [
        row
        for row in rows
        if row["type"] == "Distance" and row["refs"] == [corner, 2]
    ]
    assert len(distances) == 1, rows

    # The row is still live: a new value moves the far end, and the chamfer
    # follows it instead of the row being gone.
    index = rows.index(distances[0])
    assert core.set_constraint_value(sketch, index, 12.0)
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    points = [tuple(float(c) for c in point) for point in sketch.Points]
    length = geometry.length(geometry.sub(points[corner], points[2]))
    assert abs(length - 12.0) < 1e-6, length
    App.closeDocument(document.Name)


def test_a_chamfer_without_the_option_still_deletes_the_corner():
    """The old behavior stays when keeping is off; the option applies to chamfers."""
    document = App.newDocument("sketch3d_chamfer_keep_off")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [corner], "value": [0.0, 0.0, 0.0]}
    )

    ok, message = core.chamfer_corner(sketch, 0, 1, 2.0, keep_corner=False)
    assert ok, message
    assert len(sketch.Points) == 4, len(sketch.Points)
    assert not any(
        core.is_construction(sketch, "Point", index)
        for index in range(len(sketch.Points))
    )
    assert core.constraints_of(sketch) == []
    assert "constraint" in message, message

    # The sketch option turns keeping on for a chamfer too.
    other = core.create(document)
    kept = core.add_point(other, (0, 0, 0))
    core.add_point(other, (10, 0, 0))
    core.add_point(other, (0, 10, 0))
    core.add_segment(other, kept, 1)
    core.add_segment(other, kept, 2)
    core.set_keep_fillet_corner(other, True)
    ok, message = core.chamfer_corner(other, 0, 1, 2.0)
    assert ok, message
    assert len(other.Points) == 5, len(other.Points)
    assert core.is_construction(other, "Point", kept)
    assert "construction point" in message, message
    App.closeDocument(document.Name)


def test_a_fully_constrained_locked_chamfer_corner_is_kept_in_place():
    """Deleting it would take its rows away, so the chamfer keeps it too."""
    document = App.newDocument("sketch3d_chamfer_auto_keep")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    for index in range(3):
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [index], "value": list(sketch.Points[index])},
        )
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    assert sketch.FullyConstrained, sketch.SolverMessage
    before = [tuple(float(c) for c in point) for point in sketch.Points]

    core.set_keep_corner_option(sketch, False)
    assert not core.keep_fillet_corner(sketch)
    ok, message = core.chamfer_corner(sketch, 0, 1, 2.0)
    assert ok, message
    assert "so the sketch stays fully constrained" in message, message
    assert "still fully constrained" in message, message
    assert core.is_construction(sketch, "Point", corner), core.construction(
        sketch, "Point"
    )
    assert sketch.SolvedOK and sketch.FullyConstrained, sketch.SolverMessage
    assert int(sketch.DoF) == 0, (sketch.DoF, sketch.SolverMessage)
    after = [tuple(float(c) for c in point) for point in sketch.Points]
    for index, position in enumerate(before):
        assert geometry.length(geometry.sub(position, after[index])) < 1e-12, (
            index,
            position,
            after[index],
        )
    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows] == [
        "Lock",
        "Lock",
        "Lock",
        "OnSegment",
        "OnSegment",
        "Distance",
        "Distance",
    ], rows
    App.closeDocument(document.Name)


def test_a_kept_chamfer_corner_at_the_limit_ties_the_arm_that_is_left():
    """With one arm used up the corner stays, held on the arm that is left."""
    document = App.newDocument("sketch3d_chamfer_keep_one_arm")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 20, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)

    limit, problem = core.chamfer_limit(sketch, 0, 1)
    assert problem == "", problem
    ok, message = core.chamfer_corner(sketch, 0, 1, limit, keep_corner=True)
    assert ok, message
    # Three old points and one new one: the corner stays, the short arm goes.
    assert len(sketch.Points) == 4, len(sketch.Points)
    assert core.is_construction(sketch, "Point", corner), core.construction(
        sketch, "Point"
    )
    assert core.segments(sketch) == [(3, 2), (1, 3)], core.segments(sketch)
    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows] == ["OnSegment", "Distance"], rows
    assert rows[0]["refs"] == [0, 0], rows[0]
    assert core.constraint_text(rows[0], sketch) == "P1 on line S1"
    assert rows[1]["refs"] == [0, 3], rows[1]
    assert abs(rows[1]["value"] - limit) < 1e-12, rows[1]
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    App.closeDocument(document.Name)


def test_a_kept_chamfer_corner_goes_when_both_arms_are_used_up():
    """No leg is left to hold the corner on, so it is deleted as before."""
    document = App.newDocument("sketch3d_chamfer_keep_no_arm")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)

    limit, problem = core.chamfer_limit(sketch, 0, 1)
    assert problem == "", problem
    ok, message = core.chamfer_corner(sketch, 0, 1, limit, keep_corner=True)
    assert ok, message
    assert len(sketch.Points) == 2, len(sketch.Points)
    assert not any(
        core.is_construction(sketch, "Point", index)
        for index in range(len(sketch.Points))
    )
    assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
    assert "construction point" not in message, message
    App.closeDocument(document.Name)


def test_a_kept_chamfer_corner_keeps_the_angle_between_the_arms():
    """The angle row still measures the angle at the kept corner."""
    document = App.newDocument("sketch3d_chamfer_keep_angle")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (10, 10, 0))  # a 45 degree corner
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)
    core.add_constraint(sketch, {"type": "Angle", "refs": [0, 1], "value": 45.0})

    ok, message = core.chamfer_corner(sketch, 0, 1, 2.0, keep_corner=True)
    assert ok, message
    angles = [row for row in core.constraints_of(sketch) if row["type"] == "Angle"]
    assert len(angles) == 1, core.constraints_of(sketch)
    assert angles[0]["refs"] == [0, 1], angles[0]
    assert angles[0].get("corner") == corner, angles[0]
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    points = [tuple(float(c) for c in point) for point in sketch.Points]
    pairs = core.segments(sketch)
    # Read the angle from the kept corner out along each trimmed arm: its far
    # end is the old point that is not the corner (the cut points are new).
    far_ends = []
    for pair in pairs[:2]:
        far_ends.append(
            next(index for index in pair if index < 3 and index != corner)
        )
    away_a = geometry.unit(geometry.sub(points[far_ends[0]], points[corner]))
    away_b = geometry.unit(geometry.sub(points[far_ends[1]], points[corner]))
    angle = math.degrees(geometry.angle_between(away_a, away_b))
    assert abs(angle - 45.0) < 1e-6, angle
    App.closeDocument(document.Name)


def test_fillet_at_the_limit_starts_and_ends_on_the_arms():
    import math

    document = App.newDocument("sketch3d_fillet_limit")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, 0, 1)
    second = core.add_segment(sketch, 0, 2)

    limit, problem = core.fillet_limit(sketch, first, second)
    assert problem == "", problem
    ok, message = core.fillet_corner(sketch, first, second, limit)
    assert ok, message

    # The arc runs from one far end to the other: both arms are used up, so no
    # empty segment is left behind and the arc is all there is.
    pairs = core.segments(sketch)
    assert pairs == [], pairs
    assert len(core.arcs(sketch)) == 1, core.arcs(sketch)
    points = [tuple(float(c) for c in point) for point in sketch.Points]
    assert len(points) == 3, points  # the two ends and the middle
    for point in points:
        assert abs(math.hypot(point[0] - 10.0, point[1] - 10.0) - 10.0) < 1e-9, point
        assert math.hypot(point[0], point[1]) > 1e-6, point

    document.recompute()
    edges = sketch.Shape.Edges
    assert len(edges) == 1, edges
    assert isinstance(edges[0].Curve, Part.Circle), edges[0].Curve
    assert abs(edges[0].Curve.Radius - 10.0) < 1e-9, edges[0].Curve.Radius
    assert abs(edges[0].Length - 10.0 * math.pi / 2.0) < 1e-6, edges[0].Length

    App.closeDocument(document.Name)


def test_a_fillet_at_the_limit_ties_the_arm_that_is_left():
    """The arm that was used up is gone, so its row goes and the index moves."""
    document = App.newDocument("sketch3d_fillet_one_arm")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))  # the short arm
    core.add_point(sketch, (0, 20, 0))  # the long arm
    short = core.add_segment(sketch, 0, 1)
    long_arm = core.add_segment(sketch, 0, 2)

    limit, problem = core.fillet_limit(sketch, short, long_arm)
    assert problem == "", problem
    ok, message = core.fillet_corner(sketch, short, long_arm, limit, keep_corner=False)
    assert ok, message
    # The short arm is used up, so the long arm moves down one index; the one
    # Tangent row has to name it there.
    assert core.segments(sketch) == [(3, 1)], core.segments(sketch)
    assert core.arcs(sketch) == [(0, 2, 3)], core.arcs(sketch)
    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows] == [
        "Radius",
        "Tangent",
        "ArcMid",
    ], rows
    assert abs(rows[0]["value"] - limit) < 1e-12, rows[0]
    assert rows[1]["refs"] == [0, 0], rows[1]
    assert rows[1]["kinds"] == ["Segment", "Arc"], rows[1]
    core.solve(sketch)
    assert sketch.SolvedOK, sketch.SolverMessage

    # The other way round, the long arm is the first pick and it is the short
    # one after it that goes: the row still names the arm that stayed.
    other = core.create(document)
    corner = core.add_point(other, (0, 0, 0))
    core.add_point(other, (0, 20, 0))
    core.add_point(other, (10, 0, 0))
    long_first = core.add_segment(other, corner, 1)
    short_second = core.add_segment(other, corner, 2)
    limit, problem = core.fillet_limit(other, long_first, short_second)
    assert problem == "", problem
    ok, message = core.fillet_corner(other, long_first, short_second, limit, keep_corner=False)
    assert ok, message
    # The long arm was stored from the corner out, so it still is: the corner
    # goes and its end becomes the tangent point, in its own place.
    assert core.segments(other) == [(2, 0)], core.segments(other)
    rows = core.constraints_of(other)
    assert [row["type"] for row in rows] == [
        "Radius",
        "Tangent",
        "ArcMid",
    ], rows
    assert rows[1]["refs"] == [0, 0], rows[1]

    App.closeDocument(document.Name)


def test_a_kept_corner_at_the_limit_ties_the_arm_that_is_left():
    """With one arm used up the corner stays, held on the arm that is left."""
    document = App.newDocument("sketch3d_fillet_keep_one_arm")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 20, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)

    limit, problem = core.fillet_limit(sketch, 0, 1)
    assert problem == "", problem
    ok, message = core.fillet_corner(sketch, 0, 1, limit, keep_corner=True)
    assert ok, message
    # Three old points and two new ones: the corner stays, the short arm goes.
    assert len(sketch.Points) == 5, len(sketch.Points)
    assert core.is_construction(sketch, "Point", corner), core.construction(
        sketch, "Point"
    )
    assert core.segments(sketch) == [(4, 2)], core.segments(sketch)
    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows] == [
        "OnSegment",
        "Radius",
        "Tangent",
        "ArcMid",
    ], rows
    assert rows[0]["refs"] == [0, 0], rows[0]
    assert core.constraint_text(rows[0], sketch) == "P1 on line S1"
    report = core.solve(sketch)
    assert report["ok"], sketch.SolverMessage
    App.closeDocument(document.Name)


def test_a_kept_corner_goes_when_both_arms_are_used_up():
    """No leg is left to hold the corner on, so it is deleted as before."""
    document = App.newDocument("sketch3d_fillet_keep_no_arm")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, 1)
    core.add_segment(sketch, corner, 2)

    limit, problem = core.fillet_limit(sketch, 0, 1)
    assert problem == "", problem
    ok, message = core.fillet_corner(sketch, 0, 1, limit, keep_corner=True)
    assert ok, message
    assert len(sketch.Points) == 3, len(sketch.Points)
    assert not any(
        core.is_construction(sketch, "Point", index)
        for index in range(len(sketch.Points))
    )
    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows] == ["Radius", "ArcMid"], rows
    App.closeDocument(document.Name)


def test_a_used_up_arm_keeps_the_other_segments_straight():
    """Dropping an arm shifts the segment list, so its refs have to move too."""
    document = App.newDocument("sketch3d_chamfer_shifts")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))  # the corner
    core.add_point(sketch, (10, 0, 0))  # the short arm
    core.add_point(sketch, (0, 25, 0))  # the long arm
    core.add_point(sketch, (30, 20, 0))
    core.add_point(sketch, (40, 20, 0))
    short = core.add_segment(sketch, 0, 1)
    long_arm = core.add_segment(sketch, 0, 2)
    free = core.add_segment(sketch, 3, 4)
    # The free segment and the long arm, before anything moves.
    core.add_constraint(sketch, {"type": "Parallel", "refs": [free, long_arm]})

    limit, problem = core.chamfer_limit(sketch, short, long_arm)
    assert problem == "", problem
    assert abs(limit - 10.0) < 1e-9, limit
    ok, message = core.chamfer_corner(sketch, short, long_arm, limit, keep_corner=False)
    assert ok, message

    remaining = core.constraints_of(sketch)
    assert len(remaining) == 1, remaining
    refs = remaining[0]["refs"]
    points = [tuple(float(c) for c in point) for point in sketch.Points]
    pairs = core.segments(sketch)
    named = [sorted(points[index] for index in pairs[ref]) for ref in refs]
    # The short arm is gone, so the long arm moved from 1 to 0 and the free
    # segment from 2 to 1; the constraint still names those two.
    assert sorted(named[0]) == [(30.0, 20.0, 0.0), (40.0, 20.0, 0.0)], named
    assert sorted(named[1]) == [(0.0, 10.0, 0.0), (0.0, 25.0, 0.0)], named

    App.closeDocument(document.Name)


def test_the_sketch_maps_into_a_2d_sketch():
    """A 2D sketch takes the sketch's edges and points through the mirror.

    The Sketcher's external geometry only accepts a ``Part::Feature``, so the
    sketch keeps a hidden Part feature with the same shape, and the 3D view
    selects that one; this is what the click-selection hands over.  The
    carrier is a ``Part::FeaturePython`` so a Python view provider can veto
    its deletion while the sketch is open.
    """
    document = App.newDocument("map_into_2d")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_point(sketch, (10, 5, 0))
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 1, 2)
    document.recompute()

    carrier = core.shape_carrier(sketch)
    assert carrier is not None, carrier
    assert carrier.TypeId == "Part::FeaturePython", carrier.TypeId
    assert carrier.isDerivedFrom("Part::Feature"), carrier.TypeId
    assert carrier is not sketch
    assert len(carrier.Shape.Edges) == 2, carrier.Shape.Edges
    assert len(carrier.Shape.Vertexes) == 7, carrier.Shape.Vertexes
    # Vertex<n> is the n-th point of the sketch, on the mirror too.
    third = carrier.Shape.getElement("Vertex3")
    assert abs(third.Point.x - 10.0) < 1e-6, third.Point
    assert abs(third.Point.y - 5.0) < 1e-6, third.Point

    flat = document.addObject("Sketcher::SketchObject", "Flat")
    document.recompute()
    flat.addExternal(carrier.Name, "Edge1")
    flat.addExternal(carrier.Name, "Vertex3")
    document.recompute()
    assert len(flat.ExternalGeometry) == 1, flat.ExternalGeometry
    assert tuple(flat.ExternalGeometry[0][1]) == ("Edge1", "Vertex3"), (
        flat.ExternalGeometry
    )

    # The mirror follows the sketch as it is edited.
    core.add_point(sketch, (20, 0, 0))
    core.add_segment(sketch, 0, 3)
    document.recompute()
    assert len(carrier.Shape.Edges) == 3, carrier.Shape.Edges

    App.closeDocument(document.Name)


def test_the_mirror_resolves_back_to_its_sketch():
    """A selection of the mirror counts as a selection of the sketch."""
    document = App.newDocument("mirror_owner")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    document.recompute()

    carrier = core.shape_carrier(sketch)
    assert carrier is not None
    assert core.sketch_of_carrier(carrier) is sketch, core.sketch_of_carrier(carrier)
    assert core.sketch_of_carrier(sketch) is None
    # Asking twice keeps the same mirror, and dropping the sketch drops it too.
    assert core.ensure_shape_carrier(sketch) is carrier
    assert (
        len(
            [
                obj
                for obj in document.Objects
                if obj.TypeId == "Part::FeaturePython"
            ]
        )
        == 1
    )
    core.remove_shape_carrier(sketch)
    assert core.shape_carrier(sketch) is None
    assert [
        obj for obj in document.Objects if obj.TypeId == "Part::FeaturePython"
    ] == []

    App.closeDocument(document.Name)


def test_locking_a_line_pins_its_ends_and_fully_constrains_it():
    document = App.newDocument("lock_line")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, first, second)
    core.solve(sketch)
    assert not core.fully_constrained(sketch)
    assert sketch.DoF == 6, sketch.DoF

    # One Lock, one triple per end: the whole line is held where it is.
    core.add_constraint(
        sketch,
        {
            "type": "Lock",
            "refs": [first, second],
            "value": [2.0, 3.0, 4.0, 12.0, 3.0, 4.0],
        },
    )
    report = core.solve(sketch)
    assert report["ok"], report
    assert report["dof"] == 0, report
    assert core.fully_constrained(sketch)
    assert core.locked_points(sketch) == {first, second}
    for index, expected in ((first, (2, 3, 4)), (second, (12, 3, 4))):
        moved = App.Vector(*sketch.Points[index]) - App.Vector(*expected)
        assert moved.Length < 1e-6, tuple(sketch.Points[index])
    assert len(sketch.Shape.Edges) == 1, sketch.Shape.Edges
    App.closeDocument(document.Name)


def test_deleting_an_end_removes_the_lock_that_held_the_line():
    document = App.newDocument("lock_line_deleted_end")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, first, second)
    core.add_constraint(
        sketch,
        {"type": "Lock", "refs": [first, second], "value": [0, 0, 0, 10, 0, 0]},
    )
    assert core.locked_points(sketch) == {first, second}

    core.delete_point(sketch, second)
    assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    assert core.locked_points(sketch) == set(), core.locked_points(sketch)
    App.closeDocument(document.Name)


def test_an_angle_between_two_lines_that_do_not_meet():
    document = App.newDocument("angle_separate_lines")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (0, 5, 5), (10, 5, 1)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    assert core.segment_angle(sketch, 0, 1) is None

    core.add_constraint(sketch, {"type": "Angle", "refs": [0, 1], "value": 60.0})
    assert core.constraints_of(sketch)[0].get("meet") is True
    report = core.solve(sketch)
    assert report["ok"], report
    assert sketch.DoF == 10, sketch.DoF
    measured = core.segment_direction_angle(sketch, 0, 1)
    assert measured is not None and abs(measured - 60.0) < 1e-6, measured
    points = [tuple(point) for point in sketch.Points]
    direction_a = geometry.sub(points[1], points[0])
    direction_b = geometry.sub(points[3], points[2])
    normal = geometry.unit(
        geometry.cross(geometry.unit(direction_a), geometry.unit(direction_b))
    )
    gap = abs(geometry.dot(geometry.sub(points[2], points[0]), normal))
    assert gap < 1e-6, gap
    assert (
        core.constraint_text(core.constraints_of(sketch)[0], sketch)
        == "Angle S1, S2 = 60°"
    ), core.constraint_text(core.constraints_of(sketch)[0], sketch)
    App.closeDocument(document.Name)


def test_the_aim_is_given_only_to_free_pairs():
    document = App.newDocument("angle_aim_scope")
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (0, 5, 0),
        (10, 5, 0),
        (0, 10, 0),
        (10, 10, 0),
    ):
        core.add_point(sketch, position)
    for index in range(3):
        core.add_segment(sketch, 2 * index, 2 * index + 1)

    # The first pair is free: its angle also aims the two lines.
    core.add_constraint(sketch, {"type": "Angle", "refs": [0, 1], "value": 30.0})
    assert core.constraints_of(sketch)[0].get("meet") is True

    # The second row names segment 1, which the first angle already holds, so
    # it keeps the directions only.
    core.add_constraint(sketch, {"type": "Angle", "refs": [1, 2], "value": 40.0})
    assert core.constraints_of(sketch)[1].get("meet") is None
    App.closeDocument(document.Name)

    # A segment that shares a point with another line is not free either.
    other = App.newDocument("angle_aim_shared")
    shared = core.create(other)
    for position in ((0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 5), (10, 10, 5)):
        core.add_point(shared, position)
    core.add_segment(shared, 0, 1)
    core.add_segment(shared, 1, 2)  # shares point 1 with the first line
    core.add_segment(shared, 3, 4)
    core.add_constraint(
        shared, {"type": "Perpendicular", "refs": [0, 2]}
    )
    assert core.constraints_of(shared)[0].get("meet") is None
    App.closeDocument(other.Name)


def test_an_old_free_pair_takes_the_aim_on_its_first_solve():
    document = App.newDocument("angle_aim_migration")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (0, 5, 5), (10, 5, 1)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    # A row saved before the aim existed: no flag.
    sketch.Constraints = [{"type": "Angle", "refs": [0, 1], "value": 60.0}]
    assert "meet" not in core.constraints_of(sketch)[0]

    report = core.solve(sketch)
    assert report["ok"], report
    assert core.constraints_of(sketch)[0].get("meet") is True
    points = [tuple(point) for point in sketch.Points]
    direction_a = geometry.sub(points[1], points[0])
    direction_b = geometry.sub(points[3], points[2])
    normal = geometry.unit(
        geometry.cross(geometry.unit(direction_a), geometry.unit(direction_b))
    )
    gap = abs(geometry.dot(geometry.sub(points[2], points[0]), normal))
    assert gap < 1e-6, gap
    App.closeDocument(document.Name)

    # An old chain is not free: it keeps the direction-only rows.
    chain_doc = App.newDocument("angle_aim_migration_chain")
    chain = core.create(chain_doc)
    for row in range(3):
        chain_points = ((0, 5 * row, 0), (10, 5 * row, 0))
        for position in chain_points:
            core.add_point(chain, position)
    for index in range(3):
        core.add_segment(chain, 2 * index, 2 * index + 1)
    chain.Constraints = [
        {"type": "Angle", "refs": [0, 1], "value": 30.0},
        {"type": "Angle", "refs": [1, 2], "value": 40.0},
    ]
    assert core.solve(chain)["ok"]
    assert all("meet" not in row for row in core.constraints_of(chain))
    App.closeDocument(chain_doc.Name)


def test_lock_rows_pin_the_selected_elements():
    document = App.newDocument("lock_rows")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (20, 0, 0)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 1, 2)
    core._set_arcs(sketch, [(0, 1, 2)])

    rows = core.lock_rows(sketch, segment_indices=[0])
    assert rows == [
        {
            "type": "Lock",
            "refs": [0, 1],
            "value": [0.0, 0.0, 0.0, 10.0, 0.0, 0.0],
        }
    ], rows

    # A segment selected with one of its own ends locks once.
    rows = core.lock_rows(sketch, points=[0], segment_indices=[0])
    assert [row["refs"] for row in rows] == [[0, 1]], rows

    # Each element keeps its row, so a chained pair pins its shared point twice.
    rows = core.lock_rows(sketch, segment_indices=[0, 1])
    assert [row["refs"] for row in rows] == [[0, 1], [1, 2]], rows

    # An arc is its start, middle and end.
    rows = core.lock_rows(sketch, arc_indices=[0])
    assert [row["refs"] for row in rows] == [[0, 1, 2]], rows

    # Stale indices and the origin have no points to pin.
    assert core.lock_rows(sketch, segment_indices=[99]) == []
    assert core.lock_rows(sketch, arc_indices=[99]) == []
    assert core.lock_rows(sketch, points=[99, core.ORIGIN]) == []
    assert core.lock_rows(sketch) == []

    # Points an existing Lock holds are left to it.
    core.add_constraint(sketch, {"type": "Lock", "refs": [0], "value": [0, 0, 0]})
    rows = core.lock_rows(sketch, segment_indices=[0])
    assert [row["refs"] for row in rows] == [[1]], rows
    assert core.lock_rows(sketch, points=[0]) == []
    App.closeDocument(document.Name)


def test_toggle_lock_locks_free_points_and_unlocks_locked_ones():
    document = App.newDocument("toggle_lock")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (20, 0, 0)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)

    # Locking the segment pins both ends; the same call unlocks them again.
    assert core.toggle_lock(sketch, segment_indices=[0]) == (2, True)
    assert core.constraints_of(sketch)[0]["refs"] == [0, 1]
    assert core.locked_points(sketch) == {0, 1}
    assert core.toggle_lock(sketch, segment_indices=[0]) == (2, False)
    assert core.constraints_of(sketch) == []
    assert core.locked_points(sketch) == set()

    # A mixed selection locks only its free points: point 0 is held and point
    # 1 is free, so one press adds a row for point 1 alone.
    core.toggle_lock(sketch, points=[0])
    assert core.toggle_lock(sketch, points=[0, 1]) == (1, True)
    assert [row["refs"] for row in core.constraints_of(sketch)] == [[0], [1]]
    # Every selected point is locked now, so the same press unlocks both.
    assert core.toggle_lock(sketch, points=[0, 1]) == (2, False)
    assert core.constraints_of(sketch) == []

    # A row that holds two points gives up one selected end and keeps the
    # other locked with its own value triple.
    core.add_constraint(
        sketch,
        {
            "type": "Lock",
            "refs": [1, 2],
            "value": [10.0, 0.0, 0.0, 20.0, 0.0, 0.0],
        },
    )
    assert core.toggle_lock(sketch, points=[1]) == (1, False)
    rows = core.constraints_of(sketch)
    assert rows == [
        {"type": "Lock", "refs": [2], "value": [20.0, 0.0, 0.0]}
    ], rows
    assert core.toggle_lock(sketch, points=[2]) == (1, False)
    assert core.constraints_of(sketch) == []

    # The origin has no lock to add or remove.
    assert core.toggle_lock(sketch, points=[core.ORIGIN, 99]) == (0, False)
    assert core.constraints_of(sketch) == []
    App.closeDocument(document.Name)


def test_toggle_lock_unlocks_when_other_selected_points_are_already_fixed():
    """A hold-by-constraint point counts as held, so Lock unlocks the Lock row."""
    document = App.newDocument("toggle_lock_mixed_fixed")
    try:
        sketch = core.create(document)
        locked_point = core.add_point(sketch, (20, 0, 0))
        pinned_origin = core.add_point(sketch, (10, 0, 0))
        core.add_constraint(
            sketch,
            {
                "type": "Lock",
                "refs": [locked_point],
                "value": [20.0, 0.0, 0.0],
            },
        )
        core.add_constraint(
            sketch,
            {"type": "Coincident", "refs": [pinned_origin, core.ORIGIN]},
        )
        report = core.solve(sketch)
        assert report["ok"], sketch.SolverMessage
        assert core.fixed_points(sketch) == {locked_point, pinned_origin}

        count, locked = core.toggle_lock(
            sketch, points=[locked_point, pinned_origin]
        )
        assert (count, locked) == (1, False)
        assert core.locked_points(sketch) == set()
        assert [row["type"] for row in core.constraints_of(sketch)] == [
            "Coincident"
        ]
    finally:
        App.closeDocument(document.Name)


def test_a_locked_filleted_chain_unlocks_in_one_action_with_auto_remove_on():
    """A long locked chain fillets; selecting all of it then unlocks every Lock."""
    document = App.newDocument("sketch3d_fillet_then_unlock")
    try:
        sketch = core.create(document)
        core.set_auto_remove_redundants(sketch, True)
        positions = (
            (0, 0, 0),
            (10, 0, 0),
            (10, 10, 0),
            (20, 10, 0),
            (20, 20, 0),
            (30, 20, 0),
        )
        for position in positions:
            core.add_point(sketch, position)
        for index in range(len(positions) - 1):
            core.add_segment(sketch, index, index + 1)
        for index in range(len(positions)):
            core.add_constraint(
                sketch,
                {
                    "type": "Lock",
                    "refs": [index],
                    "value": list(sketch.Points[index]),
                },
            )
        report = core.solve(sketch)
        assert report["ok"], sketch.SolverMessage
        assert sketch.FullyConstrained, sketch.SolverMessage

        ok, message = core.fillet_chain(sketch, list(range(5)), 2.0)
        assert ok, message
        assert len(core.arcs(sketch)) == 4, core.arcs(sketch)
        rows = core.constraints_of(sketch)
        # Auto-remove stays on, and both kept-corner rows survive at each
        # rounded corner: they are part of the new shape, not redundant rows.
        on_segment = [row for row in rows if row["type"] == "OnSegment"]
        assert len(on_segment) == 8, rows
        assert core.locked_points(sketch) == set(range(6))
        all_points = list(range(len(sketch.Points)))
        all_segments = list(range(len(core.segments(sketch))))
        assert core.fixed_points(sketch) == set(all_points)

        count, locked = core.toggle_lock(
            sketch,
            points=all_points,
            segment_indices=all_segments,
        )
        assert (count, locked) == (6, False)
        assert core.locked_points(sketch) == set()
        assert not [
            row for row in core.constraints_of(sketch) if row["type"] == "Lock"
        ]
    finally:
        App.closeDocument(document.Name)


def test_a_lock_moves_with_its_points_when_an_index_shifts():
    """Deleting another point renumbers the Lock's references with the points."""
    document = App.newDocument("lock_shift")
    sketch = core.create(document)
    first = core.add_point(sketch, (-10, 0, 0))
    second = core.add_point(sketch, (0, 0, 0))
    core.add_segment(sketch, first, second)
    third = core.add_point(sketch, (10, 0, 0))
    fourth = core.add_point(sketch, (20, 0, 0))
    core.add_segment(sketch, third, fourth)
    core.add_constraint(
        sketch,
        {
            "type": "Lock",
            "refs": [third, fourth],
            "value": [10.0, 0.0, 0.0, 20.0, 0.0, 0.0],
        },
    )

    # The first point goes: every index above it moves down a place, and the
    # Lock has to move with them, or it would pin whatever took its place.
    core.delete_point(sketch, first)
    constraints = core.constraints_of(sketch)
    assert len(constraints) == 1, constraints
    assert constraints[0]["refs"] == [1, 2], constraints[0]
    assert constraints[0]["value"] == [10.0, 0.0, 0.0, 20.0, 0.0, 0.0], constraints[0]
    core.solve(sketch)
    points = [
        tuple(round(value, 6) for value in sketch.Points[index]) for index in (1, 2)
    ]
    assert points == [(10.0, 0.0, 0.0), (20.0, 0.0, 0.0)], points
    App.closeDocument(document.Name)


def test_a_fillet_moves_the_lock_with_its_points():
    """The fillet drops the corner point, so the Lock's index moves too."""
    document = App.newDocument("lock_fillet")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    right = core.add_point(sketch, (10, 0, 0))
    up = core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, right)
    core.add_segment(sketch, corner, up)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [right], "value": [10.0, 0.0, 0.0]}
    )
    core.fillet_corner(sketch, 0, 1, 2.0)
    document.recompute()

    locks = [row for row in core.constraints_of(sketch) if row["type"] == "Lock"]
    assert len(locks) == 1, core.constraints_of(sketch)
    refs = locks[0]["refs"]
    assert len(refs) == 1, locks[0]
    locked = tuple(round(value, 6) for value in sketch.Points[refs[0]])
    assert locked == (10.0, 0.0, 0.0), locked
    core.solve(sketch)
    locked = tuple(round(value, 6) for value in sketch.Points[refs[0]])
    assert locked == (10.0, 0.0, 0.0), locked
    App.closeDocument(document.Name)


def test_a_radius_holds_the_size_of_an_arc():
    document = App.newDocument("radius_arc")
    sketch = core.create(document)
    for point in ((0, 0, 0), (10, 0, 0), (5, 5, 0)):
        core.add_point(sketch, point)
    core.add_arc(sketch, 0, 1, 2)
    row = {"type": "Radius", "refs": [0], "kinds": ["Arc"], "value": 10.0}
    assert core.constraint_text(row, sketch) == "Radius A1 = 10"
    assert abs(core.element_radius(sketch, "Arc", 0) - 5.0) < 1e-6
    assert core.add_constraint(sketch, row) == 0
    assert core.size_row(sketch, "Arc", 0) == 0
    assert core.size_row(sketch, "Circle", 0) is None
    report = core.solve(sketch)
    assert report["ok"], report
    assert sketch.SolvedOK, sketch.SolverMessage
    assert abs(core.element_radius(sketch, "Arc", 0) - 10.0) < 1e-6
    assert sketch.DoF == 8, sketch.DoF

    # The same measurement as a diameter: the row changes, it is not added again.
    assert core.set_size_constraint(sketch, 0, "Diameter", 12.0)
    report = core.solve(sketch)
    assert report["ok"], report
    assert abs(core.element_radius(sketch, "Arc", 0) - 6.0) < 1e-6
    assert core.constraint_text(
        core.constraints_of(sketch)[0], sketch
    ) == "Diameter A1 = 12"

    # A size has to be more than nothing.
    assert not core.set_size_constraint(sketch, 0, "Radius", 0.0)
    assert not core.set_constraint_value(sketch, 0, 0.0)
    assert core.set_constraint_value(sketch, 0, 7.0)
    assert core.constraints_of(sketch)[0]["value"] == 7.0
    App.closeDocument(document.Name)


def test_a_diameter_names_the_circle_it_sizes():
    document = App.newDocument("diameter_circle")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (5, 0, 0))
    core.add_circle(sketch, centre, rim, (0, 0, 1))
    row = {"type": "Diameter", "refs": [0], "kinds": ["Circle"], "value": 4.0}
    assert core.constraint_text(row, sketch) == "Diameter C1 = 4"
    core.add_constraint(sketch, row)
    report = core.solve(sketch)
    assert report["ok"], report
    assert sketch.SolvedOK, sketch.SolverMessage
    assert abs(core.element_radius(sketch, "Circle", 0) - 2.0) < 1e-6
    assert sketch.DoF == 5, sketch.DoF
    App.closeDocument(document.Name)


def test_a_size_goes_with_the_element_it_names():
    document = App.newDocument("size_delete")
    sketch = core.create(document)
    for point in (
        (0, 0, 0),
        (10, 0, 0),
        (5, 5, 0),
        (20, 0, 0),
        (20, 5, 0),
        (25, 0, 0),
    ):
        core.add_point(sketch, point)
    core.add_arc(sketch, 0, 1, 2)
    core.add_arc(sketch, 3, 4, 5)
    core.add_circle(sketch, 3, 5, (0, 0, 1))
    core.add_circle(sketch, 1, 2, (0, 0, 1))
    for ref, kind in ((0, "Arc"), (1, "Arc"), (0, "Circle"), (1, "Circle")):
        core.add_constraint(
            sketch, {"type": "Radius", "refs": [ref], "kinds": [kind], "value": 10.0}
        )

    # Deleting the first arc takes its Radius with it, and the second arc moves
    # down a place, so its row says A1.
    core.delete_arc(sketch, 0)
    texts = [
        core.constraint_text(row, sketch)
        for row in core.constraints_of(sketch)
        if row["type"] in core.SIZE_CONSTRAINTS
    ]
    assert texts == ["Radius A1 = 10", "Radius C1 = 10", "Radius C2 = 10"], texts

    # Deleting the first circle takes its Radius with it, and the second circle
    # moves down a place.
    core.delete_circle(sketch, 0)
    texts = [
        core.constraint_text(row, sketch)
        for row in core.constraints_of(sketch)
        if row["type"] in core.SIZE_CONSTRAINTS
    ]
    assert texts == ["Radius A1 = 10", "Radius C1 = 10"], texts

    # A point the remaining circle runs through takes the circle and its Radius.
    core.delete_point(sketch, 1)
    texts = [
        core.constraint_text(row, sketch)
        for row in core.constraints_of(sketch)
        if row["type"] in core.SIZE_CONSTRAINTS
    ]
    assert texts == ["Radius A1 = 10"], texts

    # A point the last arc runs through takes the arc and its Radius.
    core.delete_point(sketch, 2)
    assert [
        row for row in core.constraints_of(sketch) if row["type"] in core.SIZE_CONSTRAINTS
    ] == []
    App.closeDocument(document.Name)


def test_a_size_survives_a_save_and_a_reload():
    document = App.newDocument("size_roundtrip")
    sketch = core.create(document)
    for point in ((0, 0, 0), (10, 0, 0), (5, 5, 0)):
        core.add_point(sketch, point)
    core.add_arc(sketch, 0, 1, 2)
    core.add_constraint(
        sketch, {"type": "Radius", "refs": [0], "kinds": ["Arc"], "value": 10.0}
    )

    path = os.path.join(tempfile.gettempdir(), "sketch3d_radius.FCStd")
    if os.path.exists(path):
        os.remove(path)
    document.saveAs(path)
    App.closeDocument(document.Name)

    reopened = App.openDocument(path)
    restored = reopened.getObject("Sketch3D")
    assert restored is not None
    rows = [
        row for row in core.constraints_of(restored) if row["type"] in core.SIZE_CONSTRAINTS
    ]
    assert len(rows) == 1, rows
    assert rows[0]["kinds"] == ["Arc"], rows[0]
    assert core.constraint_text(rows[0], restored) == "Radius A1 = 10"
    assert core.size_row(restored, "Arc", 0) == 0
    report = core.solve(restored)
    assert abs(core.element_radius(restored, "Arc", 0) - 10.0) < 1e-6, report

    App.closeDocument(reopened.Name)
    os.remove(path)


def test_the_size_offered_and_the_solve_agree_on_almost_flat_arcs():
    # A chord of ten with a bulge from a millimetre down to a millionth of one: a
    # radius the panel offers has to be the radius the solve measures, or the
    # sketch is refused a constraint the dialog just let in.
    for height in (1e-3, 1e-6, 1e-9, 1e-12):
        document = App.newDocument("radius_flatness")
        sketch = core.create(document)
        for point in ((0, 0, 0), (5, height, 0), (10, 0, 0)):
            core.add_point(sketch, point)
        core.add_arc(sketch, 0, 1, 2)
        radius = core.element_radius(sketch, "Arc", 0)
        if radius is None:
            assert core.constraints_of(sketch) == []
        else:
            core.add_constraint(
                sketch,
                {"type": "Radius", "refs": [0], "kinds": ["Arc"], "value": radius},
            )
            report = core.solve(sketch)
            assert report["ok"], (height, radius, report)
            assert report["broken"] == [], (height, radius, report["broken"])
        App.closeDocument(document.Name)


def test_a_flat_arc_can_be_given_a_bigger_radius():
    document = App.newDocument("radius_flat_edit")
    sketch = core.create(document)
    for point in ((0, 0, 0), (5, 1e-6, 0), (10, 0, 0)):
        core.add_point(sketch, point)
    core.add_arc(sketch, 0, 1, 2)
    start = core.element_radius(sketch, "Arc", 0)
    assert start is not None, start
    core.add_constraint(
        sketch, {"type": "Radius", "refs": [0], "kinds": ["Arc"], "value": start}
    )
    assert core.solve(sketch)["ok"], sketch.SolverMessage
    assert core.set_constraint_value(sketch, 0, start * 100.0)
    report = core.solve(sketch)
    assert report["ok"], report
    assert sketch.SolvedOK, sketch.SolverMessage
    assert abs(core.element_radius(sketch, "Arc", 0) / (start * 100.0) - 1.0) < 1e-6

    # Beyond what the chord can express the arc is left as it was, and the
    # status says plainly that the size cannot be reached.
    before = core.element_radius(sketch, "Arc", 0)
    core.set_constraint_value(sketch, 0, 1e14)
    report = core.solve(sketch)
    assert not report["ok"], report
    assert abs(core.element_radius(sketch, "Arc", 0) / before - 1.0) < 1e-6
    assert "Cannot reach: Radius #1" in sketch.SolverMessage, sketch.SolverMessage
    App.closeDocument(document.Name)


def test_a_flat_arc_radius_is_reported_in_the_status():
    document = App.newDocument("radius_flat")
    sketch = core.create(document)
    for point in ((0, 0, 0), (10, 0, 0), (20, 0, 0)):
        core.add_point(sketch, point)
    core.add_arc(sketch, 0, 1, 2)
    assert core.element_radius(sketch, "Arc", 0) is None
    core.add_constraint(
        sketch, {"type": "Radius", "refs": [0], "kinds": ["Arc"], "value": 5.0}
    )
    core.solve(sketch)
    assert not sketch.SolvedOK, sketch.SolverMessage
    assert "Cannot act: Radius #1" in sketch.SolverMessage, sketch.SolverMessage
    App.closeDocument(document.Name)


def test_a_tangent_names_the_elements_it_joins():
    document = App.newDocument("tangent_name")
    sketch = core.create(document)
    for point in ((0, 0, 0), (10, 0, 0), (1, 1, 0), (2, 0, 0)):
        core.add_point(sketch, point)
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 0, 2, 3)
    row = {"type": "Tangent", "refs": [0, 0], "kinds": ["Segment", "Arc"]}
    assert core.add_constraint(sketch, row) == 0
    assert core.constraint_text(row, sketch) == "Tangent S1, A1"
    assert core.tangent_corner(sketch, row) == 0, core.tangent_corner(sketch, row)
    assert not core.tangent_has_no_direction(sketch, row)
    assert core.tangent_exists(sketch, [0, 0], ["Segment", "Arc"])
    # An element of some other kind is not relabelled as a segment.
    odd = {"type": "Tangent", "refs": [0, 1], "kinds": ["Circle", "Segment"]}
    assert core.constraint_text(odd, sketch) == "Tangent C1, S2"
    report = core.solve(sketch)
    assert report["ok"], report
    # Four points are twelve degrees of freedom, and tangency holds two.
    assert sketch.DoF == 10, sketch.DoF
    App.closeDocument(document.Name)


def test_a_tangent_follows_a_segment_and_goes_with_the_elements_it_names():
    document = App.newDocument("tangent_delete")
    sketch = core.create(document)
    for point in ((0, 0, 0), (10, 0, 0), (20, 0, 0), (0, 10, 0), (1, 1, 0), (2, 0, 0)):
        core.add_point(sketch, point)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 1, 2)
    core.add_segment(sketch, 0, 3)
    core.add_arc(sketch, 0, 4, 5)
    core.add_constraint(
        sketch, {"type": "Tangent", "refs": [0, 1], "kinds": ["Segment", "Segment"]}
    )
    core.add_constraint(
        sketch, {"type": "Tangent", "refs": [2, 0], "kinds": ["Segment", "Arc"]}
    )

    # The first segment goes, so the Tangent between the two arms goes with it,
    # and the segment the other Tangent names moves down a place.
    core.delete_segment(sketch, 0)
    rows = [row for row in core.constraints_of(sketch) if row["type"] == "Tangent"]
    assert len(rows) == 1, rows
    assert rows[0]["refs"] == [1, 0], rows
    assert core.constraint_text(rows[0], sketch) == "Tangent S2, A1"
    assert core.tangent_corner(sketch, rows[0]) == 0

    # The arc goes, so the Tangent that named it goes.
    core.delete_arc(sketch, 0)
    assert [
        row for row in core.constraints_of(sketch) if row["type"] == "Tangent"
    ] == []
    App.closeDocument(document.Name)


def test_a_tangent_goes_with_a_point_one_of_its_elements_runs_through():
    document = App.newDocument("tangent_point")
    sketch = core.create(document)
    for point in (
        (0, 0, 0),
        (10, 0, 0),
        (1, 1, 0),
        (2, 0, 0),
        (20, 20, 0),
        (30, 20, 0),
    ):
        core.add_point(sketch, point)
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 0, 2, 3)
    core.add_segment(sketch, 4, 5)
    core.add_constraint(
        sketch, {"type": "Tangent", "refs": [0, 0], "kinds": ["Segment", "Arc"]}
    )
    # A point of the other segment goes: the Tangent's elements come before it,
    # so they keep their numbers and the constraint stays.
    core.delete_point(sketch, 4)
    assert len(core.constraints_of(sketch)) == 1, core.constraints_of(sketch)
    assert core.constraint_text(core.constraints_of(sketch)[0], sketch) == (
        "Tangent S1, A1"
    )
    # The joint itself goes, so the Tangent goes too.
    core.delete_point(sketch, 0)
    assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    App.closeDocument(document.Name)


def test_a_tangent_with_no_direction_is_reported_in_the_status():
    document = App.newDocument("tangent_flat")
    sketch = core.create(document)
    for point in ((0, 0, 0), (10, 0, 0), (1, 1, 0), (2, 2, 0)):
        core.add_point(sketch, point)
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 0, 2, 3)
    row = {"type": "Tangent", "refs": [0, 0], "kinds": ["Segment", "Arc"]}
    assert core.tangent_has_no_direction(sketch, row)
    core.add_constraint(sketch, row)
    core.solve(sketch)
    assert not sketch.SolvedOK, sketch.SolverMessage
    assert "Cannot act: Tangent #1" in sketch.SolverMessage, sketch.SolverMessage
    App.closeDocument(document.Name)


def test_the_tangent_check_matches_the_solve_on_a_nearly_flat_arc():
    # A height of 1e-6 over a 40-unit chord is flat enough that the arc has no
    # centre the solver can use.  Whichever way that goes, the panel's check and
    # the solve's own report must agree, so a pair the panel lets in never comes
    # back as "Cannot act".
    for height in (1e-5, 2e-6, 1e-6, 5e-7, 1e-7):
        document = App.newDocument("tangent_flat_arc")
        sketch = core.create(document)
        for point in ((0, 0, 0), (20, 0, 0), (20, height, 0), (40, 0, 0)):
            core.add_point(sketch, point)
        core.add_segment(sketch, 0, 1)
        core.add_arc(sketch, 0, 2, 3)
        row = {"type": "Tangent", "refs": [0, 0], "kinds": ["Segment", "Arc"]}
        asked = core.tangent_has_no_direction(sketch, row)
        core.add_constraint(sketch, row)
        report = core.solve(sketch)
        assert asked == bool(report["broken"]), (height, asked, report["broken"])
        App.closeDocument(document.Name)


def test_a_tangent_that_cannot_act_is_described_with_any_other_fault():
    document = App.newDocument("tangent_describe")
    sketch = core.create(document)
    tangent = {"type": "Tangent", "refs": [0, 0], "kinds": ["Segment", "Arc"]}
    distance = {"type": "Distance", "refs": [1, 2], "value": 10.0}
    report = {"ok": False, "broken": [0], "problems": [(1, 10.0)], "dof": 4}
    message = core.describe(report, [tangent, distance])
    assert "Cannot act: Tangent #1" in message, message
    assert "Cannot satisfy: Distance #2 (10)" in message, message
    App.closeDocument(document.Name)


def test_a_tangent_survives_a_save_and_a_reload():
    document = App.newDocument("tangent_roundtrip")
    sketch = core.create(document)
    for point in ((0, 0, 0), (10, 0, 0), (1, 1, 0), (2, 0, 0)):
        core.add_point(sketch, point)
    core.add_segment(sketch, 0, 1)
    core.add_arc(sketch, 0, 2, 3)
    core.add_constraint(
        sketch, {"type": "Tangent", "refs": [0, 0], "kinds": ["Segment", "Arc"]}
    )

    path = os.path.join(tempfile.gettempdir(), "sketch3d_tangent.FCStd")
    if os.path.exists(path):
        os.remove(path)
    document.saveAs(path)
    App.closeDocument(document.Name)

    reopened = App.openDocument(path)
    restored = reopened.getObject("Sketch3D")
    assert restored is not None
    rows = [row for row in core.constraints_of(restored) if row["type"] == "Tangent"]
    assert len(rows) == 1, rows
    assert rows[0]["kinds"] == ["Segment", "Arc"], rows[0]
    assert core.constraint_text(rows[0], restored) == "Tangent S1, A1"
    assert core.tangent_corner(restored, rows[0]) == 0

    App.closeDocument(reopened.Name)
    os.remove(path)


def test_a_circle_tangent_survives_a_save_and_a_reload():
    document = App.newDocument("circle_tangent_roundtrip")
    sketch = core.create(document)
    for point in ((0, 0, 0), (5, 0, 0), (3, 0, 0), (5, 0, 0)):
        core.add_point(sketch, point)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_circle(sketch, 2, 3, (0, 0, 1))
    core.add_constraint(
        sketch,
        {
            "type": "Tangent",
            "refs": [0, 1],
            "kinds": ["Circle", "Circle"],
            "mode": "Internal",
        },
    )

    path = os.path.join(tempfile.gettempdir(), "sketch3d_circle_tangent.FCStd")
    if os.path.exists(path):
        os.remove(path)
    document.saveAs(path)
    App.closeDocument(document.Name)

    reopened = App.openDocument(path)
    restored = reopened.getObject("Sketch3D")
    assert restored is not None
    rows = [row for row in core.constraints_of(restored) if row["type"] == "Tangent"]
    assert len(rows) == 1, rows
    assert rows[0]["kinds"] == ["Circle", "Circle"], rows[0]
    assert rows[0]["mode"] == "Internal", rows[0]
    assert core.constraint_text(rows[0], restored) == "Tangent C1, C2 (inside)"
    assert core.solve(restored)["ok"], restored.SolverMessage

    App.closeDocument(reopened.Name)
    os.remove(path)


def test_a_fillet_drops_a_tangent_between_the_arms_it_rounds():
    document = App.newDocument("tangent_fillet")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    right = core.add_point(sketch, (10, 0, 0))
    up = core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, right)
    core.add_segment(sketch, corner, up)
    core.add_constraint(
        sketch, {"type": "Tangent", "refs": [0, 1], "kinds": ["Segment", "Segment"]}
    )
    core.fillet_corner(sketch, 0, 1, 2.0)
    document.recompute()
    # The rounded arms no longer meet, so there is no joint to be tangent at.
    # The two rows that hold the new arc to the arms replace it.
    rows = [row for row in core.constraints_of(sketch) if row["type"] == "Tangent"]
    assert len(rows) == 2, rows
    assert all(row["kinds"] == ["Segment", "Arc"] for row in rows), rows
    assert sorted(row["refs"][0] for row in rows) == [0, 1], rows
    assert all(row["refs"][1] == 0 for row in rows), rows
    assert len(core.profile_shape(sketch).Edges) == 3
    App.closeDocument(document.Name)


def test_a_collinear_row_reads_as_two_lines():
    document = App.newDocument("collinear_row")
    sketch = core.create(document)
    for position in (
        (0, 0, 0),
        (10, 0, 0),
        (2, 10, 0),
        (2, 13, 0),
        (30, 0, 0),
        (40, 3, 0),
    ):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    core.add_segment(sketch, 4, 5)
    core.add_constraint(sketch, {"type": "Collinear", "refs": [1, 2]})
    core.solve(sketch)
    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows] == ["Collinear"], rows
    assert core.constraint_text(rows[0], sketch) == "Collinear S2, S3"
    assert sketch.SolvedOK, sketch.SolverMessage
    # The third line came onto the second line's endless line.
    pairs = core.segments(sketch)
    start, end = pairs[1]
    direction = core.geometry.sub(sketch.Points[end], sketch.Points[start])
    unit = core.geometry.unit(direction)
    for index in pairs[2]:
        gap = core.geometry.sub(sketch.Points[index], sketch.Points[start])
        assert core.geometry.length(core.geometry.cross(unit, gap)) < 1e-6

    # A line deleted before the pair moves the row's references down with it.
    assert core.delete_segment(sketch, 0)
    rows = core.constraints_of(sketch)
    assert [row.get("refs") for row in rows] == [[0, 1]], rows
    assert core.constraint_text(rows[0], sketch) == "Collinear S1, S2"
    App.closeDocument(document.Name)


def test_a_collinear_row_brings_a_dragged_line_back():
    document = App.newDocument("collinear_drag")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (2, 5, 0), (2, 8, 0)):
        core.add_point(sketch, position)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 2, 3)
    core.add_constraint(sketch, {"type": "Collinear", "refs": [0, 1]})
    core.solve(sketch)
    assert sketch.SolvedOK, sketch.SolverMessage
    # A drag takes the second line off the common line: the next solve puts it
    # back, and the dragged line keeps the length the drag gave it.
    core.set_points(sketch, {3: (6, 9, 0)})
    dragged = core.segment_length(sketch, 1)
    core.solve(sketch)
    assert sketch.SolvedOK, sketch.SolverMessage
    assert abs(core.segment_length(sketch, 1) - dragged) < 1e-6
    start, end = core.segments(sketch)[1]
    assert abs(sketch.Points[start].y) < 1e-6, tuple(sketch.Points[start])
    assert abs(sketch.Points[end].y) < 1e-6, tuple(sketch.Points[end])

    # Every end is locked: a pair that is not collinear cannot be moved, so the
    # solve reports the conflict and leaves the points exactly where they are.
    core.set_points(
        sketch, {0: (0, 0, 0), 1: (10, 0, 0), 2: (2, 5, 0), 3: (2, 8, 0)}
    )
    for index in range(4):
        core.add_constraint(
            sketch,
            {
                "type": "Lock",
                "refs": [index],
                "value": list(tuple(sketch.Points[index])),
            },
        )
    before = [tuple(point) for point in sketch.Points]
    core.solve(sketch)
    assert not sketch.SolvedOK, sketch.SolverMessage
    assert [tuple(point) for point in sketch.Points] == before
    App.closeDocument(document.Name)


def test_a_joint_perpendicular_at_the_far_end_survives_a_fillet():
    """Shortening an arm does not remove a joint at its other end."""
    document = App.newDocument("joint_perpendicular_fillet")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    right = core.add_point(sketch, (10, 0, 0))
    up = core.add_point(sketch, (0, 10, 0))
    core.add_segment(sketch, corner, right)
    core.add_segment(sketch, corner, up)
    middle = core.add_point(sketch, (12, 2, 0))
    last = core.add_point(sketch, (14, 0, 0))
    core.add_arc(sketch, right, middle, last)
    core.add_constraint(
        sketch,
        {
            "type": "PerpendicularJoint",
            "refs": [0, 0],
            "kinds": ["Arc", "Segment"],
        },
    )
    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=False)
    assert ok, message
    document.recompute()
    rows = [
        row
        for row in core.constraints_of(sketch)
        if row.get("type") == "PerpendicularJoint"
    ]
    assert len(rows) == 1, core.constraints_of(sketch)
    assert rows[0]["refs"] == [0, 0], rows[0]
    # The corner went; the far end, where the arc meets the arm, stayed.
    assert core.tangent_corner(sketch, rows[0]) == 0
    App.closeDocument(document.Name)


def test_delete_elements_goes_from_the_back_and_counts_what_went():
    """One call deletes points, segments and arcs without losing its indices."""
    document = App.newDocument("delete_elements")
    sketch = core.create(document)
    for point in ((0, 0, 0), (20, 0, 0), (40, 0, 0), (0, 20, 0)):
        core.add_point(sketch, point)
    core.add_segment(sketch, 0, 1)
    core.add_segment(sketch, 1, 2)
    core.add_arc(sketch, 0, 1, 3)
    core.add_constraint(sketch, {"type": "Distance", "refs": [0, 1], "value": 20.0})
    core.set_construction(sketch, "Point", 1, True)

    # Points 2 then 0: point 2 takes the segment on it, point 0 takes the other
    # segment and the arc, and the dimension has nothing left to hold.
    removed = core.delete_elements(sketch, point_indices=[2, 0])
    assert removed == 5, removed  # 2 points + 2 segments + the arc
    assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
    assert core.segments(sketch) == [], core.segments(sketch)
    assert core.arcs(sketch) == [], core.arcs(sketch)
    assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    assert tuple(sketch.Points[0]) == (20.0, 0.0, 0.0), tuple(sketch.Points[0])
    # The construction flag went with its point, not with the index.
    assert core.construction(sketch, "Point") == [True, False], core.construction(
        sketch, "Point"
    )

    # A repeated index is spent once, and an out-of-range one is skipped.
    assert core.delete_elements(sketch, point_indices=[0, 0]) == 1
    assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
    assert core.delete_elements(sketch, point_indices=[9], segment_indices=[4]) == 0
    assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
    App.closeDocument(document.Name)


def test_a_circle_is_an_edge_that_follows_the_segments_and_arcs():
    document = App.newDocument("sketch3d_circle")
    sketch = core.create(document, origin=(0, 0, 0), normal=(0, 0, 1), size=80)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (10, 0, 0))
    other = core.add_point(sketch, (20, 0, 0))
    core.add_segment(sketch, rim, other)
    arc_middle = core.add_point(sketch, (-5, 5, 0))
    arc_end = core.add_point(sketch, (-10, 0, 0))
    core.add_arc(sketch, rim, arc_middle, arc_end)

    index = core.add_circle(sketch, centre, rim, (0, 0, 1))
    assert index == 0 and core.circles(sketch) == [(centre, rim)], core.circles(sketch)
    radius = core.circle_radius(sketch, 0)
    assert abs(radius - 10.0) < 1e-9, radius
    assert core.circle_edge_name(sketch, 0) == "Edge3", core.circle_edge_name(sketch, 0)
    assert sketch.Proxy.getSubObjects(sketch)[:3] == ("Edge1", "Edge2", "Edge3")
    resolved = sketch.Proxy.getSubObject(sketch, "Edge3", 2)
    assert resolved is not None and resolved[2].Curve.__class__.__name__ == "Circle"
    assert abs(resolved[2].Curve.Radius - 10.0) < 1e-9, resolved[2].Curve.Radius
    assert core.circle_of_edge(sketch, 2) == 0, core.circle_of_edge(sketch, 2)
    assert core.circle_of_edge(sketch, 1) is None

    # The same circle again, or the same one facing the other way, is refused.
    for normal in ((0, 0, 1), (0, 0, -1)):
        try:
            core.add_circle(sketch, centre, rim, normal)
        except ValueError:
            pass
        else:
            raise AssertionError("duplicate circle accepted")

    # A rim point dragged off the plane sizes the circle by what stays in it.
    core.set_point(sketch, rim, (10, 0, 4))
    assert abs(core.circle_radius(sketch, 0) - 10.0) < 1e-9
    assert core.circle_edge_name(sketch, 0) == "Edge3"
    core.set_point(sketch, rim, (10, 0, 0))

    # Construction: no edge, no name, out of the shape.  Only the number of
    # edges is counted: an arc's edge carries a Part.Circle too, so the edge's
    # curve class cannot tell a circle from an arc.
    edges = len(core.profile_shape(sketch).Edges)
    core.toggle_construction(sketch, circles=[0])
    assert core.circle_edge_name(sketch, 0) is None
    assert len(core.profile_shape(sketch).Edges) == edges - 1
    core.toggle_construction(sketch, circles=[0])
    assert len(core.profile_shape(sketch).Edges) == edges

    # A Lock on a circle holds its centre and its rim.
    rows = core.lock_rows(sketch, circle_indices=[0])
    assert len(rows) == 1 and sorted(rows[0]["refs"]) == sorted([centre, rim]), rows

    # Deleting the centre takes the circle with it.
    core.delete_point(sketch, centre)
    assert core.circles(sketch) == [], core.circles(sketch)
    assert core.delete_elements(sketch, circle_indices=[0]) == 0
    App.closeDocument(document.Name)


def test_a_fillet_keeps_a_circle_elsewhere_intact():
    """A fillet deletes a point, so the circles after it have to move down."""
    document = App.newDocument("circle_fillet")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    right = core.add_point(sketch, (10, 0, 0))
    up = core.add_point(sketch, (0, 10, 0))
    core.add_point(sketch, (40, 20, 0))  # centre
    core.add_point(sketch, (50, 20, 0))  # rim
    core.add_segment(sketch, corner, right)
    core.add_segment(sketch, corner, up)
    core.add_circle(sketch, 3, 4, (0, 0, 1))
    core.set_construction(sketch, "Circle", 0, True)

    core.fillet_corner(sketch, 0, 1, 2.0)
    document.recompute()

    # The corner point went, so the circle's indices moved with the points that
    # are left; it still runs through the same two positions, with its own
    # normal, radius and construction flag.
    assert len(core.circles(sketch)) == 1, core.circles(sketch)
    centre_row, rim_row = core.circles(sketch)[0]
    assert tuple(round(value, 6) for value in sketch.Points[centre_row]) == (
        40.0,
        20.0,
        0.0,
    ), tuple(sketch.Points[centre_row])
    assert tuple(round(value, 6) for value in sketch.Points[rim_row]) == (
        50.0,
        20.0,
        0.0,
    ), tuple(sketch.Points[rim_row])
    assert abs(core.circle_radius(sketch, 0) - 10.0) < 1e-9, core.circle_radius(
        sketch, 0
    )
    normal = core.circle_normals(sketch)[0]
    assert abs(normal[2] - 1.0) < 1e-9, normal
    assert core.construction(sketch, "Circle") == [True]
    core.solve(sketch)
    assert abs(core.circle_radius(sketch, 0) - 10.0) < 1e-9, core.circle_radius(
        sketch, 0
    )
    App.closeDocument(document.Name)


def test_a_fillet_or_chamfer_takes_a_circle_on_the_corner_with_it():
    """A circle running through the corner point cannot survive the reshape."""
    for operation in ("fillet", "chamfer"):
        document = App.newDocument("circle_corner_" + operation)
        sketch = core.create(document)
        corner = core.add_point(sketch, (0, 0, 0))
        right = core.add_point(sketch, (10, 0, 0))
        up = core.add_point(sketch, (0, 10, 0))
        core.add_segment(sketch, corner, right)
        core.add_segment(sketch, corner, up)
        core.add_circle(sketch, corner, right, (0, 0, 1))
        if operation == "fillet":
            core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=False)
        else:
            core.chamfer_corner(sketch, 0, 1, 2.0, keep_corner=False)
        document.recompute()
        assert core.circles(sketch) == [], core.circles(sketch)
        assert core.circle_normals(sketch) == [], core.circle_normals(sketch)
        assert core.construction(sketch, "Circle") == []
        assert len(core.profile_shape(sketch).Edges) == 3, len(
            core.profile_shape(sketch).Edges
        )
        App.closeDocument(document.Name)


def test_a_lock_row_names_the_circle_it_holds():
    document = App.newDocument("circle_lock_name")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (20, 0, 0))
    core.add_circle(sketch, centre, rim, (0, 0, 1))
    row = core.lock_rows(sketch, circle_indices=[0])[0]
    assert core.constraint_text(row, sketch) == "Lock C1", core.constraint_text(
        row, sketch
    )
    App.closeDocument(document.Name)


def test_adding_a_circle_needs_more_than_its_two_points():
    """A plane whose normal runs along the rim line leaves no radius at all."""
    document = App.newDocument("circle_no_radius")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    for normal in ((1, 0, 0), (-3, 0, 0)):
        try:
            core.add_circle(sketch, 0, 1, normal)
        except ValueError:
            pass
        else:
            raise AssertionError("a circle with no radius was accepted")
    assert core.circles(sketch) == [], core.circles(sketch)
    core.add_circle(sketch, 0, 1, (0, 1, 0))
    assert abs(core.circle_radius(sketch, 0) - 10.0) < 1e-9
    App.closeDocument(document.Name)


def test_a_preview_sample_is_not_drawn_as_a_point():
    """A preview's samples are curve, not points: they get no marker."""
    builder = nodes.SketchNodes()
    builder.update(
        points=[(0, 0, 0), (10, 0, 0), (4, 4, 0), (6, 6, 0)],
        segments=[],
        point_count=2,
        editing=True,
    )
    coordinates = collect_coordinates(builder.geometry_root)
    assert len(coordinates) == 2, coordinates
    assert abs(coordinates[0][0]) < 1e-6, coordinates
    assert abs(coordinates[1][0] - 10.0) < 1e-4, coordinates


def test_circles_survive_a_save_and_a_reload():
    document = App.newDocument("sketch3d_circle_roundtrip")
    sketch = core.create(document, origin=(0, 0, 0), normal=(0, 0, 1), size=80)
    centre = core.add_point(sketch, (1, 2, 0))
    rim = core.add_point(sketch, (4, 6, 3))
    extra = core.add_point(sketch, (6, 2, 0))
    core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_on_circle(sketch, extra, 0)
    core.set_construction(sketch, "Circle", 0, True)

    path = os.path.join(tempfile.gettempdir(), "sketch3d_circles.FCStd")
    if os.path.exists(path):
        os.remove(path)
    document.saveAs(path)
    App.closeDocument(document.Name)

    reopened = App.openDocument(path)
    restored = reopened.getObject("Sketch3D")
    assert restored is not None
    assert core.circles(restored) == [(0, 1)], core.circles(restored)
    normal = core.circle_normals(restored)[0]
    assert abs(normal[2] - 1.0) < 1e-9, normal
    assert core.construction(restored, "Circle") == [True]
    # The rim is off the circle's plane: the radius is what stays in it.
    assert abs(core.circle_radius(restored, 0) - 5.0) < 1e-9
    assert core.circle_points(restored, 0) == [2], core.circle_points(restored, 0)
    texts = [core.constraint_text(row, restored) for row in core.constraints_of(restored)]
    assert texts == ["P3 on circle C1"], texts

    App.closeDocument(reopened.Name)
    os.remove(path)


def test_an_on_circle_row_names_the_point_and_circle():
    document = App.newDocument("sketch3d_on_circle_text")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (10, 0, 0))
    extra = core.add_point(sketch, (0, 10, 0))
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_on_circle(sketch, extra, circle)

    assert core.circle_points(sketch, circle) == [extra]
    row = core.constraints_of(sketch)[0]
    assert row["kinds"] == ["Point", "Circle"], row
    assert core.constraint_text(row, sketch) == "P3 on circle C1", core.constraint_text(
        row, sketch
    )
    App.closeDocument(document.Name)


def test_a_point_is_held_on_a_circle_only_once():
    document = App.newDocument("sketch3d_on_circle_once")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (10, 0, 0))
    extra = core.add_point(sketch, (0, 10, 0))
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_on_circle(sketch, extra, circle)
    try:
        core.add_on_circle(sketch, extra, circle)
    except ValueError:
        pass
    else:
        assert False, "a second OnCircle row was added for the same pair"
    assert core.circle_points(sketch, circle) == [extra], core.circle_points(
        sketch, circle
    )
    App.closeDocument(document.Name)


def test_deleting_a_circle_drops_its_on_circle_rows_and_renumbers_the_rest():
    document = App.newDocument("sketch3d_on_circle_delete")
    sketch = core.create(document)
    first = core.add_circle(
        sketch,
        core.add_point(sketch, (0, 0, 0)),
        core.add_point(sketch, (10, 0, 0)),
        (0, 0, 1),
    )
    second = core.add_circle(
        sketch,
        core.add_point(sketch, (50, 0, 0)),
        core.add_point(sketch, (60, 0, 0)),
        (0, 0, 1),
    )
    extra = core.add_point(sketch, (50, 10, 0))
    core.add_on_circle(sketch, extra, second)

    # Deleting the first circle takes its two points, so the rest move down
    # two places and the row follows them.
    core.delete_circle(sketch, first)
    assert len(sketch.Points) == 3, [tuple(p) for p in sketch.Points]
    row = core.constraints_of(sketch)[0]
    moved = core.circle_points(sketch, 0)
    assert row["refs"] == [moved[0], 0], row
    assert moved == [extra - 2], moved
    # Deleting the circle itself takes the row with it.
    core.delete_circle(sketch, 0)
    assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    App.closeDocument(document.Name)


def test_deleting_an_earlier_point_shifts_an_on_circle_row():
    document = App.newDocument("sketch3d_on_circle_shift")
    sketch = core.create(document)
    core.add_point(sketch, (-20, 0, 0))
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (10, 0, 0))
    extra = core.add_point(sketch, (0, 10, 0))
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_on_circle(sketch, extra, circle)

    core.delete_point(sketch, 0)
    assert core.circles(sketch) == [(0, 1)], core.circles(sketch)
    row = core.constraints_of(sketch)[0]
    assert row["refs"] == [2, 0], row
    assert row["kinds"] == ["Point", "Circle"], row
    assert core.circle_points(sketch, 0) == [2], core.circle_points(sketch, 0)
    assert core.constraint_text(row, sketch) == "P3 on circle C1"
    App.closeDocument(document.Name)


def test_a_point_is_held_on_a_segment_line():
    document = App.newDocument("sketch3d_on_segment")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    extra = core.add_point(sketch, (5, 5, 0))
    segment = core.add_segment(sketch, start, end)
    core.add_on_segment(sketch, extra, segment)

    row = core.constraints_of(sketch)[0]
    assert row["type"] == "OnSegment", row
    assert row["refs"] == [extra, segment], row
    assert row["kinds"] == ["Point", "Segment"], row
    assert core.constraint_text(row, sketch) == "P3 on line S1"

    try:
        core.add_on_segment(sketch, extra, segment)
    except ValueError:
        pass
    else:
        assert False, "a second OnSegment row was added for the same pair"
    try:
        core.add_on_segment(sketch, start, segment)
    except ValueError:
        pass
    else:
        assert False, "an OnSegment row was added for a point that defines the segment"
    App.closeDocument(document.Name)


def test_a_point_is_held_on_an_arcs_circle():
    document = App.newDocument("sketch3d_on_arc")
    sketch = core.create(document)
    start = core.add_point(sketch, (10, 0, 0))
    middle = core.add_point(sketch, (0, 10, 0))
    end = core.add_point(sketch, (-10, 0, 0))
    extra = core.add_point(sketch, (20, 0, 5))
    arc = core.add_arc(sketch, start, middle, end)
    core.add_on_arc(sketch, extra, arc)

    row = core.constraints_of(sketch)[0]
    assert row["type"] == "OnArc", row
    assert row["refs"] == [extra, arc], row
    assert row["kinds"] == ["Point", "Arc"], row
    assert core.constraint_text(row, sketch) == "P4 on arc A1"

    try:
        core.add_on_arc(sketch, extra, arc)
    except ValueError:
        pass
    else:
        assert False, "a second OnArc row was added for the same pair"
    try:
        core.add_on_arc(sketch, start, arc)
    except ValueError:
        pass
    else:
        assert False, "an OnArc row was added for a point that defines the arc"
    App.closeDocument(document.Name)


def test_deleting_an_earlier_point_shifts_an_on_segment_row():
    document = App.newDocument("sketch3d_on_segment_shift")
    sketch = core.create(document)
    core.add_point(sketch, (-20, 0, 0))
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    extra = core.add_point(sketch, (5, 5, 0))
    segment = core.add_segment(sketch, start, end)
    core.add_on_segment(sketch, extra, segment)

    core.delete_point(sketch, 0)
    assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
    row = core.constraints_of(sketch)[0]
    assert row["refs"] == [2, 0], row
    assert core.constraint_text(row, sketch) == "P3 on line S1"
    App.closeDocument(document.Name)


def test_deleting_a_segment_or_its_point_drops_an_on_segment_row():
    document = App.newDocument("sketch3d_on_segment_delete")
    sketch = core.create(document)
    start = core.add_point(sketch, (0, 0, 0))
    end = core.add_point(sketch, (10, 0, 0))
    extra = core.add_point(sketch, (5, 5, 0))
    segment = core.add_segment(sketch, start, end)
    core.add_on_segment(sketch, extra, segment)

    # Deleting the point the row holds takes the row with it.
    core.delete_point(sketch, extra)
    assert core.constraints_of(sketch) == [], core.constraints_of(sketch)

    # Deleting the segment takes the row too, and the point is left alone.
    extra = core.add_point(sketch, (5, 5, 0))
    core.add_on_segment(sketch, extra, 0)
    core.delete_segment(sketch, 0)
    assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    assert len(sketch.Points) == 1, [tuple(point) for point in sketch.Points]
    App.closeDocument(document.Name)


def test_deleting_an_earlier_segment_shifts_an_on_segment_row():
    document = App.newDocument("sketch3d_on_segment_shift_segment")
    sketch = core.create(document)
    first_start = core.add_point(sketch, (0, 0, 0))
    first_end = core.add_point(sketch, (10, 0, 0))
    second_start = core.add_point(sketch, (0, 10, 0))
    second_end = core.add_point(sketch, (10, 10, 0))
    extra = core.add_point(sketch, (5, 15, 0))
    core.add_segment(sketch, first_start, first_end)
    core.add_segment(sketch, second_start, second_end)
    core.add_on_segment(sketch, extra, 1)

    core.delete_segment(sketch, 0)
    assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
    row = core.constraints_of(sketch)[0]
    assert row["refs"] == [2, 0], row
    assert core.constraint_text(row, sketch) == "P3 on line S1"
    App.closeDocument(document.Name)


def test_deleting_an_earlier_point_shifts_an_on_arc_row():
    document = App.newDocument("sketch3d_on_arc_shift")
    sketch = core.create(document)
    core.add_point(sketch, (-20, 0, 0))
    start = core.add_point(sketch, (10, 0, 0))
    middle = core.add_point(sketch, (0, 10, 0))
    end = core.add_point(sketch, (-10, 0, 0))
    extra = core.add_point(sketch, (20, 0, 5))
    arc = core.add_arc(sketch, start, middle, end)
    core.add_on_arc(sketch, extra, arc)

    core.delete_point(sketch, 0)
    assert core.arcs(sketch) == [(0, 1, 2)], core.arcs(sketch)
    row = core.constraints_of(sketch)[0]
    assert row["refs"] == [3, 0], row
    assert core.constraint_text(row, sketch) == "P4 on arc A1"
    App.closeDocument(document.Name)


def test_deleting_an_arc_drops_its_on_arc_row():
    document = App.newDocument("sketch3d_on_arc_delete")
    sketch = core.create(document)
    start = core.add_point(sketch, (10, 0, 0))
    middle = core.add_point(sketch, (0, 10, 0))
    end = core.add_point(sketch, (-10, 0, 0))
    extra = core.add_point(sketch, (20, 0, 5))
    arc = core.add_arc(sketch, start, middle, end)
    core.add_on_arc(sketch, extra, arc)

    core.delete_arc(sketch, arc)
    assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    assert len(sketch.Points) == 1, [tuple(point) for point in sketch.Points]
    App.closeDocument(document.Name)


def test_deleting_an_earlier_arc_shifts_an_on_arc_row():
    document = App.newDocument("sketch3d_on_arc_shift_arc")
    sketch = core.create(document)
    first = core.add_arc(
        sketch,
        core.add_point(sketch, (10, 0, 0)),
        core.add_point(sketch, (0, 10, 0)),
        core.add_point(sketch, (-10, 0, 0)),
    )
    second = core.add_arc(
        sketch,
        core.add_point(sketch, (20, 0, 0)),
        core.add_point(sketch, (20, 10, 0)),
        core.add_point(sketch, (20, 0, -10)),
    )
    extra = core.add_point(sketch, (30, 0, 5))
    core.add_on_arc(sketch, extra, second)

    core.delete_arc(sketch, first)
    assert core.arcs(sketch) == [(0, 1, 2)], core.arcs(sketch)
    row = core.constraints_of(sketch)[0]
    assert row["refs"] == [3, 0], row
    assert core.constraint_text(row, sketch) == "P4 on arc A1"
    App.closeDocument(document.Name)


def test_an_on_segment_row_follows_a_fillet():
    document = App.newDocument("sketch3d_on_segment_fillet")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    right = core.add_point(sketch, (10, 0, 0))
    up = core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, right)
    second = core.add_segment(sketch, corner, up)
    extra = core.add_point(sketch, (5, 5, 0))
    core.add_on_segment(sketch, extra, first)

    ok, message = core.fillet_corner(sketch, first, second, 2.0, keep_corner=False)
    assert ok, message
    row = core.constraints_of(sketch)[0]
    assert row["type"] == "OnSegment", row
    assert row["refs"] == [2, 0], row
    assert core.constraint_text(row, sketch) == "P3 on line S1"
    App.closeDocument(document.Name)


def test_an_on_arc_row_goes_with_an_arc_the_fillet_removes():
    document = App.newDocument("sketch3d_on_arc_fillet")
    sketch = core.create(document)
    corner = core.add_point(sketch, (0, 0, 0))
    right = core.add_point(sketch, (10, 0, 0))
    up = core.add_point(sketch, (0, 10, 0))
    first = core.add_segment(sketch, corner, right)
    second = core.add_segment(sketch, corner, up)
    middle = core.add_point(sketch, (5, 5, 0))
    end = core.add_point(sketch, (0, 10, 0))
    arc = core.add_arc(sketch, corner, middle, end)
    extra = core.add_point(sketch, (20, 0, 0))
    core.add_on_arc(sketch, extra, arc)

    # The arc runs through the corner the fillet removes, so it goes, and the
    # row that held a point on it goes too.
    ok, message = core.fillet_corner(sketch, first, second, 2.0, keep_corner=False)
    assert ok, message
    assert [
        row for row in core.constraints_of(sketch) if row["type"] == "OnArc"
    ] == [], core.constraints_of(sketch)
    App.closeDocument(document.Name)


def test_a_circle_normal_is_angled_to_an_axis():
    document = App.newDocument("sketch3d_circle_normal_angle")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (10, 0, 0))
    extra = core.add_point(sketch, (0, 10, 0))
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_on_circle(sketch, extra, circle)
    original_radius = core.circle_radius(sketch, circle)
    original_centre = tuple(sketch.Points[centre])
    row = core.add_constraint(
        sketch,
        {
            "type": "NormalAngleAxis",
            "refs": [circle],
            "kinds": ["Circle"],
            "axis": "X",
            "value": 60.0,
        },
    )
    assert (
        core.constraint_text(core.constraints_of(sketch)[row], sketch)
        == "Angle C1 normal to the X axis = 60°"
    )

    report = core.solve(sketch)
    assert report["ok"], report
    normal = core.element_normal(sketch, "Circle", circle)
    assert abs(math.degrees(geometry.angle_between(normal, (1.0, 0.0, 0.0))) - 60.0) < 1e-6, normal
    centre_position = tuple(sketch.Points[centre])
    extra_position = tuple(sketch.Points[extra])
    offset = geometry.sub(extra_position, centre_position)
    assert abs(geometry.dot(offset, normal)) < 1e-6, (normal, extra_position)
    assert abs(geometry.length(offset) - original_radius) < 1e-6, offset
    rim_offset = geometry.sub(tuple(sketch.Points[rim]), centre_position)
    assert abs(geometry.dot(rim_offset, normal)) < 1e-6, (normal, rim_offset)
    assert abs(core.circle_radius(sketch, circle) - original_radius) < 1e-6
    assert max(
        abs(a - b) for a, b in zip(centre_position, original_centre)
    ) < 1e-6, centre_position

    assert core.set_constraint_value(sketch, row, 30.0)
    report = core.solve(sketch)
    assert report["ok"], report
    normal = core.element_normal(sketch, "Circle", circle)
    assert abs(math.degrees(geometry.angle_between(normal, (1.0, 0.0, 0.0))) - 30.0) < 1e-6, normal
    rim_offset = geometry.sub(
        tuple(sketch.Points[rim]), tuple(sketch.Points[centre])
    )
    assert abs(geometry.dot(rim_offset, normal)) < 1e-6, (normal, rim_offset)
    assert abs(core.circle_radius(sketch, circle) - original_radius) < 1e-6
    assert max(
        abs(a - b)
        for a, b in zip(tuple(sketch.Points[centre]), original_centre)
    ) < 1e-6, tuple(sketch.Points[centre])
    App.closeDocument(document.Name)


def test_two_axis_angles_turn_a_circle_about_its_centre():
    document = App.newDocument("sketch3d_circle_two_normal_angles")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (10, 0, 0))
    extra = core.add_point(sketch, (0, 10, 0))
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_on_circle(sketch, extra, circle)
    for axis in ("X", "Y"):
        core.add_constraint(
            sketch,
            {
                "type": "NormalAngleAxis",
                "refs": [circle],
                "kinds": ["Circle"],
                "axis": axis,
                "value": 60.0,
            },
        )
    report = core.solve(sketch)
    assert report["ok"], report
    normal = core.element_normal(sketch, "Circle", circle)
    for axis in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)):
        assert abs(math.degrees(geometry.angle_between(normal, axis)) - 60.0) < 1e-6, normal
    assert abs(core.circle_radius(sketch, circle) - 10.0) < 1e-6
    assert max(
        abs(a - b) for a, b in zip(tuple(sketch.Points[centre]), (0, 0, 0))
    ) < 1e-6
    for point in (rim, extra):
        offset = geometry.sub(tuple(sketch.Points[point]), (0.0, 0.0, 0.0))
        assert abs(geometry.dot(offset, normal)) < 1e-6, (point, offset, normal)
        assert abs(geometry.length(offset) - 10.0) < 1e-6, (point, offset)
    App.closeDocument(document.Name)


def test_a_normal_angle_at_the_axis_peak_turns_a_circle():
    document = App.newDocument("sketch3d_circle_normal_peak")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (10, 0, 0))
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_constraint(
        sketch,
        {
            "type": "NormalAngleAxis",
            "refs": [circle],
            "kinds": ["Circle"],
            "axis": "Z",
            "value": 50.0,
        },
    )
    report = core.solve(sketch)
    assert report["ok"], report
    normal = core.element_normal(sketch, "Circle", circle)
    assert abs(math.degrees(geometry.angle_between(normal, (0.0, 0.0, 1.0))) - 50.0) < 1e-6, normal
    assert abs(core.circle_radius(sketch, circle) - 10.0) < 1e-6
    assert max(
        abs(a - b) for a, b in zip(tuple(sketch.Points[centre]), (0, 0, 0))
    ) < 1e-6
    App.closeDocument(document.Name)


def test_a_normal_angle_takes_a_locked_circle_with_it():
    document = App.newDocument("sketch3d_circle_normal_lock")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (10, 0, 0))
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    row = core.add_constraint(
        sketch,
        {
            "type": "NormalAngleAxis",
            "refs": [circle],
            "kinds": ["Circle"],
            "axis": "X",
            "value": 60.0,
        },
    )
    assert core.solve(sketch)["ok"]
    lock = core.add_constraint(
        sketch,
        {
            "type": "Lock",
            "refs": [centre, rim],
            "value": list(tuple(sketch.Points[centre]))
            + list(tuple(sketch.Points[rim])),
        },
    )
    assert core.set_constraint_value(sketch, row, 30.0)
    report = core.solve(sketch)
    assert report["ok"], report
    normal = core.element_normal(sketch, "Circle", circle)
    assert abs(math.degrees(geometry.angle_between(normal, (1.0, 0.0, 0.0))) - 30.0) < 1e-6, normal
    assert abs(core.circle_radius(sketch, circle) - 10.0) < 1e-6
    assert max(
        abs(a - b) for a, b in zip(tuple(sketch.Points[centre]), (0, 0, 0))
    ) < 1e-6
    locked = core.constraints_of(sketch)[lock]
    centre_lock = tuple(locked["value"][0:3])
    rim_lock = tuple(locked["value"][3:6])
    assert max(
        abs(a - b) for a, b in zip(centre_lock, tuple(sketch.Points[centre]))
    ) < 1e-6, (centre_lock, tuple(sketch.Points[centre]))
    assert max(
        abs(a - b) for a, b in zip(rim_lock, tuple(sketch.Points[rim]))
    ) < 1e-6, (rim_lock, tuple(sketch.Points[rim]))
    App.closeDocument(document.Name)


def test_a_normal_angle_leaves_a_circles_radius_free():
    document = App.newDocument("sketch3d_circle_normal_radius")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (40, 0, 0))
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_constraint(
        sketch,
        {
            "type": "NormalAngleAxis",
            "refs": [circle],
            "kinds": ["Circle"],
            "axis": "X",
            "value": 60.0,
        },
    )
    assert core.solve(sketch)["ok"]
    assert abs(core.circle_radius(sketch, circle) - 40.0) < 1e-6

    # Pulling the rim out grows the circle: the normal angle holds the plane,
    # not the size, so the rim is free to set a new radius.
    centre_position = tuple(sketch.Points[centre])
    offset = geometry.sub(tuple(sketch.Points[rim]), centre_position)
    points = [App.Vector(*tuple(point)) for point in sketch.Points]
    points[rim] = App.Vector(*geometry.add(centre_position, geometry.scale(offset, 2.0)))
    sketch.Points = points
    report = core.solve(sketch)
    assert report["ok"], report
    assert abs(core.circle_radius(sketch, circle) - 80.0) < 1e-6
    normal = core.element_normal(sketch, "Circle", circle)
    assert abs(math.degrees(geometry.angle_between(normal, (1.0, 0.0, 0.0))) - 60.0) < 1e-6, normal
    assert max(
        abs(a - b) for a, b in zip(tuple(sketch.Points[centre]), centre_position)
    ) < 1e-6
    App.closeDocument(document.Name)


def test_normal_angles_with_no_common_plane_report_their_rows():
    document = App.newDocument("sketch3d_circle_normal_impossible")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (40, 0, 0))
    extra = core.add_point(sketch, (0, 40, 0))
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_on_circle(sketch, extra, circle)
    for axis in ("X", "Y", "Z"):
        core.add_constraint(
            sketch,
            {
                "type": "NormalAngleAxis",
                "refs": [circle],
                "kinds": ["Circle"],
                "axis": axis,
                "value": 60.0,
            },
        )
    report = core.solve(sketch)
    assert not report["ok"], report
    normal_rows = [
        number
        for number, constraint in enumerate(core.constraints_of(sketch))
        if constraint["type"] == "NormalAngleAxis"
    ]
    assert [index for index, _residual in report["problems"]] == normal_rows, report["problems"]
    assert "Cannot satisfy" in sketch.SolverMessage, sketch.SolverMessage
    # No normal meets all three cones, so the circle is not turned at all.
    assert abs(core.circle_radius(sketch, circle) - 40.0) < 1e-6
    normal = core.element_normal(sketch, "Circle", circle)
    assert abs(abs(normal[2]) - 1.0) < 1e-6, normal
    assert max(
        abs(a - b) for a, b in zip(tuple(sketch.Points[rim]), (40, 0, 0))
    ) < 1e-6
    App.closeDocument(document.Name)


def test_two_circles_hold_an_angle_between_their_plane_normals():
    document = App.newDocument("sketch3d_normal_element_circles")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (30, 0, 0), (40, 0, 0)):
        core.add_point(sketch, position)
    first = core.add_circle(sketch, 0, 1, (0, 0, 1))
    second = core.add_circle(sketch, 2, 3, (0, 0, 1))
    row = core.add_constraint(
        sketch,
        {
            "type": "NormalAngleElement",
            "refs": [first, second],
            "kinds": ["Circle", "Circle"],
            "value": 60.0,
            "label": "Angle",
        },
    )
    assert (
        core.constraint_text(core.constraints_of(sketch)[row], sketch)
        == "Angle C1 normal to C2 = 60°"
    )

    report = core.solve(sketch)
    assert report["ok"], report
    normal = core.element_normal(sketch, "Circle", first)
    reference = core.element_normal(sketch, "Circle", second)
    assert abs(
        math.degrees(geometry.angle_between(normal, reference)) - 60.0
    ) < 1e-6, (normal, reference)
    assert abs(abs(reference[2]) - 1.0) < 1e-6, reference
    assert abs(core.circle_radius(sketch, first) - 10.0) < 1e-6
    assert abs(core.circle_radius(sketch, second) - 10.0) < 1e-6
    assert max(
        abs(a - b) for a, b in zip(tuple(sketch.Points[0]), (0, 0, 0))
    ) < 1e-6
    assert max(
        abs(a - b) for a, b in zip(tuple(sketch.Points[2]), (30, 0, 0))
    ) < 1e-6
    rim_offset = geometry.sub(tuple(sketch.Points[1]), tuple(sketch.Points[0]))
    assert abs(geometry.dot(rim_offset, normal)) < 1e-6, (normal, rim_offset)
    assert abs(geometry.length(rim_offset) - 10.0) < 1e-6
    assert max(
        abs(a - b) for a, b in zip(tuple(sketch.Points[3]), (40, 0, 0))
    ) < 1e-6

    # The row edits like any other angle, and the reference stays put.
    assert core.set_constraint_value(sketch, row, 30.0)
    report = core.solve(sketch)
    assert report["ok"], report
    normal = core.element_normal(sketch, "Circle", first)
    reference = core.element_normal(sketch, "Circle", second)
    assert abs(
        math.degrees(geometry.angle_between(normal, reference)) - 30.0
    ) < 1e-6, (normal, reference)
    assert abs(core.circle_radius(sketch, first) - 10.0) < 1e-6
    assert max(
        abs(a - b) for a, b in zip(tuple(sketch.Points[2]), (30, 0, 0))
    ) < 1e-6
    App.closeDocument(document.Name)


def test_an_antiparallel_reference_is_the_same_cone():
    document = App.newDocument("sketch3d_normal_element_antiparallel")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (30, 0, 0), (40, 0, 0)):
        core.add_point(sketch, position)
    subject = core.add_circle(sketch, 0, 1, (0, 0, 1))
    reference = core.add_circle(sketch, 2, 3, (0, 0, -1))
    axis_row = {
        "type": "NormalAngleAxis",
        "refs": [subject],
        "kinds": ["Circle"],
        "axis": "Z",
        "value": 60.0,
        "label": "Angle",
    }
    element_row = {
        "type": "NormalAngleElement",
        "refs": [subject, reference],
        "kinds": ["Circle", "Circle"],
        "value": 120.0,
        "label": "Angle",
    }
    # 60 degrees from +Z is 120 degrees from -Z: the two rows describe one
    # cone, so the panel must accept them before either row is stored.
    assert (
        core.normal_angle_target(
            sketch, "Circle", subject, extra=element_row
        )
        is not None
    )
    core.add_constraint(sketch, axis_row)
    core.add_constraint(sketch, element_row)
    report = core.solve(sketch)
    assert report["ok"], report
    normal = core.element_normal(sketch, "Circle", subject)
    facing = core.element_normal(sketch, "Circle", reference)
    assert abs(
        math.degrees(geometry.angle_between(normal, (0.0, 0.0, 1.0))) - 60.0
    ) < 1e-6, normal
    assert abs(
        math.degrees(geometry.angle_between(normal, facing)) - 120.0
    ) < 1e-6, (normal, facing)
    assert abs(facing[2] + 1.0) < 1e-6, facing
    assert abs(core.circle_radius(sketch, subject) - 10.0) < 1e-6
    assert abs(core.circle_radius(sketch, reference) - 10.0) < 1e-6
    App.closeDocument(document.Name)


def test_an_antiparallel_reference_at_the_wrong_angle_is_refused():
    document = App.newDocument("sketch3d_normal_element_antiparallel_bad")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (30, 0, 0), (40, 0, 0)):
        core.add_point(sketch, position)
    subject = core.add_circle(sketch, 0, 1, (0, 0, 1))
    reference = core.add_circle(sketch, 2, 3, (0, 0, -1))
    core.add_constraint(
        sketch,
        {
            "type": "NormalAngleAxis",
            "refs": [subject],
            "kinds": ["Circle"],
            "axis": "Z",
            "value": 60.0,
            "label": "Angle",
        },
    )
    element_row = {
        "type": "NormalAngleElement",
        "refs": [subject, reference],
        "kinds": ["Circle", "Circle"],
        "value": 60.0,
        "label": "Angle",
    }
    # 60 degrees from +Z is 120 degrees from -Z, so this row cannot hold.
    assert (
        core.normal_angle_target(
            sketch, "Circle", subject, extra=element_row
        )
        is None
    )
    row = core.add_constraint(sketch, element_row)
    report = core.solve(sketch)
    assert not report["ok"], report
    assert row in [index for index, _residual in report["problems"]], report
    App.closeDocument(document.Name)


def test_two_arcs_hold_an_angle_between_their_plane_normals():
    document = App.newDocument("sketch3d_normal_element_arcs")
    sketch = core.create(document)
    for start in (0, 30):
        core.add_point(sketch, (start, 0, 0))
        core.add_point(sketch, (start + 10, 10, 0))
        core.add_point(sketch, (start + 20, 0, 0))
        core.add_arc(sketch, 3 * (start // 30), 3 * (start // 30) + 1, 3 * (start // 30) + 2)
    before = [
        geometry.circle_through(*[tuple(sketch.Points[index]) for index in triple])
        for triple in core.arcs(sketch)
    ]
    row = core.add_constraint(
        sketch,
        {
            "type": "NormalAngleElement",
            "refs": [0, 1],
            "kinds": ["Arc", "Arc"],
            "value": 60.0,
            "label": "Angle",
        },
    )
    assert (
        core.constraint_text(core.constraints_of(sketch)[row], sketch)
        == "Angle A1 normal to A2 = 60°"
    )
    report = core.solve(sketch)
    assert report["ok"], report
    normal = core.element_normal(sketch, "Arc", 0)
    reference = core.element_normal(sketch, "Arc", 1)
    assert normal is not None and reference is not None
    assert abs(
        math.degrees(geometry.angle_between(normal, reference)) - 60.0
    ) < 1e-5, (normal, reference)
    assert abs(core.element_radius(sketch, "Arc", 0) - 10.0) < 1e-5
    assert abs(core.element_radius(sketch, "Arc", 1) - 10.0) < 1e-5
    for index, triple in enumerate(core.arcs(sketch)):
        after = geometry.circle_through(
            *[tuple(sketch.Points[point]) for point in triple]
        )
        assert after is not None
        assert (
            geometry.length(geometry.sub(after[0], before[index][0])) < 1e-6
        ), (after, before[index])
    App.closeDocument(document.Name)


def test_a_chain_of_element_normals_settles_from_the_far_end():
    document = App.newDocument("sketch3d_normal_element_chain")
    sketch = core.create(document)
    for index in range(3):
        core.add_point(sketch, (30 * index, 0, 0))
        core.add_point(sketch, (30 * index + 10, 0, 0))
        core.add_circle(sketch, 2 * index, 2 * index + 1, (0, 0, 1))
    core.add_constraint(
        sketch,
        {
            "type": "NormalAngleAxis",
            "refs": [2],
            "kinds": ["Circle"],
            "axis": "X",
            "value": 60.0,
            "label": "Angle",
        },
    )
    core.add_constraint(
        sketch,
        {
            "type": "NormalAngleElement",
            "refs": [1, 2],
            "kinds": ["Circle", "Circle"],
            "value": 30.0,
            "label": "Angle",
        },
    )
    core.add_constraint(
        sketch,
        {
            "type": "NormalAngleElement",
            "refs": [0, 1],
            "kinds": ["Circle", "Circle"],
            "value": 20.0,
            "label": "Angle",
        },
    )
    report = core.solve(sketch)
    assert report["ok"], report
    normals = [
        core.element_normal(sketch, "Circle", index) for index in range(3)
    ]
    assert abs(
        math.degrees(geometry.angle_between(normals[0], normals[1])) - 20.0
    ) < 1e-6
    assert abs(
        math.degrees(geometry.angle_between(normals[1], normals[2])) - 30.0
    ) < 1e-6
    assert abs(
        math.degrees(geometry.angle_between(normals[2], (1.0, 0.0, 0.0)))
        - 60.0
    ) < 1e-6
    App.closeDocument(document.Name)


def test_a_normal_element_angle_goes_with_either_element():
    document = App.newDocument("sketch3d_normal_element_delete")
    sketch = core.create(document)
    for index in range(3):
        core.add_point(sketch, (30 * index, 0, 0))
        core.add_point(sketch, (30 * index + 10, 0, 0))
        core.add_circle(sketch, 2 * index, 2 * index + 1, (0, 0, 1))
    core.add_constraint(
        sketch,
        {
            "type": "NormalAngleElement",
            "refs": [1, 2],
            "kinds": ["Circle", "Circle"],
            "value": 45.0,
            "label": "Angle",
        },
    )
    core.delete_circle(sketch, 0)
    rows = [
        row
        for row in core.constraints_of(sketch)
        if row.get("type") == "NormalAngleElement"
    ]
    assert len(rows) == 1, rows
    assert rows[0]["refs"] == [0, 1], rows[0]
    assert rows[0]["kinds"] == ["Circle", "Circle"], rows[0]

    # The second element is the reference; deleting it takes the row too.
    core.delete_circle(sketch, 1)
    assert not [
        row
        for row in core.constraints_of(sketch)
        if row.get("type") == "NormalAngleElement"
    ]
    App.closeDocument(document.Name)


def test_an_arc_with_no_plane_cannot_be_a_normal_reference():
    document = App.newDocument("sketch3d_normal_element_flat_ref")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 0, 0))
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    for position in ((30, 0, 0), (40, 0, 0), (50, 0, 0)):
        core.add_point(sketch, position)
    core.add_arc(sketch, 2, 3, 4)
    row = core.add_constraint(
        sketch,
        {
            "type": "NormalAngleElement",
            "refs": [0, 0],
            "kinds": ["Circle", "Arc"],
            "value": 60.0,
            "label": "Angle",
        },
    )
    report = core.solve(sketch)
    assert not report["ok"], report
    assert row in [index for index, _residual in report["problems"]], report
    assert row in report["broken"], report
    assert "no plane normal" in sketch.SolverMessage, sketch.SolverMessage
    App.closeDocument(document.Name)


def test_a_turned_circle_normal_survives_save_and_reload():
    document = App.newDocument("sketch3d_normal_angle_save")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (10, 0, 0))
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_constraint(
        sketch,
        {
            "type": "NormalAngleAxis",
            "refs": [circle],
            "kinds": ["Circle"],
            "axis": "X",
            "value": 60.0,
        },
    )
    assert core.solve(sketch)["ok"]

    path = os.path.join(tempfile.gettempdir(), "sketch3d_normal_angle.FCStd")
    if os.path.exists(path):
        os.remove(path)
    document.saveAs(path)
    App.closeDocument(document.Name)

    reopened = App.openDocument(path)
    restored = reopened.getObject("Sketch3D")
    assert restored is not None
    rows = [
        row
        for row in core.constraints_of(restored)
        if row.get("type") == "NormalAngleAxis"
    ]
    assert len(rows) == 1, rows
    assert rows[0]["kinds"] == ["Circle"], rows[0]
    assert abs(float(rows[0]["value"]) - 60.0) < 1e-9, rows[0]
    normal = core.element_normal(restored, "Circle", 0)
    assert abs(
        math.degrees(geometry.angle_between(normal, (1.0, 0.0, 0.0))) - 60.0
    ) < 1e-6, normal
    assert abs(core.circle_radius(restored, 0) - 10.0) < 1e-6
    assert max(
        abs(a - b) for a, b in zip(tuple(restored.Points[0]), (0, 0, 0))
    ) < 1e-6
    assert (
        core.constraint_text(rows[0], restored)
        == "Angle C1 normal to the X axis = 60°"
    )

    App.closeDocument(reopened.Name)
    os.remove(path)


def test_a_normal_element_angle_survives_save_and_reload():
    document = App.newDocument("sketch3d_normal_element_save")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (30, 0, 0), (40, 0, 0)):
        core.add_point(sketch, position)
    first = core.add_circle(sketch, 0, 1, (0, 0, 1))
    second = core.add_circle(sketch, 2, 3, (0, 0, 1))
    core.add_constraint(
        sketch,
        {
            "type": "NormalAngleElement",
            "refs": [first, second],
            "kinds": ["Circle", "Circle"],
            "value": 60.0,
            "label": "Angle",
        },
    )
    assert core.solve(sketch)["ok"]

    path = os.path.join(tempfile.gettempdir(), "sketch3d_normal_element.FCStd")
    if os.path.exists(path):
        os.remove(path)
    document.saveAs(path)
    App.closeDocument(document.Name)

    reopened = App.openDocument(path)
    restored = reopened.getObject("Sketch3D")
    assert restored is not None
    rows = [
        row
        for row in core.constraints_of(restored)
        if row.get("type") == "NormalAngleElement"
    ]
    assert len(rows) == 1, rows
    assert rows[0]["refs"] == [0, 1], rows[0]
    assert rows[0]["kinds"] == ["Circle", "Circle"], rows[0]
    assert abs(float(rows[0]["value"]) - 60.0) < 1e-9, rows[0]
    assert (
        core.constraint_text(rows[0], restored)
        == "Angle C1 normal to C2 = 60°"
    )
    normal = core.element_normal(restored, "Circle", 0)
    reference = core.element_normal(restored, "Circle", 1)
    assert abs(
        math.degrees(geometry.angle_between(normal, reference)) - 60.0
    ) < 1e-6, (normal, reference)
    assert abs(core.circle_radius(restored, 0) - 10.0) < 1e-6

    App.closeDocument(reopened.Name)
    os.remove(path)


def test_an_arc_normal_is_angled_to_an_axis():
    document = App.newDocument("sketch3d_arc_normal_angle")
    sketch = core.create(document)
    core.add_point(sketch, (0, 0, 0))
    core.add_point(sketch, (10, 10, 0))
    core.add_point(sketch, (20, 0, 0))
    arc = core.add_arc(sketch, 0, 1, 2)
    before = geometry.circle_through(
        *[tuple(sketch.Points[index]) for index in (0, 1, 2)]
    )
    assert before is not None
    row = core.add_constraint(
        sketch,
        {
            "type": "NormalAngleAxis",
            "refs": [arc],
            "kinds": ["Arc"],
            "axis": "X",
            "value": 60.0,
        },
    )
    assert (
        core.constraint_text(core.constraints_of(sketch)[row], sketch)
        == "Angle A1 normal to the X axis = 60°"
    )
    report = core.solve(sketch)
    assert report["ok"], report
    normal = core.element_normal(sketch, "Arc", arc)
    assert normal is not None
    assert abs(math.degrees(geometry.angle_between(normal, (1.0, 0.0, 0.0))) - 60.0) < 1e-5, normal
    after = geometry.circle_through(
        *[tuple(sketch.Points[index]) for index in (0, 1, 2)]
    )
    assert after is not None
    assert (
        geometry.length(geometry.sub(after[0], before[0])) < 1e-6
    ), (after, before)
    assert abs(after[1] - before[1]) < 1e-6, (after, before)
    App.closeDocument(document.Name)


def test_a_normal_angle_goes_with_its_circle():
    document = App.newDocument("sketch3d_normal_angle_delete")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (30, 0, 0), (40, 0, 0)):
        core.add_point(sketch, position)
    core.add_circle(sketch, 0, 1, (0, 0, 1))
    core.add_circle(sketch, 2, 3, (0, 0, 1))
    core.add_constraint(
        sketch,
        {
            "type": "NormalAngleAxis",
            "refs": [1],
            "kinds": ["Circle"],
            "axis": "Y",
            "value": 45.0,
        },
    )
    core.delete_circle(sketch, 0)
    rows = [
        row
        for row in core.constraints_of(sketch)
        if row.get("type") == "NormalAngleAxis"
    ]
    assert len(rows) == 1, rows
    assert rows[0]["refs"] == [0], rows[0]
    assert rows[0]["kinds"] == ["Circle"], rows[0]

    core.delete_circle(sketch, 0)
    assert [
        row
        for row in core.constraints_of(sketch)
        if row.get("type") == "NormalAngleAxis"
    ] == []
    App.closeDocument(document.Name)


def test_an_arc_with_no_plane_reports_its_normal_angle():
    document = App.newDocument("sketch3d_arc_normal_broken")
    sketch = core.create(document)
    for position in ((0, 0, 0), (10, 0, 0), (20, 0, 0)):
        core.add_point(sketch, position)
    core.add_arc(sketch, 0, 1, 2)
    core.add_constraint(
        sketch,
        {
            "type": "NormalAngleAxis",
            "refs": [0],
            "kinds": ["Arc"],
            "axis": "X",
            "value": 30.0,
        },
    )
    report = core.solve(sketch)
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]
    assert "no plane normal" in sketch.SolverMessage, sketch.SolverMessage
    App.closeDocument(document.Name)


def test_deleting_a_circle_point_drops_its_on_circle_rows():
    document = App.newDocument("sketch3d_on_circle_owner_delete")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    rim = core.add_point(sketch, (10, 0, 0))
    extra = core.add_point(sketch, (0, 10, 0))
    other = core.add_point(sketch, (-10, 0, 0))
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_on_circle(sketch, extra, circle)
    core.add_on_circle(sketch, other, circle)
    assert len(core.constraints_of(sketch)) == 2

    # A circle goes with any of its own points, and its rows go with it.
    core.delete_point(sketch, centre)
    assert core.circles(sketch) == [], core.circles(sketch)
    assert core.constraints_of(sketch) == [], core.constraints_of(sketch)
    App.closeDocument(document.Name)


def test_filleting_a_corner_drops_the_on_circle_row_for_that_point():
    document = App.newDocument("sketch3d_on_circle_fillet")
    sketch = core.create(document)
    a = core.add_point(sketch, (0, 0, 0))
    corner = core.add_point(sketch, (10, 0, 0))
    b = core.add_point(sketch, (10, 10, 0))
    core.add_segment(sketch, a, corner)
    core.add_segment(sketch, corner, b)
    centre = core.add_point(sketch, (30, 0, 0))
    rim = core.add_point(sketch, (40, 0, 0))
    extra = core.add_point(sketch, (30, 10, 0))
    circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
    core.add_on_circle(sketch, extra, circle)
    # A row can name any point; this one names the corner, which the fillet
    # removes.  It goes with the corner; the row for the extra point stays and
    # follows both points down a place.
    core.add_on_circle(sketch, corner, circle)

    ok, message = core.fillet_corner(sketch, 0, 1, 2.0, keep_corner=False)
    assert ok, message
    assert core.circles(sketch) != [], core.circles(sketch)
    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows] == [
        "OnCircle",
        "Radius",
        "Tangent",
        "Tangent",
        "ArcMid",
    ], rows
    assert rows[0]["refs"] == [4, 0], rows[0]
    assert [row["refs"] for row in rows[2:4]] == [[0, 0], [1, 0]], rows[2:4]
    assert rows[4]["refs"] == [0], rows[4]
    assert core.circle_points(sketch, 0) == [4], core.circle_points(sketch, 0)
    App.closeDocument(document.Name)


def test_a_circle_is_drawn_as_a_closed_loop():
    builder = nodes.SketchNodes()
    builder.update(
        points=[(0, 0, 0), (10, 0, 0)],
        segments=[],
        circles=[((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 10.0)],
        editing=True,
    )
    coordinates = collect_coordinates(builder.geometry_root)
    # Coin keeps coordinates as 32-bit floats, so the comparison is loose.
    ring = [
        point
        for point in coordinates
        if abs(point[0] ** 2 + point[1] ** 2 - 100.0) < 1e-4 and abs(point[2]) < 1e-6
    ]
    assert len(ring) >= 90, len(ring)
    assert max(abs(a - b) for a, b in zip(ring[0], ring[-1])) < 1e-4, ring[-1]

    # Selected, the same curve goes in the highlight layer.
    builder.update(
        points=[(0, 0, 0), (10, 0, 0)],
        segments=[],
        circles=[((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 10.0)],
        selected_circles=[0],
        editing=True,
    )
    highlight = collect_coordinates(builder.highlight_root)
    assert len(highlight) >= 90, len(highlight)
    assert close_color(collect_colors(builder.highlight_root)[0], nodes.COLORS["highlight"])

    # Construction: blue and dashed, and gone outside the panel.
    builder.update(
        points=[(0, 0, 0), (10, 0, 0)],
        segments=[],
        circles=[((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 10.0)],
        construction_circles=[True],
        editing=True,
    )
    colours = collect_colors(builder.geometry_root)
    assert any(close_color(colour, nodes.CONSTRUCTION_COLOR) for colour in colours), colours
    assert collect_patterns(builder.geometry_root) == [0x3333], collect_patterns(
        builder.geometry_root
    )
    builder.update(
        points=[(0, 0, 0), (10, 0, 0)],
        segments=[],
        circles=[((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 10.0)],
        construction_circles=[True],
        editing=False,
    )
    assert collect_coordinates(builder.geometry_root) == [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0)], (
        collect_coordinates(builder.geometry_root)
    )


def test_named_constraints_and_expressions_drive_geometry():
    """A named dimension can drive another one, and errors are refused."""
    document = App.newDocument("named_expressions")
    sketch = core.create(document)
    a = core.add_point(sketch, (0, 0, 0))
    b = core.add_point(sketch, (10, 0, 0))
    c = core.add_point(sketch, (20, 0, 0))
    core.add_segment(sketch, a, b)
    core.add_segment(sketch, b, c)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [a], "value": [0.0, 0.0, 0.0]}
    )
    width = core.add_constraint(
        sketch, {"type": "Distance", "refs": [a, b], "value": 10.0}
    )
    double = core.add_constraint(
        sketch, {"type": "Distance", "refs": [b, c], "value": 20.0}
    )
    assert core.set_constraint_name(sketch, width, "Width")
    assert core.set_constraint_name(sketch, double, "Double")
    assert core.set_constraint_expression(sketch, double, "Constraints.Width * 2")
    core.solve(sketch, recompute=True)

    rows = core.constraints_of(sketch)
    assert rows[double]["value"] == 20.0, rows[double]
    assert rows[double]["expression"] == "Constraints.Width * 2", rows[double]
    assert rows[double]["expression_property"] in sketch.PropertiesList
    assert "Width" in core.constraint_text(rows[width], sketch)
    assert "Double" in core.constraint_text(rows[double], sketch)
    assert "(fx)" in core.constraint_text(rows[double], sketch)
    assert abs(sketch.Constraints.Width.Value - 10.0) < 1e-9
    assert abs(sketch.evalExpression("Constraints.Width * 2").Value - 20.0) < 1e-9
    length = (App.Vector(*sketch.Points[c]) - App.Vector(*sketch.Points[b])).Length
    assert abs(length - 20.0) < 1e-6, length

    # Changing the named source updates the expression row and the geometry.
    assert core.set_constraint_value(sketch, width, 15.0)
    core.solve(sketch, recompute=True)
    rows = core.constraints_of(sketch)
    assert rows[double]["value"] == 30.0, rows[double]
    length = (App.Vector(*sketch.Points[c]) - App.Vector(*sketch.Points[b])).Length
    assert abs(length - 30.0) < 1e-6, length

    # Renaming the source rewrites the expressions that use it.
    assert core.set_constraint_name(sketch, width, "Base")
    rows = core.constraints_of(sketch)
    assert rows[double]["expression"] == "Constraints.Base * 2", rows[double]
    assert any(
        path.lstrip(".") == rows[double]["expression_property"]
        and "Base" in expression
        for path, expression in sketch.ExpressionEngine
    ), sketch.ExpressionEngine

    # A self reference, a loop, a wrong unit, a syntax error and a missing name
    # are all refused without changing the stored expression.
    for bad in (
        "Constraints.Double * 2",
        "30 deg",
        "2 * * 3",
        "Constraints.Nope * 2",
    ):
        try:
            core.set_constraint_expression(sketch, double, bad)
        except ValueError:
            continue
        raise AssertionError("accepted bad expression {!r}".format(bad))
    try:
        core.set_constraint_expression(sketch, width, "Constraints.Double / 2")
    except ValueError as error:
        assert "loop" in str(error).lower(), str(error)
    else:
        raise AssertionError("accepted a loop between two constraints")
    assert core.constraints_of(sketch)[double]["expression"] == "Constraints.Base * 2"

    # A non-valued named constraint has no number to use in an expression.
    assert core.set_constraint_name(sketch, 0, "Locked")
    try:
        core.set_constraint_expression(sketch, double, "Constraints.Locked * 2")
    except ValueError as error:
        assert "no value" in str(error).lower(), str(error)
    else:
        raise AssertionError("accepted a non-valued constraint in an expression")

    # Clearing and deleting release the hidden expression property.
    prop = core.constraints_of(sketch)[double]["expression_property"]
    assert core.clear_constraint_expression(sketch, double)
    assert prop not in sketch.PropertiesList
    assert "expression" not in core.constraints_of(sketch)[double]
    assert core.set_constraint_expression(sketch, double, "Constraints.Base * 2")
    prop = core.constraints_of(sketch)[double]["expression_property"]
    assert core.remove_constraint(sketch, double)
    assert prop not in sketch.PropertiesList
    try:
        core.add_constraint(
            sketch,
            {"type": "Distance", "refs": [a, b], "value": 1.0, "name": "Base"},
        )
    except ValueError:
        pass
    else:
        raise AssertionError("accepted a duplicate constraint name")
    try:
        core.add_constraint(
            sketch,
            {
                "type": "Lock",
                "refs": [b],
                "value": [0.0, 0.0, 0.0],
                "expression": "1 mm",
            },
        )
    except ValueError:
        pass
    else:
        raise AssertionError("accepted an expression on a non-valued constraint")
    App.closeDocument(document.Name)


def test_expressions_follow_spreadsheet_varset_and_other_objects():
    """Spreadsheet aliases, VarSet properties and other objects handshake."""
    document = App.newDocument("global_expressions")
    sketch = core.create(document)
    a = core.add_point(sketch, (0, 0, 0))
    b = core.add_point(sketch, (10, 0, 0))
    c = core.add_point(sketch, (20, 0, 0))
    core.add_segment(sketch, a, b)
    core.add_segment(sketch, b, c)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [a], "value": [0.0, 0.0, 0.0]}
    )
    width = core.add_constraint(
        sketch, {"type": "Distance", "refs": [a, b], "value": 10.0}
    )
    double = core.add_constraint(
        sketch, {"type": "Distance", "refs": [b, c], "value": 20.0}
    )
    assert core.set_constraint_name(sketch, width, "Width")
    assert core.set_constraint_name(sketch, double, "Double")

    sheet = document.addObject("Spreadsheet::Sheet", "Sheet")
    sheet.set("A1", "20 mm")
    sheet.setAlias("A1", "width")
    report = document.addObject("Spreadsheet::Sheet", "Report")
    report.set("B1", "=" + sketch.Name + ".Constraints.Width * 2")
    document.recompute()
    assert abs(report.get("B1").Value - 20.0) < 1e-9, report.get("B1")

    assert core.set_constraint_expression(sketch, double, "Sheet.width")
    core.solve(sketch, recompute=True)
    assert abs(core.constraints_of(sketch)[double]["value"] - 20.0) < 1e-9
    sheet.set("A1", "35 mm")
    document.recompute()
    assert abs(core.constraints_of(sketch)[double]["value"] - 35.0) < 1e-9
    length = (App.Vector(*sketch.Points[c]) - App.Vector(*sketch.Points[b])).Length
    assert abs(length - 35.0) < 1e-6, length

    # A spreadsheet cell follows a named constraint of the sketch.
    assert core.set_constraint_value(sketch, width, 15.0)
    core.solve(sketch, recompute=True)
    document.recompute()
    assert abs(report.get("B1").Value - 30.0) < 1e-9, report.get("B1")

    # An App::VarSet property drives the sketch the same way.
    variables = document.addObject("App::VarSet", "Vars")
    variables.addProperty("App::PropertyLength", "width", "Vars", "width")
    variables.width = 12.0
    document.recompute()
    assert core.set_constraint_expression(sketch, double, "Vars.width")
    core.solve(sketch, recompute=True)
    assert abs(core.constraints_of(sketch)[double]["value"] - 12.0) < 1e-9
    variables.width = 18.0
    document.recompute()
    assert abs(core.constraints_of(sketch)[double]["value"] - 18.0) < 1e-9

    # Another object can use the named expression-driven constraint.
    box = document.addObject("Part::Box", "Box")
    box.setExpression("Length", sketch.Name + ".Constraints.Double * 2")
    document.recompute()
    assert abs(box.Length.Value - 36.0) < 1e-6, box.Length
    variables.width = 25.0
    document.recompute()
    assert abs(core.constraints_of(sketch)[double]["value"] - 25.0) < 1e-9
    assert abs(box.Length.Value - 50.0) < 1e-6, box.Length

    # Names, expressions and the handshake survive a save and reload.
    path = os.path.join(tempfile.gettempdir(), "sketch3d_global_expressions.FCStd")
    if os.path.exists(path):
        os.remove(path)
    document.saveAs(path)
    App.closeDocument(document.Name)
    reopened = App.openDocument(path)
    try:
        reloaded = reopened.getObject("Sketch3D")
        assert abs(reloaded.Constraints.Width.Value - 15.0) < 1e-9
        rows = core.constraints_of(reloaded)
        assert rows[double]["name"] == "Double", rows[double]
        assert rows[double]["expression"] == "Vars.width", rows[double]
        assert abs(rows[double]["value"] - 25.0) < 1e-9, rows[double]
        reloaded_vars = reopened.getObject("Vars")
        reloaded_vars.width = 40.0
        reopened.recompute()
        rows = core.constraints_of(reloaded)
        assert abs(rows[double]["value"] - 40.0) < 1e-9, rows[double]
        length = (
            App.Vector(*reloaded.Points[c]) - App.Vector(*reloaded.Points[b])
        ).Length
        assert abs(length - 40.0) < 1e-6, length
        reloaded_box = reopened.getObject("Box")
        assert abs(reloaded_box.Length.Value - 80.0) < 1e-6, reloaded_box.Length
    finally:
        App.closeDocument(reopened.Name)
        if os.path.exists(path):
            os.remove(path)


def test_renaming_a_named_constraint_rewrites_external_expressions():
    """Renaming a named dimension keeps Box, Sheet, VarSet and other sketches."""
    document = App.newDocument("rename_external_expressions")
    sketch = core.create(document)
    sketch.Label = "My Sketch"
    a = core.add_point(sketch, (0, 0, 0))
    b = core.add_point(sketch, (10, 0, 0))
    c = core.add_point(sketch, (20, 0, 0))
    core.add_segment(sketch, a, b)
    core.add_segment(sketch, b, c)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [a], "value": [0.0, 0.0, 0.0]}
    )
    width = core.add_constraint(
        sketch, {"type": "Distance", "refs": [a, b], "value": 10.0}
    )
    double = core.add_constraint(
        sketch, {"type": "Distance", "refs": [b, c], "value": 20.0}
    )
    assert core.set_constraint_name(sketch, width, "Width")
    assert core.set_constraint_name(sketch, double, "Double")
    assert core.set_constraint_expression(sketch, double, "Constraints.Width * 2")

    box = document.addObject("Part::Box", "Box")
    box.setExpression("Length", sketch.Name + ".Constraints.Width * 2")
    box2 = document.addObject("Part::Box", "Box2")
    box2.setExpression(
        "Length", "<<{}>>.Constraints.Width + 1 mm".format(sketch.Label)
    )
    report = document.addObject("Spreadsheet::Sheet", "Report")
    report.set("B1", "=" + sketch.Name + ".Constraints.Width * 3")
    variables = document.addObject("App::VarSet", "Vars")
    variables.addProperty("App::PropertyLength", "total", "Vars", "total")
    variables.setExpression("total", sketch.Name + ".Constraints.Width * 4")

    other = core.create(document, name="OtherSketch")
    oa = core.add_point(other, (0, 0, 0))
    ob = core.add_point(other, (5, 0, 0))
    core.add_segment(other, oa, ob)
    core.add_constraint(
        other, {"type": "Lock", "refs": [oa], "value": [0.0, 0.0, 0.0]}
    )
    other_index = core.add_constraint(
        other, {"type": "Distance", "refs": [oa, ob], "value": 20.0}
    )
    assert core.set_constraint_expression(
        other, other_index, sketch.Name + ".Constraints.Width * 2"
    )
    document.recompute()
    assert abs(box.Length.Value - 20.0) < 1e-6, box.Length
    assert abs(box2.Length.Value - 11.0) < 1e-6, box2.Length
    assert abs(report.get("B1").Value - 30.0) < 1e-9, report.get("B1")
    assert abs(variables.total.Value - 40.0) < 1e-6, variables.total
    assert abs(core.constraints_of(other)[other_index]["value"] - 20.0) < 1e-9

    # Renaming the source rewrites every external reference, not only the
    # expressions inside the sketch itself.
    assert core.set_constraint_name(sketch, width, "Base")
    document.recompute()
    assert core.constraints_of(sketch)[double]["expression"] == "Constraints.Base * 2"
    assert "Base" in dict(box.ExpressionEngine)["Length"], box.ExpressionEngine
    assert "Base" in dict(box2.ExpressionEngine)["Length"], box2.ExpressionEngine
    assert "Base" in report.getContents("B1"), report.getContents("B1")
    assert "Base" in dict(variables.ExpressionEngine)["total"], variables.ExpressionEngine
    assert (
        core.constraints_of(other)[other_index]["expression"]
        == sketch.Name + ".Constraints.Base * 2"
    ), core.constraints_of(other)[other_index]
    assert abs(box.Length.Value - 20.0) < 1e-6, box.Length
    assert abs(box2.Length.Value - 11.0) < 1e-6, box2.Length
    assert abs(report.get("B1").Value - 30.0) < 1e-9, report.get("B1")
    assert abs(variables.total.Value - 40.0) < 1e-6, variables.total
    assert abs(core.constraints_of(other)[other_index]["value"] - 20.0) < 1e-9

    # A name that an expression still uses cannot be cleared.
    try:
        core.set_constraint_name(sketch, width, "")
    except ValueError as error:
        assert "use it" in str(error).lower(), str(error)
    else:
        raise AssertionError("cleared a name that expressions still use")
    assert core.constraints_of(sketch)[width]["name"] == "Base"
    assert core.constraints_of(sketch)[double]["expression"] == "Constraints.Base * 2"

    # Renaming again rewrites the label form too.
    assert core.set_constraint_name(sketch, width, "Size")
    document.recompute()
    assert "Size" in dict(box2.ExpressionEngine)["Length"], box2.ExpressionEngine
    assert "<<{}>>.Constraints.Size".format(sketch.Label) in dict(
        box2.ExpressionEngine
    )["Length"]
    assert abs(box2.Length.Value - 11.0) < 1e-6, box2.Length

    # A name no expression uses can still be cleared.
    d = core.add_point(sketch, (0, 10, 0))
    free = core.add_constraint(
        sketch, {"type": "Distance", "refs": [a, d], "value": 10.0}
    )
    assert core.set_constraint_name(sketch, free, "Free")
    assert core.set_constraint_name(sketch, free, "")
    assert "name" not in core.constraints_of(sketch)[free]
    App.closeDocument(document.Name)


def test_a_named_expression_survives_deleting_an_unused_point():
    """Remapping geometry keeps the name, expression and hidden property."""
    document = App.newDocument("expression_remap")
    sketch = core.create(document)
    unused = core.add_point(sketch, (-10, 0, 0))
    a = core.add_point(sketch, (0, 0, 0))
    b = core.add_point(sketch, (10, 0, 0))
    core.add_segment(sketch, a, b)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [a], "value": [0.0, 0.0, 0.0]}
    )
    index = core.add_constraint(
        sketch, {"type": "Distance", "refs": [a, b], "value": 10.0}
    )
    assert core.set_constraint_name(sketch, index, "Width")
    assert core.set_constraint_expression(sketch, index, "2 * 5 mm")
    prop = core.constraints_of(sketch)[index]["expression_property"]
    assert core.delete_point(sketch, unused)
    rows = core.constraints_of(sketch)
    assert rows[index]["name"] == "Width", rows[index]
    assert rows[index]["expression"] == "2 * 5 mm", rows[index]
    assert rows[index]["expression_property"] == prop, rows[index]
    assert prop in sketch.PropertiesList
    assert rows[index]["refs"] == [0, 1], rows[index]
    core.solve(sketch, recompute=True)
    assert abs(rows[index]["value"] - 10.0) < 1e-9
    App.closeDocument(document.Name)


def test_helix_expressions_follow_sheets_varsets_and_named_constraints():
    """Pitch and radii accept expressions from the document and the sketch."""
    document = App.newDocument("helix_expressions")
    sheet = document.addObject("Spreadsheet::Sheet", "Sheet")
    sheet.set("A1", "20 mm")
    sheet.setAlias("A1", "pitch")
    sheet.set("A2", "8 mm")
    sheet.setAlias("A2", "r0")
    variables = document.addObject("App::VarSet", "Vars")
    variables.addProperty("App::PropertyLength", "r1", "Vars", "r1")
    variables.r1 = 8.0
    document.recompute()

    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [first], "value": [0.0, 0.0, 0.0]}
    )
    width = core.add_constraint(
        sketch, {"type": "Distance", "refs": [first, second], "value": 100.0}
    )
    assert core.set_constraint_name(sketch, width, "Width")

    # Bad expressions are refused before any helper geometry is added.
    bad_index, bad_message = core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "pitch_mode": "Average",
            "start_radius": 8.0,
            "end_radius": 8.0,
            "start_condition": "Free",
            "end_condition": "Free",
            "expressions": {"pitch": "30 deg"},
        },
    )
    assert bad_index is None and "length" in bad_message.lower(), bad_message
    assert core.helices(sketch) == [] and len(sketch.Points) == 2

    index, message = core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "pitch_mode": "Average",
            "start_radius": 8.0,
            "end_radius": 8.0,
            "start_condition": "Free",
            "end_condition": "Free",
            "expressions": {
                "pitch": "Sheet.pitch",
                "start_radius": "Sheet.r0",
                "end_radius": "Vars.r1",
            },
        },
    )
    assert index == 0 and message == "", (index, message)
    core.solve(sketch, recompute=True)
    params = core.helix_parameters(sketch, 0)
    assert abs(params["pitch"] - 20.0) < 1e-6, params
    assert abs(params["start_radius"] - 8.0) < 1e-6, params
    assert abs(params["end_radius"] - 8.0) < 1e-6, params
    assert params["expressions"] == {
        "pitch": "Sheet.pitch",
        "start_radius": "Sheet.r0",
        "end_radius": "Vars.r1",
    }, params
    entry = core.helices(sketch)[0]
    props = entry["expression_properties"]
    assert set(props) == {"pitch", "start_radius", "end_radius"}, props
    engine = dict(sketch.ExpressionEngine)
    for field, expression in entry["expressions"].items():
        assert props[field] in sketch.PropertiesList, props
        assert engine.get(props[field]) == expression, engine

    # Spreadsheet aliases and VarSet properties drive geometry on recompute.
    sheet.set("A1", "25 mm")
    sheet.set("A2", "6 mm")
    variables.r1 = 12.0
    document.recompute()
    params = core.helix_parameters(sketch, 0)
    assert abs(params["pitch"] - 25.0) < 1e-6, params
    assert abs(params["start_radius"] - 6.0) < 1e-6, params
    assert abs(params["end_radius"] - 12.0) < 1e-6, params
    entry = core.helices(sketch)[0]
    start_offset = App.Vector(*sketch.Points[entry["start_point"]]) - App.Vector(
        *sketch.Points[first]
    )
    end_offset = App.Vector(*sketch.Points[entry["end_point"]]) - App.Vector(
        *sketch.Points[second]
    )
    assert abs(start_offset.Length - 6.0) < 1e-6, start_offset
    assert abs(end_offset.Length - 12.0) < 1e-6, end_offset

    # A named constraint of the same sketch drives a radius too.
    assert core.set_helix_expression(
        sketch, 0, "end_radius", "Constraints.Width / 10"
    )
    core.solve(sketch, recompute=True)
    params = core.helix_parameters(sketch, 0)
    assert abs(params["end_radius"] - 10.0) < 1e-6, params
    assert core.set_constraint_value(sketch, width, 120.0)
    core.solve(sketch, recompute=True)
    params = core.helix_parameters(sketch, 0)
    assert abs(params["pitch"] - 25.0) < 1e-6, params
    assert abs(params["end_radius"] - 12.0) < 1e-6, params

    # Clearing one expression keeps its value and releases its property.
    pitch_prop = core.helices(sketch)[0]["expression_properties"]["pitch"]
    assert core.clear_helix_expression(sketch, 0, "pitch")
    assert pitch_prop not in sketch.PropertiesList
    entry = core.helices(sketch)[0]
    assert "pitch" not in entry.get("expressions", {}), entry
    assert "pitch" not in entry.get("expression_properties", {}), entry
    assert abs(core.helix_parameters(sketch, 0)["pitch"] - 25.0) < 1e-6

    for field, bad in (
        ("pitch", "30 deg"),
        ("pitch", "2 * * 3"),
        ("pitch", "Sheet.nope"),
        ("pitch", "0 mm"),
        ("start_radius", "-1 mm"),
        ("end_radius", "2000000000 mm"),
    ):
        try:
            core.set_helix_expression(sketch, 0, field, bad)
        except ValueError:
            continue
        raise AssertionError("accepted bad helix expression {!r}".format(bad))
    assert "pitch" not in core.helices(sketch)[0].get("expressions", {})
    assert core.helices(sketch)[0]["expressions"]["start_radius"] == "Sheet.r0"

    # Expressions survive save and reload and still follow their sources.
    path = os.path.join(
        tempfile.gettempdir(), "sketch3d_helix_expressions.FCStd"
    )
    if os.path.exists(path):
        os.remove(path)
    document.saveAs(path)
    App.closeDocument(document.Name)
    reopened = App.openDocument(path)
    try:
        reloaded = reopened.getObject("Sketch3D")
        entry = core.helices(reloaded)[0]
        assert entry["expressions"] == {
            "start_radius": "Sheet.r0",
            "end_radius": "Constraints.Width / 10",
        }, entry
        params = core.helix_parameters(reloaded, 0)
        assert abs(params["start_radius"] - 6.0) < 1e-6, params
        assert abs(params["end_radius"] - 12.0) < 1e-6, params
        reloaded_sheet = reopened.getObject("Sheet")
        reloaded_sheet.set("A2", "9 mm")
        reopened.recompute()
        params = core.helix_parameters(reloaded, 0)
        assert abs(params["start_radius"] - 9.0) < 1e-4, params
        width_index = next(
            index
            for index, row in enumerate(core.constraints_of(reloaded))
            if row.get("name") == "Width"
        )
        assert core.set_constraint_value(reloaded, width_index, 150.0)
        core.solve(reloaded, recompute=True)
        params = core.helix_parameters(reloaded, 0)
        assert abs(params["end_radius"] - 15.0) < 1e-4, params
    finally:
        App.closeDocument(reopened.Name)
        if os.path.exists(path):
            os.remove(path)


def test_a_helix_radius_expression_waits_for_a_continuous_end():
    """An end-radius expression stays stored but inactive on Continuous."""
    document = App.newDocument("helix_continuous_expression")
    sheet = document.addObject("Spreadsheet::Sheet", "Sheet")
    sheet.set("A1", "15 mm")
    sheet.setAlias("A1", "r1")
    document.recompute()
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    index, message = core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "pitch_mode": "Average",
            "start_radius": 8.0,
            "end_radius": 0.0,
            "start_condition": "Free",
            "end_condition": "Continuous",
            "expressions": {"end_radius": "Sheet.r1"},
        },
    )
    assert index == 0 and message == "", (index, message)
    core.solve(sketch, recompute=True)
    params = core.helix_parameters(sketch, 0)
    assert abs(params["end_radius"]) < 1e-6, params
    entry = core.helices(sketch)[0]
    prop = entry["expression_properties"]["end_radius"]
    assert abs(getattr(sketch, prop).Value - 15.0) < 1e-6

    sheet.set("A1", "25 mm")
    document.recompute()
    assert abs(core.helix_parameters(sketch, 0)["end_radius"]) < 1e-6
    assert abs(getattr(sketch, prop).Value - 25.0) < 1e-6

    # Freeing the end activates the stored expression without re-typing it.
    ok, message = core.update_helix(
        sketch,
        0,
        {
            "kind": "path",
            "path": [["Segment", segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "pitch_mode": "Average",
            "start_radius": 8.0,
            "end_radius": 8.0,
            "start_condition": "Free",
            "end_condition": "Free",
        },
    )
    assert ok, message
    core.solve(sketch, recompute=True)
    params = core.helix_parameters(sketch, 0)
    assert abs(params["end_radius"] - 25.0) < 1e-4, params
    assert params["expressions"] == {"end_radius": "Sheet.r1"}, params
    App.closeDocument(document.Name)


def test_a_flat_spiral_follows_sheet_expressions():
    """Flat spiral pitch and radii update from spreadsheet aliases."""
    document = App.newDocument("spiral_expressions")
    sheet = document.addObject("Spreadsheet::Sheet", "Sheet")
    sheet.set("A1", "4 mm")
    sheet.setAlias("A1", "pitch")
    sheet.set("A2", "3 mm")
    sheet.setAlias("A2", "r0")
    sheet.set("A3", "15 mm")
    sheet.setAlias("A3", "r1")
    document.recompute()
    sketch = core.create(document)
    index, message = core.add_helix(
        sketch,
        {
            "kind": "spiral",
            "centre": None,
            "normal": [0.0, 0.0, 1.0],
            "reference": [0.0, 1.0, 0.0],
            "hand": "Right",
            "pitch": 4.0,
            "start_radius": 3.0,
            "end_radius": 15.0,
            "expressions": {
                "pitch": "Sheet.pitch",
                "start_radius": "Sheet.r0",
                "end_radius": "Sheet.r1",
            },
        },
    )
    assert index == 0 and message == "", (index, message)
    core.solve(sketch, recompute=True)
    params = core.helix_parameters(sketch, 0)
    assert abs(params["pitch"] - 4.0) < 1e-6, params
    assert abs(params["start_radius"] - 3.0) < 1e-6, params
    assert abs(params["end_radius"] - 15.0) < 1e-6, params
    assert params["expressions"] == {
        "pitch": "Sheet.pitch",
        "start_radius": "Sheet.r0",
        "end_radius": "Sheet.r1",
    }, params

    sheet.set("A1", "5 mm")
    sheet.set("A2", "3 mm")
    sheet.set("A3", "20 mm")
    document.recompute()
    params = core.helix_parameters(sketch, 0)
    assert abs(params["pitch"] - 5.0) < 1e-4, params
    assert abs(params["start_radius"] - 3.0) < 1e-4, params
    assert abs(params["end_radius"] - 20.0) < 1e-4, params
    entry = core.helices(sketch)[0]
    centre = sketch.Points[entry["centre"]]
    start_offset = App.Vector(*sketch.Points[entry["start_point"]]) - App.Vector(
        *centre
    )
    end_offset = App.Vector(*sketch.Points[entry["end_point"]]) - App.Vector(*centre)
    assert abs(start_offset.Length - 3.0) < 1e-4, start_offset
    assert abs(end_offset.Length - 20.0) < 1e-4, end_offset
    App.closeDocument(document.Name)


def test_a_helix_helper_keeps_a_user_distance_constraint():
    """The clock projection must not reset a radius held by another row."""
    document = App.newDocument("helix_helper_distance")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    index, message = core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "pitch_mode": "Average",
            "start_radius": 10.0,
            "end_radius": 10.0,
            "start_condition": "Free",
            "end_condition": "Free",
        },
    )
    assert index == 0 and message == "", (index, message)
    core.solve(sketch, recompute=True)
    entry = core.helices(sketch)[0]
    helper = entry["start_point"]
    row = core.add_constraint(
        sketch,
        {"type": "Distance", "refs": [first, helper], "value": 15.0},
    )
    core.solve(sketch, recompute=True)
    assert sketch.SolvedOK, sketch.SolverMessage
    distance = (
        App.Vector(*sketch.Points[helper]) - App.Vector(*sketch.Points[first])
    ).Length
    assert abs(distance - 15.0) < 1e-6, distance
    assert abs(core.constraints_of(sketch)[row]["value"] - 15.0) < 1e-9
    assert abs(core.helix_parameters(sketch, 0)["start_radius"] - 15.0) < 1e-6
    App.closeDocument(document.Name)


def test_undoing_a_helix_expression_edit_restores_the_previous_state():
    """Set and clear of a helix expression each undo as one step."""
    document = App.newDocument("helix_expression_undo")
    document.UndoMode = 1
    sheet = document.addObject("Spreadsheet::Sheet", "Sheet")
    sheet.set("A1", "30 mm")
    sheet.setAlias("A1", "pitch")
    document.recompute()
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    index, message = core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "pitch_mode": "Average",
            "start_radius": 8.0,
            "end_radius": 8.0,
            "start_condition": "Free",
            "end_condition": "Free",
        },
    )
    assert index == 0 and message == "", (index, message)
    core.solve(sketch, recompute=True)
    document.recompute()

    document.openTransaction("Set helix expression")
    assert core.set_helix_expression(sketch, 0, "pitch", "Sheet.pitch")
    document.commitTransaction()
    core.solve(sketch, recompute=True)
    assert abs(core.helix_parameters(sketch, 0)["pitch"] - 30.0) < 1e-4
    prop = core.helices(sketch)[0]["expression_properties"]["pitch"]
    assert prop in sketch.PropertiesList

    document.undo()
    document.recompute()
    entry = core.helices(sketch)[0]
    assert "expressions" not in entry, entry
    assert prop not in sketch.PropertiesList, sketch.PropertiesList
    assert abs(core.helix_parameters(sketch, 0)["pitch"] - 20.0) < 1e-6
    assert not any(
        "HelixValue" in str(path) for path, _expression in sketch.ExpressionEngine
    )

    document.openTransaction("Set helix expression again")
    assert core.set_helix_expression(sketch, 0, "pitch", "Sheet.pitch")
    document.commitTransaction()
    core.solve(sketch, recompute=True)
    document.openTransaction("Clear helix expression")
    assert core.clear_helix_expression(sketch, 0, "pitch")
    document.commitTransaction()
    core.solve(sketch, recompute=True)
    entry = core.helices(sketch)[0]
    assert "expressions" not in entry, entry
    assert not [
        name for name in sketch.PropertiesList if name.startswith("HelixValue")
    ]
    assert abs(core.helix_parameters(sketch, 0)["pitch"] - 30.0) < 1e-4

    document.undo()
    document.recompute()
    entry = core.helices(sketch)[0]
    assert entry["expressions"] == {"pitch": "Sheet.pitch"}, entry
    assert entry["expression_properties"]["pitch"] in sketch.PropertiesList
    assert abs(core.helix_parameters(sketch, 0)["pitch"] - 30.0) < 1e-4
    App.closeDocument(document.Name)


def test_a_path_helix_builds_helpers_shape_and_edges():
    document = App.newDocument("helix_path")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    index, message = core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "pitch_mode": "Average",
            "start_radius": 10.0,
            "end_radius": 10.0,
            "start_condition": "Free",
            "end_condition": "Free",
        },
    )
    assert index == 0 and message == "", (index, message)
    entry = core.helices(sketch)[0]
    assert entry["start_line"] is not None and entry["end_line"] is not None
    assert core.construction(sketch, "Point")[entry["start_point"]] is True
    assert core.construction(sketch, "Point")[entry["end_point"]] is True
    assert core.construction(sketch, "Segment")[entry["start_line"]] is True
    assert core.construction(sketch, "Segment")[entry["end_line"]] is True
    rows = core.constraints_of(sketch)
    assert [row["type"] for row in rows] == ["ClockAngle", "ClockAngle"], rows
    assert rows[0]["value"] == 0.0 and rows[1]["value"] == 0.0, rows
    core.solve(sketch, recompute=True)
    assert sketch.SolvedOK, sketch.SolverMessage
    assert sketch.Shape.ShapeType == "Compound", sketch.Shape.ShapeType
    types = [edge.Curve.TypeId for edge in sketch.Shape.Edges]
    assert types == ["Part::GeomLine", "Part::GeomBSplineCurve"], types
    assert sketch.Proxy.getSubObjects(sketch) == (
        "Edge1",
        "Edge2",
        "Vertex1",
        "Vertex2",
    ), sketch.Proxy.getSubObjects(sketch)
    assert core.helix_edge_name(sketch, 0) == "Edge2"
    assert core.helix_of_edge(sketch, 1) == 0
    assert sketch.getSubObject("Edge2").Curve.TypeId == "Part::GeomBSplineCurve"

    sketch.SingleWire = True
    sketch.recompute()
    assert sketch.Shape.ShapeType == "Compound", sketch.Shape.ShapeType
    assert "helix" in str(sketch.SingleWireStatus).lower(), sketch.SingleWireStatus
    assert abs(float(sketch.SingleWireLength)) < 1e-9, sketch.SingleWireLength
    sketch.SingleWire = False
    sketch.recompute()

    core.set_construction(sketch, "Helix", 0, True)
    sketch.recompute()
    assert [edge.Curve.TypeId for edge in sketch.Shape.Edges] == ["Part::GeomLine"]
    assert core.helix_edge_name(sketch, 0) is None
    core.set_construction(sketch, "Helix", 0, False)
    sketch.recompute()
    assert core.helix_edge_name(sketch, 0) == "Edge2"
    App.closeDocument(document.Name)


def test_a_flat_spiral_uses_a_point_or_the_origin():
    document = App.newDocument("helix_spiral")
    sketch = core.create(document)
    centre = core.add_point(sketch, (10, 20, 30))
    index, message = core.add_helix(
        sketch,
        {
            "kind": "spiral",
            "centre": centre,
            "normal": [0.0, 0.0, 1.0],
            "reference": [0.0, 1.0, 0.0],
            "hand": "Right",
            "pitch": 5.0,
            "start_radius": 5.0,
            "end_radius": 25.0,
        },
    )
    assert index == 0 and message == "", (index, message)
    entry = core.helices(sketch)[0]
    assert entry["centre"] == centre and entry["centre_owned"] is False
    assert entry["start_line"] is not None and entry["end_line"] is not None
    core.solve(sketch, recompute=True)
    assert sketch.SolvedOK, sketch.SolverMessage
    assert [edge.Curve.TypeId for edge in sketch.Shape.Edges] == [
        "Part::GeomBSplineCurve"
    ]
    params = core.helix_parameters(sketch, 0)
    assert params["kind"] == "spiral", params
    assert abs(params["pitch"] - 5.0) < 1e-6, params
    assert abs(params["start_radius"] - 5.0) < 1e-6, params
    assert abs(params["end_radius"] - 25.0) < 1e-6, params

    origin_sketch = core.create(document, name="SpiralOrigin")
    index, message = core.add_helix(
        origin_sketch,
        {
            "kind": "spiral",
            "centre": None,
            "normal": [0.0, 0.0, 1.0],
            "reference": [0.0, 1.0, 0.0],
            "hand": "Left",
            "pitch": 5.0,
            "start_radius": 5.0,
            "end_radius": 25.0,
        },
    )
    assert index == 0 and message == "", (index, message)
    origin_entry = core.helices(origin_sketch)[0]
    assert origin_entry["centre_owned"] is True
    assert origin_entry["centre"] is not None
    core.solve(origin_sketch, recompute=True)
    assert origin_sketch.SolvedOK, origin_sketch.SolverMessage
    core.delete_helix(origin_sketch, 0)
    assert core.helices(origin_sketch) == []
    assert len(origin_sketch.Points) == 0 and core.segments(origin_sketch) == []
    assert core.constraints_of(origin_sketch) == []

    clock_sketch = core.create(document, name="SpiralClock")
    index, message = core.add_helix(
        clock_sketch,
        {
            "kind": "spiral",
            "centre": None,
            "normal": [0.0, 0.0, -1.0],
            "reference": [0.0, 1.0, 0.0],
            "hand": "Right",
            "pitch": 5.0,
            "start_radius": 5.0,
            "end_radius": 10.0,
            "start_clock": 90.0,
        },
    )
    assert index == 0 and message == "", (index, message)
    clock_entry = core.helices(clock_sketch)[0]
    start_helper = tuple(clock_sketch.Points[clock_entry["start_point"]])
    assert abs(start_helper[0] - 5.0) < 1e-6, start_helper
    assert abs(start_helper[1]) < 1e-6, start_helper
    core.solve(clock_sketch, recompute=True)
    assert clock_sketch.SolvedOK, clock_sketch.SolverMessage
    assert abs(core.helix_parameters(clock_sketch, 0)["start_clock"] - 90.0) < 1e-6

    core.delete_helix(sketch, 0)
    assert core.helices(sketch) == []
    assert len(sketch.Points) == 1, [tuple(p) for p in sketch.Points]
    assert tuple(sketch.Points[0]) == (10.0, 20.0, 30.0)
    assert core.segments(sketch) == [] and core.constraints_of(sketch) == []
    App.closeDocument(document.Name)


def test_helix_clock_angle_changes_pitch_and_keeps_radius():
    document = App.newDocument("helix_clock")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 10.0,
            "end_radius": 10.0,
        },
    )
    core.solve(sketch, recompute=True)
    entry = core.helices(sketch)[0]
    line = entry["start_line"]
    helper = entry["start_point"]
    row = core.find_clock_constraint(sketch, line)
    assert row is not None
    assert core.set_constraint_value(sketch, row, 90.0)
    core.solve(sketch, recompute=True)
    params = core.helix_parameters(sketch, 0)
    assert abs(params["start_clock"] - 90.0) < 1e-6, params
    assert abs(params["start_radius"] - 10.0) < 1e-6, params
    assert abs(params["pitch"] - 100.0 / 5.75) < 1e-3, params
    assert core.set_constraint_value(sketch, row, 180.0)
    core.solve(sketch, recompute=True)
    params = core.helix_parameters(sketch, 0)
    assert abs(params["start_clock"] - 180.0) < 1e-6, params
    assert abs(params["start_radius"] - 10.0) < 1e-6, params
    assert abs(params["pitch"] - 100.0 / 5.5) < 1e-3, params
    helper_position = tuple(sketch.Points[helper])
    assert abs(math.hypot(helper_position[1], helper_position[2]) - 10.0) < 1e-6
    text = core.constraint_text(core.constraints_of(sketch)[row], sketch)
    assert "ClockAngle" in text and "180" in text, text
    App.closeDocument(document.Name)


def test_helix_edit_updates_conditions_and_repicks_source():
    document = App.newDocument("helix_edit")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    first_segment = core.add_segment(sketch, first, second)
    third = core.add_point(sketch, (0, 50, 0))
    fourth = core.add_point(sketch, (0, 150, 0))
    second_segment = core.add_segment(sketch, third, fourth)
    core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", first_segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 10.0,
            "end_radius": 10.0,
        },
    )
    core.solve(sketch, recompute=True)
    spec = {
        "kind": "path",
        "path": [["Segment", first_segment, False]],
        "hand": "Left",
        "pitch": 25.0,
        "pitch_mode": "Minimum",
        "start_radius": 5.0,
        "end_radius": 0.0,
        "start_condition": "Parallel",
        "end_condition": "Continuous",
        "start_clock": 0.0,
    }
    ok, message = core.update_helix(sketch, 0, spec)
    assert ok, message
    core.solve(sketch, recompute=True)
    assert sketch.SolvedOK, sketch.SolverMessage
    params = core.helix_parameters(sketch, 0)
    assert params["hand"] == "Left", params
    assert params["start_condition"] == "Parallel", params
    assert params["end_condition"] == "Continuous", params
    assert abs(params["start_radius"] - 5.0) < 1e-6, params
    assert abs(params["end_radius"]) < 1e-6, params
    entry = core.helices(sketch)[0]
    assert entry["end_line"] is None
    assert any(
        row.get("type") == "Coincident"
        and set(row.get("refs") or []) == {entry["end_point"], second}
        for row in core.constraints_of(sketch)
    ), core.constraints_of(sketch)

    spec["end_radius"] = 8.0
    spec["end_condition"] = "Free"
    ok, message = core.update_helix(sketch, 0, spec)
    assert ok, message
    core.solve(sketch, recompute=True)
    params = core.helix_parameters(sketch, 0)
    assert abs(params["end_radius"] - 8.0) < 1e-6, params
    entry = core.helices(sketch)[0]
    assert entry["end_line"] is not None

    spec["path"] = [["Segment", second_segment, False]]
    ok, message = core.update_helix(sketch, 0, spec)
    assert ok, message
    core.solve(sketch, recompute=True)
    assert sketch.SolvedOK, sketch.SolverMessage
    entry = core.helices(sketch)[0]
    assert entry["path"] == [["Segment", second_segment, False]], entry
    assert len(sketch.Points) == 6, len(sketch.Points)
    start_helper = tuple(sketch.Points[entry["start_point"]])
    end_helper = tuple(sketch.Points[entry["end_point"]])
    assert abs(start_helper[1] - 50.0) < 1e-6, start_helper
    assert abs(start_helper[2] - 5.0) < 1e-6, start_helper
    assert abs(end_helper[1] - 150.0) < 1e-6, end_helper
    App.closeDocument(document.Name)


def test_deleting_a_helix_cleans_helpers_but_keeps_unrelated_geometry():
    document = App.newDocument("helix_delete")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 10.0,
            "end_radius": 10.0,
        },
    )
    entry = core.helices(sketch)[0]
    start_point = entry["start_point"]
    other = core.add_point(sketch, (50, 50, 50))
    core.add_segment(sketch, start_point, other)
    core.delete_helix(sketch, 0)
    assert core.helices(sketch) == []
    assert len(sketch.Points) == 4, [tuple(p) for p in sketch.Points]
    assert core.segments(sketch) == [(0, 1), (2, 3)], core.segments(sketch)
    assert core.constraints_of(sketch) == []

    dropped = core.create(document, name="HelixDropPath")
    a = core.add_point(dropped, (0, 0, 0))
    b = core.add_point(dropped, (100, 0, 0))
    path_segment = core.add_segment(dropped, a, b)
    core.add_helix(
        dropped,
        {
            "kind": "path",
            "path": [["Segment", path_segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 10.0,
            "end_radius": 10.0,
        },
    )
    core.delete_segment(dropped, path_segment)
    assert core.helices(dropped) == []
    assert len(dropped.Points) == 2 and core.segments(dropped) == [(0, 1)]
    assert core.constraints_of(dropped) == []

    helper_drop = core.create(document, name="HelixDropHelper")
    c = core.add_point(helper_drop, (0, 0, 0))
    d = core.add_point(helper_drop, (100, 0, 0))
    helper_segment = core.add_segment(helper_drop, c, d)
    core.add_helix(
        helper_drop,
        {
            "kind": "path",
            "path": [["Segment", helper_segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 10.0,
            "end_radius": 10.0,
        },
    )
    helper_entry = core.helices(helper_drop)[0]
    core.delete_point(helper_drop, helper_entry["start_point"])
    assert core.helices(helper_drop) == []
    assert len(helper_drop.Points) == 2 and core.segments(helper_drop) == [(0, 1)]
    assert core.constraints_of(helper_drop) == []
    App.closeDocument(document.Name)


def test_deleting_a_helix_with_other_geometry_keeps_indices():
    document = App.newDocument("helix_combined_delete")
    sketch = core.create(document)
    unused = core.add_point(sketch, (-10, 0, 0))
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    path_segment = core.add_segment(sketch, first, second)
    left = core.add_point(sketch, (0, 50, 0))
    right = core.add_point(sketch, (40, 50, 0))
    other_segment = core.add_segment(sketch, left, right)
    core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", path_segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 10.0,
            "end_radius": 10.0,
        },
    )
    removed = core.delete_elements(
        sketch,
        point_indices=[unused],
        segment_indices=[other_segment],
        helix_indices=[0],
    )
    assert removed >= 4, removed
    assert core.helices(sketch) == []
    assert len(sketch.Points) == 2, [tuple(p) for p in sketch.Points]
    assert core.segments(sketch) == [(0, 1)], core.segments(sketch)
    assert core.constraints_of(sketch) == []

    pair = core.create(document, name="HelixCombinedTwo")
    a = core.add_point(pair, (0, 0, 0))
    b = core.add_point(pair, (100, 0, 0))
    first_path = core.add_segment(pair, a, b)
    c = core.add_point(pair, (0, 50, 0))
    d = core.add_point(pair, (100, 50, 0))
    second_path = core.add_segment(pair, c, d)
    for path_segment in (first_path, second_path):
        core.add_helix(
            pair,
            {
                "kind": "path",
                "path": [["Segment", path_segment, False]],
                "hand": "Right",
                "pitch": 20.0,
                "start_radius": 10.0,
                "end_radius": 10.0,
            },
        )
    extra_left = core.add_point(pair, (0, -50, 0))
    extra_right = core.add_point(pair, (20, -50, 0))
    extra = core.add_segment(pair, extra_left, extra_right)
    assert len(core.helices(pair)) == 2
    assert len(core.constraints_of(pair)) == 4
    core.delete_elements(pair, segment_indices=[extra], helix_indices=[0, 1])
    assert core.helices(pair) == []
    assert len(pair.Points) == 4, [tuple(p) for p in pair.Points]
    assert core.segments(pair) == [(0, 1), (2, 3)], core.segments(pair)
    assert core.constraints_of(pair) == []
    App.closeDocument(document.Name)


def test_helix_repick_keeps_helper_points_used_by_other_geometry():
    document = App.newDocument("helix_repick_shared")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    first_segment = core.add_segment(sketch, first, second)
    third = core.add_point(sketch, (0, 50, 0))
    fourth = core.add_point(sketch, (0, 150, 0))
    second_segment = core.add_segment(sketch, third, fourth)
    core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", first_segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 10.0,
            "end_radius": 10.0,
        },
    )
    core.solve(sketch, recompute=True)
    entry = core.helices(sketch)[0]
    old_end = entry["end_point"]
    other = core.add_point(sketch, (50, 50, 50))
    core.add_segment(sketch, old_end, other)
    old_end_position = tuple(sketch.Points[old_end])
    ok, message = core.update_helix(
        sketch,
        0,
        {
            "kind": "path",
            "path": [["Segment", second_segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 10.0,
            "end_radius": 10.0,
        },
    )
    assert ok, message
    core.solve(sketch, recompute=True)
    assert sketch.SolvedOK, sketch.SolverMessage
    entry = core.helices(sketch)[0]
    assert entry["path"] == [["Segment", second_segment, False]], entry
    positions = [tuple(point) for point in sketch.Points]
    assert len(positions) == 8, positions
    assert old_end_position in positions, (old_end_position, positions)
    assert any(
        {positions[a], positions[b]} == {old_end_position, (50.0, 50.0, 50.0)}
        for a, b in core.segments(sketch)
    ), core.segments(sketch)
    App.closeDocument(document.Name)


def test_a_failed_solve_keeps_clock_helpers_where_they_were():
    document = App.newDocument("helix_clock_rollback")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 10.0,
            "end_radius": 10.0,
        },
    )
    core.solve(sketch, recompute=True)
    entry = core.helices(sketch)[0]
    helper = entry["start_point"]
    before = tuple(sketch.Points[helper])
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [first], "value": [0.0, 0.0, 0.0]}
    )
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [second], "value": [100.0, 0.0, 0.0]}
    )
    core.add_constraint(
        sketch, {"type": "Lock", "refs": [helper], "value": list(before)}
    )
    line = entry["start_line"]
    row = core.find_clock_constraint(sketch, line)
    assert core.set_constraint_value(sketch, row, 90.0)
    report = core.solve(sketch, recompute=True)
    assert report["ok"] is False, report
    after = tuple(sketch.Points[helper])
    assert all(abs(a - b) < 1e-9 for a, b in zip(before, after)), (before, after)
    App.closeDocument(document.Name)


def test_deleting_a_zero_radius_helix_drops_its_automatic_coincident():
    document = App.newDocument("helix_zero_delete")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 0.0,
            "end_radius": 10.0,
        },
    )
    core.solve(sketch, recompute=True)
    entry = core.helices(sketch)[0]
    start_helper = entry["start_point"]
    other = core.add_point(sketch, (50, 50, 50))
    core.add_segment(sketch, start_helper, other)
    assert any(
        row.get("type") == "Coincident" and row.get("helix_auto")
        for row in core.constraints_of(sketch)
    )
    core.delete_helix(sketch, 0)
    assert core.helices(sketch) == []
    assert not any(
        row.get("type") == "Coincident" for row in core.constraints_of(sketch)
    ), core.constraints_of(sketch)
    # The helper point survives because the extra segment uses it.
    positions = [tuple(point) for point in sketch.Points]
    assert any(
        {
            tuple(positions[a]),
            tuple(positions[b]),
        }
        == {tuple(positions[start_helper]), (50.0, 50.0, 50.0)}
        for a, b in core.segments(sketch)
    ), core.segments(sketch)
    App.closeDocument(document.Name)


def test_repicking_a_spiral_into_the_opposite_view_updates_its_clock_frame():
    document = App.newDocument("helix_spiral_repick_opposite")
    sketch = core.create(document)
    centre = core.add_point(sketch, (0, 0, 0))
    core.add_helix(
        sketch,
        {
            "kind": "spiral",
            "centre": centre,
            "normal": [0.0, 0.0, 1.0],
            "reference": [0.0, 1.0, 0.0],
            "hand": "Right",
            "pitch": 5.0,
            "start_radius": 5.0,
            "end_radius": 10.0,
            "start_clock": 90.0,
        },
    )
    core.solve(sketch, recompute=True)
    ok, message = core.update_helix(
        sketch,
        0,
        {
            "kind": "spiral",
            "centre": centre,
            "normal": [0.0, 0.0, -1.0],
            "reference": [0.0, 1.0, 0.0],
            "hand": "Right",
            "pitch": 5.0,
            "start_radius": 5.0,
            "end_radius": 10.0,
            "start_clock": 90.0,
        },
    )
    assert ok, message
    core.solve(sketch, recompute=True)
    assert sketch.SolvedOK, sketch.SolverMessage
    entry = core.helices(sketch)[0]
    assert entry["normal"] == [0.0, 0.0, -1.0], entry
    rows = [
        row for row in core.constraints_of(sketch) if row.get("type") == "ClockAngle"
    ]
    assert rows and all(row.get("normal") == [0.0, 0.0, -1.0] for row in rows), rows
    params = core.helix_parameters(sketch, 0)
    assert abs(params["start_clock"] - 90.0) < 1e-6, params
    start_helper = tuple(sketch.Points[entry["start_point"]])
    assert abs(start_helper[0] - 5.0) < 1e-6, start_helper
    assert abs(start_helper[1]) < 1e-6, start_helper
    App.closeDocument(document.Name)


def test_helix_remaps_when_earlier_geometry_is_deleted():
    document = App.newDocument("helix_remap")
    sketch = core.create(document)
    unused = core.add_point(sketch, (-10, 0, 0))
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 10.0,
            "end_radius": 10.0,
        },
    )
    entry = core.helices(sketch)[0]
    old_start = entry["start_point"]
    old_line = entry["start_line"]
    core.delete_point(sketch, unused)
    entry = core.helices(sketch)[0]
    assert entry["path"] == [["Segment", 0, False]], entry
    assert entry["start_point"] == old_start - 1, entry
    assert entry["start_line"] == old_line, entry
    assert core.find_clock_constraint(sketch, entry["start_line"]) is not None
    assert core.radial_clock_info(sketch, entry["start_line"]) == (0, "start")
    core.solve(sketch, recompute=True)
    assert sketch.SolvedOK, sketch.SolverMessage

    shifted = core.create(document, name="HelixRemapSegment")
    a = core.add_point(shifted, (0, 0, 0))
    b = core.add_point(shifted, (10, 0, 0))
    c = core.add_point(shifted, (20, 0, 0))
    d = core.add_point(shifted, (120, 0, 0))
    first_segment = core.add_segment(shifted, a, b)
    second_segment = core.add_segment(shifted, c, d)
    core.add_helix(
        shifted,
        {
            "kind": "path",
            "path": [["Segment", second_segment, False]],
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 10.0,
            "end_radius": 10.0,
        },
    )
    entry = core.helices(shifted)[0]
    old_line = entry["start_line"]
    core.delete_segment(shifted, first_segment)
    entry = core.helices(shifted)[0]
    assert entry["path"] == [["Segment", 0, False]], entry
    assert entry["start_line"] == old_line - 1, entry
    assert core.find_clock_constraint(shifted, entry["start_line"]) is not None
    core.solve(shifted, recompute=True)
    assert shifted.SolvedOK, shifted.SolverMessage
    App.closeDocument(document.Name)


def test_helix_validation_errors_and_radius_warning():
    document = App.newDocument("helix_validation")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    base = {
        "kind": "path",
        "path": [["Segment", segment, False]],
        "hand": "Right",
        "pitch": 20.0,
        "start_radius": 10.0,
        "end_radius": 10.0,
    }
    for changes, fragment in (
        ({"pitch": 0.0}, "pitch"),
        ({"start_radius": 0.0, "end_radius": 0.0}, "both be zero"),
        ({"kind": "spiral", "centre": None, "normal": [0, 0, 1], "reference": [0, 1, 0], "start_radius": 5.0, "end_radius": 5.0}, "different"),
        ({"pitch": 0.1}, "more than 200 turns"),
    ):
        spec = dict(base)
        spec.update(changes)
        index, message = core.add_helix(sketch, spec)
        assert index is None and fragment in message.lower(), (changes, message)
        ok, curve, message = core.preview_helix(sketch, spec)
        assert not ok and curve is None and fragment in message.lower(), (changes, message)
    assert core.helices(sketch) == []

    arc_sketch = core.create(document, name="HelixArcWarning")
    a = core.add_point(arc_sketch, (0, 0, 0))
    m = core.add_point(arc_sketch, (50, 50, 0))
    b = core.add_point(arc_sketch, (100, 0, 0))
    arc = core.add_arc(arc_sketch, a, m, b)
    ok, curve, message = core.preview_helix(
        arc_sketch,
        {
            "kind": "path",
            "path": [["Arc", arc, False]],
            "hand": "Right",
            "pitch": 20.0,
            "start_radius": 60.0,
            "end_radius": 5.0,
        },
    )
    assert ok and curve, message
    assert "bend radius" in message.lower(), message
    App.closeDocument(document.Name)


def test_closed_square_helix_rejects_over_limit_and_caps_accepted():
    document = App.newDocument("closed_helix_pole_cap")
    try:
        def square_sketch(name):
            sketch = core.create(document, name=name)
            for point in ((0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)):
                core.add_point(sketch, point)
            for first, second in ((0, 1), (1, 2), (2, 3), (3, 0)):
                core.add_segment(sketch, first, second)
            core.solve(sketch, recompute=True)
            refs = helix.order_path_refs(
                [tuple(float(c) for c in point) for point in sketch.Points],
                core.segments(sketch),
                core.arcs(sketch),
                [0, 1, 2, 3],
                [],
            )
            return sketch, refs

        over, over_refs = square_sketch("OverLimitSquare")
        spec = {
            "kind": "path",
            "path": over_refs,
            "closed": True,
            "hand": "Right",
            "pitch": 2.0,
            "pitch_mode": "Average",
            "start_radius": 10.0,
            "end_radius": 10.0,
            "start_condition": "Free",
            "end_condition": "Free",
        }
        index, message = core.add_helix(over, spec)
        assert index is None and "split the path into multiple sections" in message.lower(), (
            index,
            message,
        )
        assert core.helices(over) == [] and len(over.Shape.Edges) == 4

        capped, capped_refs = square_sketch("CappedSquare")
        spec["path"] = capped_refs
        spec["pitch"] = 10.0
        index, message = core.add_helix(capped, spec)
        assert index == 0, message
        core.solve(capped, recompute=True)
        assert capped.SolvedOK, capped.SolverMessage
        helix_edges = [
            edge
            for edge in capped.Shape.Edges
            if edge.Curve.TypeId == "Part::GeomBSplineCurve"
        ]
        assert len(helix_edges) == 1, [
            edge.Curve.TypeId for edge in capped.Shape.Edges
        ]
        assert len(core.usable_helices(capped)) == len(helix_edges)
        assert helix_edges[0].Curve.isPeriodic()
        assert helix_edges[0].Curve.NbPoles <= helix.MAX_CLOSED_HELIX_POLES
        assert core.helix_edge_name(capped, 0) == "Edge5"
        assert capped.getSubObject("Edge5") is not None
    finally:
        App.closeDocument(document.Name)


def test_a_helix_survives_a_save_and_a_reload():
    document = App.newDocument("helix_roundtrip")
    sketch = core.create(document)
    first = core.add_point(sketch, (0, 0, 0))
    second = core.add_point(sketch, (100, 0, 0))
    segment = core.add_segment(sketch, first, second)
    core.add_helix(
        sketch,
        {
            "kind": "path",
            "path": [["Segment", segment, False]],
            "hand": "Left",
            "pitch": 20.0,
            "pitch_mode": "Maximum",
            "start_radius": 10.0,
            "end_radius": 5.0,
            "start_condition": "Parallel",
            "end_condition": "Free",
        },
    )
    core.solve(sketch, recompute=True)
    assert sketch.SolvedOK, sketch.SolverMessage
    path = os.path.join(tempfile.gettempdir(), "sketch3d_helix.FCStd")
    if os.path.exists(path):
        os.remove(path)
    document.saveAs(path)
    App.closeDocument(document.Name)

    reopened = App.openDocument(path)
    restored = reopened.getObject("Sketch3D")
    assert restored is not None
    entries = core.helices(restored)
    assert len(entries) == 1, entries
    assert entries[0]["kind"] == "path" and entries[0]["hand"] == "Left", entries[0]
    assert entries[0]["pitch_mode"] == "Maximum", entries[0]
    assert entries[0]["start_condition"] == "Parallel", entries[0]
    assert [row["type"] for row in core.constraints_of(restored)] == [
        "ClockAngle",
        "ClockAngle",
    ]
    assert [edge.Curve.TypeId for edge in restored.Shape.Edges] == [
        "Part::GeomLine",
        "Part::GeomBSplineCurve",
    ]
    assert core.solve(restored, recompute=True)["ok"]
    core.delete_helix(restored, 0)
    assert core.helices(restored) == []
    assert len(restored.Points) == 2 and core.segments(restored) == [(0, 1)]
    assert core.constraints_of(restored) == []
    App.closeDocument(reopened.Name)
    os.remove(path)


def test_element_chain_selects_contiguous_elements_and_stops_at_forks():
    """A chain follows joined ends and stops at a fork."""
    document = App.newDocument("element_chain")
    try:
        sketch = core.create(document)
        for point in (
            (0, 0, 0),
            (10, 0, 0),
            (15, 5, 0),
            (10, 10, 0),
            (0, 10, 0),
            (50, 0, 0),
            (60, 0, 0),
            (100, 0, 0),
            (110, 0, 0),
            (105, 10, 0),
            (0, 100, 0),
            (10, 100, 0),
            (10, 100, 0),
            (20, 100, 0),
            (20, 100, 0),
            (30, 100, 0),
            (0, 200, 0),
            (10, 200, 0),
            (20, 210, 0),
            (20, 190, 0),
            (0, 250, 0),
            (10, 250, 0),
            (10, 260, 0),
            (20, 260, 0),
            (300, 0, 0),
            (310, 0, 0),
        ):
            core.add_point(sketch, point)
        core.add_segment(sketch, 0, 1)
        core.add_arc(sketch, 1, 2, 3)
        core.add_segment(sketch, 3, 4)
        core.add_segment(sketch, 5, 6)
        core.add_segment(sketch, 7, 8)
        core.add_segment(sketch, 8, 9)
        core.add_segment(sketch, 9, 7)
        core.add_segment(sketch, 10, 11)
        core.add_segment(sketch, 12, 13)
        core.add_segment(sketch, 14, 15)
        core.add_constraint(sketch, {"type": "Coincident", "refs": [11, 12]})
        core.add_constraint(sketch, {"type": "Coincident", "refs": [13, 14]})
        core.add_segment(sketch, 16, 17)
        core.add_segment(sketch, 17, 18)
        core.add_segment(sketch, 17, 19)
        core.add_segment(sketch, 20, 21)
        core.add_segment(sketch, 21, 22)
        core.add_segment(sketch, 22, 20)
        core.add_segment(sketch, 21, 23)
        core.add_circle(sketch, 24, 25, (0, 0, 1))

        # An open chain of segments and an arc is one chain from any member.
        open_chain = {"segments": [0, 1], "arcs": [0]}
        for kind, index in (("Segment", 0), ("Arc", 0), ("Segment", 1)):
            assert core.element_chain(sketch, kind, index) == (open_chain, None)
        # Disconnected geometry is not part of the chain.
        assert core.element_chain(sketch, "Segment", 2) == (
            {"segments": [2], "arcs": []},
            None,
        )
        # A closed loop is a chain with no fork.
        assert core.element_chain(sketch, "Segment", 4) == (
            {"segments": [3, 4, 5], "arcs": []},
            None,
        )
        # Coincident-tied ends join separate points into one chain.
        assert core.element_chain(sketch, "Segment", 7) == (
            {"segments": [6, 7, 8], "arcs": []},
            None,
        )
        # Three segment ends at one point are a fork: a chain stops there, so
        # each spoke is its own single-element chain.
        for index in (9, 10, 11):
            chain, reason = core.element_chain(sketch, "Segment", index)
            assert chain == {"segments": [index], "arcs": []}, (chain, reason)
            assert reason is None, reason
        # A loop with a tail forks at the point where the tail meets it: the
        # loop stays one chain and the tail is a separate chain.
        assert core.element_chain(sketch, "Segment", 12) == (
            {"segments": [12, 13, 14], "arcs": []},
            None,
        )
        assert core.element_chain(sketch, "Segment", 15) == (
            {"segments": [15], "arcs": []},
            None,
        )
        # A fork in another piece does not block this chain.
        assert core.element_chain(sketch, "Segment", 0) == (open_chain, None)
        # Only segments and arcs can form a chain.
        chain, reason = core.element_chain(sketch, "Circle", 0)
        assert chain is None and "segments and arcs" in reason, (chain, reason)
        chain, reason = core.element_chain(sketch, "Segment", 99)
        assert chain is None and "no longer exists" in reason, (chain, reason)

        # Two ends tied to the origin meet there; a third makes a fork.
        origin_sketch = core.create(document, name="OriginChain")
        first = core.add_point(origin_sketch, (0, 0, 0))
        first_end = core.add_point(origin_sketch, (10, 0, 0))
        second = core.add_point(origin_sketch, (0, 0, 0))
        second_end = core.add_point(origin_sketch, (5, 5, 0))
        core.add_segment(origin_sketch, first, first_end)
        core.add_segment(origin_sketch, second, second_end)
        core.add_constraint(
            origin_sketch, {"type": "Coincident", "refs": [first, core.ORIGIN]}
        )
        core.add_constraint(
            origin_sketch, {"type": "Coincident", "refs": [second, core.ORIGIN]}
        )
        assert core.element_chain(origin_sketch, "Segment", 0) == (
            {"segments": [0, 1], "arcs": []},
            None,
        )
        third = core.add_point(origin_sketch, (0, 0, 0))
        third_end = core.add_point(origin_sketch, (-5, 5, 0))
        core.add_segment(origin_sketch, third, third_end)
        core.add_constraint(
            origin_sketch, {"type": "Coincident", "refs": [third, core.ORIGIN]}
        )
        # The three branches at the origin are separate chains.
        for index in (0, 1, 2):
            chain, reason = core.element_chain(origin_sketch, "Segment", index)
            assert chain == {"segments": [index], "arcs": []}, (chain, reason)
            assert reason is None, reason
    finally:
        App.closeDocument(document.Name)


def test_downgrade_options_are_exclusive_and_remove_their_children():
    """The three Data tab checks are exclusive and clean up their sub objects."""
    document = App.newDocument("downgrade_options_basic")
    try:
        sketch = core.create(document)
        for point in ((0, 0, 0), (10, 0, 0), (10, 10, 0)):
            core.add_point(sketch, point)
        core.add_segment(sketch, 0, 1)
        core.add_segment(sketch, 1, 2)
        document.recompute()

        for prop in (
            core.DOWNGRADE_TO_GROUPS,
            core.DOWNGRADE_TO_CONTIGUOUS,
            core.DOWNGRADE_TO_COPLANAR,
        ):
            assert prop in sketch.PropertiesList, prop
            assert getattr(sketch, prop) is False, prop
            assert sketch.getGroupOfProperty(prop) == core.DOWNGRADE_OPTION_GROUP
        assert core.downgrade_objects(sketch) == []

        # Group mode: the two ungrouped segments and their three points are
        # separate elements, so each gets its own sub object.
        sketch.DowngradeToGroups = True
        children = core.downgrade_objects(sketch)
        assert [child.Label for child in children] == [
            "Ungrouped Point 1",
            "Ungrouped Point 2",
            "Ungrouped Point 3",
            "Ungrouped Segment 1",
            "Ungrouped Segment 2",
        ], [child.Label for child in children]
        assert all(child.Document is document for child in children)
        point_children = [child for child in children if child.Label.startswith("Ungrouped Point")]
        segment_children = [child for child in children if child.Label.startswith("Ungrouped Segment")]
        assert all(len(child.Shape.Edges) == 0 for child in point_children)
        assert all(len(child.Shape.Vertexes) == 1 for child in point_children)
        assert [len(child.Shape.Edges) for child in segment_children] == [1, 1]

        # Turning on another option turns the first one off and replaces the
        # children instead of adding to them.
        sketch.DowngradeToContiguous = True
        assert sketch.DowngradeToGroups is False
        children = core.downgrade_objects(sketch)
        assert [child.Label for child in children] == ["Contiguous 1"], [
            child.Label for child in children
        ]
        assert len(children[0].Shape.Edges) == 2
        assert len([obj for obj in document.Objects if obj.TypeId == "Part::Feature"]) == 1

        sketch.DowngradeToCoplanar = True
        assert sketch.DowngradeToContiguous is False
        children = core.downgrade_objects(sketch)
        assert [child.Label for child in children] == ["Coplanar 1"], [
            child.Label for child in children
        ]
        assert len(children[0].Shape.Edges) == 2

        # Unchecking the last box returns to the ordinary sketch with no extra
        # tree objects left behind.
        sketch.DowngradeToCoplanar = False
        assert core.downgrade_objects(sketch) == []
        assert [obj for obj in document.Objects if obj.TypeId == "Part::Feature"] == []
        assert [child for child in children if child in document.Objects] == []
    finally:
        App.closeDocument(document.Name)


def test_downgrade_to_groups_makes_one_child_per_group_and_per_ungrouped_element():
    document = App.newDocument("downgrade_groups")
    try:
        sketch = core.create(document)
        for point in ((0, 0, 0), (10, 0, 0), (0, 5, 0), (0, 15, 0)):
            core.add_point(sketch, point)
        core.add_segment(sketch, 0, 1)
        core.add_segment(sketch, 2, 3)
        group_id = core.group_elements(sketch, segments=[0])
        document.recompute()

        sketch.DowngradeToGroups = True
        children = core.downgrade_objects(sketch)
        assert [child.Label for child in children] == [
            "Group {}".format(group_id),
            "Ungrouped Point 3",
            "Ungrouped Point 4",
            "Ungrouped Segment 2",
        ], [child.Label for child in children]
        by_label = {child.Label: child for child in children}
        group_child = by_label["Group {}".format(group_id)]
        assert len(group_child.Shape.Edges) == 1
        assert abs(group_child.Shape.Length - 10.0) < 1e-6
        assert len(by_label["Ungrouped Segment 2"].Shape.Edges) == 1

        # Dissolving the group changes the partition on the next recompute.
        assert core.ungroup_group(sketch, group_id) == 1
        document.recompute()
        children = core.downgrade_objects(sketch)
        assert [child.Label for child in children] == [
            "Ungrouped Point 1",
            "Ungrouped Point 2",
            "Ungrouped Point 3",
            "Ungrouped Point 4",
            "Ungrouped Segment 1",
            "Ungrouped Segment 2",
        ], [child.Label for child in children]

        # Construction geometry is not part of the shape and gets no child.
        helper = core.add_point(sketch, (50, 50, 50))
        core.set_construction(sketch, "Point", helper, True)
        document.recompute()
        assert len(core.downgrade_objects(sketch)) == 6
    finally:
        App.closeDocument(document.Name)


def test_downgrade_to_contiguous_splits_orphans_and_forks():
    document = App.newDocument("downgrade_contiguous")
    try:
        sketch = core.create(document)
        for point in (
            (0, 0, 0),
            (10, 0, 0),
            (10, 10, 0),
            (30, 0, 0),
            (35, 0, 0),
            (0, 20, 0),
            (10, 20, 0),
            (-10, 20, 0),
            (0, 30, 0),
            (50, 50, 0),
        ):
            core.add_point(sketch, point)
        core.add_segment(sketch, 0, 1)
        core.add_segment(sketch, 1, 2)
        core.add_circle(sketch, 3, 4, (0, 0, 1))
        core.add_segment(sketch, 5, 6)
        core.add_segment(sketch, 5, 7)
        core.add_segment(sketch, 5, 8)
        document.recompute()

        sketch.DowngradeToContiguous = True
        children = core.downgrade_objects(sketch)
        assert [child.Label for child in children] == [
            "Contiguous 1",
            "Fork 1",
            "Fork 2",
            "Fork 3",
            "Orphan 1",
            "Orphan 2",
        ], [child.Label for child in children]
        by_label = {child.Label: child for child in children}
        assert len(by_label["Contiguous 1"].Shape.Edges) == 2
        for name in ("Fork 1", "Fork 2", "Fork 3"):
            assert len(by_label[name].Shape.Edges) == 1, name
        assert len(by_label["Orphan 1"].Shape.Edges) == 1
        assert len(by_label["Orphan 2"].Shape.Edges) == 0
        assert len(by_label["Orphan 2"].Shape.Vertexes) == 1
    finally:
        App.closeDocument(document.Name)


def test_downgrade_to_coplanar_splits_by_plane_and_keeps_orphans():
    document = App.newDocument("downgrade_coplanar")
    try:
        sketch = core.create(document)
        for point in (
            (0, 0, 0),
            (10, 0, 0),
            (10, 10, 0),
            (20, 0, 0),
            (25, 0, 0),
            (0, 5, 0),
            (5, 5, 0),
            (100, 100, 100),
            (110, 110, 100),
            (1, 1, 0),
            (50, 50, 50),
        ):
            core.add_point(sketch, point)
        core.add_segment(sketch, 0, 1)
        core.add_segment(sketch, 1, 2)
        core.add_circle(sketch, 3, 4, (0, 0, 1))
        core.add_circle(sketch, 5, 6, (0, 1, 0))
        core.add_segment(sketch, 7, 8)
        document.recompute()

        sketch.DowngradeToCoplanar = True
        children = core.downgrade_objects(sketch)
        assert [child.Label for child in children] == [
            "Coplanar 1",
            "Orphan 1",
            "Coplanar 2",
            "Orphan 2",
        ], [child.Label for child in children]
        by_label = {child.Label: child for child in children}
        assert len(by_label["Coplanar 1"].Shape.Edges) == 3
        assert len(by_label["Orphan 1"].Shape.Edges) == 1
        assert len(by_label["Coplanar 2"].Shape.Edges) == 1
        assert len(by_label["Orphan 2"].Shape.Edges) == 0
        assert len(by_label["Orphan 2"].Shape.Vertexes) == 1
    finally:
        App.closeDocument(document.Name)


def test_downgrade_children_survive_save_and_reload():
    """The checked option and its child sub objects come back with the file."""
    path = os.path.join(tempfile.gettempdir(), "sketch3d_downgrade.FCStd")
    if os.path.exists(path):
        os.remove(path)
    document = App.newDocument("downgrade_roundtrip")
    try:
        sketch = core.create(document)
        for point in ((0, 0, 0), (10, 0, 0), (10, 10, 0)):
            core.add_point(sketch, point)
        core.add_segment(sketch, 0, 1)
        core.add_segment(sketch, 1, 2)
        sketch.DowngradeToContiguous = True
        document.recompute()
        labels = [child.Label for child in core.downgrade_objects(sketch)]
        assert labels == ["Contiguous 1"], labels
        document.saveAs(path)
        App.closeDocument(document.Name)

        reopened = App.openDocument(path)
        try:
            restored = reopened.getObject("Sketch3D")
            assert restored is not None
            assert restored.DowngradeToContiguous is True
            assert restored.DowngradeToGroups is False
            assert restored.DowngradeToCoplanar is False
            children = core.downgrade_objects(restored)
            assert [child.Label for child in children] == labels, [
                child.Label for child in children
            ]
            assert len(children[0].Shape.Edges) == 2
            restored.DowngradeToGroups = True
            assert restored.DowngradeToContiguous is False
            groups_children = core.downgrade_objects(restored)
            assert groups_children, "the restored sketch did not rebuild"
            assert not any(child in reopened.Objects for child in children)
        finally:
            App.closeDocument(reopened.Name)
    finally:
        if App.ActiveDocument and App.ActiveDocument.Name == document.Name:
            App.closeDocument(document.Name)
        if os.path.exists(path):
            os.remove(path)


def test_closed_path_helix_locks_pitch_and_switches_mode():
    document = App.newDocument("closed_helix_document")
    try:
        sketch = core.create(document)
        outline = [(0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)]
        for point in outline:
            core.add_point(sketch, point)
        for first, second in ((0, 1), (1, 2), (2, 3), (3, 0)):
            core.add_segment(sketch, first, second)
        core.solve(sketch, recompute=True)
        refs = helix.order_path_refs(
            [tuple(float(c) for c in point) for point in sketch.Points],
            core.segments(sketch),
            core.arcs(sketch),
            [0, 1, 2, 3],
            [],
        )
        spec = {
            "kind": "path",
            "path": refs,
            "closed": True,
            "hand": "Right",
            "pitch": 200.0,
            "pitch_mode": "Average",
            "start_radius": 10.0,
            "end_radius": 10.0,
            "start_condition": "Free",
            "end_condition": "Free",
        }
        index, message = core.add_helix(sketch, spec)
        assert index == 0 and "locked" in message.lower(), (index, message)
        entry = core.helices(sketch)[0]
        assert entry["closed"] is True, entry
        assert 0.0 < entry["pitch"] < 200.0, entry
        params = core.helix_parameters(sketch, 0)
        assert params["closed"] is True, params
        assert abs(params["pitch"] - entry["pitch"]) < 1e-6, params
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        helix_edges = [
            edge
            for edge in sketch.Shape.Edges
            if edge.Curve.TypeId == "Part::GeomBSplineCurve"
        ]
        assert len(helix_edges) == 1
        assert helix_edges[0].Closed and not helix_edges[0].Curve.isPeriodic()
        curve = core.helix_curve_points(sketch, 0)
        assert curve is not None and len(curve) > 20
        assert _point_close(curve[0], curve[-1], 1e-6), (curve[0], curve[-1])

        left_spec = dict(spec, hand="Left", pitch=50.0)
        left_index, left_message = core.add_helix(sketch, left_spec)
        assert left_index == 1 and "locked" in left_message.lower(), (
            left_index,
            left_message,
        )
        left_curve = core.helix_curve_points(sketch, 1)
        assert _point_close(left_curve[0], left_curve[-1], 1e-6)
        assert entry["pitch"] != core.helices(sketch)[1]["pitch"]

        ok, _message = core.update_helix(
            sketch, 1, dict(left_spec, closed=False)
        )
        assert ok and core.helices(sketch)[1]["closed"] is False
        ok, message = core.update_helix(sketch, 1, left_spec)
        assert ok and "locked" in message.lower(), message
        assert core.helices(sketch)[1]["closed"] is True
        assert core.helix_parameters(sketch, 1)["closed"] is True
        assert _point_close(
            core.helix_curve_points(sketch, 1)[0],
            core.helix_curve_points(sketch, 1)[-1],
            1e-6,
        )

        for bad, expected in (
            (dict(spec, path=[["Segment", 0, False]]), "circuit"),
            (dict(spec, start_radius=5.0), "same start and end radius"),
            (
                dict(spec, start_condition="Parallel"),
                "same start and end condition",
            ),
            (dict(spec, expressions={"pitch": "50 mm"}), "expressions"),
        ):
            bad_index, bad_message = core.add_helix(sketch, bad)
            assert bad_index is None and expected in bad_message.lower(), (
                bad_index,
                bad_message,
            )
        assert len(core.helices(sketch)) == 2

        open_index, _open_message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Segment", 0, False]],
                "hand": "Right",
                "pitch": 20.0,
                "start_radius": 5.0,
                "end_radius": 5.0,
            },
        )
        assert open_index == 2
        assert core.helices(sketch)[2]["closed"] is False
    finally:
        App.closeDocument(document.Name)


def test_closed_path_helix_on_a_circuit_of_arcs():
    document = App.newDocument("closed_helix_arcs")
    try:
        sketch = core.create(document)
        for point in ((50, 0, 0), (0, 50, 0), (-50, 0, 0), (0, -50, 0)):
            core.add_point(sketch, point)
        core.add_arc(sketch, 0, 1, 2)
        core.add_arc(sketch, 2, 3, 0)
        core.solve(sketch, recompute=True)
        refs = helix.order_path_refs(
            [tuple(float(c) for c in point) for point in sketch.Points],
            core.segments(sketch),
            core.arcs(sketch),
            [],
            [0, 1],
        )
        index, message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": refs,
                "closed": True,
                "hand": "Left",
                "pitch": 20.0,
                "pitch_mode": "Minimum",
                "start_radius": 5.0,
                "end_radius": 5.0,
                "start_condition": "Parallel",
                "end_condition": "Parallel",
            },
        )
        assert index == 0, message
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        params = core.helix_parameters(sketch, 0)
        assert params["closed"] is True, params
        curve = core.helix_curve_points(sketch, 0)
        assert _point_close(curve[0], curve[-1], 1e-6), (curve[0], curve[-1])
        types = [edge.Curve.TypeId for edge in sketch.Shape.Edges]
        assert "Part::GeomBSplineCurve" in types, types
    finally:
        App.closeDocument(document.Name)


def test_closed_path_helix_on_a_circle():
    document = App.newDocument("closed_helix_circle")
    try:
        sketch = core.create(document)
        centre = core.add_point(sketch, (0, 0, 0))
        rim = core.add_point(sketch, (50, 0, 0))
        circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
        core.solve(sketch, recompute=True)
        refs = helix.order_path_refs(
            [tuple(float(c) for c in point) for point in sketch.Points],
            core.segments(sketch),
            core.arcs(sketch),
            [],
            [],
            [circle],
            core.circles(sketch),
            core.circle_normals(sketch),
        )
        assert refs == [["Circle", circle, False]], refs
        spec = {
            "kind": "path",
            "path": refs,
            "closed": True,
            "hand": "Right",
            "pitch": 20.0,
            "pitch_mode": "Average",
            "start_radius": 5.0,
            "end_radius": 5.0,
            "start_condition": "Free",
            "end_condition": "Free",
        }
        index, message = core.add_helix(sketch, spec)
        assert index == 0 and "locked" in message.lower(), (index, message)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        entry = core.helices(sketch)[0]
        assert entry["closed"] is True and entry["path"] == refs, entry
        params = core.helix_parameters(sketch, 0)
        assert params["closed"] is True and params["pitch"] < 20.0, params
        curve = core.helix_curve_points(sketch, 0)
        assert curve is not None and len(curve) > 20
        assert _point_close(curve[0], curve[-1], 1e-6), (curve[0], curve[-1])
        types = [edge.Curve.TypeId for edge in sketch.Shape.Edges]
        assert "Part::GeomBSplineCurve" in types, types
        clock_rows = [
            row
            for row in core.constraints_of(sketch)
            if row.get("type") == "ClockAngle"
        ]
        assert clock_rows and all(
            row.get("path_kind") == "Circle" for row in clock_rows
        ), clock_rows

        row_index = core.find_clock_constraint(sketch, entry["start_line"])
        assert row_index is not None
        assert core.set_constraint_value(sketch, row_index, 90.0)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        curve = core.helix_curve_points(sketch, 0)
        assert _point_close(curve[0], curve[-1], 1e-6), (curve[0], curve[-1])
        params = core.helix_parameters(sketch, 0)
        assert abs(params["start_clock"] - 90.0) < 1e-6, params

        snapshot = core.copy_elements(sketch, helices=[0])
        assert len(snapshot.get("circles") or []) == 1, snapshot
        pasted = core.paste_elements(sketch, snapshot)
        assert pasted and len(pasted["circles"]) == 1, pasted
        entries = core.helices(sketch)
        assert len(entries) == 2, entries
        assert entries[1]["path"] == [["Circle", pasted["circles"][0], False]]
        pasted_curve = core.helix_curve_points(sketch, 1)
        assert pasted_curve is not None
        assert _point_close(pasted_curve[0], pasted_curve[-1], 1e-6)

        assert core.delete_circle(sketch, 0)
        remaining = core.helices(sketch)
        assert len(remaining) == 1, remaining
        assert remaining[0]["path"] == [["Circle", 0, False]], remaining[0]["path"]
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        remaining_curve = core.helix_curve_points(sketch, 0)
        assert remaining_curve is not None
        assert _point_close(remaining_curve[0], remaining_curve[-1], 1e-6)
    finally:
        App.closeDocument(document.Name)


def test_open_path_helix_reports_three_pitches_and_free_clocks():
    document = App.newDocument("helix_three_pitches")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (100, 0, 0))
        segment = core.add_segment(sketch, first, second)
        index, message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Segment", segment, False]],
                "hand": "Right",
                "pitch": 20.0,
                "pitch_mode": "Average",
                "start_radius": 10.0,
                "end_radius": 10.0,
                "start_condition": "Free",
                "end_condition": "Free",
            },
        )
        assert index == 0 and message == "", (index, message)
        core.solve(sketch, recompute=True)
        params = core.helix_parameters(sketch, 0)
        assert set(params["pitch_values"]) == {"Average", "Minimum", "Maximum"}
        for name in ("Average", "Minimum", "Maximum"):
            assert abs(params["pitch_values"][name] - 20.0) < 1e-6, params
        assert params["lock_clocks"] is True
        assert abs(params["end_clock"]) < 1e-6, params

        entry = core.helices(sketch)[0]
        spec = {
            "kind": "path",
            "path": entry["path"],
            "hand": "Right",
            "pitch": 20.0,
            "pitch_mode": "Average",
            "start_radius": 10.0,
            "end_radius": 10.0,
            "start_condition": "Free",
            "end_condition": "Free",
            "closed": False,
            "start_clock": 0.0,
            "end_clock": 90.0,
            "lock_clocks": False,
            "clock_drive": True,
            "base_turns": 5,
        }
        ok, message = core.update_helix(sketch, 0, spec)
        assert ok, message
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        params = core.helix_parameters(sketch, 0)
        assert params["lock_clocks"] is False, params
        assert abs(params["start_clock"]) < 1e-6, params
        assert abs(params["end_clock"] - 90.0) < 1e-6, params
        assert abs(params["pitch"] - 100.0 / 5.25) < 1e-4, params
        for name in ("Average", "Minimum", "Maximum"):
            assert abs(params["pitch_values"][name] - 100.0 / 5.25) < 1e-4
        curve = core.helix_curve_points(sketch, 0)
        assert curve is not None and len(curve) > 20

        # With the clocks free, moving the start clock changes the turn fraction
        # and the pitch follows.
        spec["start_clock"] = 30.0
        ok, message = core.update_helix(sketch, 0, spec)
        assert ok, message
        core.solve(sketch, recompute=True)
        params = core.helix_parameters(sketch, 0)
        assert abs(params["start_clock"] - 30.0) < 1e-6, params
        assert abs(params["pitch"] - 100.0 / (5.0 + 1.0 / 6.0)) < 1e-4, params

        # Moving a clock across the 0/360 boundary uses the shortest signed
        # angle, so the pitch updates by a small nominal amount.
        spec["start_clock"] = 30.0
        spec["end_clock"] = 0.0
        spec["turns"] = 5.0 + 1.0 / 6.0
        ok, message = core.update_helix(sketch, 0, spec)
        assert ok, message
        core.solve(sketch, recompute=True)
        params = core.helix_parameters(sketch, 0)
        expected = 100.0 / (5.0 - 1.0 / 12.0)
        assert abs(params["pitch"] - expected) < 1e-4, params
        assert abs(params["end_clock"]) < 1e-6, params

        # Locking the clocks and pitch lets the pitch drive the turn count again.
        spec["end_clock"] = 30.0
        spec["lock_clocks"] = True
        spec["pitch"] = 25.0
        ok, message = core.update_helix(sketch, 0, spec)
        assert ok, message
        core.solve(sketch, recompute=True)
        params = core.helix_parameters(sketch, 0)
        assert abs(params["pitch"] - 25.0) < 1e-4, params
        assert abs(params["end_clock"] - 30.0) < 1e-4, params
    finally:
        App.closeDocument(document.Name)


def test_closed_helix_accepts_radius_and_clock_expressions():
    document = App.newDocument("closed_helix_expressions")
    try:
        sheet = document.addObject("Spreadsheet::Sheet", "Sheet")
        sheet.set("A1", "6 mm")
        sheet.setAlias("A1", "r")
        sheet.set("A2", "45 deg")
        sheet.setAlias("A2", "a")
        document.recompute()
        sketch = core.create(document)
        for point in ((0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)):
            core.add_point(sketch, point)
        for first, second in ((0, 1), (1, 2), (2, 3), (3, 0)):
            core.add_segment(sketch, first, second)
        core.solve(sketch, recompute=True)
        refs = helix.order_path_refs(
            [tuple(float(c) for c in point) for point in sketch.Points],
            core.segments(sketch),
            core.arcs(sketch),
            [0, 1, 2, 3],
            [],
        )
        index, message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": refs,
                "closed": True,
                "hand": "Right",
                "pitch": 20.0,
                "pitch_mode": "Average",
                "start_radius": 6.0,
                "end_radius": 6.0,
                "start_condition": "Free",
                "end_condition": "Free",
                "expressions": {
                    "start_radius": "Sheet.r",
                    "start_clock": "Sheet.a",
                },
            },
        )
        assert index == 0, message
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        entry = core.helices(sketch)[0]
        props = entry["expression_properties"]
        assert set(props) == {"start_radius", "start_clock"}, props
        assert sketch.getTypeIdOfProperty(props["start_radius"]) == (
            "App::PropertyLength"
        )
        assert sketch.getTypeIdOfProperty(props["start_clock"]) == (
            "App::PropertyAngle"
        )
        params = core.helix_parameters(sketch, 0)
        assert params["closed"] is True, params
        assert abs(params["start_radius"] - 6.0) < 1e-6, params
        assert abs(params["start_clock"] - 45.0) < 1e-6, params
        assert params["expressions"] == {
            "start_radius": "Sheet.r",
            "start_clock": "Sheet.a",
        }, params
        curve = core.helix_curve_points(sketch, 0)
        assert _point_close(curve[0], curve[-1], 1e-6)

        sheet.set("A1", "8 mm")
        sheet.set("A2", "90 deg")
        document.recompute()
        params = core.helix_parameters(sketch, 0)
        assert abs(params["start_radius"] - 8.0) < 1e-4, params
        assert abs(params["start_clock"] - 90.0) < 1e-4, params
        curve = core.helix_curve_points(sketch, 0)
        assert _point_close(curve[0], curve[-1], 1e-6)

        # Closed loop pitch fields do not take expressions.
        bad_index, bad_message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": refs,
                "closed": True,
                "hand": "Right",
                "pitch": 20.0,
                "pitch_mode": "Average",
                "start_radius": 8.0,
                "end_radius": 8.0,
                "start_condition": "Free",
                "end_condition": "Free",
                "expressions": {"pitch": "Sheet.r"},
            },
        )
        assert bad_index is None and "expressions" in bad_message.lower(), (
            bad_index,
            bad_message,
        )
        assert core.set_helix_expression(sketch, 0, "start_radius", "Sheet.r")
        core.solve(sketch, recompute=True)
        assert abs(core.helix_parameters(sketch, 0)["start_radius"] - 8.0) < 1e-4
        try:
            core.set_helix_expression(sketch, 0, "pitch", "Sheet.r")
        except ValueError:
            pass
        else:
            raise AssertionError("accepted a closed helix pitch expression")
    finally:
        App.closeDocument(document.Name)


def test_step_closed_helix_pitch_returns_neighbour_values():
    document = App.newDocument("closed_helix_pitch_step")
    try:
        sketch = core.create(document)
        for point in ((0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)):
            core.add_point(sketch, point)
        for first, second in ((0, 1), (1, 2), (2, 3), (3, 0)):
            core.add_segment(sketch, first, second)
        core.solve(sketch, recompute=True)
        refs = helix.order_path_refs(
            [tuple(float(c) for c in point) for point in sketch.Points],
            core.segments(sketch),
            core.arcs(sketch),
            [0, 1, 2, 3],
            [],
        )
        index, message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": refs,
                "closed": True,
                "hand": "Right",
                "pitch": 80.0,
                "pitch_mode": "Average",
                "start_radius": 8.0,
                "end_radius": 8.0,
                "start_condition": "Free",
                "end_condition": "Free",
            },
        )
        assert index == 0, message
        core.solve(sketch, recompute=True)
        entry = core.helices(sketch)[0]
        params = core.helix_parameters(sketch, 0)
        spec = {
            "kind": "path",
            "path": entry["path"],
            "closed": True,
            "hand": params["hand"],
            "pitch": params["pitch"],
            "pitch_mode": "Average",
            "start_radius": params["start_radius"],
            "end_radius": params["end_radius"],
            "start_condition": params["start_condition"],
            "end_condition": params["end_condition"],
            "start_clock": params["start_clock"],
        }
        current = core.build_helix_candidate(sketch, spec)
        down = core.step_closed_helix_pitch(sketch, spec, "Average", -1)
        assert down is not None, current["turns"]
        assert down["turns"] > current["turns"]
        assert down["pitch"] < current["pitch_values"]["Average"]
        assert set(down["pitch_values"]) == {"Average", "Minimum", "Maximum"}
        up_spec = dict(spec, pitch=down["pitch"])
        up = core.step_closed_helix_pitch(sketch, up_spec, "Average", 1)
        assert up is not None
        assert abs(up["turns"] - current["turns"]) < 1e-6, (up, current)
        assert up["pitch"] > down["pitch"]
    finally:
        App.closeDocument(document.Name)


def test_turns_are_computed_and_editable_for_spiral_open_and_closed_helices():
    document = App.newDocument("helix_turns_three_cases")
    try:
        # Point spiral: turns are radius span / pitch, and editing turns sets pitch.
        spiral_sketch = core.create(document, name="SpiralTurns")
        index, message = core.add_helix(
            spiral_sketch,
            {
                "kind": "spiral",
                "centre": None,
                "normal": [0.0, 0.0, 1.0],
                "reference": [0.0, 1.0, 0.0],
                "hand": "Right",
                "pitch": 5.0,
                "start_radius": 5.0,
                "end_radius": 25.0,
            },
        )
        assert index == 0 and message == "", (index, message)
        core.solve(spiral_sketch, recompute=True)
        params = core.helix_parameters(spiral_sketch, 0)
        assert abs(params["turns"] - 4.0) < 1e-6, params
        assert abs(params["pitch"] - 5.0) < 1e-6, params
        spiral_spec = {
            "kind": "spiral",
            "centre": None,
            "normal": [0.0, 0.0, 1.0],
            "reference": [0.0, 1.0, 0.0],
            "hand": "Right",
            "pitch": 5.0,
            "start_radius": 5.0,
            "end_radius": 25.0,
            "turns": 8.0,
            "turn_drive": True,
        }
        ok, message = core.update_helix(spiral_sketch, 0, spiral_spec)
        assert ok, message
        core.solve(spiral_sketch, recompute=True)
        params = core.helix_parameters(spiral_sketch, 0)
        assert abs(params["turns"] - 8.0) < 1e-6, params
        assert abs(params["pitch"] - 2.5) < 1e-6, params
        spiral_spec["turn_drive"] = False
        spiral_spec.pop("turns")
        spiral_spec["pitch"] = 4.0
        ok, message = core.update_helix(spiral_sketch, 0, spiral_spec)
        assert ok, message
        core.solve(spiral_sketch, recompute=True)
        params = core.helix_parameters(spiral_sketch, 0)
        assert abs(params["turns"] - 5.0) < 1e-6, params

        # Open path: editing turns sets the active pitch, and pitch sets turns.
        open_sketch = core.create(document, name="OpenTurns")
        for point in ((0, 0, 0), (100, 0, 0), (100, 100, 0)):
            core.add_point(open_sketch, point)
        core.add_segment(open_sketch, 0, 1)
        core.add_segment(open_sketch, 1, 2)
        core.solve(open_sketch, recompute=True)
        open_spec = {
            "kind": "path",
            "path": [["Segment", 0, False], ["Segment", 1, False]],
            "hand": "Right",
            "pitch": 40.0,
            "pitch_mode": "Average",
            "start_radius": 10.0,
            "end_radius": 10.0,
            "start_condition": "Free",
            "end_condition": "Free",
            "closed": False,
            "lock_clocks": True,
        }
        index, message = core.add_helix(open_sketch, open_spec)
        assert index == 0 and message == "", (index, message)
        core.solve(open_sketch, recompute=True)
        params = core.helix_parameters(open_sketch, 0)
        assert abs(params["pitch"] - 40.0) < 1e-3, params
        initial_open_turns = params["turns"]
        assert 1.0 < initial_open_turns < 10.0, params
        open_spec["turns"] = 6.0
        open_spec["turn_drive"] = True
        ok, message = core.update_helix(open_sketch, 0, open_spec)
        assert ok, message
        core.solve(open_sketch, recompute=True)
        params = core.helix_parameters(open_sketch, 0)
        assert abs(params["turns"] - 6.0) < 1e-4, params
        assert abs(params["pitch"] - params["pitch_values"]["Average"]) < 1e-6
        turn_six_pitch = params["pitch"]
        open_spec["turn_drive"] = False
        open_spec.pop("turns")
        open_spec["pitch"] = 50.0
        ok, message = core.update_helix(open_sketch, 0, open_spec)
        assert ok, message
        core.solve(open_sketch, recompute=True)
        params = core.helix_parameters(open_sketch, 0)
        assert abs(params["pitch"] - 50.0) < 1e-3, params
        assert abs(params["turns"] - 6.0) > 0.1, params
        assert abs(params["pitch"] - turn_six_pitch) > 1e-3, params

        # Closed loop: editing turns snaps to the nearest allowed closed count.
        closed_sketch = core.create(document, name="ClosedTurns")
        for point in ((0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)):
            core.add_point(closed_sketch, point)
        for first, second in ((0, 1), (1, 2), (2, 3), (3, 0)):
            core.add_segment(closed_sketch, first, second)
        core.solve(closed_sketch, recompute=True)
        closed_spec = {
            "kind": "path",
            "path": [
                ["Segment", 0, False],
                ["Segment", 1, False],
                ["Segment", 2, False],
                ["Segment", 3, False],
            ],
            "hand": "Right",
            "pitch": 80.0,
            "pitch_mode": "Average",
            "start_radius": 8.0,
            "end_radius": 8.0,
            "start_condition": "Free",
            "end_condition": "Free",
            "closed": True,
            "start_clock": 0.0,
        }
        index, message = core.add_helix(closed_sketch, closed_spec)
        assert index == 0, message
        core.solve(closed_sketch, recompute=True)
        params = core.helix_parameters(closed_sketch, 0)
        assert params["turns"] >= 2.0, params
        closed_spec["turns"] = 3.3
        closed_spec["turn_drive"] = True
        ok, message = core.update_helix(closed_sketch, 0, closed_spec)
        assert ok, message
        core.solve(closed_sketch, recompute=True)
        params = core.helix_parameters(closed_sketch, 0)
        assert abs(params["turns"] - 3.0) < 1e-4, params
        assert abs(params["pitch"] - params["pitch_values"]["Average"]) < 1e-6
        curve = core.helix_curve_points(closed_sketch, 0)
        assert _point_close(curve[0], curve[-1], 1e-6)
    finally:
        App.closeDocument(document.Name)


def test_turns_expressions_drive_spiral_open_and_closed_helices():
    document = App.newDocument("helix_turns_expressions")
    document_name = document.Name
    path = None
    try:
        sheet = document.addObject("Spreadsheet::Sheet", "Sheet")
        sheet.set("A1", "8")
        sheet.setAlias("A1", "spiral_turns")
        sheet.set("A2", "6")
        sheet.setAlias("A2", "open_turns")
        sheet.set("A3", "4")
        sheet.setAlias("A3", "closed_turns")
        sheet.set("A4", "25 mm")
        sheet.setAlias("A4", "pitch")
        document.recompute()

        spiral_sketch = core.create(document, name="SpiralTurnsExpr")
        index, message = core.add_helix(
            spiral_sketch,
            {
                "kind": "spiral",
                "centre": None,
                "normal": [0.0, 0.0, 1.0],
                "reference": [0.0, 1.0, 0.0],
                "hand": "Right",
                "pitch": 5.0,
                "start_radius": 5.0,
                "end_radius": 25.0,
                "expressions": {"turns": "Sheet.spiral_turns"},
            },
        )
        assert index == 0 and message == "", (index, message)
        core.solve(spiral_sketch, recompute=True)
        entry = core.helices(spiral_sketch)[0]
        assert entry["expressions"] == {"turns": "Sheet.spiral_turns"}, entry
        prop = entry["expression_properties"]["turns"]
        assert spiral_sketch.getTypeIdOfProperty(prop) == "App::PropertyFloat"
        params = core.helix_parameters(spiral_sketch, 0)
        assert abs(params["turns"] - 8.0) < 1e-6, params
        assert abs(params["pitch"] - 2.5) < 1e-6, params
        sheet.set("A1", "10")
        document.recompute()
        params = core.helix_parameters(spiral_sketch, 0)
        assert abs(params["turns"] - 10.0) < 1e-6, params
        assert abs(params["pitch"] - 2.0) < 1e-6, params
        assert core.sync_expressions(spiral_sketch, solve_after=False) is False
        for bad in ("0.0001", "5 mm"):
            try:
                core.set_helix_expression(spiral_sketch, 0, "turns", bad)
            except ValueError as error:
                assert str(error), bad
            else:
                raise AssertionError(
                    "accepted bad spiral turns expression {!r}".format(bad)
                )
        try:
            core.evaluate_helix_expression(
                spiral_sketch,
                "turns",
                "0.5",
                spec={
                    "kind": "spiral",
                    "start_radius": 0.0,
                    "end_radius": 1e9,
                },
            )
        except ValueError as error:
            assert "1e9" in str(error), error
        else:
            raise AssertionError("accepted a spiral pitch above 1e9 mm")

        open_sketch = core.create(document, name="OpenTurnsExpr")
        for point in ((0, 0, 0), (100, 0, 0), (100, 100, 0)):
            core.add_point(open_sketch, point)
        core.add_segment(open_sketch, 0, 1)
        core.add_segment(open_sketch, 1, 2)
        core.solve(open_sketch, recompute=True)
        open_spec = {
            "kind": "path",
            "path": [["Segment", 0, False], ["Segment", 1, False]],
            "hand": "Right",
            "pitch": 40.0,
            "pitch_mode": "Average",
            "start_radius": 10.0,
            "end_radius": 10.0,
            "start_condition": "Free",
            "end_condition": "Free",
            "closed": False,
            "expressions": {"turns": "Sheet.open_turns"},
        }
        index, message = core.add_helix(open_sketch, open_spec)
        assert index == 0 and message == "", (index, message)
        core.solve(open_sketch, recompute=True)
        entry = core.helices(open_sketch)[0]
        assert open_sketch.getTypeIdOfProperty(
            entry["expression_properties"]["turns"]
        ) == "App::PropertyFloat"
        params = core.helix_parameters(open_sketch, 0)
        assert abs(params["turns"] - 6.0) < 1e-5, params
        assert abs(params["pitch"] - params["pitch_values"]["Average"]) < 1e-6
        sheet.set("A2", "4")
        document.recompute()
        params = core.helix_parameters(open_sketch, 0)
        assert abs(params["turns"] - 4.0) < 1e-5, params
        assert core.sync_expressions(open_sketch, solve_after=False) is False
        for bad in ("5 mm", "0", "0.5", "201"):
            try:
                core.set_helix_expression(open_sketch, 0, "turns", bad)
            except ValueError as error:
                assert str(error), bad
            else:
                raise AssertionError("accepted bad turns expression {!r}".format(bad))
        try:
            core.set_helix_expression(open_sketch, 0, "pitch", "Sheet.pitch")
        except ValueError as error:
            assert "either pitch or turns" in str(error).lower(), error
        else:
            raise AssertionError("accepted pitch and turns expressions together")
        assert core.evaluate_helix_expression(
            open_sketch, "turns", "Sheet.pitch / Sheet.pitch"
        ) == 1.0

        closed_sketch = core.create(document, name="ClosedTurnsExpr")
        for point in ((0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)):
            core.add_point(closed_sketch, point)
        for first, second in ((0, 1), (1, 2), (2, 3), (3, 0)):
            core.add_segment(closed_sketch, first, second)
        core.solve(closed_sketch, recompute=True)
        index, message = core.add_helix(
            closed_sketch,
            {
                "kind": "path",
                "path": [
                    ["Segment", 0, False],
                    ["Segment", 1, False],
                    ["Segment", 2, False],
                    ["Segment", 3, False],
                ],
                "hand": "Right",
                "pitch": 80.0,
                "pitch_mode": "Average",
                "start_radius": 8.0,
                "end_radius": 8.0,
                "start_condition": "Free",
                "end_condition": "Free",
                "closed": True,
                "start_clock": 0.0,
                "expressions": {"turns": "Sheet.closed_turns"},
            },
        )
        assert index == 0, message
        core.solve(closed_sketch, recompute=True)
        entry = core.helices(closed_sketch)[0]
        assert closed_sketch.getTypeIdOfProperty(
            entry["expression_properties"]["turns"]
        ) == "App::PropertyFloat"
        params = core.helix_parameters(closed_sketch, 0)
        assert abs(params["turns"] - 4.0) < 1e-5, params
        curve = core.helix_curve_points(closed_sketch, 0)
        assert _point_close(curve[0], curve[-1], 1e-6)
        sheet.set("A3", "5")
        document.recompute()
        params = core.helix_parameters(closed_sketch, 0)
        assert abs(params["turns"] - 5.0) < 1e-5, params
        curve = core.helix_curve_points(closed_sketch, 0)
        assert _point_close(curve[0], curve[-1], 1e-6)
        sheet.set("A3", "3.3")
        document.recompute()
        assert abs(
            core.evaluate_helix_expression(
                closed_sketch, "turns", "Sheet.closed_turns"
            )
            - 3.3
        ) < 1e-6
        params = core.helix_parameters(closed_sketch, 0)
        assert abs(params["turns"] - 3.0) < 1e-5, params
        curve = core.helix_curve_points(closed_sketch, 0)
        assert _point_close(curve[0], curve[-1], 1e-6)
        assert core.sync_expressions(closed_sketch, solve_after=False) is False
        try:
            core.evaluate_helix_expression(
                closed_sketch,
                "turns",
                "1",
                spec={"kind": "path", "closed": True},
            )
        except ValueError as error:
            assert "more than one turn" in str(error).lower(), error
        else:
            raise AssertionError("accepted one turn on a closed loop helix")

        path = os.path.join(
            tempfile.gettempdir(), "sketch3d_turns_expressions.FCStd"
        )
        if os.path.exists(path):
            os.remove(path)
        document.saveAs(path)
        App.closeDocument(document_name)
        reopened = App.openDocument(path)
        try:
            reopened_sheet = reopened.getObject("Sheet")
            reopened_sheet.set("A2", "5")
            reopened.recompute()
            reopened_open = reopened.getObject("OpenTurnsExpr")
            params = core.helix_parameters(reopened_open, 0)
            assert abs(params["turns"] - 5.0) < 1e-4, params
            assert params["expressions"]["turns"] == "Sheet.open_turns", params
        finally:
            App.closeDocument(reopened.Name)
    finally:
        if document_name in App.listDocuments():
            App.closeDocument(document_name)
        if path and os.path.exists(path):
            os.remove(path)


def test_closed_circle_helix_is_c2_and_sweeps_with_frenet():
    document = App.newDocument("closed_helix_sweep")
    try:
        sketch = core.create(document)
        centre = core.add_point(sketch, (0, 0, 0))
        rim = core.add_point(sketch, (50, 0, 0))
        circle = core.add_circle(sketch, centre, rim, (0, 0, 1))
        core.solve(sketch, recompute=True)
        refs = helix.order_path_refs(
            [tuple(float(c) for c in point) for point in sketch.Points],
            core.segments(sketch),
            core.arcs(sketch),
            [],
            [],
            [circle],
            core.circles(sketch),
            core.circle_normals(sketch),
        )
        index, message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": refs,
                "closed": True,
                "hand": "Right",
                "pitch": 20.0,
                "pitch_mode": "Average",
                "start_radius": 4.0,
                "end_radius": 4.0,
                "start_condition": "Free",
                "end_condition": "Free",
            },
        )
        assert index == 0 and "locked" in message.lower(), (index, message)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        helix_edges = [
            edge
            for edge in sketch.Shape.Edges
            if edge.Curve.TypeId == "Part::GeomBSplineCurve"
        ]
        assert len(helix_edges) == 1, [
            edge.Curve.TypeId for edge in sketch.Shape.Edges
        ]
        path_edge = helix_edges[0]
        assert path_edge.Closed
        assert path_edge.Curve.isPeriodic()
        first = path_edge.FirstParameter
        last = path_edge.LastParameter
        first_d2 = path_edge.Curve.getD2(first)[2]
        last_d2 = path_edge.Curve.getD2(last)[2]
        assert (first_d2 - last_d2).Length < 1e-7, (first_d2 - last_d2).Length

        start = path_edge.valueAt(first)
        tangent = path_edge.tangentAt(first)
        profile = document.addObject("Part::Feature", "Profile")
        profile.Shape = Part.Face(
            Part.Wire([Part.Circle(start, tangent, 1.0).toShape()])
        )
        path = document.addObject("Part::Feature", "SweepPath")
        path.Shape = path_edge
        sweep = document.addObject("Part::Sweep", "Sweep")
        sweep.Sections = [profile]
        sweep.Spine = (path, ["Edge1"])
        sweep.Solid = True
        sweep.Frenet = True
        document.recompute()
        solid = sweep.Shape
        assert not solid.isNull()
        assert solid.isValid(), sweep.State
        assert solid.isClosed()
        assert len(solid.Faces) == 1, len(solid.Faces)
        expected = math.pi * path_edge.Length
        assert abs(solid.Volume - expected) <= expected * 0.01, (
            solid.Volume,
            expected,
        )
    finally:
        App.closeDocument(document.Name)


def test_closed_circle_helix_handles_tilt_and_point_delete():
    document = App.newDocument("closed_circle_helix_tilt")
    try:
        sketch = core.create(document)
        centre = core.add_point(sketch, (0, 0, 0))
        rim = core.add_point(sketch, (40, 0, 0))
        normal = (0.0, 1.0 / math.sqrt(2.0), 1.0 / math.sqrt(2.0))
        circle = core.add_circle(sketch, centre, rim, normal)
        core.solve(sketch, recompute=True)
        index, message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Circle", circle, False]],
                "closed": True,
                "hand": "Left",
                "pitch": 20.0,
                "pitch_mode": "Minimum",
                "start_radius": 4.0,
                "end_radius": 4.0,
                "start_condition": "Parallel",
                "end_condition": "Parallel",
                "start_clock": 30.0,
            },
        )
        assert index == 0 and "locked" in message.lower(), (index, message)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        curve = core.helix_curve_points(sketch, 0)
        assert curve is not None and _point_close(curve[0], curve[-1], 1e-6)
        params = core.helix_parameters(sketch, 0)
        assert params["closed"] is True, params
        assert abs(params["start_clock"] - 30.0) < 1e-6, params
        entry = core.helices(sketch)[0]
        row_index = core.find_clock_constraint(sketch, entry["start_line"])
        assert core.set_constraint_value(sketch, row_index, 75.0)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        params = core.helix_parameters(sketch, 0)
        assert abs(params["start_clock"] - 75.0) < 1e-6, params
        curve = core.helix_curve_points(sketch, 0)
        assert curve is not None and _point_close(curve[0], curve[-1], 1e-6)

        assert core.delete_point(sketch, centre)
        assert core.circles(sketch) == [], core.circles(sketch)
        assert core.helices(sketch) == [], core.helices(sketch)
        assert core.segments(sketch) == [], core.segments(sketch)
        assert len(sketch.Points) == 1, [
            tuple(float(c) for c in point) for point in sketch.Points
        ]
        assert _point_close(tuple(sketch.Points[0]), (40.0, 0.0, 0.0), 1e-6)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
    finally:
        App.closeDocument(document.Name)


def test_tilted_circle_helix_scale_preview_matches_result():
    document = App.newDocument("circle_helix_scale_preview")
    try:
        sketch = core.create(document)
        centre = core.add_point(sketch, (0, 0, 0))
        rim = core.add_point(sketch, (50, 0, 0))
        normal = (0.0, 1.0 / math.sqrt(2.0), 1.0 / math.sqrt(2.0))
        circle = core.add_circle(sketch, centre, rim, normal)
        core.solve(sketch, recompute=True)
        index, message = core.add_helix(
            sketch,
            {
                "kind": "path",
                "path": [["Circle", circle, False]],
                "closed": True,
                "hand": "Left",
                "pitch": 20.0,
                "pitch_mode": "Average",
                "start_radius": 4.0,
                "end_radius": 4.0,
                "start_condition": "Free",
                "end_condition": "Free",
                "start_clock": 30.0,
            },
        )
        assert index == 0 and "locked" in message.lower(), (index, message)
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        before_points = [tuple(float(c) for c in point) for point in sketch.Points]
        before_curve = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(sketch, 0)
        ]
        info = core.selection_scale_info(sketch, helices=[0])
        assert info["ok"] is True, info
        assert circle in info["members"]["circles"], info["members"]
        anchor = (0.0, 0.0, 0.0)
        factors = (2.0, 0.5, 1.0)
        preview = core.selection_scale_preview(
            sketch,
            helices=[0],
            anchor=anchor,
            factors=factors,
            axes="world",
        )
        assert [tuple(float(c) for c in point) for point in sketch.Points] == before_points
        helix_preview = [row for row in preview if len(row) == len(before_curve)]
        assert helix_preview, [len(row) for row in preview]
        summary = core.scale_selection(
            sketch,
            helices=[0],
            anchor=anchor,
            factors=factors,
            axes="world",
        )
        assert summary["helices"] == 1 and summary["ellipses"] == 0, summary
        core.solve(sketch, recompute=True)
        assert sketch.SolvedOK, sketch.SolverMessage
        after_curve = [
            tuple(float(c) for c in point)
            for point in core.helix_curve_points(sketch, 0)
        ]
        assert len(after_curve) == len(before_curve)
        for actual, planned in zip(after_curve, helix_preview[0]):
            assert _point_close(actual, planned, 1e-4), (actual, planned)
        assert _point_close(after_curve[0], after_curve[-1], 1e-6)
        params = core.helix_parameters(sketch, 0)
        assert params["closed"] is True, params
        new_normal = core.circle_normals(sketch)[0]
        assert max(
            abs(new_normal[axis] - normal[axis]) for axis in range(3)
        ) > 0.05, new_normal
    finally:
        App.closeDocument(document.Name)


def test_closed_path_helix_handles_tilted_circuits_and_clock_edits():
    document = App.newDocument("closed_helix_tilted")
    try:
        def add_square(sketch, outline):
            for point in outline:
                core.add_point(sketch, point)
            for first, second in ((0, 1), (1, 2), (2, 3), (3, 0)):
                core.add_segment(sketch, first, second)
            core.solve(sketch, recompute=True)
            return helix.order_path_refs(
                [tuple(float(c) for c in point) for point in sketch.Points],
                core.segments(sketch),
                core.arcs(sketch),
                [0, 1, 2, 3],
                [],
            )

        vertical = core.create(document, name="ClosedVertical")
        vertical_refs = add_square(
            vertical, [(0, 0, 0), (100, 0, 0), (100, 0, 100), (0, 0, 100)]
        )
        index, message = core.add_helix(
            vertical,
            {
                "kind": "path",
                "path": vertical_refs,
                "closed": True,
                "hand": "Right",
                "pitch": 100.0,
                "start_radius": 10.0,
                "end_radius": 10.0,
            },
        )
        assert index == 0, message
        core.solve(vertical, recompute=True)
        assert vertical.SolvedOK, vertical.SolverMessage
        curve = core.helix_curve_points(vertical, 0)
        assert _point_close(curve[0], curve[-1], 1e-6), (curve[0], curve[-1])
        assert core.helix_parameters(vertical, 0)["closed"] is True

        skew = core.create(document, name="ClosedSkew")
        skew_refs = add_square(
            skew, [(0, 0, 0), (100, 0, 0), (100, 0, 100), (0, 40, 100)]
        )
        index, message = core.add_helix(
            skew,
            {
                "kind": "path",
                "path": skew_refs,
                "closed": True,
                "hand": "Left",
                "pitch": 100.0,
                "start_radius": 8.0,
                "end_radius": 8.0,
                "start_clock": 45.0,
            },
        )
        assert index == 0, message
        core.solve(skew, recompute=True)
        assert skew.SolvedOK, skew.SolverMessage
        curve = core.helix_curve_points(skew, 0)
        assert _point_close(curve[0], curve[-1], 1e-6), (curve[0], curve[-1])
        params = core.helix_parameters(skew, 0)
        assert params["closed"] is True, params
        assert abs(params["start_clock"] - 45.0) < 1e-6, params

        edited = core.create(document, name="ClosedClockEdit")
        edited_refs = add_square(
            edited, [(0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)]
        )
        index, message = core.add_helix(
            edited,
            {
                "kind": "path",
                "path": edited_refs,
                "closed": True,
                "hand": "Right",
                "pitch": 100.0,
                "start_radius": 10.0,
                "end_radius": 10.0,
            },
        )
        assert index == 0, message
        core.solve(edited, recompute=True)
        entry = core.helices(edited)[0]
        row_index = core.find_clock_constraint(edited, entry["start_line"])
        assert row_index is not None
        assert core.set_constraint_value(edited, row_index, 90.0)
        core.solve(edited, recompute=True)
        assert edited.SolvedOK, edited.SolverMessage
        curve = core.helix_curve_points(edited, 0)
        assert _point_close(curve[0], curve[-1], 1e-6), (curve[0], curve[-1])
        params = core.helix_parameters(edited, 0)
        assert params["closed"] is True, params
        assert abs(params["start_clock"] - 90.0) < 1e-6, params
        clock_rows = [
            row
            for row in core.constraints_of(edited)
            if row.get("type") == "ClockAngle"
        ]
        assert clock_rows and all(
            row.get("normal") and row.get("reference") for row in clock_rows
        ), clock_rows
    finally:
        App.closeDocument(document.Name)


def test_an_open_segment_chain_is_filleted_at_every_corner():
    """A multi-selected open chain rounds every joined corner it owns."""
    document = App.newDocument("sketch3d_open_fillet_chain")
    try:
        sketch = core.create(document)
        points = [
            core.add_point(sketch, position)
            for position in ((0, 0, 0), (10, 0, 0), (10, 10, 0), (20, 10, 0))
        ]
        segments = [
            core.add_segment(sketch, points[index], points[index + 1])
            for index in range(3)
        ]
        limit, problem = core.fillet_chain_limit(sketch, segments)
        assert abs(limit - 5.0) < 1e-9, (limit, problem)
        ok, message = core.fillet_chain(
            sketch, segments, 2.0, keep_corner=False
        )
        assert ok, message
        assert len(core.arcs(sketch)) == 2, core.arcs(sketch)
        assert len(core.segments(sketch)) == 3, core.segments(sketch)
        assert len(sketch.Points) == 8, len(sketch.Points)
        assert "Filleted 2 corners" in message, message
    finally:
        App.closeDocument(document.Name)


def test_a_closed_segment_chain_is_chamfered_at_every_corner():
    """A closed multi-selected chain cuts all its corners, including the seam."""
    document = App.newDocument("sketch3d_closed_chamfer_chain")
    try:
        sketch = core.create(document)
        points = [
            core.add_point(sketch, position)
            for position in ((0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0))
        ]
        segments = [
            core.add_segment(sketch, points[index], points[(index + 1) % 4])
            for index in range(4)
        ]
        limit, problem = core.chamfer_chain_limit(sketch, segments)
        assert abs(limit - 5.0) < 1e-9, (limit, problem)
        ok, message = core.chamfer_chain(
            sketch, segments, 2.0, keep_corner=False
        )
        assert ok, message
        assert len(core.segments(sketch)) == 8, core.segments(sketch)
        assert len(sketch.Points) == 8, len(sketch.Points)
        assert len(core.arcs(sketch)) == 0, core.arcs(sketch)
        assert "Chamfered 4 corners" in message, message
        too_big, refusal = core.chamfer_chain(
            sketch, list(range(8)), 4.0, keep_corner=False
        )
        assert not too_big and refusal, refusal
    finally:
        App.closeDocument(document.Name)


def test_a_coincident_joined_chain_is_filleted_and_chamfered():
    """Separate endpoints tied by Coincident count as chain corners."""
    for tool in ("fillet", "chamfer"):
        document = App.newDocument("sketch3d_coincident_chain_" + tool)
        try:
            sketch = core.create(document)
            positions = (
                (0, 0, 0),
                (10, 0, 0),
                (10, 0, 0),
                (10, 10, 0),
                (10, 10, 0),
                (20, 10, 0),
            )
            points = [core.add_point(sketch, p) for p in positions]
            segments = [
                core.add_segment(sketch, points[0], points[1]),
                core.add_segment(sketch, points[2], points[3]),
                core.add_segment(sketch, points[4], points[5]),
            ]
            core.add_constraint(
                sketch, {"type": "Coincident", "refs": [points[1], points[2]]}
            )
            core.add_constraint(
                sketch, {"type": "Coincident", "refs": [points[3], points[4]]}
            )
            core.solve(sketch, recompute=True)
            if tool == "fillet":
                limit, problem = core.fillet_chain_limit(sketch, segments)
                assert abs(limit - 5.0) < 1e-9, (limit, problem)
                ok, message = core.fillet_chain(
                    sketch, segments, 2.0, keep_corner=False
                )
            else:
                limit, problem = core.chamfer_chain_limit(sketch, segments)
                assert abs(limit - 5.0) < 1e-9, (limit, problem)
                ok, message = core.chamfer_chain(
                    sketch, segments, 2.0, keep_corner=False
                )
            assert ok, message
            assert len(core.arcs(sketch)) == (2 if tool == "fillet" else 0)
            assert len(core.segments(sketch)) == (3 if tool == "fillet" else 5)
            assert not any(
                row.get("type") == "Coincident"
                for row in core.constraints_of(sketch)
            ), core.constraints_of(sketch)
        finally:
            App.closeDocument(document.Name)


def test_a_closed_coincident_chain_is_filleted_and_chamfered():
    """All four Coincident-joined corners of a closed loop are shaped."""
    for tool in ("fillet", "chamfer"):
        document = App.newDocument("sketch3d_closed_coincident_" + tool)
        try:
            sketch = core.create(document)
            positions = (
                (0, 0, 0),
                (10, 0, 0),
                (10, 0, 0),
                (10, 10, 0),
                (10, 10, 0),
                (0, 10, 0),
                (0, 10, 0),
                (0, 0, 0),
            )
            points = [core.add_point(sketch, p) for p in positions]
            segments = [
                core.add_segment(sketch, points[index], points[index + 1])
                for index in (0, 2, 4, 6)
            ]
            for first, second in ((1, 2), (3, 4), (5, 6), (7, 0)):
                core.add_constraint(
                    sketch,
                    {"type": "Coincident", "refs": [points[first], points[second]]},
                )
            core.solve(sketch, recompute=True)
            if tool == "fillet":
                ok, message = core.fillet_chain(
                    sketch, segments, 2.0, keep_corner=False
                )
            else:
                ok, message = core.chamfer_chain(
                    sketch, segments, 2.0, keep_corner=False
                )
            assert ok, message
            assert len(core.arcs(sketch)) == (4 if tool == "fillet" else 0)
            assert len(core.segments(sketch)) == (4 if tool == "fillet" else 8)
        finally:
            App.closeDocument(document.Name)


def test_a_coincident_chain_keeps_a_constraint_on_a_joined_end():
    """A Lock on one side of a Coincident joint stays on the merged corner."""
    document = App.newDocument("sketch3d_coincident_keep_lock")
    try:
        sketch = core.create(document)
        positions = (
            (0, 0, 0),
            (10, 0, 0),
            (10, 0, 0),
            (10, 10, 0),
            (10, 10, 0),
            (20, 10, 0),
        )
        points = [core.add_point(sketch, p) for p in positions]
        segments = [
            core.add_segment(sketch, points[0], points[1]),
            core.add_segment(sketch, points[2], points[3]),
            core.add_segment(sketch, points[4], points[5]),
        ]
        core.add_constraint(
            sketch, {"type": "Coincident", "refs": [points[1], points[2]]}
        )
        core.add_constraint(
            sketch, {"type": "Coincident", "refs": [points[3], points[4]]}
        )
        core.add_constraint(
            sketch,
            {"type": "Lock", "refs": [points[2]], "value": [10.0, 0.0, 0.0]},
        )
        core.solve(sketch, recompute=True)
        ok, message = core.fillet_chain(sketch, segments, 2.0, keep_corner=True)
        assert ok, message
        locks = [
            row
            for row in core.constraints_of(sketch)
            if row.get("type") == "Lock"
        ]
        assert len(locks) == 1, locks
    finally:
        App.closeDocument(document.Name)


def test_a_single_coincident_corner_pair_can_be_shaped():
    """Two Coincident-joined segments work with the single-corner tools too."""
    for tool in ("fillet", "chamfer"):
        document = App.newDocument("sketch3d_coincident_pair_" + tool)
        try:
            sketch = core.create(document)
            points = [
                core.add_point(sketch, p)
                for p in ((0, 0, 0), (10, 0, 0), (10, 0, 0), (10, 10, 0))
            ]
            first = core.add_segment(sketch, points[0], points[1])
            second = core.add_segment(sketch, points[2], points[3])
            core.add_constraint(
                sketch, {"type": "Coincident", "refs": [points[1], points[2]]}
            )
            core.solve(sketch, recompute=True)
            if tool == "fillet":
                ok, message = core.fillet_corner(
                    sketch, first, second, 2.0, keep_corner=False
                )
            else:
                ok, message = core.chamfer_corner(
                    sketch, first, second, 2.0, keep_corner=False
                )
            assert ok, message
            assert len(core.arcs(sketch)) == (1 if tool == "fillet" else 0)
            assert len(core.segments(sketch)) == (2 if tool == "fillet" else 3)
        finally:
            App.closeDocument(document.Name)


def test_trimex_core_line_arc_and_bspline_geometry():
    """3D Trimex extends and trims a line, an arc and a real B-spline."""

    def near_vector(actual, expected, tolerance=1e-5):
        return all(
            abs(float(a) - float(b)) <= tolerance
            for a, b in zip(actual, expected)
        )

    # A line extends and trims from either end point.
    document = App.newDocument("sketch3d_trimex_line")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (10, 0, 0))
        core.add_segment(sketch, first, second)
        assert core.trimex_info(sketch, points=[second], segments=[0])["ok"]
        assert not core.trimex_info(sketch, points=[], segments=[0])["ok"]
        end_only = core.trimex_info(sketch, points=[second])
        assert end_only["ok"] and end_only["kind"] == "Segment"
        assert end_only["index"] == 0 and end_only["endpoint"] == "end"
        preview = core.trimex_preview(
            sketch, points=[second], segments=[0], amount=4.0
        )
        assert len(preview) == 1, preview
        assert near_vector(preview[0][-1], (14, 0, 0))
        summary = core.trimex_apply(
            sketch, points=[second], segments=[0], amount=4.0
        )
        assert summary["action"] == "Extended"
        assert summary["kind"] == "Segment"
        assert abs(summary["length_before"] - 10.0) < 1e-6
        assert abs(summary["length_after"] - 14.0) < 1e-6
        assert near_vector(tuple(sketch.Points[second]), (14, 0, 0))
        summary = core.trimex_apply(
            sketch, points=[first], segments=[0], amount=-5.0
        )
        assert summary["action"] == "Trimmed"
        assert near_vector(tuple(sketch.Points[first]), (5, 0, 0))
        try:
            core.trimex_apply(sketch, points=[first], segments=[0], amount=-20.0)
            raise AssertionError("an over-trim was accepted")
        except ValueError as error:
            assert "too large" in str(error), str(error)
        try:
            core.trimex_preview(sketch, points=[first], segments=[0], amount=0.0)
            raise AssertionError("a zero amount was accepted")
        except ValueError as error:
            assert "positive amount" in str(error), str(error)
        core.add_constraint(
            sketch, {"type": "Lock", "refs": [second], "value": [14, 0, 0]}
        )
        locked = core.trimex_info(sketch, points=[second], segments=[0])
        assert not locked["ok"] and "locked" in locked["reason"].lower(), locked
    finally:
        App.closeDocument(document.Name)

    # An arc extends along its tangent and trims back by arc length.
    document = App.newDocument("sketch3d_trimex_arc")
    try:
        sketch = core.create(document)
        start = core.add_point(sketch, (10, 0, 0))
        middle = core.add_point(
            sketch,
            (10 * math.cos(math.pi / 4), 10 * math.sin(math.pi / 4), 0),
        )
        end = core.add_point(sketch, (0, 10, 0))
        core.add_arc(sketch, start, middle, end)
        info = core.trimex_info(sketch, points=[end], arcs=[0])
        assert info["ok"] and info["endpoint"] == "end", info
        end_only = core.trimex_info(sketch, points=[end])
        assert end_only["ok"] and end_only["kind"] == "Arc", end_only
        assert end_only["index"] == 0 and end_only["endpoint"] == "end"
        middle_only = core.trimex_info(sketch, points=[middle])
        assert not middle_only["ok"], middle_only
        middle_info = core.trimex_info(sketch, points=[middle], arcs=[0])
        assert not middle_info["ok"] and "middle" in middle_info["reason"].lower()
        expected_end = (
            10 * math.cos(math.pi / 2 + 0.5),
            10 * math.sin(math.pi / 2 + 0.5),
            0,
        )
        preview = core.trimex_preview(sketch, points=[end], arcs=[0], amount=5.0)
        assert near_vector(preview[0][-1], expected_end), preview[0][-1]
        summary = core.trimex_apply(sketch, points=[end], arcs=[0], amount=5.0)
        assert summary["action"] == "Extended"
        assert abs(summary["length_after"] - summary["length_before"] - 5.0) < 1e-6
        assert near_vector(tuple(sketch.Points[end]), expected_end)
        assert near_vector(
            tuple(sketch.Points[middle]),
            (10 * math.cos(math.pi / 4), 10 * math.sin(math.pi / 4), 0),
        )
        summary = core.trimex_apply(sketch, points=[end], arcs=[0], amount=-5.0)
        assert summary["action"] == "Trimmed"
        assert near_vector(tuple(sketch.Points[end]), (0, 10, 0))
        summary = core.trimex_apply(sketch, points=[start], arcs=[0], amount=-2.0)
        assert abs(summary["length_before"] - summary["length_after"] - 2.0) < 1e-6
        assert near_vector(
            tuple(sketch.Points[start]),
            (10 * math.cos(0.2), 10 * math.sin(0.2), 0),
        )
        try:
            core.trimex_apply(sketch, points=[end], arcs=[0], amount=-100.0)
            raise AssertionError("an over-trim was accepted")
        except ValueError as error:
            assert "too large" in str(error), str(error)
    finally:
        App.closeDocument(document.Name)

    # A real B-spline extends and trims tangentially at either pole end.
    document = App.newDocument("sketch3d_trimex_bspline")
    try:
        sketch = core.create(document)
        poles = [(0, 0, 0), (1, 2, 0), (3, 3, 0), (6, 1, 0), (9, 2, 0)]
        indices = [core.add_point(sketch, pole) for pole in poles]
        core.add_bspline(
            sketch,
            {
                "poles": indices,
                "degree": 3,
                "knots": [0.0, 0.5, 1.0],
                "multiplicities": [4, 1, 4],
                "weights": [1.0] * 5,
                "periodic": False,
            },
        )
        old_length = core.bspline_shape(sketch, 0).Length
        info = core.trimex_info(sketch, points=[indices[-1]], bsplines=[0])
        assert info["ok"] and info["endpoint"] == "end", info
        end_only = core.trimex_info(sketch, points=[indices[-1]])
        assert end_only["ok"] and end_only["kind"] == "BSpline", end_only
        assert end_only["index"] == 0 and end_only["endpoint"] == "end"
        interior_only = core.trimex_info(sketch, points=[indices[2]])
        assert not interior_only["ok"], interior_only
        pole_and_end = core.trimex_info(
            sketch, points=[indices[2], indices[-1]]
        )
        assert pole_and_end["ok"] and pole_and_end["kind"] == "BSpline"
        assert pole_and_end["endpoint"] == "end"
        explicit_poles = core.trimex_info(
            sketch, points=[indices[2], indices[-1]], bsplines=[0]
        )
        assert explicit_poles["ok"] and explicit_poles["kind"] == "BSpline"
        assert explicit_poles["endpoint"] == "end"
        before = [tuple(float(c) for c in point) for point in sketch.Points]
        preview = core.trimex_preview(
            sketch, points=[indices[-1]], bsplines=[0], amount=4.0
        )
        far = (12.794733192202054, 3.264911064067352, 0.0)
        assert near_vector(preview[0][-1], far), preview[0][-1]
        assert [tuple(float(c) for c in point) for point in sketch.Points] == before
        summary = core.trimex_apply(
            sketch, points=[indices[-1]], bsplines=[0], amount=4.0
        )
        assert summary["action"] == "Extended"
        assert summary["kind"] == "BSpline"
        assert abs(summary["length_after"] - old_length - 4.0) < 1e-4
        assert len(sketch.Points) == len(core.bspline_poles(sketch, 0))
        assert near_vector(core.bspline_curve_points(sketch, 0)[-1], far)
        assert summary["point"] in core.bspline_poles(sketch, 0)
        trimmed = core.trimex_apply(
            sketch, points=[summary["point"]], bsplines=[0], amount=-3.0
        )
        assert trimmed["action"] == "Trimmed"
        assert abs(
            trimmed["length_after"] - (summary["length_after"] - 3.0)
        ) < 1e-4
        start_pole = core.bspline_poles(sketch, 0)[0]
        extended = core.trimex_apply(
            sketch, points=[start_pole], bsplines=[0], amount=2.0
        )
        assert extended["action"] == "Extended"
        assert abs(
            extended["length_after"] - extended["length_before"] - 2.0
        ) < 1e-4
        assert len(sketch.Points) == len(core.bspline_poles(sketch, 0))
    finally:
        App.closeDocument(document.Name)

    # Grouped geometry is refused.
    document = App.newDocument("sketch3d_trimex_group")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        second = core.add_point(sketch, (8, 0, 0))
        core.add_segment(sketch, first, second)
        core.group_elements(sketch, segments=[0])
        grouped = core.trimex_info(sketch, points=[second], segments=[0])
        assert not grouped["ok"] and "ungroup" in grouped["reason"].lower()
    finally:
        App.closeDocument(document.Name)

    # A grouped arc middle or B-spline interior pole is refused too.
    document = App.newDocument("sketch3d_trimex_group_control")
    try:
        sketch = core.create(document)
        start = core.add_point(sketch, (10, 0, 0))
        middle = core.add_point(sketch, (0, 10, 0))
        end = core.add_point(sketch, (-10, 0, 0))
        core.add_arc(sketch, start, middle, end)
        core.group_elements(sketch, points=[middle])
        grouped_arc = core.trimex_info(sketch, points=[start], arcs=[0])
        assert not grouped_arc["ok"], grouped_arc
        assert "ungroup" in grouped_arc["reason"].lower(), grouped_arc

        curve_sketch = core.create(document)
        poles = [(0, 0, 0), (1, 2, 0), (3, 3, 0), (6, 1, 0), (9, 2, 0)]
        indices = [core.add_point(curve_sketch, pole) for pole in poles]
        core.add_bspline(
            curve_sketch,
            {
                "poles": indices,
                "degree": 3,
                "knots": [0.0, 0.5, 1.0],
                "multiplicities": [4, 1, 4],
                "weights": [1.0] * 5,
                "periodic": False,
            },
        )
        core.group_elements(curve_sketch, points=[indices[2]])
        grouped_curve = core.trimex_info(
            curve_sketch, points=[indices[-1]], bsplines=[0]
        )
        assert not grouped_curve["ok"], grouped_curve
        assert "ungroup" in grouped_curve["reason"].lower(), grouped_curve
    finally:
        App.closeDocument(document.Name)


def test_knot_creates_closed_overhand_bspline_with_size_and_tightness():
    """3D Knot makes a closed periodic overhand-knot B-spline in free space."""

    def near(actual, expected, tolerance=1e-5):
        return abs(float(actual) - float(expected)) <= tolerance

    document = App.newDocument("sketch3d_knot")
    try:
        sketch = core.create(document)
        origin = tuple(float(c) for c in sketch.PlaneOrigin)
        points = core.knot_points(
            sketch, kind="Simple overhand knot", tightness=1.0, size=20.0
        )
        assert len(points) == core.KNOT_SAMPLES
        spans = [
            max(point[axis] for point in points)
            - min(point[axis] for point in points)
            for axis in range(3)
        ]
        assert near(max(spans), 20.0), spans
        assert spans[2] > 3.0, spans
        for axis in range(3):
            centre = (
                max(point[axis] for point in points)
                + min(point[axis] for point in points)
            ) * 0.5
            assert near(centre, origin[axis]), (axis, centre, origin)

        summary = core.add_knot(
            sketch, kind="overhand", tightness=1.0, size=20.0
        )
        assert summary["ok"] is True
        assert summary["index"] == 0
        assert summary["kind"] == "overhand"
        assert summary["label"] == "Simple overhand knot"
        assert summary["tightness"] == 1.0 and summary["size"] == 20.0
        assert len(core.bsplines(sketch)) == 1
        entry = core.bsplines(sketch)[0]
        assert entry["periodic"] is True
        assert entry["degree"] == 3
        poles = core.bspline_poles(sketch, 0)
        assert len(poles) == len(entry["poles"]) and len(poles) > 20
        shape = core.bspline_shape(sketch, 0)
        assert shape is not None and shape.isClosed() and shape.isValid()
        box = shape.BoundBox
        assert near(max(box.XLength, box.YLength, box.ZLength), 20.0, 1e-4)
        assert box.ZLength > 3.0, box.ZLength
        sampled = core.bspline_curve_points(sketch, 0)
        assert sampled and all(
            math.isfinite(coordinate)
            for point in sampled
            for coordinate in point
        )

        # Default arguments create the same overhand knot as a second curve.
        default = core.add_knot(sketch)
        assert default["kind"] == "overhand"
        assert default["index"] == 1
        assert len(core.bsplines(sketch)) == 2

        # Size scales the knot linearly without changing its proportions.
        larger = core.knot_points(sketch, tightness=1.0, size=40.0)
        larger_spans = [
            max(point[axis] for point in larger)
            - min(point[axis] for point in larger)
            for axis in range(3)
        ]
        for small_span, large_span in zip(spans, larger_spans):
            assert near(large_span, small_span * 2.0), (small_span, large_span)

        # Tightness changes the knot shape while size keeps the same span.
        tighter = core.knot_points(sketch, tightness=3.0, size=20.0)
        tighter_spans = [
            max(point[axis] for point in tighter)
            - min(point[axis] for point in tighter)
            for axis in range(3)
        ]
        assert near(max(tighter_spans), 20.0), tighter_spans
        assert tighter_spans[2] > spans[2] + 1.0, (spans, tighter_spans)
        assert any(
            not near(a, b)
            for first, second in zip(points, tighter)
            for a, b in zip(first, second)
        )

        # The knot is placed around the given origin and normal in free space.
        shifted = core.knot_points(
            sketch, tightness=1.0, size=10.0, origin=(5, 6, 7), normal=(0, 1, 0)
        )
        for axis, wanted in enumerate((5.0, 6.0, 7.0)):
            centre = (
                max(point[axis] for point in shifted)
                + min(point[axis] for point in shifted)
            ) * 0.5
            assert near(centre, wanted), (axis, centre, wanted)
        shifted_spans = [
            max(point[axis] for point in shifted)
            - min(point[axis] for point in shifted)
            for axis in range(3)
        ]
        assert near(max(shifted_spans), 10.0), shifted_spans
        assert shifted_spans[1] > 1.5, shifted_spans

        for kwargs, expected in (
            ({"kind": "nope"}, "unknown knot type"),
            ({"tightness": 0.0}, "greater than zero"),
            ({"size": -1.0}, "greater than zero"),
        ):
            try:
                core.add_knot(sketch, **kwargs)
                raise AssertionError("invalid knot input was accepted")
            except ValueError as error:
                assert expected in str(error).lower(), str(error)
    finally:
        App.closeDocument(document.Name)


def test_knot_periodic_bspline_survives_save_and_reload():
    """A created periodic knot B-spline keeps its closed shape after reload."""
    path = os.path.join(tempfile.gettempdir(), "sketch3d_knot_reload.FCStd")
    if os.path.exists(path):
        os.remove(path)
    document_name = "knot_save_reload"
    document = App.newDocument(document_name)
    try:
        sketch = core.create(document)
        summary = core.add_knot(
            sketch, kind="overhand", tightness=2.0, size=12.0
        )
        original_shape = core.bspline_shape(sketch, summary["index"])
        assert original_shape is not None and original_shape.isClosed()
        document.recompute()
        document.saveAs(path)
        App.closeDocument(document_name)

        reopened = App.openDocument(path)
        try:
            restored = reopened.getObject("Sketch3D")
            assert restored is not None
            assert len(core.bsplines(restored)) == 1
            entry = core.bsplines(restored)[0]
            assert entry["periodic"] is True, entry
            shape = core.bspline_shape(restored, 0)
            assert shape is not None and shape.isClosed() and shape.isValid()
            box = shape.BoundBox
            assert abs(
                max(box.XLength, box.YLength, box.ZLength) - 12.0
            ) < 1e-4, (box.XLength, box.YLength, box.ZLength)
            assert abs(shape.Length - original_shape.Length) < 1e-6

            # The stored knot values survive the reload and stay editable.
            info = core.knot_info(restored, 0)
            assert info is not None
            assert info["kind"] == "overhand"
            assert abs(info["tightness"] - 2.0) < 1e-12
            assert abs(info["size"] - 12.0) < 1e-12
            assert info["open_ends"] is False
            poles_before = core.bspline_poles(restored, 0)
            points_before = len(restored.Points)
            updated = core.update_knot(
                restored, 0, tightness=2.5, size=9.0, open_ends=True
            )
            assert updated["index"] == 0 and updated["open_ends"] is True
            assert core.bspline_poles(restored, 0) == poles_before
            assert len(restored.Points) == points_before
            assert core.bsplines(restored)[0]["periodic"] is False
            opened_shape = core.bspline_shape(restored, 0)
            assert opened_shape is not None
            assert not opened_shape.isClosed() and opened_shape.isValid()
            opened_box = opened_shape.BoundBox
            assert abs(
                max(
                    opened_box.XLength,
                    opened_box.YLength,
                    opened_box.ZLength,
                )
                - 9.0
            ) < 1e-4
            reopened_info = core.knot_info(restored, 0)
            assert reopened_info["open_ends"] is True
            assert abs(reopened_info["size"] - 9.0) < 1e-12
        finally:
            App.closeDocument(reopened.Name)
    finally:
        if document_name in App.listDocuments():
            App.closeDocument(document_name)
        if os.path.exists(path):
            os.remove(path)


def test_open_ends_knot_and_update_keep_in_place_poles_and_frame():
    """Open-ended knots fit in place and edits keep the same pole points."""

    def near(actual, expected, tolerance=1e-5):
        return abs(float(actual) - float(expected)) <= tolerance

    document = App.newDocument("sketch3d_knot_open_edit")
    try:
        sketch = core.create(document)
        origin = (3.0, 4.0, 5.0)
        normal = (0.0, 1.0, 0.0)
        closed_summary = core.add_knot(
            sketch,
            tightness=1.0,
            size=20.0,
            origin=origin,
            normal=normal,
        )
        assert closed_summary["open_ends"] is False
        info = core.knot_info(sketch, 0)
        assert info is not None and info["open_ends"] is False
        assert info["origin"] == origin and info["normal"] == normal
        pole_indices = core.bspline_poles(sketch, 0)
        assert len(pole_indices) == len(core.bsplines(sketch)[0]["poles"])
        assert len(pole_indices) > 20

        open_points = core.knot_points(
            sketch,
            tightness=1.0,
            size=20.0,
            origin=origin,
            normal=normal,
            open_ends=True,
        )
        assert len(open_points) == core.KNOT_SAMPLES - 1

        summary = core.add_knot(
            sketch,
            tightness=2.0,
            size=12.0,
            origin=origin,
            normal=normal,
            open_ends=True,
        )
        assert summary["ok"] is True
        assert summary["index"] == 1 and summary["open_ends"] is True
        entry = core.bsplines(sketch)[1]
        assert entry["periodic"] is False, entry
        assert len(entry["poles"]) == len(pole_indices)
        shape = core.bspline_shape(sketch, 1)
        assert shape is not None and not shape.isClosed() and shape.isValid()
        box = shape.BoundBox
        assert near(max(box.XLength, box.YLength, box.ZLength), 12.0, 1e-4)
        assert box.YLength > 3.0, box.YLength
        low = (box.XMin, box.YMin, box.ZMin)
        high = (box.XMax, box.YMax, box.ZMax)
        for axis, wanted in enumerate(origin):
            assert near((low[axis] + high[axis]) * 0.5, wanted, 1e-4)
        first = shape.valueAt(shape.FirstParameter)
        last = shape.valueAt(shape.LastParameter)
        assert (first - last).Length > 0.1
        opened_info = core.knot_info(sketch, 1)
        assert opened_info["open_ends"] is True
        assert opened_info["origin"] == origin and opened_info["normal"] == normal
        assert near(opened_info["tightness"], 2.0, 1e-12)
        assert near(opened_info["size"], 12.0, 1e-12)

        points_before = len(sketch.Points)
        updated = core.update_knot(
            sketch, 0, open_ends=True, tightness=2.5, size=8.0
        )
        assert updated["index"] == 0 and updated["open_ends"] is True
        assert len(core.bsplines(sketch)) == 2
        assert core.bspline_poles(sketch, 0) == pole_indices
        assert len(sketch.Points) == points_before
        entry = core.bsplines(sketch)[0]
        assert entry["periodic"] is False, entry
        shape = core.bspline_shape(sketch, 0)
        assert shape is not None and not shape.isClosed() and shape.isValid()
        box = shape.BoundBox
        assert near(max(box.XLength, box.YLength, box.ZLength), 8.0, 1e-4)
        assert box.YLength > 1.5, box.YLength
        low = (box.XMin, box.YMin, box.ZMin)
        high = (box.XMax, box.YMax, box.ZMax)
        for axis, wanted in enumerate(origin):
            assert near((low[axis] + high[axis]) * 0.5, wanted, 1e-4)
        updated_info = core.knot_info(sketch, 0)
        assert updated_info["open_ends"] is True
        assert updated_info["origin"] == origin and updated_info["normal"] == normal
        assert near(updated_info["tightness"], 2.5, 1e-12)
        assert near(updated_info["size"], 8.0, 1e-12)

        closed_again = core.update_knot(
            sketch, 0, open_ends=False, tightness=1.0, size=20.0
        )
        assert closed_again["open_ends"] is False
        entry = core.bsplines(sketch)[0]
        assert entry["periodic"] is True, entry
        shape = core.bspline_shape(sketch, 0)
        assert shape is not None and shape.isClosed() and shape.isValid()
        box = shape.BoundBox
        assert near(max(box.XLength, box.YLength, box.ZLength), 20.0, 1e-4)

        try:
            core.update_knot(sketch, 99, size=5.0)
            raise AssertionError("updating a missing knot was accepted")
        except ValueError as error:
            assert "not a 3d knot" in str(error).lower(), str(error)
        try:
            core.update_knot(sketch, 0, tightness=0.0)
            raise AssertionError("an invalid knot edit was accepted")
        except ValueError as error:
            assert "greater than zero" in str(error).lower(), str(error)
    finally:
        App.closeDocument(document.Name)


def test_monkey_fist_knot_has_ball_shape_closed_open_and_edits():
    """Monkey's Fist follows the knot controls and edits in place."""

    def near(actual, expected, tolerance=1e-5):
        return abs(float(actual) - float(expected)) <= tolerance

    document = App.newDocument("sketch3d_monkey_fist")
    try:
        sketch = core.create(document)
        for alias in (
            "Monkey's Fist",
            "monkey's fist knot",
            "monkeys_fist",
            "monkeys-fist",
            "monkey fist",
            "Monkey",
        ):
            assert core.knot_type_id(alias) == "monkeys_fist", alias
        assert core.KNOT_LABELS["monkeys_fist"] == "Monkey's Fist knot"

        origin = tuple(float(c) for c in sketch.PlaneOrigin)
        points = core.knot_points(
            sketch, kind="Monkey's Fist", tightness=1.0, size=20.0
        )
        assert len(points) == core.KNOT_SAMPLES
        # The three coils connect at three distinct points, so no closed
        # sample point is repeated.
        assert len(
            {tuple(round(value, 9) for value in point) for point in points}
        ) == len(points)
        spans = [
            max(point[axis] for point in points)
            - min(point[axis] for point in points)
            for axis in range(3)
        ]
        assert near(max(spans), 20.0), spans
        # The three coils fill a ball, so every axis has a wide span.
        assert min(spans) > 15.0, spans
        assert max(spans) - min(spans) < 2.0, spans
        for axis in range(3):
            centre = (
                max(point[axis] for point in points)
                + min(point[axis] for point in points)
            ) * 0.5
            assert near(centre, origin[axis]), (axis, centre, origin)

        overhand = core.knot_points(
            sketch, kind="overhand", tightness=1.0, size=20.0
        )
        assert any(
            not near(a, b, 1e-3)
            for first, second in zip(points, overhand)
            for a, b in zip(first, second)
        )

        # Size scales the fist linearly without changing its proportions.
        larger = core.knot_points(
            sketch, kind="monkeys_fist", tightness=1.0, size=40.0
        )
        larger_spans = [
            max(point[axis] for point in larger)
            - min(point[axis] for point in larger)
            for axis in range(3)
        ]
        for small_span, large_span in zip(spans, larger_spans):
            assert near(large_span, small_span * 2.0), (small_span, large_span)

        # Tightness changes the fist while its largest span stays at size.
        tighter = core.knot_points(
            sketch, kind="monkeys_fist", tightness=3.0, size=20.0
        )
        tighter_spans = [
            max(point[axis] for point in tighter)
            - min(point[axis] for point in tighter)
            for axis in range(3)
        ]
        assert near(max(tighter_spans), 20.0), tighter_spans
        assert min(tighter_spans) > 15.0, tighter_spans
        assert any(
            not near(a, b)
            for first, second in zip(points, tighter)
            for a, b in zip(first, second)
        )

        open_points = core.knot_points(
            sketch,
            kind="monkeys_fist",
            tightness=1.0,
            size=20.0,
            open_ends=True,
        )
        assert len(open_points) == core.KNOT_SAMPLES - 1
        assert len(
            {tuple(round(value, 9) for value in point) for point in open_points}
        ) == len(open_points)

        shifted = core.knot_points(
            sketch,
            kind="monkeys_fist",
            size=10.0,
            origin=(5, 6, 7),
            normal=(0, 1, 0),
        )
        shifted_spans = [
            max(point[axis] for point in shifted)
            - min(point[axis] for point in shifted)
            for axis in range(3)
        ]
        assert near(max(shifted_spans), 10.0), shifted_spans
        assert min(shifted_spans) > 7.0, shifted_spans
        for axis, wanted in enumerate((5.0, 6.0, 7.0)):
            centre = (
                max(point[axis] for point in shifted)
                + min(point[axis] for point in shifted)
            ) * 0.5
            assert near(centre, wanted), (axis, centre, wanted)

        closed = core.add_knot(
            sketch, kind="monkeys_fist", tightness=1.0, size=20.0
        )
        assert closed["ok"] is True
        assert closed["kind"] == "monkeys_fist"
        assert closed["label"] == "Monkey's Fist knot"
        assert closed["open_ends"] is False
        index = closed["index"]
        entry = core.bsplines(sketch)[index]
        assert entry["periodic"] is True
        assert entry["degree"] == 3
        poles = core.bspline_poles(sketch, index)
        assert len(poles) == len(entry["poles"]) and len(poles) > 20
        shape = core.bspline_shape(sketch, index)
        assert shape is not None and shape.isClosed() and shape.isValid()
        box = shape.BoundBox
        assert near(max(box.XLength, box.YLength, box.ZLength), 20.0, 1e-4)
        assert min(box.XLength, box.YLength, box.ZLength) > 15.0, box
        info = core.knot_info(sketch, index)
        assert info["kind"] == "monkeys_fist"
        assert info["label"] == "Monkey's Fist knot"
        assert info["open_ends"] is False
        assert near(info["tightness"], 1.0, 1e-12)
        assert near(info["size"], 20.0, 1e-12)

        # The open-ended Monkey's Fist has two free ends and keeps the same
        # pole points as the closed fist.
        opened = core.add_knot(
            sketch,
            kind="monkeys_fist",
            tightness=2.0,
            size=12.0,
            open_ends=True,
        )
        open_index = opened["index"]
        assert opened["open_ends"] is True
        assert core.bspline_poles(sketch, open_index) and len(
            core.bspline_poles(sketch, open_index)
        ) == len(poles)
        entry = core.bsplines(sketch)[open_index]
        assert entry["periodic"] is False
        open_shape = core.bspline_shape(sketch, open_index)
        assert open_shape is not None
        assert not open_shape.isClosed() and open_shape.isValid()
        open_box = open_shape.BoundBox
        assert near(
            max(open_box.XLength, open_box.YLength, open_box.ZLength),
            12.0,
            1e-4,
        )
        first = open_shape.valueAt(open_shape.FirstParameter)
        last = open_shape.valueAt(open_shape.LastParameter)
        gap = (first - last).Length
        assert 0.05 < gap < 12.0 * 0.2, gap
        opened_info = core.knot_info(sketch, open_index)
        assert opened_info["kind"] == "monkeys_fist"
        assert opened_info["open_ends"] is True
        assert near(opened_info["tightness"], 2.0, 1e-12)
        assert near(opened_info["size"], 12.0, 1e-12)

        # Editing keeps the pole points and the B-spline in place through
        # closed/open changes, size and tightness changes and type changes.
        point_count = len(sketch.Points)
        updated = core.update_knot(
            sketch, index, tightness=3.0, size=8.0, open_ends=True
        )
        assert updated["index"] == index and updated["open_ends"] is True
        assert core.bspline_poles(sketch, index) == poles
        assert len(sketch.Points) == point_count
        entry = core.bsplines(sketch)[index]
        assert entry["periodic"] is False
        shape = core.bspline_shape(sketch, index)
        assert shape is not None and not shape.isClosed() and shape.isValid()
        box = shape.BoundBox
        assert near(max(box.XLength, box.YLength, box.ZLength), 8.0, 1e-4)
        updated_info = core.knot_info(sketch, index)
        assert updated_info["open_ends"] is True
        assert near(updated_info["tightness"], 3.0, 1e-12)
        assert near(updated_info["size"], 8.0, 1e-12)

        closed_again = core.update_knot(
            sketch, index, tightness=1.0, size=20.0, open_ends=False
        )
        assert closed_again["open_ends"] is False
        assert core.bspline_poles(sketch, index) == poles
        entry = core.bsplines(sketch)[index]
        assert entry["periodic"] is True
        shape = core.bspline_shape(sketch, index)
        assert shape is not None and shape.isClosed() and shape.isValid()
        box = shape.BoundBox
        assert near(max(box.XLength, box.YLength, box.ZLength), 20.0, 1e-4)

        switched = core.update_knot(
            sketch, index, kind="overhand", tightness=1.0, size=20.0
        )
        assert switched["kind"] == "overhand"
        assert core.bspline_poles(sketch, index) == poles
        shape = core.bspline_shape(sketch, index)
        assert shape is not None and shape.isClosed() and shape.isValid()
        assert core.knot_info(sketch, index)["kind"] == "overhand"

        back = core.update_knot(
            sketch, index, kind="Monkey's Fist", tightness=1.0, size=20.0
        )
        assert back["kind"] == "monkeys_fist"
        assert core.bspline_poles(sketch, index) == poles
        shape = core.bspline_shape(sketch, index)
        assert shape is not None and shape.isClosed() and shape.isValid()
        assert core.knot_info(sketch, index)["kind"] == "monkeys_fist"

        # The full range of tightness factors still makes valid closed and
        # open fists without collapsing the coils onto each other.
        for tightness in (core.KNOT_MIN_TIGHTNESS, core.KNOT_MAX_TIGHTNESS):
            extreme_points = core.knot_points(
                sketch,
                kind="monkeys_fist",
                tightness=tightness,
                size=15.0,
            )
            assert len(
                {
                    tuple(round(value, 9) for value in point)
                    for point in extreme_points
                }
            ) == len(extreme_points)
            for open_ends in (False, True):
                result = core.update_knot(
                    sketch,
                    index,
                    kind="monkeys_fist",
                    tightness=tightness,
                    size=15.0,
                    open_ends=open_ends,
                )
                assert result["ok"] is True
                shape = core.bspline_shape(sketch, index)
                assert shape is not None and shape.isValid()
                assert shape.isClosed() is (not open_ends)
                box = shape.BoundBox
                assert near(
                    max(box.XLength, box.YLength, box.ZLength), 15.0, 1e-4
                )
                if open_ends:
                    first = shape.valueAt(shape.FirstParameter)
                    last = shape.valueAt(shape.LastParameter)
                    gap = (first - last).Length
                    assert 0.02 < gap < 15.0 * 0.2, gap

        # Sample counts that do not divide evenly into three coils still
        # close cleanly and produce a valid B-spline.
        for steps in (10, 49):
            summary = core.add_knot(
                sketch,
                kind="monkeys_fist",
                tightness=1.0,
                size=10.0,
                steps=steps,
            )
            assert summary["ok"] is True
            shape = core.bspline_shape(sketch, summary["index"])
            assert shape is not None and shape.isClosed() and shape.isValid()
            box = shape.BoundBox
            assert near(
                max(box.XLength, box.YLength, box.ZLength), 10.0, 1e-4
            )
    finally:
        App.closeDocument(document.Name)


def test_knot_keeps_scaled_moved_placement_and_legacy_knot_is_editable():
    """Editing a scaled or moved knot keeps its current place and size."""

    def near(actual, expected, tolerance=1e-5):
        return abs(float(actual) - float(expected)) <= tolerance

    document = App.newDocument("sketch3d_knot_transform_edit")
    try:
        sketch = core.create(document)
        core.add_knot(sketch, tightness=1.0, size=7.0)
        core.scale_selection(
            sketch,
            bsplines=[0],
            anchor=(0.0, 0.0, 0.0),
            factors=2.0,
            axes="world",
        )
        shape = core.bspline_shape(sketch, 0)
        box = shape.BoundBox
        assert near(max(box.XLength, box.YLength, box.ZLength), 14.0, 1e-4)
        info = core.knot_info(sketch, 0)
        assert near(info["size"], 14.0, 1e-4)
        updated = core.update_knot(sketch, 0, tightness=2.0)
        assert updated["size"] == info["size"]
        shape = core.bspline_shape(sketch, 0)
        box = shape.BoundBox
        assert near(max(box.XLength, box.YLength, box.ZLength), 14.0, 1e-4)
        info = core.knot_info(sketch, 0)
        assert near(info["tightness"], 2.0, 1e-12)

        poles = core.bspline_poles(sketch, 0)
        delta = (5.0, -2.0, 1.0)
        core.set_points(
            sketch,
            {
                pole: tuple(
                    float(sketch.Points[pole][axis]) + delta[axis]
                    for axis in range(3)
                )
                for pole in poles
            },
        )
        updated = core.update_knot(sketch, 0, size=10.0)
        assert updated["ok"] is True
        shape = core.bspline_shape(sketch, 0)
        box = shape.BoundBox
        assert near(max(box.XLength, box.YLength, box.ZLength), 10.0, 1e-4)
        centre = (
            (box.XMin + box.XMax) * 0.5,
            (box.YMin + box.YMax) * 0.5,
            (box.ZMin + box.ZMax) * 0.5,
        )
        for axis in range(3):
            assert near(centre[axis], delta[axis], 1e-4)

        # A knot made before editable metadata existed still opens for edit.
        legacy_sketch = core.create(document)
        core.add_knot(legacy_sketch, tightness=1.0, size=12.0)
        entries = core.bsplines(legacy_sketch)
        entries[0].pop("knot", None)
        core._set_bsplines(legacy_sketch, entries)
        assert "knot" not in core.bsplines(legacy_sketch)[0]
        legacy_info = core.knot_info(legacy_sketch, 0)
        assert legacy_info is not None and legacy_info["open_ends"] is False
        assert near(legacy_info["size"], 12.0, 1e-4)
        legacy_update = core.update_knot(
            legacy_sketch, 0, tightness=2.0, open_ends=True, size=8.0
        )
        assert legacy_update["open_ends"] is True
        entry = core.bsplines(legacy_sketch)[0]
        assert entry["periodic"] is False and isinstance(entry.get("knot"), dict)
        legacy_shape = core.bspline_shape(legacy_sketch, 0)
        assert legacy_shape is not None and not legacy_shape.isClosed()
        legacy_box = legacy_shape.BoundBox
        assert near(
            max(legacy_box.XLength, legacy_box.YLength, legacy_box.ZLength),
            8.0,
            1e-4,
        )
    finally:
        App.closeDocument(document.Name)


def test_trimex_endpoint_only_handles_shared_ends_and_open_knot_bspline():
    """One end point alone resolves one open element and refuses a shared end."""
    document = App.newDocument("sketch3d_trimex_endpoint_only")
    try:
        sketch = core.create(document)
        first = core.add_point(sketch, (0, 0, 0))
        shared = core.add_point(sketch, (10, 0, 0))
        last = core.add_point(sketch, (10, 10, 0))
        core.add_segment(sketch, first, shared)
        core.add_segment(sketch, shared, last)
        free_end = core.trimex_info(sketch, points=[first])
        assert free_end["ok"] and free_end["index"] == 0, free_end
        assert free_end["endpoint"] == "start"
        ambiguous = core.trimex_info(sketch, points=[shared])
        assert not ambiguous["ok"], ambiguous
        assert "more than one" in ambiguous["reason"].lower(), ambiguous
        explicit = core.trimex_info(sketch, points=[shared], segments=[1])
        assert explicit["ok"] and explicit["endpoint"] == "start", explicit

        # An open knot is an open B-spline and works from its end point alone.
        knot_sketch = core.create(document)
        core.add_knot(knot_sketch, tightness=1.0, size=10.0, open_ends=True)
        poles = core.bspline_poles(knot_sketch, 0)
        knot_end = core.trimex_info(knot_sketch, points=[poles[-1]])
        assert knot_end["ok"] and knot_end["kind"] == "BSpline", knot_end
        assert knot_end["endpoint"] == "end"
        preview = core.trimex_preview(
            knot_sketch, points=[poles[-1]], amount=1.0
        )
        assert preview and len(preview[0]) >= 2
        summary = core.trimex_apply(
            knot_sketch, points=[poles[-1]], amount=1.0
        )
        assert summary["action"] == "Extended", summary
        assert summary["kind"] == "BSpline", summary
        assert abs(summary["length_after"] - summary["length_before"] - 1.0) < 1e-3
    finally:
        App.closeDocument(document.Name)


sys.exit(main())
