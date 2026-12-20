"""Headless checks for the parts of the addon that need no FreeCAD GUI.

Run with FreeCAD's own interpreter, which is the one that ships numpy:

    "<FreeCAD install>/bin/FreeCADCmd.exe" tests/test_core_math.py

or with any interpreter that has numpy (``python -m pytest`` works too, and
``python tests/test_core_math.py`` prints a short summary).
"""

import math
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_PACKAGE = os.path.join(os.path.dirname(_HERE), "freecad", "Sketch3D")
sys.path.insert(0, _PACKAGE)

import geometry  # noqa: E402
import helix  # noqa: E402
import solver  # noqa: E402


def close(a, b, tolerance=1e-7):
    return abs(a - b) <= tolerance


def test_ray_line_closest():
    # The cursor ray decides how far, the line's direction decides the way.
    target = geometry.ray_line_closest(
        (60, 40, 10), (0, 0, -1), (10, 10, 0), (1, 0, 0)
    )
    assert target is not None, target
    assert close(target[0], 60.0) and close(target[1], 10.0) and close(target[2], 0.0), target

    # An axis leaving the plane of the ray works the same way.
    target = geometry.ray_line_closest((10, 0, 30), (0, 1, 0), (10, 0, 0), (0, 0, 1))
    assert target is not None, target
    assert close(target[0], 10.0) and close(target[1], 0.0) and close(target[2], 30.0), target

    # An axis pointing straight at the camera has no single nearest point.
    assert geometry.ray_line_closest((0, 0, 10), (0, 0, -1), (0, 0, 0), (0, 0, 1)) is None


def test_geometry():
    normal = (0, 0, 1)
    u, v = geometry.plane_basis(normal)
    assert close(geometry.length(u), 1.0) and close(geometry.length(v), 1.0)
    assert close(geometry.dot(u, normal), 0.0) and close(geometry.dot(v, normal), 0.0)

    corners = geometry.plane_corners((0, 0, 0), normal, 20)
    assert len(corners) == 4
    for corner in corners:
        assert close(geometry.dot(corner, normal), 0.0), corner

    hit = geometry.ray_plane_intersection((5, 5, 10), (0, 0, -1), (0, 0, 0), normal)
    assert hit is not None and close(hit[2], 0.0) and close(hit[0], 5.0)

    assert geometry.ray_plane_intersection((0, 0, 1), (1, 0, 0), (0, 0, 0), normal) is None

    assert close(geometry.project_on_plane((3, 4, 9), (0, 0, 0), normal)[2], 0.0)

    assert close(geometry.point_segment_distance_2d((5, 5), (0, 0), (10, 0)), 5.0)
    assert close(geometry.point_segment_distance_2d((20, 0), (0, 0), (10, 0)), 10.0)
    assert close(geometry.point_segment_distance_2d((0, 0), (4, 4), (4, 4)), 32 ** 0.5)

    lines = geometry.grid_lines((0, 0, 0), normal, 10, 20)
    assert len(lines) == 6, len(lines)  # -10, 0, 10 in both directions

    # Grids can leave the border and the two centre lines to their own lines,
    # so no pair of lines shares a place on the plane.
    inside = geometry.grid_lines((0, 0, 0), normal, 10, 20, skip_border=True)
    assert len(inside) == 2, len(inside)  # only 0 in both directions
    no_axes = geometry.grid_lines(
        (0, 0, 0), normal, 10, 20, skip_border=True, skip_axis=True
    )
    assert len(no_axes) == 0, len(no_axes)
    inner = geometry.grid_lines(
        (0, 0, 0), normal, 10, 40, skip_border=True, skip_axis=True
    )
    assert len(inner) == 4, len(inner)  # -10 and 10 in both directions
    for start, end in inner:
        fixed = 0 if abs(start[0] - end[0]) < 1e-9 else 1
        offset = start[fixed]
        assert abs(offset) > 1e-9, (start, end)
        assert abs(abs(offset) - 20.0) > 1e-9, (start, end)

    # A spacing that does not divide the size, and the opposite normal, behave
    # the same way: no line lands on the border or on an axis.
    for face_normal in ((0, 0, -1), (0, 1, 0), (1, 0, 0)):
        sparse = geometry.grid_lines(
            (0, 0, 0), face_normal, 7, 30, skip_border=True, skip_axis=True
        )
        assert sparse, face_normal
        for start, end in sparse:
            delta = [end[axis] - start[axis] for axis in range(3)]
            fixed = [axis for axis in range(3) if abs(delta[axis]) < 1e-9]
            assert len(fixed) == 2, (start, end)
            for axis in fixed:
                value = start[axis]
                if abs(value) <= 1e-9:
                    # Only the plane normal may be zero; a centre grid line
                    # along a world axis would be on that axis.
                    assert abs(face_normal[axis]) > 0.5, (face_normal, start, end)
                else:
                    assert abs(abs(value) - 15.0) > 1e-9, (start, end)


def test_arc_through_three_points():
    first, middle, last = (0, 0, 0), (1, 1, 0), (2, 0, 0)
    samples = geometry.arc_points(first, middle, last)
    assert samples is not None and len(samples) > 30, samples
    assert close(samples[0][0], 0.0) and close(samples[0][1], 0.0), samples[0]
    assert close(samples[-1][0], 2.0) and close(samples[-1][1], 0.0), samples[-1]

    # Every sample sits on the circle through the three points, and the middle
    # of the run passes the middle point: the short way round.
    centre, radius = geometry.circle_through(first, middle, last)
    assert close(radius, 1.0), radius
    for point in samples:
        assert close(geometry.length(geometry.sub(point, centre)), radius), point
    assert close(samples[len(samples) // 2][1], 1.0), samples[len(samples) // 2]

    # The other way round works too: the middle point picks the side.
    below = geometry.arc_points((0, 0, 0), (1, -1, 0), (2, 0, 0))
    assert close(below[len(below) // 2][1], -1.0), below[len(below) // 2]

    # Three points in one line carry no arc at all.
    assert geometry.arc_points((0, 0, 0), (1, 0, 0), (2, 0, 0)) is None

    # The polyline helper falls back to the straight line through the points,
    # and reports no arc when the ends touch.
    line = geometry.arc_polyline((0, 0, 0), (1, 0, 0), (2, 0, 0))
    assert line == [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (2.0, 0.0, 0.0)], line
    assert geometry.arc_polyline((0, 0, 0), (1, 1, 0), (0, 0, 0)) is None
    assert len(geometry.arc_polyline(first, middle, last)) == len(samples)


def test_distance_in_3d():
    points = [(0, 0, 0), (1, 1, 1)]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0, 0, 0]},
        {"type": "Distance", "refs": [0, 1], "value": 5.0},
    ]
    report = solver.solve(points, [], constraints)
    assert report["ok"], report
    moved = report["points"][1]
    assert close(geometry.length(moved), 5.0)
    # It must move along the existing direction, not snap to an axis.
    assert close(moved[0], 5.0 / 3 ** 0.5)


def test_plane_and_axis_constraints():
    points = [(0, 0, 0), (7, 0, 4), (7, 0, 4)]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0, 0, 0]},
        {"type": "OnPlane", "refs": [1]},
        {"type": "Distance", "refs": [0, 1], "value": 10.0},
        {"type": "Coincident", "refs": [1, 2]},
    ]
    report = solver.solve(points, [], constraints)
    assert report["ok"], report
    assert close(report["points"][1][2], 0.0), report["points"]
    assert close(geometry.length(report["points"][1]), 10.0), report["points"]
    assert close(report["points"][1][0], report["points"][2][0]), report["points"]


def test_a_point_on_a_global_axis():
    report = solver.solve(
        [(2.0, 5.0, 7.0)], [], [{"type": "OnAxis", "refs": [0], "axis": 2}]
    )
    assert report["ok"], report
    x, y, z = report["points"][0]
    assert close(x, 0.0, 1e-6) and close(y, 0.0, 1e-6), report["points"]
    assert close(z, 7.0, 1e-6), report["points"]  # the run along the axis is free

    # The line runs through the sketch plane origin, wherever that is.
    report = solver.solve(
        [(2.0, 5.0, 0.0)],
        [],
        [{"type": "OnAxis", "refs": [0], "axis": "X"}],
        plane_origin=(10.0, 0.0, 0.0),
    )
    assert report["ok"], report
    x, y, z = report["points"][0]
    assert close(y, 0.0, 1e-6) and close(z, 0.0, 1e-6), report["points"]


def test_a_point_at_a_distance_from_a_global_axis():
    report = solver.solve(
        [(2.0, 3.0, 4.0)],
        [],
        [{"type": "AxisDistance", "refs": [0], "axis": 0, "value": 10.0}],
    )
    assert report["ok"], report
    x, y, z = report["points"][0]
    assert close(math.hypot(y, z), 10.0, 1e-6), report["points"]
    assert close(x, 2.0, 1e-6), report["points"]

    # A distance grows out of the axis, not stuck where the point sits on it.
    report = solver.solve(
        [(2.0, 0.0, 0.0)],
        [],
        [{"type": "AxisDistance", "refs": [0], "axis": 0, "value": 5.0}],
    )
    assert report["ok"], report
    x, y, z = report["points"][0]
    assert close(math.hypot(y, z), 5.0, 1e-6), report["points"]


def test_an_unknown_axis_makes_no_constraint():
    points = [(2.0, 3.0, 4.0)]
    report = solver.solve(
        [points[0]], [], [{"type": "OnAxis", "refs": [0], "axis": 7}]
    )
    assert report["ok"], report
    assert tuple(report["points"][0]) == points[0], report["points"]
    assert solver.axis_index({"axis": "bad"}) is None

    report = solver.solve(
        [points[0]],
        [],
        [{"type": "AxisDistance", "refs": [0], "axis": 7, "value": 5.0}],
    )
    assert report["ok"], report
    assert tuple(report["points"][0]) == points[0], report["points"]


def test_the_axis_line_across_a_view():
    assert geometry.axis_view_direction((1.0, 0.0, 0.0), (0.0, 0.0, -1.0)) == (
        1.0,
        0.0,
        0.0,
    )
    assert geometry.axis_view_direction((0.0, 0.0, 1.0), (0.0, 0.0, -1.0)) is None


def test_a_segment_against_a_global_axis():
    points = [(0.0, 0.0, 0.0), (4.0, 3.0, 0.0)]
    segments = [0, 1]
    report = solver.solve(
        points, segments, [{"type": "ParallelAxis", "refs": [0], "axis": 0}]
    )
    assert report["ok"], report
    first, second = report["points"]
    assert close(second[1] - first[1], 0.0, 1e-6), report["points"]

    report = solver.solve(
        points, segments, [{"type": "PerpendicularAxis", "refs": [0], "axis": 2}]
    )
    assert report["ok"], report
    first, second = report["points"]
    assert close(second[2] - first[2], 0.0, 1e-6), report["points"]

    report = solver.solve(
        points,
        segments,
        [{"type": "AngleAxis", "refs": [0], "axis": 0, "value": 60.0}],
    )
    assert report["ok"], report
    first, second = report["points"]
    direction = geometry.unit(geometry.sub(second, first))
    angle = math.degrees(geometry.angle_between(direction, (1.0, 0.0, 0.0)))
    assert close(angle, 60.0, 1e-4), angle


def test_point_symmetry():
    """The third point is the midpoint of the other two, in every axis."""
    points = [(0, 0, 0), (10, 0, 0), (3, 4, 5)]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0, 0, 0]},
        {"type": "Lock", "refs": [1], "value": [10, 0, 0]},
        {"type": "Symmetric", "refs": [0, 1, 2]},
    ]
    report = solver.solve(points, [], constraints)
    assert report["ok"], report
    centre = report["points"][2]
    assert close(centre[0], 5.0) and close(centre[1], 0.0) and close(centre[2], 0.0), centre
    # Nine coordinates, nine equations: nothing is left to move.
    assert report["dof"] == 0, report["dof"]

    # The sketch origin can be the point in the middle, so two points straddle
    # it - wherever that origin is.
    report = solver.solve(
        [(2, 3, 4), (-1, 0, 1)],
        [],
        [{"type": "Symmetric", "refs": [0, 1, solver.ORIGIN]}],
        plane_origin=(4, 5, 6),
    )
    assert report["ok"], report
    first, second = report["points"]
    for axis, centre in enumerate((4.0, 5.0, 6.0)):
        assert close((first[axis] + second[axis]) / 2.0, centre), (first, second)
    assert report["dof"] == 3, report["dof"]


def test_line_symmetry():
    """Two points are mirror images across a segment's infinite line."""
    points = [(0, 0, 0), (10, 0, 0), (-2, 3, 4), (5, 6, 7)]
    segments = [0, 1]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0, 0, 0]},
        {"type": "Lock", "refs": [1], "value": [10, 0, 0]},
        {"type": "Lock", "refs": [2], "value": [-2, 3, 4]},
        {"type": "SymmetricLine", "refs": [2, 3], "line": 0},
    ]
    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    mirrored = report["points"][3]
    for axis, expected in enumerate((-2.0, -3.0, -4.0)):
        assert close(mirrored[axis], expected, 1e-6), (mirrored, axis)
    # The line is locked, the pair point is locked and the mirror fixes the
    # other three coordinates: nothing is left to move.
    assert report["dof"] == 0, report["dof"]

    # The origin may be one of the mirrored points: it is fixed, so the other
    # point lands on its reflection across the line.
    report = solver.solve(
        [(0, 10, 0), (10, 10, 0), (5, 5, 0)],
        [0, 1],
        [
            {"type": "Lock", "refs": [0], "value": [0, 10, 0]},
            {"type": "Lock", "refs": [1], "value": [10, 10, 0]},
            {"type": "SymmetricLine", "refs": [solver.ORIGIN, 2], "line": 0},
        ],
    )
    assert report["ok"], report
    mirrored = report["points"][2]
    for axis, expected in enumerate((0.0, 20.0, 0.0)):
        assert close(mirrored[axis], expected, 1e-6), (mirrored, axis)
    assert report["dof"] == 0, report["dof"]

    # A locked point that is not the mirror image is a conflict.
    constraints = constraints[:3] + [
        {"type": "Lock", "refs": [3], "value": [9, 6, 7]},
        {"type": "SymmetricLine", "refs": [2, 3], "line": 0},
    ]
    report = solver.solve(points, segments, constraints)
    assert not report["ok"], report
    assert 4 in [index for index, _residual in report["problems"]], report["problems"]

    # A mirror segment of no length has no line, and is reported, not passed.
    report = solver.solve(
        [(0, 0, 0), (0, 0, 0), (-2, 3, 0), (2, 3, 0)],
        [0, 1],
        [{"type": "SymmetricLine", "refs": [2, 3], "line": 0}],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]


def test_axis_symmetry():
    """Two points are mirror images across a global axis through the origin."""
    origin = (4.0, 5.0, 6.0)
    locked = (3.0, 7.0, -2.0)
    for axis_index in range(3):
        expected = [2.0 * origin[index] - locked[index] for index in range(3)]
        expected[axis_index] = locked[axis_index]
        report = solver.solve(
            [locked, (9.0, 9.0, 9.0)],
            [],
            [
                {"type": "Lock", "refs": [0], "value": list(locked)},
                {"type": "SymmetricAxis", "refs": [0, 1], "axis": axis_index},
            ],
            plane_origin=origin,
        )
        assert report["ok"], (axis_index, report)
        mirrored = report["points"][1]
        for axis in range(3):
            assert close(mirrored[axis], expected[axis], 1e-6), (
                axis_index,
                mirrored,
                expected,
            )
        # The locked point holds three coordinates; the mirror fixes the other
        # point's three coordinates too, so nothing is left to move.
        assert report["dof"] == 0, (axis_index, report["dof"])

    # With no point locked, the pair keeps three degrees of freedom: it can
    # move along the axis and orbit it in opposite positions.  The axis name
    # is accepted as well as its number.
    report = solver.solve(
        [(2.0, 3.0, 4.0), (-1.0, 8.0, 2.0)],
        [],
        [{"type": "SymmetricAxis", "refs": [0, 1], "axis": "Y"}],
        plane_origin=origin,
    )
    assert report["ok"], report
    first, second = report["points"]
    for index in range(3):
        if index == 1:
            assert close(first[index], second[index], 1e-6), (first, second)
        else:
            assert close(
                (first[index] + second[index]) / 2.0, origin[index], 1e-6
            ), (first, second)
    assert report["dof"] == 3, report["dof"]

    # Two locked points that are not mirror images are a conflict.
    report = solver.solve(
        [locked, (2.0, 8.0, -2.0)],
        [],
        [
            {"type": "Lock", "refs": [0], "value": list(locked)},
            {"type": "Lock", "refs": [1], "value": [2.0, 8.0, -2.0]},
            {"type": "SymmetricAxis", "refs": [0, 1], "axis": 0},
        ],
        plane_origin=(0.0, 0.0, 0.0),
    )
    assert not report["ok"], report
    assert 2 in [index for index, _residual in report["problems"]], report["problems"]


def test_point_symmetry_reports_a_conflict():
    """Three locks that disagree with the symmetry are over-constrained."""
    points = [(0, 0, 0), (10, 0, 0), (9, 0, 0)]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0, 0, 0]},
        {"type": "Lock", "refs": [1], "value": [10, 0, 0]},
        {"type": "Lock", "refs": [2], "value": [9, 0, 0]},
        {"type": "Symmetric", "refs": [0, 1, 2]},
    ]
    report = solver.solve(points, [], constraints)
    assert not report["ok"], report
    assert 3 in [index for index, _residual in report["problems"]], report["problems"]


def test_segment_constraints():
    points = [(0, 0, 0), (4, 3, 0), (0, 0, 0), (0, 0, 2)]
    segments = [0, 1, 2, 3]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0, 0, 0]},
        {"type": "Lock", "refs": [2], "value": [0, 0, 0]},
        {"type": "Perpendicular", "refs": [0, 1]},
        {"type": "EqualLength", "refs": [0, 1]},
    ]
    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    direction_a = geometry.sub(report["points"][1], report["points"][0])
    direction_b = geometry.sub(report["points"][3], report["points"][2])
    assert close(geometry.dot(geometry.unit(direction_a), geometry.unit(direction_b)), 0.0)
    assert close(geometry.length(direction_a), geometry.length(direction_b))

    parallel = [
        {"type": "Lock", "refs": [0], "value": [0, 0, 0]},
        {"type": "Lock", "refs": [2], "value": [0, 0, 0]},
        {"type": "Parallel", "refs": [0, 1]},
    ]
    report = solver.solve(points, segments, parallel)
    assert report["ok"], report
    cross = geometry.cross(
        geometry.unit(geometry.sub(report["points"][1], report["points"][0])),
        geometry.unit(geometry.sub(report["points"][3], report["points"][2])),
    )
    assert close(geometry.length(cross), 0.0, 1e-6)


def test_three_segments_can_have_one_length():
    """An EqualLength row with three segments makes every length match."""
    points = [
        (0, 0, 0),
        (10, 0, 0),
        (0, 1, 0),
        (4, 1, 0),
        (0, 2, 0),
        (7, 2, 0),
    ]
    segments = [0, 1, 2, 3, 4, 5]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0, 0, 0]},
        {"type": "Lock", "refs": [2], "value": [0, 1, 0]},
        {"type": "Lock", "refs": [4], "value": [0, 2, 0]},
        {"type": "EqualLength", "refs": [0, 1, 2]},
    ]
    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    moved = report["points"]
    lengths = [
        geometry.length(geometry.sub(moved[end], moved[start]))
        for start, end in ((0, 1), (2, 3), (4, 5))
    ]
    assert close(lengths[0], lengths[1], 1e-6), lengths
    assert close(lengths[0], lengths[2], 1e-6), lengths
    assert lengths[0] > 1.0, lengths
    # Three equal lengths hold two conditions, one per segment after the first.
    assert report["dof"] == 7, report["dof"]


def test_a_multi_equal_length_with_a_zero_length_segment_is_reported():
    """A segment of no length is reported instead of collapsing the rest."""
    points = [
        (0, 0, 0),
        (10, 0, 0),
        (0, 1, 0),
        (0, 1, 0),
        (0, 2, 0),
        (5, 2, 0),
    ]
    report = solver.solve(
        points, [0, 1, 2, 3, 4, 5], [{"type": "EqualLength", "refs": [0, 1, 2]}]
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]
    moved = report["points"]
    first = geometry.length(geometry.sub(moved[1], moved[0]))
    third = geometry.length(geometry.sub(moved[5], moved[4]))
    assert close(first, 10.0, 1e-6), first
    assert close(third, 5.0, 1e-6), third


def test_arc_length_follows_the_drawn_arc():
    """The sweep that sets an arc's length follows its middle point."""
    points = [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (-1.0, 0.0, 0.0)]
    length = solver.arc_length(points, (0, 1, 2))
    assert length is not None and close(length, math.pi, 1e-6), length
    # A major arc: start, through the left point, to the bottom, 3/4 turn.
    major = [(1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, -1.0, 0.0)]
    length = solver.arc_length(major, (0, 1, 2))
    assert length is not None and close(length, 1.5 * math.pi, 1e-6), length
    # A flat arc has no curved length.
    flat = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (2.0, 0.0, 0.0)]
    assert solver.arc_length(flat, (0, 1, 2)) is None


def test_a_line_and_an_arc_can_have_one_length():
    """An EqualLength row comparing a line and an arc matches curved length."""
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (0.0, 5.0, 0.0),
        (1.0, 6.0, 0.0),
        (2.0, 5.0, 0.0),
    ]
    segments = [0, 1]
    arcs = [(2, 3, 4)]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
        {"type": "Lock", "refs": [1], "value": [10.0, 0.0, 0.0]},
        {
            "type": "EqualLength",
            "refs": [0, 0],
            "kinds": ["Segment", "Arc"],
        },
    ]
    report = solver.solve(points, segments, constraints, arcs=arcs)
    assert report["ok"], report
    moved = report["points"]
    line = geometry.length(geometry.sub(moved[1], moved[0]))
    arc = solver.arc_length(moved, arcs[0])
    assert arc is not None and arc > 0.1, arc
    assert close(line, 10.0, 1e-6), line
    assert close(line, arc, 1e-6), (line, arc)
    assert report["dof"] == 8, report["dof"]


def test_a_line_an_arc_and_a_circle_can_have_one_length():
    """A circle's circumference joins a line and an arc in EqualLength."""
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (0.0, 5.0, 0.0),
        (1.0, 6.0, 0.0),
        (2.0, 5.0, 0.0),
        (20.0, 0.0, 0.0),
        (21.0, 0.0, 0.0),
    ]
    segments = [0, 1]
    arcs = [(2, 3, 4)]
    circles = [(5, 6, (0.0, 0.0, 1.0))]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
        {"type": "Lock", "refs": [1], "value": [10.0, 0.0, 0.0]},
        {
            "type": "EqualLength",
            "refs": [0, 0, 0],
            "kinds": ["Segment", "Arc", "Circle"],
        },
    ]
    report = solver.solve(
        points, segments, constraints, arcs=arcs, circles=circles
    )
    assert report["ok"], report
    moved = report["points"]
    line = geometry.length(geometry.sub(moved[1], moved[0]))
    arc = solver.arc_length(moved, arcs[0])
    radius = solver.circle_radius(moved, (5, 6), (0.0, 0.0, 1.0))
    assert arc is not None and radius is not None, (arc, radius)
    circle = 2.0 * math.pi * radius
    assert close(line, 10.0, 1e-6), line
    assert close(line, arc, 1e-6), (line, arc)
    assert close(line, circle, 1e-6), (line, circle)
    assert report["dof"] == 13, report["dof"]


def test_a_multi_equal_length_reports_a_flat_arc_or_circle_without_radius():
    """A flat arc or a rim on its centre gives EqualLength no length."""
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (0.0, 5.0, 0.0),
        (1.0, 5.0, 0.0),
        (2.0, 5.0, 0.0),
    ]
    report = solver.solve(
        points,
        [0, 1],
        [
            {
                "type": "EqualLength",
                "refs": [0, 0],
                "kinds": ["Segment", "Arc"],
            }
        ],
        arcs=[(2, 3, 4)],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]
    assert report["problems"] == [], report["problems"]
    moved = report["points"]
    assert close(
        geometry.length(geometry.sub(moved[1], moved[0])), 10.0, 1e-6
    ), moved

    # A circle whose rim point sits on its centre has no length either.
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (20.0, 0.0, 0.0),
        (20.0, 0.0, 0.0),
    ]
    report = solver.solve(
        points,
        [0, 1],
        [
            {
                "type": "EqualLength",
                "refs": [0, 0],
                "kinds": ["Segment", "Circle"],
            }
        ],
        circles=[(2, 3, (0.0, 0.0, 1.0))],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]
    assert report["problems"] == [], report["problems"]


def test_a_line_and_an_arc_sharing_both_ends_have_no_equal_length():
    """A chord can never equal the curved length over the same two ends."""
    points = [(0.0, 0.0, 0.0), (2.0, 0.0, 0.0), (1.0, 1.0, 0.0)]
    segments = [0, 1]
    arcs = [(0, 2, 1)]
    report = solver.solve(
        points,
        segments,
        [
            {
                "type": "EqualLength",
                "refs": [0, 0],
                "kinds": ["Segment", "Arc"],
            }
        ],
        arcs=arcs,
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]
    assert report["problems"] == [], report["problems"]
    moved = report["points"]
    arc = solver.arc_length(moved, arcs[0])
    assert arc is not None and close(arc, math.pi, 1e-6), arc


def test_two_lines_can_be_made_collinear():
    """A Collinear row puts two lines on one endless line, lengths kept."""
    points = [(0, 0, 0), (10, 0, 0), (2, -5, 0), (2, 5, 0)]
    segments = [0, 1, 2, 3]
    report = solver.solve(points, segments, [{"type": "Collinear", "refs": [0, 1]}])
    assert report["ok"], report
    moved = report["points"]
    first = geometry.sub(moved[1], moved[0])
    second = geometry.sub(moved[3], moved[2])
    # The row turns and slides the second line; it does not stretch either one.
    assert close(geometry.length(first), 10.0, 1e-6), geometry.length(first)
    assert close(geometry.length(second), 10.0, 1e-6), geometry.length(second)
    unit = geometry.unit(first)
    for index in range(4):
        across = geometry.length(
            geometry.cross(unit, geometry.sub(moved[index], moved[0]))
        )
        assert close(across, 0.0, 1e-6), (index, across, moved)

    # The first line stays when its ends are locked: the second line comes to it.
    locked = [
        {"type": "Collinear", "refs": [0, 1]},
        {"type": "Lock", "refs": [0], "value": [0, 0, 0]},
        {"type": "Lock", "refs": [1], "value": [10, 0, 0]},
    ]
    report = solver.solve(points, segments, locked)
    assert report["ok"], report
    assert close(report["points"][2][1], 0.0, 1e-6), report["points"]
    assert close(report["points"][3][1], 0.0, 1e-6), report["points"]
    kept = geometry.sub(report["points"][3], report["points"][2])
    assert close(geometry.length(kept), 10.0, 1e-6), geometry.length(kept)

    # A line with no length has no line to hold, and is reported, not passed.
    report = solver.solve(
        [(0, 0, 0), (0, 0, 0), (0, 2, 0), (10, 2, 0)],
        segments,
        [{"type": "Collinear", "refs": [0, 1]}],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]


def test_two_arcs_can_have_equal_radii():
    """An EqualRadius row makes two arcs share one radius."""
    points = [
        (0.0, 0.0, 0.0),
        (1.0, 1.0, 0.0),
        (2.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (12.0, 2.0, 0.0),
        (14.0, 0.0, 0.0),
    ]
    arcs = [(0, 1, 2), (3, 4, 5)]
    report = solver.solve(
        points,
        [],
        [{"type": "EqualRadius", "refs": [0, 1], "kinds": ["Arc", "Arc"]}],
        arcs=arcs,
    )
    assert report["ok"], report
    moved = report["points"]
    first = solver.arc_radius(moved, arcs[0])
    second = solver.arc_radius(moved, arcs[1])
    assert first is not None and second is not None, moved
    assert first > 0.1 and second > 0.1, (first, second)
    assert close(first, second, 1e-6), (first, second)
    assert report["dof"] == 17, report["dof"]


def test_two_circles_can_have_equal_radii():
    """An EqualRadius row makes two circles share one radius."""
    points = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (50.0, 0.0, 0.0), (70.0, 0.0, 0.0)]
    circles = [(0, 1, (0.0, 0.0, 1.0)), (2, 3, (0.0, 0.0, 1.0))]
    report = solver.solve(
        points,
        [],
        [
            {
                "type": "EqualRadius",
                "refs": [0, 1],
                "kinds": ["Circle", "Circle"],
            }
        ],
        circles=circles,
    )
    assert report["ok"], report
    moved = report["points"]
    first = solver.circle_radius(moved, (0, 1), (0.0, 0.0, 1.0))
    second = solver.circle_radius(moved, (2, 3), (0.0, 0.0, 1.0))
    assert first is not None and second is not None, moved
    assert first > 0.1 and second > 0.1, (first, second)
    assert close(first, second, 1e-6), (first, second)
    assert report["dof"] == 11, report["dof"]


def test_an_arc_and_a_circle_can_have_equal_radii():
    """The row mixes an arc and a circle as readily as two of one kind."""
    points = [
        (0.0, 0.0, 0.0),
        (1.0, 1.0, 0.0),
        (2.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (20.0, 0.0, 0.0),
    ]
    report = solver.solve(
        points,
        [],
        [
            {
                "type": "EqualRadius",
                "refs": [0, 0],
                "kinds": ["Arc", "Circle"],
            }
        ],
        arcs=[(0, 1, 2)],
        circles=[(3, 4, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    moved = report["points"]
    arc = solver.arc_radius(moved, (0, 1, 2))
    circle = solver.circle_radius(moved, (3, 4), (0.0, 0.0, 1.0))
    assert arc is not None and circle is not None, moved
    assert arc > 0.1 and circle > 0.1, (arc, circle)
    assert close(arc, circle, 1e-6), (arc, circle)
    assert report["dof"] == 14, report["dof"]


def test_an_equal_radius_without_a_radius_is_reported():
    """A flat arc or a rim on its centre gives the row nothing to compare."""
    # A flat arc has no radius.
    points = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (2.0, 0.0, 0.0), (10.0, 0.0, 0.0), (20.0, 0.0, 0.0)]
    report = solver.solve(
        points,
        [],
        [{"type": "EqualRadius", "refs": [0, 0], "kinds": ["Arc", "Circle"]}],
        arcs=[(0, 1, 2)],
        circles=[(3, 4, (0.0, 0.0, 1.0))],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]
    assert report["problems"] == [], report["problems"]

    # A circle whose rim point sits on its centre has none either.
    points = [(0.0, 0.0, 0.0), (1.0, 1.0, 0.0), (2.0, 0.0, 0.0), (10.0, 0.0, 0.0), (10.0, 0.0, 0.0)]
    report = solver.solve(
        points,
        [],
        [{"type": "EqualRadius", "refs": [0, 0], "kinds": ["Arc", "Circle"]}],
        arcs=[(0, 1, 2)],
        circles=[(3, 4, (0.0, 0.0, 1.0))],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]

    # A dangling element is skipped, not reported: the row can still act on
    # the one that is there.
    report = solver.solve(
        [(10.0, 0.0, 0.0), (20.0, 0.0, 0.0)],
        [],
        [{"type": "EqualRadius", "refs": [0, 0], "kinds": ["Arc", "Circle"]}],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    assert report["broken"] == [], report["broken"]
    assert report["dof"] == 6, report["dof"]


def test_three_arcs_and_circles_can_have_one_radius():
    """An EqualRadius row with three elements makes every radius match."""
    points = [
        (0.0, 0.0, 0.0),
        (1.0, 1.0, 0.0),
        (2.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (13.0, 3.0, 0.0),
        (16.0, 0.0, 0.0),
        (30.0, 0.0, 0.0),
        (35.0, 0.0, 0.0),
    ]
    arcs = [(0, 1, 2), (3, 4, 5)]
    circles = [(6, 7, (0.0, 0.0, 1.0))]
    report = solver.solve(
        points,
        [],
        [
            {
                "type": "EqualRadius",
                "refs": [0, 0, 1],
                "kinds": ["Arc", "Circle", "Arc"],
            }
        ],
        arcs=arcs,
        circles=circles,
    )
    assert report["ok"], report
    moved = report["points"]
    radii = [
        solver.arc_radius(moved, arcs[0]),
        solver.circle_radius(moved, (6, 7), (0.0, 0.0, 1.0)),
        solver.arc_radius(moved, arcs[1]),
    ]
    assert all(radius is not None and radius > 0.1 for radius in radii), radii
    assert close(radii[0], radii[1], 1e-6), radii
    assert close(radii[0], radii[2], 1e-6), radii
    # Eight free points give 24 coordinates; two equalities leave 22.
    assert report["dof"] == 22, report["dof"]


def test_a_multi_equal_radius_reports_a_flat_arc():
    """A flat arc among three equal elements is reported, not passed."""
    points = [
        (0.0, 0.0, 0.0),
        (1.0, 0.0, 0.0),
        (2.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (20.0, 0.0, 0.0),
        (30.0, 0.0, 0.0),
        (40.0, 0.0, 0.0),
    ]
    report = solver.solve(
        points,
        [],
        [
            {
                "type": "EqualRadius",
                "refs": [0, 0, 1],
                "kinds": ["Arc", "Circle", "Circle"],
            }
        ],
        arcs=[(0, 1, 2)],
        circles=[(3, 4, (0.0, 0.0, 1.0)), (5, 6, (0.0, 0.0, 1.0))],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]


def _line_gap(points, first, second):
    """Distance between the endless lines through two segments."""
    start_a, end_a = (points[index] for index in first)
    start_b, end_b = (points[index] for index in second)
    direction_a = geometry.sub(end_a, start_a)
    direction_b = geometry.sub(end_b, start_b)
    normal = geometry.cross(geometry.unit(direction_a), geometry.unit(direction_b))
    span = geometry.length(normal)
    if span < 1e-9:
        # Parallel lines: the gap is across their shared direction.
        return geometry.length(
            geometry.cross(
                geometry.sub(start_b, start_a), geometry.unit(direction_a)
            )
        )
    return abs(
        geometry.dot(
            geometry.sub(start_b, start_a), geometry.scale(normal, 1.0 / span)
        )
    )


def test_separate_lines_aim_at_one_point():
    """Perpendicular and Angle bring two lines that do not meet to one point."""
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),  # a line along X, in the plane z = 0
        (0.0, 5.0, 5.0),
        (0.0, 15.0, 5.0),  # a line along Y, five above and five across
    ]
    segments = [0, 1, 2, 3]
    report = solver.solve(
        points,
        segments,
        [{"type": "Perpendicular", "refs": [0, 1], "meet": True}],
    )
    assert report["ok"], report
    first = geometry.sub(report["points"][1], report["points"][0])
    second = geometry.sub(report["points"][3], report["points"][2])
    assert close(
        geometry.dot(geometry.unit(first), geometry.unit(second)), 0.0, 1e-6
    )
    assert _line_gap(report["points"], (0, 1), (2, 3)) < 1e-6, report["points"]
    # The lines turned and moved without being stretched, and the meeting holds
    # one more direction than the direction alone used to.
    assert close(geometry.length(first), 10.0, 1e-6), geometry.length(first)
    assert close(geometry.length(second), 10.0, 1e-6), geometry.length(second)
    assert report["dof"] == 10, report["dof"]

    # An Angle between two skew lines: they cross at the requested angle, and
    # they still do not share an endpoint.
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (0.0, 5.0, 5.0),
        (10.0, 5.0, 1.0),
    ]
    report = solver.solve(
        points,
        segments,
        [{"type": "Angle", "refs": [0, 1], "value": 60.0, "meet": True}],
    )
    assert report["ok"], report
    first = geometry.sub(report["points"][1], report["points"][0])
    second = geometry.sub(report["points"][3], report["points"][2])
    measured = math.degrees(geometry.angle_between(first, second))
    assert close(measured, 60.0, 1e-5), measured
    assert _line_gap(report["points"], (0, 1), (2, 3)) < 1e-6, report["points"]
    assert close(geometry.length(first), 10.0, 1e-6), geometry.length(first)
    assert close(
        geometry.length(second), math.sqrt(116.0), 1e-6
    ), geometry.length(second)
    assert report["dof"] == 10, report["dof"]

    # 0 degrees asks for parallel lines, which have no crossing point: the
    # directions are held, but the offset is left as it is.
    report = solver.solve(
        points,
        segments,
        [{"type": "Angle", "refs": [0, 1], "value": 0.0, "meet": True}],
    )
    assert report["ok"], report
    first = geometry.sub(report["points"][1], report["points"][0])
    second = geometry.sub(report["points"][3], report["points"][2])
    assert close(
        geometry.length(
            geometry.cross(geometry.unit(first), geometry.unit(second))
        ),
        0.0,
        1e-6,
    )
    assert _line_gap(report["points"], (0, 1), (2, 3)) > 1e-6, report["points"]


def test_angle_at_a_shared_corner():
    """An Angle constraint opens two arms to the given degrees at their corner."""
    points = [
        (0.0, 0.0, 0.0),
        (5.0, 0.0, 0.0),
        (5.0 * math.cos(math.radians(60.0)), 5.0 * math.sin(math.radians(60.0)), 0.0),
    ]
    segments = [0, 1, 0, 2]  # both arms leave point 0
    opened = [
        {"type": "Lock", "refs": [0], "value": [0, 0, 0]},
        {"type": "Lock", "refs": [1], "value": [5, 0, 0]},
        {"type": "Distance", "refs": [0, 2], "value": 5.0},
        {"type": "Angle", "refs": [0, 1], "value": 90.0},
    ]
    corner = geometry.corner_angle(points, (0, 1), (0, 2))
    assert corner is not None and close(corner[0], 60.0, 1e-9), corner

    report = solver.solve(points, segments, opened)
    assert report["ok"], report
    corner = geometry.corner_angle(report["points"], (0, 1), (0, 2))
    assert corner is not None and close(corner[0], 90.0, 1e-6), corner

    # The arms keep their lengths; only the direction of the free one turns.
    assert close(geometry.length(geometry.sub(report["points"][1], report["points"][0])), 5.0)
    assert close(geometry.length(geometry.sub(report["points"][2], report["points"][0])), 5.0)
    # The free arm turned up from the X axis, and stayed in the XY plane.
    moved = report["points"][2]
    assert close(moved[1], 5.0, 1e-6), moved
    assert close(moved[2], 0.0, 1e-6), moved


def test_an_angle_turns_the_arm_without_stretching_it():
    """Turning an arm must not change the length of an arm nobody dimensioned."""
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (10.0 * math.cos(math.radians(30.0)), 10.0 * math.sin(math.radians(30.0)), 0.0),
    ]
    segments = [0, 1, 0, 2]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0, 0, 0]},
        {"type": "Lock", "refs": [1], "value": [10, 0, 0]},
        {"type": "Angle", "refs": [0, 1], "value": 90.0},
    ]
    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    corner = geometry.corner_angle(report["points"], (0, 1), (0, 2))
    assert corner is not None and close(corner[0], 90.0, 1e-7), corner
    arm = geometry.sub(report["points"][2], report["points"][0])
    assert close(geometry.length(arm), 10.0, 1e-6), geometry.length(arm)

    # ...while a length the sketch really does dimension still wins.
    dimensioned = constraints + [{"type": "Distance", "refs": [0, 2], "value": 12.0}]
    report = solver.solve(points, segments, dimensioned)
    assert report["ok"], report
    arm = geometry.sub(report["points"][2], report["points"][0])
    assert close(geometry.length(arm), 12.0, 1e-6), geometry.length(arm)
    corner = geometry.corner_angle(report["points"], (0, 1), (0, 2))
    assert corner is not None and close(corner[0], 90.0, 1e-6), corner


def test_a_locked_arm_end_is_not_dragged_by_the_turn():
    """A Lock on one arm's end holds it, so the other arm takes the turn."""
    points = [
        (0.0, 0.0, 0.0),
        (10.0 * math.cos(math.radians(10.0)), 10.0 * math.sin(math.radians(10.0)), 0.0),
        (10.0, 0.0, 0.0),
    ]
    segments = [0, 1, 0, 2]
    constraints = [
        {"type": "Lock", "refs": [2], "value": [10, 0, 0]},
        {"type": "Angle", "refs": [0, 1], "value": 170.0},
    ]
    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    corner = geometry.corner_angle(report["points"], (0, 1), (0, 2))
    assert corner is not None and close(corner[0], 170.0, 1e-6), corner
    # The free arm turned and kept its 10 mm; it did not double to reach 170.
    turned = geometry.sub(report["points"][1], report["points"][0])
    assert close(geometry.length(turned), 10.0, 1e-6), geometry.length(turned)
    # The locked end stayed where the Lock put it.
    locked = geometry.sub(report["points"][2], (10.0, 0.0, 0.0))
    assert close(geometry.length(locked), 0.0, 1e-6), report["points"]


def test_an_angle_and_a_perpendicular_together_converge():
    """Two constraints that say the same thing must not read as a conflict."""
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (10.0 * math.cos(math.radians(60.0)), 10.0 * math.sin(math.radians(60.0)), 0.0),
    ]
    segments = [0, 1, 0, 2]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0, 0, 0]},
        {"type": "Lock", "refs": [1], "value": [10, 0, 0]},
        {"type": "Angle", "refs": [0, 1], "value": 90.0},
        {"type": "Perpendicular", "refs": [0, 1]},
    ]
    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    corner = geometry.corner_angle(report["points"], (0, 1), (0, 2))
    assert corner is not None and close(corner[0], 90.0, 1e-6), corner
    arm = geometry.sub(report["points"][2], report["points"][0])
    assert close(geometry.length(arm), 10.0, 1e-6), geometry.length(arm)


def test_a_straight_joint_opens_in_the_sketch_plane():
    """Arms in one line have no unsigned slope, so the sign comes from the plane."""
    points = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (25.0, 0.0, 0.0)]
    segments = [0, 1, 0, 2]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0, 0, 0]},
        {"type": "Lock", "refs": [1], "value": [10, 0, 0]},
        {"type": "Angle", "refs": [0, 1], "value": 90.0},
    ]
    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    corner = geometry.corner_angle(report["points"], (0, 1), (0, 2))
    assert corner is not None and close(corner[0], 90.0, 1e-6), corner
    arm = geometry.sub(report["points"][2], report["points"][0])
    assert close(geometry.length(arm), 25.0, 1e-6), geometry.length(arm)
    # It opened in the drawing plane (the XY plane of the sketch).
    assert close(report["points"][2][2], 0.0, 1e-6), report["points"][2]

    # A folded-back joint (180 degrees) can be opened too.
    folded = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (-10.0, 0.0, 0.0)]
    opened = [
        {"type": "Lock", "refs": [0], "value": [0, 0, 0]},
        {"type": "Lock", "refs": [1], "value": [10, 0, 0]},
        {"type": "Angle", "refs": [0, 1], "value": 60.0},
    ]
    report = solver.solve(folded, segments, opened)
    assert report["ok"], report
    corner = geometry.corner_angle(report["points"], (0, 1), (0, 2))
    assert corner is not None and close(corner[0], 60.0, 1e-6), corner
    arm = geometry.sub(report["points"][2], report["points"][0])
    assert close(geometry.length(arm), 10.0, 1e-6), geometry.length(arm)


def test_the_angle_is_measured_inside_the_corner():
    """How the two segments store their endpoints does not change the angle."""
    points = [(0, 0, 0), (5, 0, 0), (0, 5, 0)]
    for first, second in (((0, 1), (0, 2)), ((1, 0), (2, 0)), ((1, 0), (0, 2))):
        corner = geometry.corner_angle(points, first, second)
        assert corner is not None, (first, second)
        assert close(corner[0], 90.0, 1e-9), (first, second, corner)
    # The same corner with both segments stored from their other end.
    corner = geometry.corner_angle(points, (0, 1), (2, 0))
    assert corner is not None and close(corner[0], 90.0, 1e-9), corner


def test_degrees_of_freedom_are_counted():
    """The solver reports what is left to constrain."""
    points = [(0, 0, 0), (10, 0, 0)]
    segments = [0, 1]

    free = solver.solve(points, segments, [])
    assert free["dof"] == 6, free["dof"]

    lock = [{"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]}]
    half = solver.solve(points, segments, lock)
    assert half["dof"] == 3, half["dof"]

    pinned = lock + [{"type": "Lock", "refs": [1], "value": [10.0, 0.0, 0.0]}]
    done = solver.solve(points, segments, pinned)
    assert done["ok"], done
    assert done["dof"] == 0, done["dof"]

    # A constraint that repeats another one holds no extra direction.
    distance = {"type": "Distance", "refs": [0, 1], "value": 10.0}
    once = solver.solve(points, segments, lock + [distance])
    twice = solver.solve(points, segments, lock + [distance, dict(distance)])
    assert once["dof"] == 2, once["dof"]
    assert twice["dof"] == 2, twice["dof"]

    # A distance of zero ties the points together, so it holds all three.
    tie = lock + [{"type": "Distance", "refs": [0, 1], "value": 0.0}]
    tied = solver.solve(points, segments, tie)
    assert tied["ok"], tied
    assert tied["dof"] == 0, tied["dof"]
    assert max(abs(c) for c in tied["points"][1]) < 1e-6, tied["points"][1]


def test_a_satisfied_angle_leaves_the_geometry_alone():
    points = [(0, 0, 0), (5, 0, 0), (0, 5, 0)]
    segments = [0, 1, 0, 2]
    constraints = [{"type": "Angle", "refs": [0, 1], "value": 90.0}]
    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    for moved, original in zip(report["points"], points):
        assert close(geometry.length(geometry.sub(moved, original)), 0.0), report["points"]


def test_an_angle_between_two_lines_that_do_not_meet():
    """Two separate lines are held to the angle between their directions."""
    points = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 5.0, 0.0), (10.0, 5.0, 0.0)]
    segments = [0, 1, 2, 3]
    constraints = [{"type": "Angle", "refs": [0, 1], "value": 45.0}]
    assert geometry.corner_angle(points, (0, 1), (2, 3)) is None

    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    assert report["dof"] == 11, report["dof"]
    first = geometry.sub(report["points"][1], report["points"][0])
    second = geometry.sub(report["points"][3], report["points"][2])
    measured = math.degrees(geometry.angle_between(first, second))
    assert close(measured, 45.0, 1e-6), measured
    # Both lines turned, and neither grew: a turn, not a chord.
    for index in (0, 1):
        span = geometry.sub(
            report["points"][2 * index + 1], report["points"][2 * index]
        )
        assert close(geometry.length(span), 10.0, 1e-6), geometry.length(span)


def test_an_angle_keeps_a_tilted_pair_in_its_plane():
    """Two lines in a tilted plane turn inside it, not out of it."""
    # Both lines lie in the plane x - y + z = 0, through the origin.
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 10.0, 0.0),
        (0.0, 5.0, 5.0),
        (0.0, 15.0, 15.0),
    ]
    segments = [0, 1, 2, 3]
    constraints = [{"type": "Angle", "refs": [0, 1], "value": 45.0}]

    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    first = geometry.sub(report["points"][1], report["points"][0])
    second = geometry.sub(report["points"][3], report["points"][2])
    measured = math.degrees(geometry.angle_between(first, second))
    assert close(measured, 45.0, 1e-6), measured
    # The lines stayed in their own plane, and at their own length.
    for row in report["points"]:
        assert abs(row[0] - row[1] + row[2]) < 1e-6, row
    assert close(geometry.length(first), math.sqrt(200.0), 1e-6)
    assert close(geometry.length(second), math.sqrt(200.0), 1e-6)


def test_a_parallel_leaves_its_stationary_spot():
    """A Parallel between arms at right angles solves, instead of flying off."""
    points = [(0.0, 0.0, 0.0), (4.0, 3.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 2.0)]
    segments = [0, 1, 2, 3]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
        {"type": "Lock", "refs": [2], "value": [0.0, 0.0, 0.0]},
        {"type": "Parallel", "refs": [0, 1]},
    ]

    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    first = geometry.sub(report["points"][1], report["points"][0])
    second = geometry.sub(report["points"][3], report["points"][2])
    assert geometry.length(geometry.cross(first, second)) < 1e-6, geometry.cross(
        first, second
    )
    # The arms turned where they stood, and the sketch stayed its own size.
    assert close(geometry.length(first), 5.0, 1e-6), geometry.length(first)
    assert close(geometry.length(second), 2.0, 1e-6), geometry.length(second)
    largest = max(abs(value) for row in report["points"] for value in row)
    assert largest < 100.0, largest


def test_a_perpendicular_leaves_its_stationary_spot():
    """A Perpendicular between arms exactly in line opens to a right angle."""
    points = [(0.0, 0.0, 0.0), (4.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 2.0)]
    segments = [0, 1, 2, 3]
    constraints = [
        {"type": "Perpendicular", "refs": [0, 1]},
    ]

    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    first = geometry.sub(report["points"][1], report["points"][0])
    second = geometry.sub(report["points"][3], report["points"][2])
    assert close(geometry.dot(geometry.unit(first), geometry.unit(second)), 0.0, 1e-6)
    assert close(geometry.length(first), 4.0, 1e-6), geometry.length(first)
    assert close(geometry.length(second), 2.0, 1e-6), geometry.length(second)


def test_three_lines_at_angles_keep_their_lengths():
    """Chained angles turn the lines; they do not stretch them."""
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (0.0, 5.0, 0.0),
        (10.0, 5.0, 0.0),
        (0.0, 10.0, 0.0),
        (10.0, 10.0, 0.0),
    ]
    segments = [0, 1, 2, 3, 4, 5]
    constraints = [
        {"type": "Angle", "refs": [0, 1], "value": 60.0},
        {"type": "Angle", "refs": [1, 2], "value": 120.0},
    ]

    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    spans = [
        geometry.sub(report["points"][1], report["points"][0]),
        geometry.sub(report["points"][3], report["points"][2]),
        geometry.sub(report["points"][5], report["points"][4]),
    ]
    measured = [
        math.degrees(geometry.angle_between(spans[0], spans[1])),
        math.degrees(geometry.angle_between(spans[1], spans[2])),
    ]
    assert close(measured[0], 60.0, 1e-6), measured
    assert close(measured[1], 120.0, 1e-6), measured
    for span in spans:
        assert close(geometry.length(span), 10.0, 1e-6), geometry.length(span)
    largest = max(abs(value) for row in report["points"] for value in row)
    assert largest < 100.0, largest


def test_three_lines_with_one_locked_solve_to_a_sane_size():
    """Angles around a locked line settle, instead of flying off."""
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (0.0, 5.0, 0.0),
        (10.0, 5.0, 0.0),
        (0.0, 10.0, 0.0),
        (10.0, 10.0, 0.0),
    ]
    segments = [0, 1, 2, 3, 4, 5]
    constraints = [
        {"type": "Lock", "refs": [4, 5], "value": [0.0, 10.0, 0.0, 10.0, 10.0, 0.0]},
        {"type": "Angle", "refs": [0, 1], "value": 60.0},
        {"type": "Angle", "refs": [1, 2], "value": 120.0},
    ]

    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    largest = max(abs(value) for row in report["points"] for value in row)
    assert largest < 200.0, largest
    assert close(geometry.length(geometry.sub(report["points"][4], (0, 10, 0))), 0.0)
    assert close(geometry.length(geometry.sub(report["points"][5], (10, 10, 0))), 0.0)
    spans = [
        geometry.sub(report["points"][1], report["points"][0]),
        geometry.sub(report["points"][3], report["points"][2]),
        geometry.sub(report["points"][5], report["points"][4]),
    ]
    assert close(math.degrees(geometry.angle_between(spans[0], spans[1])), 60.0, 1e-6)
    assert close(math.degrees(geometry.angle_between(spans[1], spans[2])), 120.0, 1e-6)
    for span in spans[:2]:
        assert close(geometry.length(span), 10.0, 1e-6), geometry.length(span)


def test_angles_in_a_cycle_stay_within_reach():
    """A ring of four angled lines turns in place, without sliding away."""
    points = []
    for row in range(4):
        points.extend([(0.0, 5.0 * row, 0.0), (10.0, 5.0 * row, 0.0)])
    segments = list(range(8))
    constraints = [
        {"type": "Angle", "refs": [0, 1], "value": 30.0},
        {"type": "Angle", "refs": [1, 2], "value": 40.0},
        {"type": "Angle", "refs": [2, 3], "value": 50.0},
        {"type": "Angle", "refs": [3, 0], "value": 120.0},
    ]

    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    moves = [
        geometry.length(geometry.sub(moved, original))
        for moved, original in zip(report["points"], points)
    ]
    assert max(moves) < 40.0, max(moves)
    for index in range(4):
        span = geometry.sub(
            report["points"][2 * index + 1], report["points"][2 * index]
        )
        assert close(geometry.length(span), 10.0, 1e-6), geometry.length(span)


def test_a_fourth_angle_solves_on_top_of_three():
    """Angles added one at a time keep solving, the way a user adds them."""
    points = []
    for row in range(4):
        points.extend([(0.0, 5.0 * row, 0.0), (10.0, 5.0 * row, 0.0)])
    segments = list(range(8))
    constraints = [
        {"type": "Angle", "refs": [0, 1], "value": 30.0},
        {"type": "Angle", "refs": [1, 2], "value": 40.0},
        {"type": "Angle", "refs": [2, 3], "value": 50.0},
    ]

    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    grown = list(constraints) + [{"type": "Angle", "refs": [3, 0], "value": 120.0}]
    report = solver.solve(report["points"], segments, grown)
    assert report["ok"], report
    directions = []
    for index in range(4):
        span = geometry.sub(
            report["points"][2 * index + 1], report["points"][2 * index]
        )
        directions.append(span)
    assert close(
        math.degrees(geometry.angle_between(directions[3], directions[0])), 120.0, 1e-6
    )


def test_a_dimensioned_arm_does_not_stretch_its_partner():
    """A Distance owns its arm's length; the other arm still turns in place."""
    points = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 10.0, 0.0), (10.0, 10.0, 0.0)]
    segments = [0, 1, 2, 3]
    constraints = [
        {"type": "Distance", "refs": [0, 1], "value": 25.0},
        {"type": "Angle", "refs": [0, 1], "value": 60.0},
    ]

    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    dimensioned = geometry.sub(report["points"][1], report["points"][0])
    partner = geometry.sub(report["points"][3], report["points"][2])
    assert close(geometry.length(dimensioned), 25.0, 1e-6), geometry.length(dimensioned)
    assert close(geometry.length(partner), 10.0, 1e-6), geometry.length(partner)
    assert close(
        math.degrees(geometry.angle_between(dimensioned, partner)), 60.0, 1e-6
    )


def test_contradictory_angles_stay_put_and_report():
    """An impossible pair of angle constraints stops, instead of flying away."""
    points = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 5.0, 0.0), (10.0, 5.0, 0.0)]
    segments = [0, 1, 2, 3]
    constraints = [
        {"type": "Angle", "refs": [0, 1], "value": 60.0},
        {"type": "Parallel", "refs": [0, 1]},
    ]

    report = solver.solve(points, segments, constraints)
    assert not report["ok"], report
    largest = max(abs(value) for row in report["points"] for value in row)
    assert largest < 1000.0, largest
    assert report["max_residual"] > 1e-3, report["max_residual"]
    # Nothing that cannot be met is left behind: the sketch is as it was.
    for moved, original in zip(report["points"], points):
        assert close(geometry.length(geometry.sub(moved, original)), 0.0), moved


def test_a_stale_segment_entry_does_not_crash_the_solve():
    """A segment pointing past the last point is ignored, as everywhere else."""
    points = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (5.0, 5.0, 0.0), (6.0, 5.0, 0.0)]
    segments = [0, 1, 0, 5]
    constraints = [{"type": "Angle", "refs": [0, 1], "value": 45.0}]

    report = solver.solve(points, segments, constraints)
    assert isinstance(report["ok"], bool), report
    assert len(report["points"]) == 4, report["points"]


def test_a_chain_of_dimensioned_segments_solves():
    """A chain of dimensions that add up to a long reach still solves."""
    points = [(float(index), 0.0, 0.0) for index in range(11)]
    segments = []
    constraints = []
    for index in range(10):
        segments.extend([index, index + 1])
        constraints.append(
            {"type": "Distance", "refs": [index, index + 1], "value": 100.0}
        )

    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    span = geometry.length(geometry.sub(report["points"][10], report["points"][0]))
    assert close(span, 1000.0, 1e-6), span
    for index in range(10):
        step = geometry.sub(report["points"][index + 1], report["points"][index])
        assert close(geometry.length(step), 100.0, 1e-6), geometry.length(step)


def test_an_angle_turns_a_line_whose_partner_is_locked():
    """A locked line stays put; the free one turns to the angle at its length."""
    points = [(0.0, 5.0, 0.0), (10.0, 5.0, 0.0), (0.0, 0.0, 0.0), (10.0, 0.0, 0.0)]
    segments = [0, 1, 2, 3]
    constraints = [
        {"type": "Lock", "refs": [0, 1], "value": [0.0, 5.0, 0.0, 10.0, 5.0, 0.0]},
        {"type": "Angle", "refs": [0, 1], "value": 90.0},
    ]
    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    # The locked line did not move.
    assert close(geometry.length(geometry.sub(report["points"][0], (0, 5, 0))), 0.0)
    assert close(
        geometry.length(geometry.sub(report["points"][1], (10, 5, 0))), 0.0
    )
    # The free one turned to 90 degrees, and kept its own length.
    locked = geometry.sub(report["points"][1], report["points"][0])
    free = geometry.sub(report["points"][3], report["points"][2])
    measured = math.degrees(geometry.angle_between(free, locked))
    assert close(measured, 90.0, 1e-6), measured
    assert close(geometry.length(free), 10.0, 1e-6), geometry.length(free)


def test_distance_to_the_global_planes():
    """Plane distances are signed offsets from the world planes."""
    points = [(0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)]
    constraints = [
        {"type": "PlaneDistanceXY", "refs": [0], "value": 4.0},
        {"type": "PlaneDistanceXZ", "refs": [1], "value": -3.0},
        {"type": "PlaneDistanceYZ", "refs": [2], "value": 2.0},
    ]

    report = solver.solve(points, [], constraints)
    assert report["ok"], report
    assert close(report["points"][0][2], 4.0), report["points"][0]
    assert close(report["points"][1][1], -3.0), report["points"][1]
    assert close(report["points"][2][0], 2.0), report["points"][2]


def test_over_constrained_is_reported():
    points = [(0, 0, 0), (1, 0, 0)]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0, 0, 0]},
        {"type": "Lock", "refs": [1], "value": [1, 0, 0]},
        {"type": "Distance", "refs": [0, 1], "value": 5.0},
    ]
    report = solver.solve(points, [], constraints)
    assert not report["ok"], report
    assert report["problems"], report
    # The three constraints cannot all hold; the solver reports the conflict
    # instead of silently distorting the geometry.
    assert report["max_residual"] > 1.0, report


def test_dangling_reference_is_ignored():
    points = [(0, 0, 0)]
    constraints = [
        {"type": "Coincident", "refs": [0, 9]},
        {"type": "Nonsense", "refs": [0]},
    ]
    report = solver.solve(points, [], constraints)
    assert report["ok"], report


def test_a_malformed_segment_endpoint_does_not_break_the_solve():
    """An out-of-range segment end must not make the solver index past a point."""
    points = [(0.0, 0.0, 0.0), (5.0, 0.0, 0.0)]
    report = solver.solve(
        points,
        [0, 5],
        [{"type": "Coincident", "refs": [0, 1]}],
    )
    assert report["ok"], report
    assert report["problems"] == [], report["problems"]
    assert report["max_residual"] < 1e-6, report["max_residual"]
    assert math.dist(report["points"][0], report["points"][1]) < 1e-6, report["points"]


def test_a_lock_can_pin_a_whole_segment():
    """One Lock with a triple per reference holds both ends of a line."""
    points = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0)]
    report = solver.solve(
        points,
        [0, 1],
        [
            {
                "type": "Lock",
                "refs": [0, 1],
                "value": [1.0, 2.0, 3.0, 11.0, 2.0, 3.0],
            }
        ],
    )
    assert report["ok"], report
    assert report["dof"] == 0, report
    for index, expected in ((0, (1.0, 2.0, 3.0)), (1, (11.0, 2.0, 3.0))):
        offset = geometry.sub(report["points"][index], expected)
        assert close(geometry.length(offset), 0.0, 1e-9), report["points"]


def test_a_lock_can_pin_a_whole_arc():
    """An arc is held by its start, middle and end, in the one constraint."""
    points = [(0.0, 0.0, 0.0), (5.0, 0.5, 0.0), (10.0, 0.0, 0.0)]
    report = solver.solve(
        points,
        [],
        [
            {
                "type": "Lock",
                "refs": [0, 1, 2],
                "value": [0.0, 1.0, 0.0, 5.0, 6.0, 0.0, 10.0, 1.0, 0.0],
            }
        ],
    )
    assert report["ok"], report
    assert report["dof"] == 0, report
    for index, expected in (
        (0, (0.0, 1.0, 0.0)),
        (1, (5.0, 6.0, 0.0)),
        (2, (10.0, 1.0, 0.0)),
    ):
        offset = geometry.sub(report["points"][index], expected)
        assert close(geometry.length(offset), 0.0, 1e-9), report["points"]


def test_a_malformed_lock_pins_nothing():
    """A Lock the solver would skip must not read as pinning its points."""
    constraints = [
        {"type": "Lock", "refs": [0, 1], "value": [0.0, 0.0, 0.0]},
        {"type": "Lock", "refs": [2], "value": [1.0, 2.0, 3.0]},
    ]
    assert solver.locked_points(constraints) == {2}, solver.locked_points(constraints)


def test_a_tangent_straightens_a_corner():
    """Two segments that share a point leave it as one line that carries on."""
    points = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 10.0, 0.0)]
    segments = [0, 1, 0, 2]  # both arms leave point 0
    report = solver.solve(points, segments, [{"type": "Tangent", "refs": [0, 1]}])
    assert report["ok"], report
    moved = report["points"]
    # The joint stays where the two segments met.
    assert close(moved[0][0], 0.0, 1e-6) and close(moved[0][1], 0.0, 1e-6), moved[0]
    first = geometry.sub(moved[1], moved[0])
    second = geometry.sub(moved[2], moved[0])
    # One line, with the arms pointing away from each other rather than folding.
    assert close(geometry.dot(geometry.unit(first), geometry.unit(second)), -1.0, 1e-6)
    assert close(geometry.length(first), 10.0, 1e-6), geometry.length(first)
    assert close(geometry.length(second), 10.0, 1e-6), geometry.length(second)
    # Two directions on one line is two conditions: two degrees of freedom go.
    assert report["dof"] == 7, report["dof"]


def test_a_segment_is_tangent_to_an_arc_at_the_point_they_share():
    """A segment leaving an arc runs square to the radius there."""
    # The arc through (0,0), (1,1), (2,0) is the circle of radius 1 at (1,0).
    points = [
        (0.0, 0.0, 0.0),
        (1.0, 1.0, 0.0),
        (2.0, 0.0, 0.0),
        (1.0, 1.0, 0.0),  # the segment leaves the arc's start at 45 degrees
    ]
    report = solver.solve(
        points,
        [0, 3],
        [{"type": "Tangent", "refs": [0, 0], "kinds": ["Segment", "Arc"]}],
        arcs=[(0, 1, 2)],
    )
    assert report["ok"], report
    moved = report["points"]
    drawn = geometry.circle_through(moved[0], moved[1], moved[2])
    assert drawn is not None, moved
    radius = geometry.sub(moved[0], drawn[0])
    line = geometry.sub(moved[3], moved[0])
    assert close(geometry.dot(geometry.unit(line), geometry.unit(radius)), 0.0, 1e-6)
    # The segment keeps its length and the joint does not slide.
    assert close(geometry.length(line), math.sqrt(2.0), 1e-6), geometry.length(line)
    assert close(geometry.length(moved[0]), 0.0, 1e-6), moved[0]


def test_two_arcs_are_tangent_where_they_meet():
    """Two arcs that share a point leave it with the same tangent line."""
    points = [
        (0.0, 0.0, 0.0),
        (1.0, 1.0, 0.0),
        (2.0, 0.0, 0.0),
        (1.0, 0.0, 0.0),
        (1.0, 1.0, 0.0),
    ]
    report = solver.solve(
        points,
        [],
        [{"type": "Tangent", "refs": [0, 1], "kinds": ["Arc", "Arc"]}],
        arcs=[(0, 1, 2), (0, 3, 4)],
    )
    assert report["ok"], report
    moved = report["points"]
    first = geometry.circle_through(moved[0], moved[1], moved[2])
    second = geometry.circle_through(moved[0], moved[3], moved[4])
    assert first is not None and second is not None, moved
    radius_a = geometry.unit(geometry.sub(moved[0], first[0]))
    radius_b = geometry.unit(geometry.sub(moved[0], second[0]))
    # Both tangents are square to their own radius, so the radii are in one line.
    assert close(geometry.length(geometry.cross(radius_a, radius_b)), 0.0, 1e-6)


def test_a_segment_is_perpendicular_to_an_arc_at_their_joint():
    """A segment leaving an arc at its end runs along the radius there."""
    # The arc through (0,0), (1,1), (2,0) is the circle of radius 1 at (1,0).
    points = [
        (0.0, 0.0, 0.0),
        (1.0, 1.0, 0.0),
        (2.0, 0.0, 0.0),
        (1.0, 1.0, 0.0),  # the segment leaves the arc's start at 45 degrees
    ]
    report = solver.solve(
        points,
        [0, 3],
        [
            {
                "type": "PerpendicularJoint",
                "refs": [0, 0],
                "kinds": ["Arc", "Segment"],
            }
        ],
        arcs=[(0, 1, 2)],
    )
    assert report["ok"], report
    moved = report["points"]
    drawn = geometry.circle_through(moved[0], moved[1], moved[2])
    assert drawn is not None, moved
    centre = drawn[0]
    radius = geometry.unit(geometry.sub(moved[0], centre))
    line = geometry.sub(moved[3], moved[0])
    # Square to the tangent at the joint means along the radius there.
    assert close(abs(geometry.dot(geometry.unit(line), radius)), 1.0, 1e-6)
    # The segment keeps its length and the joint does not slide.
    assert close(geometry.length(line), math.sqrt(2.0), 1e-6), geometry.length(line)
    assert close(geometry.length(moved[0]), 0.0, 1e-6), moved[0]


def test_a_joint_perpendicular_leaves_a_tangent_start():
    """A segment already along the arc's tangent still turns square to it."""
    points = [
        (0.0, 0.0, 0.0),
        (1.0, 1.0, 0.0),
        (2.0, 0.0, 0.0),
        (0.0, 2.0, 0.0),
    ]
    report = solver.solve(
        points,
        [0, 3],
        [
            {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
            {"type": "Lock", "refs": [1], "value": [1.0, 1.0, 0.0]},
            {"type": "Lock", "refs": [2], "value": [2.0, 0.0, 0.0]},
            {
                "type": "PerpendicularJoint",
                "refs": [0, 0],
                "kinds": ["Arc", "Segment"],
            },
        ],
        arcs=[(0, 1, 2)],
    )
    assert report["ok"], report
    moved = report["points"]
    drawn = geometry.circle_through(moved[0], moved[1], moved[2])
    assert drawn is not None, moved
    radius = geometry.unit(geometry.sub(moved[0], drawn[0]))
    line = geometry.unit(geometry.sub(moved[3], moved[0]))
    assert close(abs(geometry.dot(line, radius)), 1.0, 1e-5)


def test_a_coincident_pair_is_a_joint_for_a_tangent():
    """Two separate ends joined by a Coincident make one tangent joint."""
    points = [
        (4.0, 1.0, 0.0),  # segment start
        (5.0, 1.0, 0.0),  # segment end, apart from the arc start
        (5.0, 0.0, 0.0),  # arc start, a separate point
        (6.0, 1.0, 0.0),
        (7.0, 0.0, 0.0),
    ]
    report = solver.solve(
        points,
        [0, 1],
        [
            {"type": "Coincident", "refs": [1, 2]},
            {"type": "Tangent", "refs": [0, 0], "kinds": ["Segment", "Arc"]},
        ],
        arcs=[(2, 3, 4)],
    )
    assert report["ok"], report
    moved = report["points"]
    # The Coincident still holds the two ends together.
    assert close(
        geometry.length(geometry.sub(moved[1], moved[2])), 0.0, 1e-6
    ), moved
    drawn = geometry.circle_through(moved[2], moved[3], moved[4])
    assert drawn is not None, moved
    radius = geometry.unit(geometry.sub(moved[2], drawn[0]))
    line = geometry.unit(geometry.sub(moved[1], moved[0]))
    assert close(geometry.dot(line, radius), 0.0, 1e-6), (line, radius)
    # The segment turns; it does not grow.
    assert close(
        geometry.length(geometry.sub(moved[1], moved[0])), 1.0, 1e-6
    ), geometry.length(geometry.sub(moved[1], moved[0]))


def test_a_coincident_pair_is_a_joint_for_a_perpendicular_joint():
    """The square joint also acts across a Coincident pair."""
    points = [
        (4.0, 1.0, 0.0),
        (5.0, 0.0, 0.0),
        (5.0, 0.0, 0.0),
        (6.0, 1.0, 0.0),
        (7.0, 0.0, 0.0),
    ]
    report = solver.solve(
        points,
        [0, 1],
        [
            {"type": "Coincident", "refs": [1, 2]},
            {
                "type": "PerpendicularJoint",
                "refs": [0, 0],
                "kinds": ["Segment", "Arc"],
            },
        ],
        arcs=[(2, 3, 4)],
    )
    assert report["ok"], report
    moved = report["points"]
    assert close(
        geometry.length(geometry.sub(moved[1], moved[2])), 0.0, 1e-6
    ), moved
    drawn = geometry.circle_through(moved[2], moved[3], moved[4])
    assert drawn is not None, moved
    radius = geometry.unit(geometry.sub(moved[2], drawn[0]))
    line = geometry.unit(geometry.sub(moved[1], moved[0]))
    assert close(abs(geometry.dot(line, radius)), 1.0, 1e-6), (line, radius)
    assert close(
        geometry.length(geometry.sub(moved[1], moved[0])), math.sqrt(2.0), 1e-6
    ), geometry.length(geometry.sub(moved[1], moved[0]))


def test_a_coincident_pair_is_a_joint_for_a_flat_perpendicular_joint():
    """A square joint across a Coincident pair has a direction to turn to."""
    points = [
        (5.0, 1.0, 0.0),  # segment start, along the arc's tangent
        (5.0, 0.0, 0.0),  # segment end
        (5.0, 0.0, 0.0),  # arc start, a separate point
        (6.0, 1.0, 0.0),
        (7.0, 0.0, 0.0),
    ]
    report = solver.solve(
        points,
        [0, 1],
        [
            {"type": "Coincident", "refs": [1, 2]},
            {
                "type": "PerpendicularJoint",
                "refs": [0, 0],
                "kinds": ["Segment", "Arc"],
            },
        ],
        arcs=[(2, 3, 4)],
    )
    assert report["ok"], report
    moved = report["points"]
    assert close(
        geometry.length(geometry.sub(moved[1], moved[2])), 0.0, 1e-6
    ), moved
    drawn = geometry.circle_through(moved[2], moved[3], moved[4])
    assert drawn is not None, moved
    radius = geometry.unit(geometry.sub(moved[2], drawn[0]))
    line = geometry.unit(geometry.sub(moved[1], moved[0]))
    assert close(abs(geometry.dot(line, radius)), 1.0, 1e-6), (line, radius)
    assert close(
        geometry.length(geometry.sub(moved[1], moved[0])), 1.0, 1e-6
    ), geometry.length(geometry.sub(moved[1], moved[0]))


def test_a_line_is_tangent_to_a_circle():
    """A line lies in the circle's plane at one radius from the centre."""
    points = [
        (0.0, 0.0, 0.0),  # circle centre, held still
        (5.0, 0.0, 0.0),  # circle rim
        (-6.0, 4.0, 2.0),  # line, above the circle's plane
        (6.0, 4.0, 2.0),
    ]
    report = solver.solve(
        points,
        [2, 3],
        [
            {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
            {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 5.0},
            {
                "type": "Tangent",
                "refs": [0, 0],
                "kinds": ["Segment", "Circle"],
            },
        ],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    moved = report["points"]
    normal = tuple(report["circle_normals"][0])
    offset = geometry.sub(moved[1], moved[0])
    across = geometry.sub(
        offset, geometry.scale(normal, geometry.dot(offset, normal))
    )
    assert close(geometry.length(across), 5.0, 1e-6)
    direction = geometry.sub(moved[3], moved[2])
    unit = geometry.unit(direction)
    from_centre = geometry.sub(moved[2], moved[0])
    assert close(abs(geometry.dot(unit, normal)), 0.0, 1e-6)
    assert close(geometry.dot(from_centre, normal), 0.0, 1e-6)
    distance = geometry.length(geometry.cross(from_centre, unit))
    assert close(distance, 5.0, 1e-6), distance
    assert close(geometry.length(direction), 12.0, 1e-6)


def test_a_line_through_the_centre_is_moved_to_tangency():
    """A line through the centre has a flat distance row; the solve still moves it."""
    points = [
        (0.0, 0.0, 0.0),
        (5.0, 0.0, 0.0),
        (-6.0, 0.0, 0.0),
        (6.0, 0.0, 0.0),
    ]
    report = solver.solve(
        points,
        [2, 3],
        [
            {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
            {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 5.0},
            {
                "type": "Tangent",
                "refs": [0, 0],
                "kinds": ["Segment", "Circle"],
            },
        ],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    moved = report["points"]
    direction = geometry.sub(moved[3], moved[2])
    unit = geometry.unit(direction)
    distance = geometry.length(
        geometry.cross(geometry.sub(moved[2], moved[0]), unit)
    )
    assert close(distance, 5.0, 1e-6), distance
    assert close(geometry.length(direction), 12.0, 1e-6)


def test_a_locked_line_through_a_centre_still_gets_a_tangent_circle():
    """The circle moves off the pinned line's centre instead of the line."""
    points = [
        (0.0, 0.0, 0.0),
        (5.0, 0.0, 0.0),
        (-6.0, 0.0, 0.0),
        (6.0, 0.0, 0.0),
    ]
    report = solver.solve(
        points,
        [2, 3],
        [
            {"type": "Lock", "refs": [2], "value": [-6.0, 0.0, 0.0]},
            {"type": "Lock", "refs": [3], "value": [6.0, 0.0, 0.0]},
            {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 5.0},
            {
                "type": "Tangent",
                "refs": [0, 0],
                "kinds": ["Segment", "Circle"],
            },
        ],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    moved = report["points"]
    direction = geometry.sub(moved[3], moved[2])
    unit = geometry.unit(direction)
    distance = geometry.length(
        geometry.cross(geometry.sub(moved[2], moved[0]), unit)
    )
    assert close(distance, 5.0, 1e-6), distance
    assert close(geometry.length(direction), 12.0, 1e-6)
    assert close(moved[2][0], -6.0, 1e-6) and close(moved[3][0], 6.0, 1e-6)


def test_two_circles_are_tangent_outside():
    """The centre distance becomes the sum of the radii."""
    points = [
        (0.0, 0.0, 0.0),  # circle A centre, held still
        (2.0, 0.0, 0.0),  # circle A rim
        (5.0, 0.0, 0.0),  # circle B centre
        (6.0, 0.0, 0.0),  # circle B rim
    ]
    report = solver.solve(
        points,
        [],
        [
            {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
            {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 2.0},
            {"type": "Radius", "refs": [1], "kinds": ["Circle"], "value": 1.0},
            {
                "type": "Tangent",
                "refs": [0, 1],
                "kinds": ["Circle", "Circle"],
                "mode": "External",
            },
        ],
        circles=[(0, 1, (0.0, 0.0, 1.0)), (2, 3, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    moved = report["points"]
    assert close(geometry.length(geometry.sub(moved[2], moved[0])), 3.0, 1e-6)
    assert close(geometry.length(geometry.sub(moved[1], moved[0])), 2.0, 1e-6)
    assert close(geometry.length(geometry.sub(moved[3], moved[2])), 1.0, 1e-6)


def _nearest_on_rim(centre, normal, radius, other):
    """The point of one circle nearest *other*, given its centre and plane."""
    offset = [other[index] - centre[index] for index in range(3)]
    depth = sum(offset[index] * normal[index] for index in range(3))
    flat = [offset[index] - depth * normal[index] for index in range(3)]
    size = math.sqrt(sum(value * value for value in flat))
    return [centre[index] + radius * flat[index] / size for index in range(3)]


def test_the_plane_of_a_tangent_pair_pitches_with_a_drag():
    """The two circles share one plane, and that plane turns with a drag."""
    points = [
        (0.0, 0.0, 0.0),  # circle A centre, held still
        (2.0, 0.0, 0.0),  # circle A rim
        (5.0, 0.0, 0.0),  # circle B centre
        (6.0, 0.0, 0.0),  # circle B rim
    ]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
        {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 2.0},
        {"type": "Radius", "refs": [1], "kinds": ["Circle"], "value": 1.0},
        {
            "type": "Tangent",
            "refs": [0, 1],
            "kinds": ["Circle", "Circle"],
            "mode": "External",
        },
    ]
    report = solver.solve(
        points,
        [],
        constraints,
        circles=[(0, 1, (0.0, 0.0, 1.0)), (2, 3, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    assert close(report["points"][2][0], 3.0, 1e-6), report["points"]

    # Six small drags of the second centre, each a step up out of the plane:
    # the pair pitches as one and the rims still meet.
    for _step in range(6):
        dragged = [tuple(point) for point in report["points"]]
        dragged[2] = (dragged[2][0], dragged[2][1], dragged[2][2] + 1.0)
        report = solver.solve(
            dragged,
            [],
            constraints,
            circles=[
                (0, 1, tuple(report["circle_normals"][0])),
                (2, 3, tuple(report["circle_normals"][1])),
            ],
        )
        assert report["ok"], report

    normals = report["circle_normals"]
    assert all(close(normals[0][i], normals[1][i], 1e-6) for i in range(3)), normals
    assert normals[0][2] < 0.99, normals  # the shared plane really turned
    moved = report["points"]
    offset = geometry.sub(moved[2], moved[0])
    assert close(geometry.length(offset), 3.0, 1e-6), moved
    assert abs(geometry.dot(offset, normals[0])) < 1e-6, (offset, normals)
    contact_a = _nearest_on_rim(moved[0], normals[0], 2.0, moved[2])
    contact_b = _nearest_on_rim(moved[2], normals[1], 1.0, moved[0])
    assert all(close(contact_a[i], contact_b[i], 1e-6) for i in range(3)), (
        contact_a,
        contact_b,
    )
    # A pitch does not resize either circle, because each rim stays in its own
    # plane.
    assert close(geometry.length(geometry.sub(moved[1], moved[0])), 2.0, 1e-6), moved
    assert close(geometry.length(geometry.sub(moved[3], moved[2])), 1.0, 1e-6), moved

    # A drag of the rim turns the plane further, and the rim still sits on the
    # circle it belongs to.
    rim_dragged = [tuple(point) for point in moved]
    rim_dragged[3] = (rim_dragged[3][0], rim_dragged[3][1], rim_dragged[3][2] + 5.0)
    rim_report = solver.solve(
        rim_dragged,
        [],
        constraints,
        circles=[
            (0, 1, tuple(normals[0])),
            (2, 3, tuple(normals[1])),
        ],
    )
    assert rim_report["ok"], rim_report
    rim_norms = rim_report["circle_normals"]
    assert rim_norms[0][2] < normals[0][2], (normals, rim_norms)
    rim_moved = rim_report["points"]
    assert close(geometry.length(geometry.sub(rim_moved[3], rim_moved[2])), 1.0, 1e-6), (
        rim_moved
    )


def test_an_offset_circle_pair_picks_the_nearer_branch():
    """The branch is the touching place nearest the geometry already there."""
    points = [
        (0.0, 0.0, 0.0),
        (5.0, 0.0, 0.0),
        (3.2, 0.0, 4.0),  # in-plane distance 3.2, straight-line 5.12
        (5.2, 0.0, 4.0),
    ]
    circles = [(0, 1, (0.0, 0.0, 1.0)), (2, 3, (0.0, 0.0, 1.0))]
    constraint = {
        "type": "Tangent",
        "refs": [0, 1],
        "kinds": ["Circle", "Circle"],
    }
    assert solver.tangent_mode(points, (), circles, constraint) == "Internal"


def test_two_circles_are_tangent_inside():
    """The centre distance becomes the difference of the radii."""
    points = [
        (0.0, 0.0, 0.0),  # circle A centre, held still
        (5.0, 0.0, 0.0),  # circle A rim
        (2.0, 0.0, 0.0),  # circle B centre, inside A
        (4.0, 0.0, 0.0),  # circle B rim
    ]
    report = solver.solve(
        points,
        [],
        [
            {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
            {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 5.0},
            {"type": "Radius", "refs": [1], "kinds": ["Circle"], "value": 2.0},
            {
                "type": "Tangent",
                "refs": [0, 1],
                "kinds": ["Circle", "Circle"],
                "mode": "Internal",
            },
        ],
        circles=[(0, 1, (0.0, 0.0, 1.0)), (2, 3, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    moved = report["points"]
    assert close(geometry.length(geometry.sub(moved[2], moved[0])), 3.0, 1e-6)
    assert close(geometry.length(geometry.sub(moved[1], moved[0])), 5.0, 1e-6)
    assert close(geometry.length(geometry.sub(moved[3], moved[2])), 2.0, 1e-6)


def test_a_circle_and_an_arc_keep_the_branch_the_row_names():
    """The branch on the row is the one the arc solve holds."""
    points = [
        (0.0, 0.0, 0.0),  # circle centre, held still
        (2.5, 0.0, 0.0),  # circle rim
        (4.0, 0.0, 0.0),  # arc start
        (5.0, 1.0, 1.0),  # arc middle, above the circle's plane
        (6.0, 0.0, 0.0),  # arc end
    ]
    arcs = [(2, 3, 4)]
    circles = [(0, 1, (0.0, 0.0, 1.0))]
    row = {"type": "Tangent", "refs": [0, 0], "kinds": ["Circle", "Arc"]}
    mode = solver.tangent_mode(points, arcs, circles, row)
    assert mode in ("External", "Internal"), mode
    arc_size = solver.arc_radius(points, arcs[0])
    assert arc_size is not None, points
    report = solver.solve(
        points,
        [],
        [
            {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
            {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 2.5},
            {"type": "Radius", "refs": [0], "kinds": ["Arc"], "value": arc_size},
            dict(row, mode=mode),
        ],
        arcs=arcs,
        circles=circles,
    )
    assert report["ok"], report
    moved = report["points"]
    drawn = geometry.circle_through(moved[2], moved[3], moved[4])
    assert drawn is not None, moved
    # The arc's own plane came round to the circle's: the pair is one plane.
    circle_normal = report["circle_normals"][0]
    arc_normal = geometry.unit(
        geometry.cross(
            geometry.sub(moved[3], moved[2]),
            geometry.sub(moved[4], moved[2]),
        )
    )
    assert geometry.length(geometry.cross(circle_normal, arc_normal)) < 1e-6, (
        circle_normal,
        arc_normal,
    )
    distance = geometry.length(geometry.sub(drawn[0], moved[0]))
    expected = abs(2.5 - arc_size) if mode == "Internal" else 2.5 + arc_size
    assert close(distance, expected, 1e-6), (distance, expected, mode)


def test_a_circle_is_tangent_to_an_arc():
    """An arc uses its full circle, and its plane turns to meet the circle."""
    points = [
        (0.0, 0.0, 0.0),  # circle centre, held still
        (2.0, 0.0, 0.0),  # circle rim
        (4.0, 0.0, 0.0),  # arc start
        (5.0, 1.0, 0.0),  # arc middle
        (6.0, 0.0, 0.0),  # arc end
    ]
    report = solver.solve(
        points,
        [],
        [
            {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
            {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 2.0},
            {"type": "Radius", "refs": [0], "kinds": ["Arc"], "value": 1.0},
            {
                "type": "Tangent",
                "refs": [0, 0],
                "kinds": ["Circle", "Arc"],
                "mode": "External",
            },
        ],
        arcs=[(2, 3, 4)],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    moved = report["points"]
    drawn = geometry.circle_through(moved[2], moved[3], moved[4])
    assert drawn is not None, moved
    assert close(geometry.length(geometry.sub(drawn[0], moved[0])), 3.0, 1e-6)
    assert close(drawn[1], 1.0, 1e-6)
    normal = geometry.arc_normal(moved[2], moved[3], moved[4])
    assert normal is not None, moved
    assert close(abs(geometry.dot(normal, (0.0, 0.0, 1.0))), 1.0, 1e-6)


def test_two_circles_at_one_centre_are_moved_to_tangency():
    """Concentric circles have a flat distance row; the solve still separates them."""
    points = [
        (0.0, 0.0, 0.0),  # circle A centre, held still
        (5.0, 0.0, 0.0),  # circle A rim
        (0.0, 0.0, 0.0),  # circle B centre, on the same spot
        (3.0, 0.0, 0.0),  # circle B rim
    ]
    report = solver.solve(
        points,
        [],
        [
            {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
            {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 5.0},
            {"type": "Radius", "refs": [1], "kinds": ["Circle"], "value": 3.0},
            {
                "type": "Tangent",
                "refs": [0, 1],
                "kinds": ["Circle", "Circle"],
                "mode": "External",
            },
        ],
        circles=[(0, 1, (0.0, 0.0, 1.0)), (2, 3, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    moved = report["points"]
    assert close(geometry.length(geometry.sub(moved[2], moved[0])), 8.0, 1e-6)
    assert close(geometry.length(geometry.sub(moved[1], moved[0])), 5.0, 1e-6)
    assert close(geometry.length(geometry.sub(moved[3], moved[2])), 3.0, 1e-6)


def test_a_joint_perpendicular_with_no_direction_is_reported():
    """A straight arc has no tangent at the joint, so the row cannot act."""
    points = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (2.0, 0.0, 0.0), (0.0, 1.0, 0.0)]
    report = solver.solve(
        points,
        [0, 3],
        [
            {
                "type": "PerpendicularJoint",
                "refs": [0, 0],
                "kinds": ["Arc", "Segment"],
            }
        ],
        arcs=[(0, 1, 2)],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]
    assert report["problems"] == [], report["problems"]


def test_a_joint_perpendicular_without_a_shared_point_is_reported():
    """A row whose elements do not meet has nowhere to act, so it is broken."""
    points = [
        (0.0, 0.0, 0.0),
        (1.0, 1.0, 0.0),
        (2.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (11.0, 0.0, 0.0),
    ]
    report = solver.solve(
        points,
        [3, 4],
        [
            {
                "type": "PerpendicularJoint",
                "refs": [0, 0],
                "kinds": ["Arc", "Segment"],
            }
        ],
        arcs=[(0, 1, 2)],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]
    assert report["problems"] == [], report["problems"]


def test_a_tangent_with_no_direction_is_reported_not_satisfied():
    # The arc's three points are in a line, so it has no tangent at the joint
    # and the constraint cannot measure anything there.
    points = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (1.0, 1.0, 0.0), (2.0, 2.0, 0.0)]
    report = solver.solve(
        points,
        [0, 1],
        [{"type": "Tangent", "refs": [0, 0], "kinds": ["Segment", "Arc"]}],
        arcs=[(0, 2, 3)],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]
    assert report["problems"] == [], report["problems"]
    assert report["dof"] == 12, report["dof"]

    # A segment of no length has no direction either.
    report = solver.solve(
        [(0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (10.0, 0.0, 0.0)],
        [0, 1, 1, 2],
        [{"type": "Tangent", "refs": [0, 1], "kinds": ["Segment", "Segment"]}],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]

    # A row whose element is gone is skipped, not reported as broken.
    report = solver.solve(
        points,
        [0, 1],
        [{"type": "Tangent", "refs": [0, 1], "kinds": ["Segment", "Arc"]}],
        arcs=[(2, 2, 3)],
    )
    assert report["broken"] == [], report["broken"]


def test_a_tangent_without_a_joint_is_reported():
    """Elements with no shared point or Coincident have no joint to act at."""
    points = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 5.0, 0.0), (0.0, 15.0, 0.0)]
    segments = [0, 1, 2, 3]
    report = solver.solve(points, segments, [{"type": "Tangent", "refs": [0, 1]}])
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]
    assert report["dof"] == 12, report["dof"]
    for moved, original in zip(report["points"], points):
        assert close(moved[0], original[0]) and close(moved[1], original[1]), report[
            "points"
        ]


def test_a_segment_is_perpendicular_to_a_circle_plane():
    """A segment square to a circle's plane runs along its normal, and slides."""
    # The circle is in the XY plane at the origin, radius 10.  The segment
    # starts in that plane, so it lies in the plane instead of piercing it.
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (0.0, 0.0, 0.0),
        (10.0, 10.0, 0.0),
    ]
    report = solver.solve(
        points,
        [2, 3],
        [
            {
                "type": "PerpendicularPlane",
                "refs": [0, 0],
                "kinds": ["Segment", "Circle"],
            }
        ],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    moved = report["points"]
    offset = geometry.sub(moved[3], moved[2])
    line = geometry.unit(offset)
    # Along the circle's normal, either way round: the line pierces the plane.
    assert close(abs(geometry.dot(line, (0.0, 0.0, 1.0))), 1.0, 1e-6), line
    # The line turns square to the plane; it does not grow.
    assert close(geometry.length(offset), math.sqrt(200.0), 1e-6), offset
    # Only the direction is held: the line may still slide in the plane, and
    # nothing ties it to the centre or the rim.  The circle's two points stay
    # free as well.
    assert report["dof"] == 10, report["dof"]

    # The same solved line, slid in the plane, is still square to the plane.
    constraint = {
        "type": "PerpendicularPlane",
        "refs": [0, 0],
        "kinds": ["Segment", "Circle"],
    }
    slid = [
        (x + 5.0, y + 3.0, z) if index >= 2 else (x, y, z)
        for index, (x, y, z) in enumerate(moved)
    ]
    report = solver.solve(
        slid, [2, 3], [constraint], circles=[(0, 1, (0.0, 0.0, 1.0))]
    )
    assert report["ok"], report
    for moved_point, slid_point in zip(report["points"], slid):
        assert close(
            geometry.length(geometry.sub(moved_point, slid_point)), 0.0, 1e-6
        ), (moved_point, slid_point)


def test_a_segment_along_a_circle_normal_needs_no_move():
    """A line already square to the plane is left where it is."""
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (5.0, 5.0, -4.0),
        (5.0, 5.0, 6.0),
    ]
    report = solver.solve(
        points,
        [2, 3],
        [
            {
                "type": "PerpendicularPlane",
                "refs": [0, 0],
                "kinds": ["Segment", "Circle"],
            }
        ],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    for moved, original in zip(report["points"], points):
        assert close(geometry.length(geometry.sub(moved, original)), 0.0, 1e-6), (
            moved,
            original,
        )


def test_a_plane_perpendicular_with_no_direction_is_reported():
    """A segment of no length has no direction to hold square to a plane."""
    report = solver.solve(
        [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (5.0, 5.0, 5.0), (5.0, 5.0, 5.0)],
        [2, 3],
        [
            {
                "type": "PerpendicularPlane",
                "refs": [0, 0],
                "kinds": ["Segment", "Circle"],
            }
        ],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]


def test_a_plane_perpendicular_to_a_missing_element_is_skipped():
    """A row left behind by a deleted element is skipped, not reported."""
    report = solver.solve(
        [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0)],
        [0, 1],
        [
            {
                "type": "PerpendicularPlane",
                "refs": [0, 9],
                "kinds": ["Segment", "Circle"],
            }
        ],
        circles=[],
    )
    assert report["ok"], report
    assert report["broken"] == [], report["broken"]


def test_a_segment_is_parallel_to_a_circle_plane():
    """Both ends stay one distance from the circle's plane, and may slide."""
    # The circle is in the XY plane at the origin, radius 10.  The line starts
    # at 45 degrees to that plane, so its ends are at different heights.
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (-5.0, 0.0, -3.0),
        (5.0, 0.0, 7.0),
    ]
    constraint = {
        "type": "ParallelPlane",
        "refs": [0, 0],
        "kinds": ["Segment", "Circle"],
    }
    report = solver.solve(
        points, [2, 3], [constraint], circles=[(0, 1, (0.0, 0.0, 1.0))]
    )
    assert report["ok"], report
    moved = report["points"]
    offset = geometry.sub(moved[3], moved[2])
    line = geometry.unit(offset)
    # Across the normal, so the line lies in a plane parallel to the circle's.
    assert close(geometry.dot(line, (0.0, 0.0, 1.0)), 0.0, 1e-6), line
    # Both ends are the same signed distance from the circle's plane.
    assert close(moved[2][2], moved[3][2], 1e-6), moved
    # The line turned; it did not grow, and the circle did not move.
    assert close(geometry.length(offset), math.sqrt(200.0), 1e-6), offset
    for index in (0, 1):
        assert close(
            geometry.length(geometry.sub(moved[index], points[index])), 0.0, 1e-6
        ), (moved[index], points[index])
    # One condition is held: the heading across the plane normal.
    assert report["dof"] == 11, report["dof"]

    # The same solved line, slid in the plane and along the normal, is still
    # parallel to the plane: both ends move by the same offset.
    slid = [
        (x + 4.0, y - 2.0, z + 1.5) if index >= 2 else (x, y, z)
        for index, (x, y, z) in enumerate(moved)
    ]
    report = solver.solve(
        slid, [2, 3], [constraint], circles=[(0, 1, (0.0, 0.0, 1.0))]
    )
    assert report["ok"], report
    for moved_point, slid_point in zip(report["points"], slid):
        assert close(
            geometry.length(geometry.sub(moved_point, slid_point)), 0.0, 1e-6
        ), (moved_point, slid_point)


def test_a_segment_square_to_a_circle_plane_turns_parallel():
    """A line standing on the plane is turned across the normal."""
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (0.0, 0.0, -5.0),
        (0.0, 0.0, 5.0),
    ]
    report = solver.solve(
        points,
        [2, 3],
        [
            {
                "type": "ParallelPlane",
                "refs": [0, 0],
                "kinds": ["Segment", "Circle"],
            }
        ],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    moved = report["points"]
    offset = geometry.sub(moved[3], moved[2])
    line = geometry.unit(offset)
    assert close(geometry.dot(line, (0.0, 0.0, 1.0)), 0.0, 1e-6), line
    assert close(moved[2][2], moved[3][2], 1e-6), moved
    assert close(geometry.length(offset), 10.0, 1e-6), offset
    assert report["dof"] == 11, report["dof"]


def test_a_parallel_plane_respects_a_locked_end_and_a_distance():
    """The line turns about a pinned end, and a Distance still holds a length."""
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (-5.0, 0.0, -3.0),
        (5.0, 0.0, 7.0),
    ]
    relation = {
        "type": "ParallelPlane",
        "refs": [0, 0],
        "kinds": ["Segment", "Circle"],
    }
    report = solver.solve(
        points,
        [2, 3],
        [
            {"type": "Lock", "refs": [2], "value": [-5.0, 0.0, -3.0]},
            relation,
        ],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    moved = report["points"]
    assert close(
        geometry.length(geometry.sub(moved[2], points[2])), 0.0, 1e-6
    ), (moved[2], points[2])
    line = geometry.unit(geometry.sub(moved[3], moved[2]))
    assert close(geometry.dot(line, (0.0, 0.0, 1.0)), 0.0, 1e-6), line
    assert close(moved[2][2], moved[3][2], 1e-6), moved

    # A Distance on the segment wins over the implicit length hold.
    report = solver.solve(
        points,
        [2, 3],
        [
            {"type": "Distance", "refs": [2, 3], "value": 20.0},
            relation,
        ],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    moved = report["points"]
    offset = geometry.sub(moved[3], moved[2])
    assert close(geometry.length(offset), 20.0, 1e-6), offset
    line = geometry.unit(offset)
    assert close(geometry.dot(line, (0.0, 0.0, 1.0)), 0.0, 1e-6), line
    assert close(moved[2][2], moved[3][2], 1e-6), moved


def test_a_segment_already_parallel_to_a_circle_plane_needs_no_move():
    """A line at one height above the plane is left where it is."""
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (-5.0, 3.0, 4.0),
        (5.0, 3.0, 4.0),
    ]
    report = solver.solve(
        points,
        [2, 3],
        [
            {
                "type": "ParallelPlane",
                "refs": [0, 0],
                "kinds": ["Segment", "Circle"],
            }
        ],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    for moved, original in zip(report["points"], points):
        assert close(geometry.length(geometry.sub(moved, original)), 0.0, 1e-6), (
            moved,
            original,
        )


def test_a_parallel_plane_with_no_direction_is_reported():
    """A segment of no length has no direction to hold parallel to a plane."""
    report = solver.solve(
        [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (5.0, 5.0, 5.0), (5.0, 5.0, 5.0)],
        [2, 3],
        [
            {
                "type": "ParallelPlane",
                "refs": [0, 0],
                "kinds": ["Segment", "Circle"],
            }
        ],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]

    # A row whose circle is gone is skipped, not reported.
    report = solver.solve(
        [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0)],
        [0, 1],
        [
            {
                "type": "ParallelPlane",
                "refs": [0, 9],
                "kinds": ["Segment", "Circle"],
            }
        ],
        circles=[],
    )
    assert report["ok"], report
    assert report["broken"] == [], report["broken"]


def test_the_third_point_of_an_arc_bulges_across_the_view():
    """The middle point of a view-perpendicular arc sits off the chord on screen."""
    first = (-20.0, 0.0, 0.0)
    last = (20.0, 0.0, 0.0)
    top = (0.0, 0.0, -1.0)  # a top view looks down -Z

    across = geometry.arc_across(top, first, last)
    assert across is not None and close(geometry.length(across), 1.0), across
    # A point on the line between the ends bulges nothing.
    assert close(geometry.arc_bulge(first, last, top, (0.0, 0.0, 0.0)), 0.0)

    middle = geometry.arc_middle(first, last, top, 10.0)
    assert close(middle[0], 0.0), middle
    assert close(abs(middle[1]), 10.0), middle
    assert close(middle[2], 0.0), middle
    assert close(geometry.arc_bulge(first, last, top, middle), 10.0), middle
    # The three points make a real arc, not the straight fallback.
    assert geometry.arc_points(first, middle, last) is not None

    # Ends that meet, and a chord pointing along the view, have no side to bulge.
    assert geometry.arc_across(top, first, first) is None
    assert geometry.arc_bulge(first, first, top, middle) is None
    assert geometry.arc_middle(first, last, (1.0, 0.0, 0.0), 10.0) is None


def test_the_arc_middle_sits_on_the_perpendicular_bisector():
    first = (10.0, -30.0, 5.0)
    last = (10.0, 30.0, 5.0)
    top = (0.0, 0.0, -1.0)
    middle = geometry.arc_middle(first, last, top, 12.0)
    # Halfway between the ends, then 12 across the view from that point.
    assert close(middle[0], 22.0), middle
    assert close(middle[1], 0.0), middle
    assert close(middle[2], 5.0), middle
    assert close(geometry.arc_bulge(first, last, top, middle), 12.0), middle


def test_a_circle_faces_the_camera():
    """A rim across the screen gives the direction the camera faces."""
    normal = geometry.circle_normal((0, 0, 0), (10, 0, 0), (0, 0, -1))
    assert tuple(round(value, 9) for value in normal) == (0.0, 0.0, 1.0), normal
    # The other way of looking at it gives the other way round, which is the
    # same plane.
    back = geometry.circle_normal((0, 0, 0), (10, 0, 0), (0, 0, 1))
    assert tuple(round(value, 9) for value in back) == (0.0, 0.0, -1.0), back


def test_a_circle_keeps_a_rim_that_is_off_the_screen_plane():
    """The plane tilts just enough to run through the point that was snapped."""
    centre = (0.0, 0.0, 0.0)
    rim = (10.0, 3.0, 4.0)
    normal = geometry.circle_normal(centre, rim, (0.0, 0.0, -1.0))
    assert abs(geometry.dot(normal, rim)) < 1e-9, normal
    assert normal[2] > 0.85, normal  # still mostly facing the camera
    # The plane turned to keep the rim, so the radius is the whole distance.
    radius = geometry.circle_radius(centre, rim, normal)
    assert abs(radius - math.hypot(10.0, math.hypot(3.0, 4.0))) < 1e-9, radius
    # A plane that does not contain the rim only keeps the part in it.
    flat = geometry.circle_radius(centre, rim, (0.0, 0.0, 1.0))
    assert abs(flat - math.hypot(10.0, 3.0)) < 1e-9, flat


def test_a_circle_seen_edge_on_has_no_plane():
    """A rim straight along the view leaves no radius to draw."""
    assert geometry.circle_normal((0, 0, 0), (0, 0, 5), (0, 0, -1)) is None
    assert geometry.circle_normal((0, 0, 0), (0, 0, 0), (0, 0, -1)) is None
    assert geometry.circle_polyline((0, 0, 0), (0, 0, 1), 0.0) is None


def test_the_nearest_polyline_wins_within_the_tolerance():
    square = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0), (0.0, 0.0)]
    far = [(100.0, 0.0), (110.0, 0.0)]
    assert geometry.nearest_polyline((5.0, 9.0), [(7, square), (3, far)], 3.0) == 7
    assert geometry.nearest_polyline((5.0, 12.5), [(7, square)], 3.0) == 7
    assert geometry.nearest_polyline((5.0, 14.0), [(7, square)], 3.0) is None
    # A point that could not be projected is skipped, not a crash.
    screen = [None, (0.0, 0.0), (10.0, 0.0)]
    assert geometry.nearest_polyline((5.0, 0.0), [(7, screen)], 3.0) == 7
    # The nearer of two touching polylines wins, with its own index.
    first = [(0.0, 0.0), (10.0, 0.0)]
    second = [(10.0, 0.0), (20.0, 0.0)]
    assert (
        geometry.nearest_polyline((5.0, 0.5), [(1, first), (2, second)], 3.0) == 1
    )


def test_a_screen_box_tells_containment_from_touching():
    rect = (0.0, 0.0, 10.0, 10.0)
    assert geometry.point_in_rect((5.0, 5.0), rect)
    # The boundary counts as inside.
    assert geometry.point_in_rect((0.0, 10.0), rect)
    assert not geometry.point_in_rect((-0.1, 5.0), rect)
    assert geometry.polyline_contained_in_rect([(1.0, 1.0), (9.0, 9.0)], rect)
    assert not geometry.polyline_contained_in_rect([(1.0, 1.0), (11.0, 1.0)], rect)
    assert not geometry.polyline_contained_in_rect([], rect)
    assert not geometry.polyline_contained_in_rect([None, (1.0, 1.0)], rect)

    # A segment through the box, one on its edge and one touching a corner.
    assert geometry.segment_touches_rect((-5.0, 5.0), (15.0, 5.0), rect)
    assert geometry.segment_touches_rect((0.0, 10.0), (10.0, 10.0), rect)
    assert geometry.segment_touches_rect((10.0, 10.0), (20.0, 20.0), rect)
    assert not geometry.segment_touches_rect((-5.0, 15.0), (15.0, 15.0), rect)
    assert not geometry.segment_touches_rect((11.0, 0.0), (11.0, 10.0), rect)

    # A polyline can enter the box even when all of its vertices are outside.
    assert geometry.polyline_touches_rect(
        [(-5.0, 5.0), (5.0, 5.0), (5.0, 15.0)], rect
    )
    assert geometry.polyline_touches_rect([None, (0.0, 5.0), (20.0, 5.0)], rect)
    assert not geometry.polyline_touches_rect(
        [None, (-5.0, 5.0), (-5.0, 15.0)], rect
    )


def test_a_circle_polyline_closes_on_itself():
    loop = geometry.circle_polyline((1.0, 2.0, 3.0), (0.0, 0.0, 1.0), 8.0)
    assert len(loop) > 8, len(loop)
    assert max(abs(a - b) for a, b in zip(loop[0], loop[-1])) < 1e-9, loop[-1]
    for point in loop:
        assert abs(math.hypot(point[0] - 1.0, point[1] - 2.0) - 8.0) < 1e-9, point
        assert abs(point[2] - 3.0) < 1e-9, point


def test_a_radius_holds_an_arcs_circle():
    points = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (5.0, 5.0, 0.0)]
    report = solver.solve(
        points,
        [],
        [{"type": "Radius", "refs": [0], "kinds": ["Arc"], "value": 10.0}],
        arcs=[(0, 1, 2)],
    )
    assert report["ok"], report
    first, middle, last = (report["points"][index] for index in (0, 1, 2))
    circle = geometry.circle_through(first, middle, last)
    assert circle is not None, circle
    assert close(circle[1], 10.0, 1e-6), circle
    # Nine coordinates around an arc, one of them held: eight are left.
    assert report["dof"] == 8, report["dof"]


def test_a_diameter_is_twice_the_radius():
    report = solver.solve(
        [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0)],
        [],
        [{"type": "Diameter", "refs": [0], "kinds": ["Circle"], "value": 12.0}],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    centre, rim = report["points"]
    radius = math.dist(centre, rim)
    assert close(radius, 6.0, 1e-6), radius
    assert report["dof"] == 5, report["dof"]


def test_a_circle_radius_counts_only_the_part_in_its_plane():
    # A rim point off the circle's plane leaves the drawn circle smaller, so the
    # constraint holds the size of the edge, not the straight distance to the
    # rim: the rim keeps its height and moves inside the plane.  The solver is
    # free to move the centre too, so only the offset is measured.
    report = solver.solve(
        [(0.0, 0.0, 0.0), (10.0, 0.0, 6.0)],
        [],
        [{"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 4.0}],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    centre, rim = report["points"]
    assert close(rim[2], 6.0, 1e-6), rim
    across = math.hypot(rim[0] - centre[0], rim[1] - centre[1])
    assert close(across, 4.0, 1e-6), across


def test_a_size_with_no_radius_to_measure_is_reported():
    # An arc whose three points are in a line has collapsed to a straight edge.
    report = solver.solve(
        [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (20.0, 0.0, 0.0)],
        [],
        [{"type": "Radius", "refs": [0], "kinds": ["Arc"], "value": 5.0}],
        arcs=[(0, 1, 2)],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]
    assert report["problems"] == [], report["problems"]
    assert report["dof"] == 9, report["dof"]

    # A circle whose rim point sits on its centre has none either.
    report = solver.solve(
        [(0.0, 0.0, 0.0), (0.0, 0.0, 0.0)],
        [],
        [{"type": "Diameter", "refs": [0], "kinds": ["Circle"], "value": 8.0}],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]

    # A row whose element is gone is skipped like any other dangling row.
    report = solver.solve(
        [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (5.0, 5.0, 0.0)],
        [],
        [{"type": "Radius", "refs": [4], "kinds": ["Arc"], "value": 5.0}],
        arcs=[(0, 1, 2)],
    )
    assert report["ok"], report
    assert report["broken"] == [], report["broken"]


def test_a_circle_radius_is_what_its_plane_shows():
    radius = solver.circle_radius(
        [(0.0, 0.0, 0.0), (10.0, 0.0, 6.0)], (0, 1), (0.0, 0.0, 1.0)
    )
    assert radius is not None and close(radius, 10.0, 1e-9), radius
    # A rim point straight out of the plane has no radius in it.
    assert (
        solver.circle_radius(
            [(0.0, 0.0, 0.0), (0.0, 0.0, 6.0)], (0, 1), (0.0, 0.0, 1.0)
        )
        is None
    )


def test_a_very_flat_arc_still_has_a_radius():
    points = [(0.0, 0.0, 0.0), (5.0, 1e-9, 0.0), (10.0, 0.0, 0.0)]
    radius = solver.arc_radius(points, (0, 1, 2))
    expected = 25.0 / (2.0 * 1e-9) + 1e-9 / 2.0
    assert radius is not None, radius
    assert close(radius / expected, 1.0, 1e-9), (radius, expected)
    # In one line there is no circle to hold.
    assert (
        solver.arc_radius(
            [(0.0, 0.0, 0.0), (5.0, 0.0, 0.0), (10.0, 0.0, 0.0)], (0, 1, 2)
        )
        is None
    )


def test_a_big_radius_is_met_within_its_own_size():
    points = [(0.0, 0.0, 0.0), (20.0, 0.002, 0.0), (40.0, 0.0, 0.0)]
    radius = solver.arc_radius(points, (0, 1, 2))
    assert radius is not None, radius
    report = solver.solve(
        points,
        [],
        [{"type": "Radius", "refs": [0], "kinds": ["Arc"], "value": radius}],
        arcs=[(0, 1, 2)],
    )
    assert report["ok"], report
    assert report["max_residual"] < 1e-5, report["max_residual"]


def test_a_flat_arc_can_be_given_a_much_bigger_radius():
    # A bulge of a millionth of a ten chord: the radius is millions long, and a
    # size a hundred times bigger still has to solve.
    points = [(0.0, 0.0, 0.0), (5.0, 1e-6, 0.0), (10.0, 0.0, 0.0)]
    for target in (1.25e8, 1.25e9, 1.25e12):
        report = solver.solve(
            points,
            [],
            [{"type": "Radius", "refs": [0], "kinds": ["Arc"], "value": target}],
            arcs=[(0, 1, 2)],
        )
        assert report["ok"], (target, report)
        radius = solver.arc_radius(report["points"], (0, 1, 2))
        assert radius is not None and close(radius / target, 1.0, 1e-6), (
            target,
            radius,
        )


def test_a_size_the_chord_cannot_reach_is_refused_in_place():
    points = [(0.0, 0.0, 0.0), (5.0, 1e-6, 0.0), (10.0, 0.0, 0.0)]
    report = solver.solve(
        points,
        [],
        [{"type": "Radius", "refs": [0], "kinds": ["Arc"], "value": 1.25e14}],
        arcs=[(0, 1, 2)],
    )
    assert not report["ok"]
    assert report["broken"] == [], report["broken"]
    assert report["problems"], report
    radius = solver.arc_radius(report["points"], (0, 1, 2))
    assert radius is not None and close(radius, 1.25e7, 1e-6), radius


def test_a_point_is_held_on_a_circle():
    """The point is pulled into the circle's plane and onto its radius."""
    report = solver.solve(
        [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 20.0, 5.0)],
        [],
        [
            # The circle is not the question here: pin it, so only the point
            # can go where the OnCircle row asks.
            {"type": "Lock", "refs": [0, 1], "value": [0.0, 0.0, 0.0, 10.0, 0.0, 0.0]},
            {"type": "OnCircle", "refs": [2, 0], "kinds": ["Point", "Circle"]},
        ],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    extra = report["points"][2]
    assert close(extra[2], 0.0), extra
    assert close(math.hypot(extra[0], extra[1]), 10.0), extra


def test_a_new_radius_takes_the_other_rim_points_with_it():
    """A radius change moves the extra point onto the new circle."""
    report = solver.solve(
        [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 10.0, 0.0)],
        [],
        [
            # Keep the centre still, so the radius change and the OnCircle row
            # have to move the rim and the extra point outwards.
            {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
            {"type": "Radius", "refs": [0], "kinds": ["Circle"], "value": 15.0},
            {"type": "OnCircle", "refs": [2, 0], "kinds": ["Point", "Circle"]},
        ],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert report["ok"], report
    centre, rim, extra = report["points"]
    assert close(math.hypot(rim[0] - centre[0], rim[1] - centre[1]), 15.0), rim
    assert close(math.hypot(extra[0] - centre[0], extra[1] - centre[1]), 15.0), extra


def test_an_on_circle_with_no_radius_is_reported():
    """A circle collapsed onto its centre has no edge to hold a point on."""
    report = solver.solve(
        [(0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (5.0, 0.0, 0.0)],
        [],
        [{"type": "OnCircle", "refs": [2, 0], "kinds": ["Point", "Circle"]}],
        circles=[(0, 1, (0.0, 0.0, 1.0))],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]


def test_a_point_is_held_on_a_segments_line():
    """The point is pulled onto the endless line through the segment."""
    report = solver.solve(
        [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (5.0, 5.0, 3.0)],
        [0, 1],
        [
            # Pin the segment, so only the point can go where the row asks.
            {
                "type": "Lock",
                "refs": [0, 1],
                "value": [0.0, 0.0, 0.0, 10.0, 0.0, 0.0],
            },
            {
                "type": "OnSegment",
                "refs": [2, 0],
                "kinds": ["Point", "Segment"],
            },
        ],
    )
    assert report["ok"], report
    extra = report["points"][2]
    assert close(extra[1], 0.0), extra
    assert close(extra[2], 0.0), extra
    assert close(extra[0], 5.0), extra


def test_a_point_on_a_segment_line_can_pass_its_end():
    """The line is endless, as in the 2D sketcher's point-on-line row."""
    report = solver.solve(
        [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (15.0, 5.0, 0.0)],
        [0, 1],
        [
            {
                "type": "Lock",
                "refs": [0, 1],
                "value": [0.0, 0.0, 0.0, 10.0, 0.0, 0.0],
            },
            {"type": "OnSegment", "refs": [2, 0]},
        ],
    )
    assert report["ok"], report
    extra = report["points"][2]
    assert close(extra[0], 15.0), extra
    assert close(extra[1], 0.0), extra


def test_an_on_segment_with_no_length_is_reported():
    """A segment collapsed onto one point has no line to hold."""
    report = solver.solve(
        [(0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (5.0, 0.0, 0.0)],
        [0, 1],
        [{"type": "OnSegment", "refs": [2, 0]}],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]


def test_a_point_is_held_on_an_arcs_circle():
    """The point is pulled into the arc's plane and onto its radius."""
    report = solver.solve(
        [
            (10.0, 0.0, 0.0),
            (0.0, 10.0, 0.0),
            (-10.0, 0.0, 0.0),
            (20.0, 0.0, 5.0),
        ],
        [],
        [
            # Pin the arc, so only the extra point can move.
            {
                "type": "Lock",
                "refs": [0, 1, 2],
                "value": [
                    10.0, 0.0, 0.0,
                    0.0, 10.0, 0.0,
                    -10.0, 0.0, 0.0,
                ],
            },
            {"type": "OnArc", "refs": [3, 0], "kinds": ["Point", "Arc"]},
        ],
        arcs=[(0, 1, 2)],
    )
    assert report["ok"], report
    extra = report["points"][3]
    assert close(extra[2], 0.0), extra
    assert close(math.hypot(extra[0], extra[1]), 10.0), extra


def test_a_point_on_an_arc_may_lie_outside_the_drawn_span():
    """The row is on the arc's circle, so the drawn span does not stop it."""
    report = solver.solve(
        [
            (10.0, 0.0, 0.0),
            (0.0, 10.0, 0.0),
            (-10.0, 0.0, 0.0),
            (0.0, -20.0, 0.0),
        ],
        [],
        [
            {
                "type": "Lock",
                "refs": [0, 1, 2],
                "value": [
                    10.0, 0.0, 0.0,
                    0.0, 10.0, 0.0,
                    -10.0, 0.0, 0.0,
                ],
            },
            {"type": "OnArc", "refs": [3, 0], "kinds": ["Point", "Arc"]},
        ],
        arcs=[(0, 1, 2)],
    )
    assert report["ok"], report
    extra = report["points"][3]
    assert close(extra[0], 0.0), extra
    assert close(extra[1], -10.0), extra
    assert close(extra[2], 0.0), extra


def test_an_on_arc_with_a_flat_arc_is_reported():
    """An arc whose three points are in a line has no circle to sit on."""
    report = solver.solve(
        [
            (0.0, 0.0, 0.0),
            (5.0, 0.0, 0.0),
            (10.0, 0.0, 0.0),
            (5.0, 5.0, 0.0),
        ],
        [],
        [{"type": "OnArc", "refs": [3, 0]}],
        arcs=[(0, 1, 2)],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]


def _vector_angle(direction_a, direction_b):
    """Unsigned angle between two vectors, in degrees."""
    dot = sum(a * b for a, b in zip(direction_a, direction_b))
    length_a = math.sqrt(sum(a * a for a in direction_a))
    length_b = math.sqrt(sum(b * b for b in direction_b))
    return math.degrees(math.acos(max(-1.0, min(1.0, dot / (length_a * length_b)))))


def test_an_arc_normal_can_be_angled_to_an_axis():
    report = solver.solve(
        [(0.0, 0.0, 0.0), (10.0, 10.0, 0.0), (20.0, 0.0, 0.0)],
        [],
        [
            {
                "type": "NormalAngleAxis",
                "refs": [0],
                "kinds": ["Arc"],
                "axis": "X",
                "value": 60.0,
            }
        ],
        arcs=[(0, 1, 2)],
    )
    assert report["ok"], report
    first, middle, last = (report["points"][index] for index in (0, 1, 2))
    across = [middle[axis] - first[axis] for axis in range(3)]
    along = [last[axis] - first[axis] for axis in range(3)]
    normal = (
        across[1] * along[2] - across[2] * along[1],
        across[2] * along[0] - across[0] * along[2],
        across[0] * along[1] - across[1] * along[0],
    )
    assert close(_vector_angle(normal, (1.0, 0.0, 0.0)), 60.0, 1e-5), normal


def test_an_arc_normal_at_the_axis_peak_turns():
    report = solver.solve(
        [(0.0, 0.0, 0.0), (10.0, 10.0, 0.0), (20.0, 0.0, 0.0)],
        [],
        [
            {
                "type": "NormalAngleAxis",
                "refs": [0],
                "kinds": ["Arc"],
                "axis": "Z",
                "value": 50.0,
            }
        ],
        arcs=[(0, 1, 2)],
    )
    assert report["ok"], report
    first, middle, last = (report["points"][index] for index in (0, 1, 2))
    across = [middle[axis] - first[axis] for axis in range(3)]
    along = [last[axis] - first[axis] for axis in range(3)]
    normal = (
        across[1] * along[2] - across[2] * along[1],
        across[2] * along[0] - across[0] * along[2],
        across[0] * along[1] - across[1] * along[0],
    )
    assert close(_vector_angle(normal, (0.0, 0.0, 1.0)), 50.0, 1e-5), normal


def test_an_arc_with_no_plane_reports_its_normal_angle():
    report = solver.solve(
        [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (20.0, 0.0, 0.0)],
        [],
        [
            {
                "type": "NormalAngleAxis",
                "refs": [0],
                "kinds": ["Arc"],
                "axis": "X",
                "value": 30.0,
            }
        ],
        arcs=[(0, 1, 2)],
    )
    assert not report["ok"], report
    assert report["broken"] == [0], report["broken"]


def test_redundant_constraints_are_named():
    """A row the other rows already hold is the one the option drops."""
    points = [(0.0, 0.0, 0.0), (3.0, 4.0, 0.0)]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
        {"type": "Lock", "refs": [1], "value": [3.0, 4.0, 0.0]},
        {"type": "Distance", "refs": [0, 1], "value": 5.0},
    ]
    assert solver.redundant_constraints(points, [], constraints) == [2]
    # With one lock gone the distance holds a direction of its own.
    loose = [constraints[0], constraints[2]]
    assert solver.redundant_constraints(points, [], loose) == []
    # Two equal rows: the later one is the one that repeats the sketch.
    repeated = constraints + [dict(constraints[2])]
    assert solver.redundant_constraints(points, [], repeated) == [2, 3]


def test_one_constraint_is_checked_for_redundancy():
    """The one-row check says what the whole-list scan says about that row."""
    points = [(0.0, 0.0, 0.0), (3.0, 4.0, 0.0)]
    locks = [
        {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
        {"type": "Lock", "refs": [1], "value": [3.0, 4.0, 0.0]},
    ]
    distance = {"type": "Distance", "refs": [0, 1], "value": 5.0}
    assert solver.constraint_adds_nothing(points, [], locks + [distance], 2)
    # Without the second lock the distance holds a direction of its own.
    assert not solver.constraint_adds_nothing(
        points, [], [locks[0], distance], 1
    )


def test_a_degenerate_placement_does_not_hide_a_real_constraint():
    """A row that only looks dependent because points line up is kept."""
    points = [(0.0, 0.0, 0.0), (3.0, 4.0, 1.0), (3.0, 4.0, 9.0)]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
        {"type": "Distance", "refs": [0, 1], "value": 10.0},
        {"type": "AlignZ", "refs": [0, 1]},
        {"type": "OnPlane", "refs": [2]},
        {"type": "Distance", "refs": [1, 2], "value": 6.0},
    ]
    assert not solver.constraint_adds_nothing(points, [], constraints, 4)
    assert solver.redundant_constraints(points, [], constraints) == []


def test_fixed_points_are_the_points_no_free_direction_moves():
    """The null space says which points the constraints hold in place."""
    points = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (10.0, 10.0, 0.0)]
    segments = [0, 1]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [0.0, 0.0, 0.0]},
        {"type": "Distance", "refs": [0, 1], "value": 10.0},
        {"type": "Coincident", "refs": [2, 0]},
    ]
    fixed = solver.fixed_points(points, segments, constraints)
    assert fixed == {0, 2}, fixed
    # No constraints, no fixed point.
    assert solver.fixed_points(points, segments, []) == set()
    # A point tied to the fixed origin is held just as a Locked one is.
    held = solver.fixed_points(
        [(3.0, 4.0, 5.0)],
        [],
        [{"type": "Coincident", "refs": [0, solver.ORIGIN]}],
        plane_origin=(0.0, 0.0, 0.0),
    )
    assert held == {0}, held
    # One plane-distance row holds each coordinate.
    planes = solver.fixed_points(
        [(3.0, 4.0, 5.0)],
        [],
        [
            {"type": "PlaneDistanceXY", "refs": [0], "value": 5.0},
            {"type": "PlaneDistanceXZ", "refs": [0], "value": 4.0},
            {"type": "PlaneDistanceYZ", "refs": [0], "value": 3.0},
        ],
    )
    assert planes == {0}, planes


def test_an_axis_row_that_a_lock_holds_is_redundant():
    """A row with a permanently zero part still repeats what a Lock holds."""
    points = [(3.0, 4.0, 5.0)]
    lock = {"type": "Lock", "refs": [0], "value": [3.0, 4.0, 5.0]}
    axis = {"type": "OnAxis", "refs": [0], "axis": 1}
    assert solver.redundant_constraints(points, [], [lock, axis]) == [1]
    assert solver.constraint_adds_nothing(points, [], [lock, axis], 1)
    # Without the lock the axis row holds two directions of its own.
    assert solver.redundant_constraints(points, [], [axis]) == []
    assert not solver.constraint_adds_nothing(points, [], [axis], 0)


def test_a_point_on_a_line_a_lock_already_holds_is_redundant():
    """A point-on-line row has an always-zero part too, and repeats a Lock."""
    points = [(5.0, 0.0, 0.0), (0.0, 0.0, 0.0), (10.0, 0.0, 0.0)]
    constraints = [
        {"type": "Lock", "refs": [0], "value": [5.0, 0.0, 0.0]},
        {"type": "Lock", "refs": [1], "value": [0.0, 0.0, 0.0]},
        {"type": "Lock", "refs": [2], "value": [10.0, 0.0, 0.0]},
    ]
    on_line = {
        "type": "OnSegment",
        "refs": [0, 0],
        "kinds": ["Point", "Segment"],
    }
    # The point lies on the middle of the segment, so the row holds, and all
    # three points are locked, so it adds nothing.  One of its three
    # directions is always zero, which used to hide the repeat.
    constraints = constraints + [on_line]
    assert solver.redundant_constraints(points, [1, 2], constraints) == [3]
    assert solver.constraint_adds_nothing(points, [1, 2], constraints, 3)


def test_a_sketch_that_cannot_settle_stops_early():
    """A sketch whose rows cannot all hold names them instead of crawling.

    This is the geometry of a real sketch - a closed frame with a filleted
    corner - whose rows pull against each other.  Every step used to shave a
    hair off the residual until the iteration cap, which on this shape took
    tens of seconds.  The check pins both halves of the fix: the solve stops
    once it stops making progress, and it still reports the same faults.
    """
    points = [
        (-0.0, 0.0, 0.0),
        (55.0, -0.0, 0.0),
        (55.0, -0.0, 65.0),
        (55.0, -55.0, 65.0),
        (55.0, -55.0, -0.0),
        (0.0, -55.0, -0.0),
        (40.0, -55.0, -0.0),
        (51.068431, -60.947054, 3.379756),
        (55.0, -55.0, 15.0),
    ]
    segments = [0, 1, 1, 2, 2, 3, 3, 8, 6, 5]
    constraints = [
        {"type": "Coincident", "refs": [0, -1]},
        {"type": "ParallelAxis", "refs": [0], "axis": 0},
        {"type": "ParallelAxis", "refs": [1], "axis": 2},
        {"type": "ParallelAxis", "refs": [2], "axis": 1},
        {"type": "ParallelAxis", "refs": [3], "axis": 2},
        {"type": "ParallelAxis", "refs": [4], "axis": 0},
        {"type": "OnAxis", "refs": [5], "axis": 1},
        {"type": "EqualLength", "refs": [0, 2]},
        {"type": "EqualLength", "refs": [2, 4]},
        {"type": "EqualLength", "refs": [3, 1]},
        {"type": "Distance", "refs": [0, 1], "value": 55.0},
        {"type": "Distance", "refs": [1, 2], "value": 65.0},
        {"type": "OnSegment", "refs": [4, 4], "kinds": ["Point", "Segment"]},
        {"type": "OnSegment", "refs": [4, 3], "kinds": ["Point", "Segment"]},
        {
            "type": "Radius",
            "refs": [0],
            "kinds": ["Arc"],
            "value": 15.0,
            "fillet": True,
        },
        {"type": "Tangent", "refs": [4, 0], "kinds": ["Segment", "Arc"]},
        {"type": "Tangent", "refs": [3, 0], "kinds": ["Segment", "Arc"]},
    ]
    report = solver.solve(points, segments, constraints, arcs=[(6, 7, 8)])
    assert not report["ok"], report
    assert report["iterations"] < 60, report["iterations"]
    assert [index for index, _residual in report["problems"]] == [
        8,
        9,
        14,
        15,
        16,
    ], report["problems"]


def test_helix_validation_and_clocking():
    params = helix.validate_parameters(
        "path", "Right", 20.0, "Average", 10.0, 10.0, "Free", "Free"
    )
    assert params["pitch"] == 20.0 and params["start_radius"] == 10.0
    for args in (
        ("path", "Right", 0.0, "Average", 10.0, 10.0, "Free", "Free"),
        ("path", "Right", 20.0, "Average", 0.0, 0.0, "Free", "Free"),
        ("path", "Right", 20.0, "Average", -1.0, 5.0, "Free", "Free"),
        ("path", "Right", 20.0, "Average", 10.0, 10.0, "Continuous", "Continuous"),
        ("spiral", "Right", 5.0, "Average", 5.0, 5.0, "Free", "Free"),
        ("spiral", "Right", 5.0, "Average", 0.0, 0.0, "Free", "Free"),
        ("spiral", "Right", 0.0, "Average", 5.0, 25.0, "Free", "Free"),
        ("path", "Sideways", 20.0, "Average", 10.0, 10.0, "Free", "Free"),
    ):
        try:
            helix.validate_parameters(*args)
        except helix.HelixError:
            pass
        else:
            raise AssertionError("accepted invalid helix values: {}".format(args))
    continuous = helix.validate_parameters(
        "path", "Right", 20.0, "Average", 10.0, 10.0, "Continuous", "Free"
    )
    assert continuous["start_radius"] == 0.0, continuous

    # 12 o'clock is world up across the travel direction; clock increases
    # clockwise looking along that direction.
    assert close(helix.path_clock_angle((0, 0, 1), (1, 0, 0)), 0.0)
    assert close(helix.path_clock_angle((0, -1, 0), (1, 0, 0)), 90.0)
    assert close(helix.path_clock_angle((0, 0, -1), (1, 0, 0)), 180.0)
    assert close(helix.plane_clock_angle((1, 0, 0), (0, 0, 1), (0, 1, 0)), 270.0)
    assert close(helix.plane_clock_angle((1, 0, 0), (0, 0, -1), (0, 1, 0)), 90.0)
    assert helix.spiral_clock_sign("Right") == -1.0
    assert helix.spiral_clock_sign("Left") == 1.0
    # In the view along the spiral normal, 90 degrees is 3 o'clock on screen.
    direction = helix.plane_clock_direction((0, 0, -1), (0, 1, 0), 90.0)
    assert close(direction[0], 1.0) and close(direction[1], 0.0), direction
    right_quarter = helix.spiral_points(
        (0, 0, 0), (0, 0, -1), (0, 1, 0), "Right", 0.25, 0.0, 5.0, 5.0
    )
    assert close(right_quarter[-1][0], -5.0) and close(right_quarter[-1][1], 0.0), (
        right_quarter[-1]
    )
    left_quarter = helix.spiral_points(
        (0, 0, 0), (0, 0, -1), (0, 1, 0), "Left", 0.25, 0.0, 5.0, 5.0
    )
    assert close(left_quarter[-1][0], 5.0) and close(left_quarter[-1][1], 0.0), (
        left_quarter[-1]
    )


def test_helix_path_and_spiral_geometry():
    points = [(0, 0, 0), (100, 0, 0)]
    path = helix.path_from_pieces(points, [(0, 1)], [], [["Segment", 0, False]])
    assert path is not None and close(path.total_length, 100.0)
    turns, warning = helix.solve_turns_for_pitch(
        path, 20.0, "Average", "Right", 0.0, 10.0, 10.0, "Free", "Free"
    )
    assert warning == "" and close(turns, 5.0, 1e-6), (turns, warning)
    curve = helix.path_helix_points(
        path, "Right", turns, 0.0, 10.0, 10.0, "Free", "Free"
    )
    assert len(curve) >= 100
    assert close(curve[0][0], 0.0) and close(curve[0][2], 10.0), curve[0]
    assert close(curve[-1][0], 100.0) and close(curve[-1][2], 10.0), curve[-1]
    for point in curve:
        assert close(math.hypot(point[1], point[2]), 10.0, 1e-6), point

    # A semicircular arc path keeps its true length and ends on the path ends.
    arc_points = [(0, 0, 0), (50, 50, 0), (100, 0, 0)]
    arc_path = helix.path_from_pieces(
        arc_points, [], [(0, 1, 2)], [["Arc", 0, False]]
    )
    assert arc_path is not None
    assert close(arc_path.total_length, math.pi * 50.0, 1e-6), arc_path.total_length
    arc_curve = helix.path_helix_points(
        arc_path, "Right", 3.0, 0.0, 5.0, 5.0, "Free", "Free"
    )
    assert close(arc_curve[0][0], 0.0) and close(arc_curve[0][2], 5.0), arc_curve[0]
    assert close(arc_curve[-1][0], 100.0) and close(arc_curve[-1][2], 5.0), arc_curve[-1]

    spiral = helix.spiral_points(
        (0, 0, 0), (0, 0, 1), (0, 1, 0), "Right", 4.0, 0.0, 5.0, 25.0
    )
    assert close(spiral[0][0], 0.0) and close(spiral[0][1], 5.0), spiral[0]
    assert close(spiral[-1][0], 0.0) and close(spiral[-1][1], 25.0), spiral[-1]
    for point in spiral:
        assert close(point[2], 0.0, 1e-9), point


def test_helix_pitch_modes_and_end_conditions():
    bent = helix.path_from_pieces(
        [(0, 0, 0), (100, 0, 0), (100, 100, 0)],
        [(0, 1), (1, 2)],
        [],
        [["Segment", 0, False], ["Segment", 1, False]],
    )
    for mode in ("Average", "Minimum", "Maximum"):
        turns, warning = helix.solve_turns_for_pitch(
            bent, 15.0, mode, "Right", 0.0, 5.0, 5.0, "Free", "Free"
        )
        assert warning == "", warning
        assert 1.0 <= turns <= helix.MAX_TURNS, turns
        stats = helix.path_gap_stats(
            bent, "Right", turns, 0.0, 5.0, 5.0, "Free", "Free"
        )
        assert close(stats[mode], 15.0, 1e-3), (mode, stats)

    straight = helix.path_from_pieces(
        [(0, 0, 0), (100, 0, 0)], [(0, 1)], [], [["Segment", 0, False]]
    )
    stats = helix.path_gap_stats(
        straight, "Right", 5.0, 0.0, 10.0, 10.0, "Free", "Free"
    )
    for mode in ("Average", "Minimum", "Maximum"):
        assert close(stats[mode], 20.0, 1e-6), (mode, stats)

    parallel = helix.path_helix_points(
        straight, "Right", 5.0, 0.0, 10.0, 10.0, "Free", "Parallel"
    )
    end = parallel[-1]
    assert close(math.hypot(end[1], end[2]), 10.0, 1e-6), end
    previous = parallel[-2]
    step = geometry.sub(end, previous)
    assert abs(step[1]) + abs(step[2]) < 0.05 * abs(step[0]), step
    continuous = helix.path_helix_points(
        straight, "Right", 5.0, 0.0, 10.0, 0.0, "Free", "Continuous"
    )
    end = continuous[-1]
    assert close(end[1], 0.0, 1e-6) and close(end[2], 0.0, 1e-6), end

    arc_path = helix.path_from_pieces(
        [(0, 0, 0), (50, 50, 0), (100, 0, 0)], [], [(0, 1, 2)], [["Arc", 0, False]]
    )
    warning = helix.path_radius_warning(arc_path, 60.0, 5.0, "Free", "Free")
    assert "bend radius" in warning, warning


def test_helix_pitch_modes_stay_accurate_on_bent_eased_paths():
    bent = helix.path_from_pieces(
        [(0, 0, 0), (100, 0, 0), (100, 100, 0)],
        [(0, 1), (1, 2)],
        [],
        [["Segment", 0, False], ["Segment", 1, False]],
    )
    cases = (
        ("Free", "Parallel", "Minimum", 10.0, 10.0, 5.0),
        ("Continuous", "Free", "Minimum", 0.0, 10.0, 2.0),
        ("Free", "Parallel", "Average", 10.0, 10.0, 5.0),
        ("Free", "Free", "Maximum", 10.0, 10.0, 15.0),
    )
    for start_condition, end_condition, mode, start_radius, end_radius, pitch in cases:
        turns, warning = helix.solve_turns_for_pitch(
            bent,
            pitch,
            mode,
            "Right",
            0.0,
            start_radius,
            end_radius,
            start_condition,
            end_condition,
        )
        assert warning == "", (mode, warning)
        assert 1.0 <= turns <= helix.MAX_TURNS, (mode, turns)
        stats = helix.path_gap_stats(
            bent,
            "Right",
            turns,
            0.0,
            start_radius,
            end_radius,
            start_condition,
            end_condition,
        )
        error = abs(stats[mode] - pitch)
        assert error <= 2e-4 * max(1.0, pitch), (
            mode,
            start_condition,
            end_condition,
            turns,
            stats,
        )

    # A view-rolled flat spiral keeps its 12 o'clock at the top of the view.
    reference = helix.plane_reference((0, 0, -1), (1, 0, 0))
    assert close(reference[0], 1.0) and close(reference[1], 0.0), reference
    reference = helix.plane_reference((0, 0, 1), (0, 1, 0))
    assert close(reference[0], 0.0) and close(reference[1], 1.0), reference


def test_helix_continuous_across_bent_path():
    eps = 1e-5

    def assert_continuous(path, joint, start_phase):
        initial_normal = helix.canonical_normal(path.start_tangent)
        left = path.sample(joint - eps, initial_normal)
        right = path.sample(joint + eps, initial_normal)
        at_joint = path.sample(joint, initial_normal)
        for index in (2, 3):
            step = geometry.length(geometry.sub(left[index], right[index]))
            assert step < 1e-4, (index, step, left[index], right[index])
            to_joint = geometry.length(geometry.sub(left[index], at_joint[index]))
            assert to_joint < 1e-4, (index, to_joint)

        def helix_point(distance):
            return helix.path_helix_point(
                path,
                distance / path.total_length,
                "Right",
                5.0,
                start_phase,
                5.0,
                5.0,
                "Free",
                "Free",
                initial_normal,
            )

        before = helix_point(joint - eps)
        after = helix_point(joint + eps)
        middle = helix_point(joint)
        for pair in ((before, after), (before, middle), (after, middle)):
            assert geometry.length(geometry.sub(*pair)) < 1e-3, (pair, joint)
        return initial_normal

    def assert_vector(vector, expected):
        assert all(close(a, b) for a, b in zip(vector, expected)), vector

    # A planar right-angle bend: frame, binormal and helix point stay continuous.
    bent = helix.path_from_pieces(
        [(0, 0, 0), (100, 0, 0), (100, 100, 0)],
        [(0, 1), (1, 2)],
        [],
        [["Segment", 0, False], ["Segment", 1, False]],
    )
    assert bent is not None
    initial_normal = assert_continuous(bent, 100.0, math.pi / 2.0)
    # Away from the corner blend, each straight piece keeps its exact frame.
    far_start = bent.sample(50.0, initial_normal)
    assert close(far_start[0][0], 50.0) and close(far_start[0][1], 0.0), far_start
    assert_vector(far_start[2], (0.0, 0.0, 1.0))
    assert_vector(far_start[3], (0.0, -1.0, 0.0))
    far_end = bent.sample(170.0, initial_normal)
    assert close(far_end[0][0], 100.0) and close(far_end[0][1], 70.0), far_end
    assert_vector(far_end[2], (0.0, 0.0, 1.0))
    assert_vector(far_end[3], (1.0, 0.0, 0.0))

    # A non-planar bend turns the normal as well as the binormal.
    skew = helix.path_from_pieces(
        [(0, 0, 0), (100, 0, 0), (100, 100, 100)],
        [(0, 1), (1, 2)],
        [],
        [["Segment", 0, False], ["Segment", 1, False]],
    )
    assert skew is not None
    assert_continuous(skew, 100.0, 0.4)

    # A sharp segment-to-arc corner stays continuous and leaves the arc exact
    # away from the blend window.
    arc_bend = helix.path_from_pieces(
        [(0, 0, 0), (50, 0, 0), (75, 25, 0), (100, 0, 0), (100, -50, 0)],
        [(0, 1), (3, 4)],
        [(1, 2, 3)],
        [
            ["Segment", 0, False],
            ["Arc", 0, False],
            ["Segment", 1, False],
        ],
    )
    assert arc_bend is not None
    arc_initial = assert_continuous(arc_bend, 50.0, math.pi / 2.0)
    arc_length = math.pi * 25.0
    centre = (75.0, 0.0, 0.0)
    for fraction in (0.5, 0.75, 0.9):
        position, tangent, normal, binormal = arc_bend.sample(
            50.0 + fraction * arc_length, arc_initial
        )
        assert close(
            geometry.length(geometry.sub(position, centre)), 25.0, 1e-6
        ), position
        assert close(geometry.dot(normal, tangent), 0.0, 1e-9), (normal, tangent)
        assert close(geometry.dot(binormal, tangent), 0.0, 1e-9), (binormal, tangent)
        assert close(geometry.length(normal), 1.0, 1e-9), normal
        assert close(geometry.length(binormal), 1.0, 1e-9), binormal


def test_helix_order_path_refs():
    points = [(0, 0, 0), (10, 0, 0), (20, 0, 0), (20, 10, 0)]
    segments = [(0, 1), (2, 1), (2, 3)]
    refs = helix.order_path_refs(points, segments, [], [1, 0, 2], [])
    assert refs == [
        ["Segment", 0, False],
        ["Segment", 1, True],
        ["Segment", 2, False],
    ], refs
    for selected, message in (
        ([], "contiguous"),
        ([0, 2], "disconnected"),
    ):
        try:
            helix.order_path_refs(points, segments, [], selected, [])
        except helix.HelixError as error:
            assert message in str(error).lower(), str(error)
        else:
            raise AssertionError("accepted bad path selection {}".format(selected))
    loop_points = [(0, 0, 0), (10, 0, 0), (10, 10, 0)]
    loop_segments = [(0, 1), (1, 2), (2, 0)]
    loop_refs = helix.order_path_refs(
        loop_points, loop_segments, [], [0, 1, 2], []
    )
    assert loop_refs == [
        ["Segment", 0, False],
        ["Segment", 1, False],
        ["Segment", 2, False],
    ], loop_refs
    loop_path = helix.path_from_pieces(
        loop_points, loop_segments, [], loop_refs
    )
    assert loop_path is not None and loop_path.closed, loop_path
    branch_points = [(0, 0, 0), (10, 0, 0), (20, 0, 0), (10, 10, 0)]
    branch_segments = [(0, 1), (1, 2), (1, 3)]
    try:
        helix.order_path_refs(branch_points, branch_segments, [], [0, 1, 2], [])
    except helix.HelixError as error:
        assert "branch" in str(error).lower(), str(error)
    else:
        raise AssertionError("accepted a branching path")


def test_clock_angle_solver_holds_direction():
    points = [(0, 0, 0), (100, 0, 0), (0, 0, 5), (100, 0, 5)]
    segments = [0, 1, 0, 2, 1, 3]
    constraints = [
        {
            "type": "ClockAngle",
            "refs": [1],
            "value": 90.0,
            "path_kind": "Segment",
            "path_ref": 0,
            "path_end": 0,
            "path_sign": 1,
        }
    ]
    report = solver.solve(points, segments, constraints)
    assert report["ok"], report
    helper = report["points"][2]
    assert helper[1] < 0.0 and abs(helper[2]) < 1e-4, helper


def test_a_grouped_rectangle_turns_to_an_angle_with_a_free_segment():
    """An angle opener that moves grouped points must fall back to full coordinates."""
    # Points 0..3 form a rigid rectangle (the hidden RigidGroup row below);
    # points 4..5 form a separate free segment.  Both start along +X, so the
    # 90 degree Angle row has no slope at that flat spot.  The opener nudges
    # one edge, which breaks the group unless the reduced solve lets go.
    points = [
        (0.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (0.0, 5.0, 0.0),
        (10.0, 5.0, 0.0),
        (0.0, 10.0, 0.0),
        (10.0, 10.0, 0.0),
    ]
    segments = [
        0, 1,
        1, 3,
        3, 2,
        2, 0,
        4, 5,
    ]
    group = {
        "type": "RigidGroup",
        "group_id": 1,
        "group": True,
        "dimension": 2,
        "anchors": [0, 1, 2],
        "frame": [10.0, 5.0, 0.0],
        "members": [[3, [1.0, 1.0]]],
        "normals": [],
    }
    report = solver.solve(
        points,
        segments,
        [group, {"type": "Angle", "refs": [4, 0], "value": 90.0}],
    )
    assert report["ok"], report
    assert report["problems"] == [], report["problems"]
    assert report["max_residual"] < 1e-6, report["max_residual"]

    moved = report["points"]
    for first, second in (
        (0, 1),
        (0, 2),
        (0, 3),
        (1, 2),
        (1, 3),
        (2, 3),
    ):
        before = math.dist(points[first], points[second])
        after = math.dist(moved[first], moved[second])
        assert close(after, before, 1e-5), (first, second, after)
    edge = [moved[1][axis] - moved[0][axis] for axis in range(3)]
    free = [moved[5][axis] - moved[4][axis] for axis in range(3)]
    free_length = math.sqrt(sum(value * value for value in free))
    assert free_length > 1.0, free_length
    dot = sum(edge[axis] * free[axis] for axis in range(3))
    span = math.sqrt(sum(value * value for value in edge))
    assert abs(dot) <= 1e-5 * max(1.0, span * free_length), (edge, free)


def test_ellipse_axes_and_polyline():
    """Conjugate radii become orthogonal principal axes of the same ellipse."""
    u = (4.0, 0.0, 0.0)
    v = (2.0, 3.0, 0.0)
    axes = geometry.ellipse_axes(u, v)
    assert axes is not None
    assert close(geometry.length(axes["major"]), axes["major_radius"])
    assert close(geometry.length(axes["minor"]), axes["minor_radius"])
    assert close(geometry.dot(axes["major"], axes["minor"]), 0.0, 1e-6)
    assert axes["major_radius"] >= axes["minor_radius"]
    assert close(
        axes["major_radius"] * axes["minor_radius"],
        geometry.length(geometry.cross(u, v)),
        1e-6,
    )
    assert close(
        axes["major_radius"] ** 2 + axes["minor_radius"] ** 2,
        geometry.dot(u, u) + geometry.dot(v, v),
        1e-6,
    )
    curve = geometry.ellipse_polyline((1.0, 2.0, 0.0), u, v)
    assert curve is not None and len(curve) > 20
    assert close(geometry.length(geometry.sub(curve[0], curve[-1])), 0.0, 1e-9)
    # A linear image of a circle is an ellipse; the drawn samples stay on it.
    sample = geometry.ellipse_polyline((0.0, 0.0, 0.0), (8.0, 0.0, 0.0), (0.0, 4.0, 0.0))
    assert sample is not None and close(sample[0][0], 8.0)
    assert geometry.ellipse_axes((1.0, 0.0, 0.0), (2.0, 0.0, 0.0)) is None
    assert geometry.ellipse_polyline((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (2.0, 0.0, 0.0)) is None


def test_closed_helix_path_math():
    points = [(0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 100, 0)]
    segments = [(0, 1), (1, 2), (2, 3), (3, 0)]
    refs = helix.order_path_refs(points, segments, [], range(4), [])
    path = helix.path_from_pieces(points, segments, [], refs)
    assert path is not None and path.closed
    assert close(path.total_length, 400.0)
    curves = {}
    for hand in ("Right", "Left"):
        assert close(
            helix.path_closed_turn_fraction(path, hand, 0.0), 0.0, 1e-9
        )
        counts = helix.closed_turn_counts(path, hand, 0.0)
        assert counts[0] == 2.0 and counts[-1] == helix.MAX_TURNS, counts[:3]
        turns, effective, warning = helix.solve_closed_turns_for_pitch(
            path, 200.0, "Average", hand, 0.0, 10.0, 10.0, "Free", "Free"
        )
        assert "locked" in warning.lower(), warning
        assert 2.0 <= turns <= helix.MAX_TURNS, turns
        assert close(turns, round(turns), 1e-9), turns
        stats = helix.path_gap_stats(
            path, hand, turns, 0.0, 10.0, 10.0, "Free", "Free"
        )
        assert close(stats["Average"], effective, 1e-9)
        curve = helix.path_helix_points(
            path, hand, turns, 0.0, 10.0, 10.0, "Free", "Free"
        )
        assert math.dist(curve[0], curve[-1]) < 1e-6
        curves[hand] = helix.path_helix_points(
            path, hand, 2.0, 0.0, 10.0, 10.0, "Free", "Free"
        )
        assert math.dist(curves[hand][0], curves[hand][-1]) < 1e-6
    assert len(curves["Right"]) == len(curves["Left"])
    assert math.dist(curves["Right"][8], curves["Left"][8]) > 1.0

    def assert_sharp_circuit(circuit_points, circuit_segments, hand, clock):
        circuit_refs = helix.order_path_refs(
            circuit_points, circuit_segments, [], range(len(circuit_segments)), []
        )
        circuit = helix.path_from_pieces(
            circuit_points, circuit_segments, [], circuit_refs
        )
        assert circuit is not None and circuit.closed and circuit.sharp_seam
        turns, _effective, _warning = helix.solve_closed_turns_for_pitch(
            circuit,
            100.0,
            "Average",
            hand,
            math.radians(clock),
            5.0,
            5.0,
            "Free",
            "Free",
            circuit.seam_normal,
        )
        curve = helix.path_helix_points(
            circuit,
            hand,
            turns,
            math.radians(clock),
            5.0,
            5.0,
            "Free",
            "Free",
            circuit.seam_normal,
        )
        assert math.dist(curve[0], curve[-1]) < 1e-6, (hand, clock, turns)

    assert_sharp_circuit(points, segments, "Right", 90.0)
    assert_sharp_circuit(points, segments, "Left", 45.0)
    vertical_points = [(0, 0, 0), (100, 0, 0), (100, 0, 100), (0, 0, 100)]
    for hand in ("Right", "Left"):
        for clock in (0.0, 45.0):
            assert_sharp_circuit(vertical_points, segments, hand, clock)
    skew_points = [(0, 0, 0), (100, 0, 0), (100, 0, 100), (0, 40, 100)]
    for hand in ("Right", "Left"):
        assert_sharp_circuit(skew_points, segments, hand, 0.0)
        assert_sharp_circuit(skew_points, segments, hand, 45.0)

    circle_points = [(50, 0, 0), (0, 50, 0), (-50, 0, 0), (0, -50, 0)]
    arcs = [(0, 1, 2), (2, 3, 0)]
    circle_refs = helix.order_path_refs(
        circle_points, [], arcs, [], [0, 1]
    )
    circle_path = helix.path_from_pieces(
        circle_points, [], arcs, circle_refs
    )
    assert circle_path is not None and circle_path.closed
    assert close(circle_path.total_length, math.pi * 100.0, 1e-6)
    for hand in ("Right", "Left"):
        assert close(
            helix.path_closed_turn_fraction(circle_path, hand, 0.0), 0.0, 1e-9
        )
        turns, _effective, warning = helix.solve_closed_turns_for_pitch(
            circle_path, 20.0, "Average", hand, 0.0, 5.0, 5.0, "Free", "Free"
        )
        assert close(turns, round(turns), 1e-9) and "locked" in warning.lower()
        curve = helix.path_helix_points(
            circle_path, hand, turns, 0.0, 5.0, 5.0, "Free", "Free"
        )
        assert math.dist(curve[0], curve[-1]) < 1e-6

    closed = helix.validate_parameters(
        "path", "Right", 20.0, "Average", 5.0, 5.0, "Free", "Free", True
    )
    assert closed["closed"] is True
    invalid = (
        ("spiral", "Right", 5.0, "Average", 5.0, 25.0, "Free", "Free", True),
        ("path", "Right", 20.0, "Average", 5.0, 6.0, "Free", "Free", True),
        ("path", "Right", 20.0, "Average", 5.0, 5.0, "Free", "Parallel", True),
        ("path", "Right", 20.0, "Average", 10.0, 10.0, "Continuous", "Free", True),
    )
    for args in invalid:
        try:
            helix.validate_parameters(*args)
        except helix.HelixError:
            pass
        else:
            raise AssertionError("accepted invalid closed helix values: {}".format(args))


def test_a_circle_makes_a_closed_helix_path():
    points = [(0.0, 0.0, 0.0), (50.0, 0.0, 0.0)]
    circles = [(0, 1)]
    normals = [(0.0, 0.0, 1.0)]
    refs = helix.order_path_refs(
        points, [], [], [], [], [0], circles, normals
    )
    assert refs == [["Circle", 0, False]], refs
    try:
        helix.order_path_refs(
            points,
            [(0, 1)],
            [],
            [0],
            [],
            [0],
            [(0, 1)],
            normals,
        )
    except helix.HelixError as error:
        assert "circle alone" in str(error).lower(), error
    else:
        raise AssertionError("accepted a circle mixed with a segment")

    path = helix.path_from_pieces(points, [], [], refs, circles, normals)
    assert path is not None and path.closed and not path.sharp_seam
    assert close(path.total_length, 100.0 * math.pi, 1e-6)
    assert path.start_point == 1 and path.end_point == 1
    assert close(path.start_tangent[1], 1.0, 1e-9), path.start_tangent

    reverse_refs = [["Circle", 0, True]]
    reverse = helix.path_from_pieces(
        points, [], [], reverse_refs, circles, normals
    )
    assert reverse is not None and reverse.closed
    assert close(reverse.start_tangent[1], -1.0, 1e-9), reverse.start_tangent

    tilted_points = [(0.0, 0.0, 0.0), (40.0, 0.0, 0.0)]
    tilted_normal = (0.0, 1.0 / math.sqrt(2.0), 1.0 / math.sqrt(2.0))
    tilted = helix.path_from_pieces(
        tilted_points,
        [],
        [],
        [["Circle", 0, False]],
        circles,
        [tilted_normal],
    )
    assert tilted is not None and tilted.closed
    for selected_path, hand, clock, radius in (
        (path, "Right", 0.0, 5.0),
        (path, "Left", 45.0, 5.0),
        (reverse, "Right", 0.0, 5.0),
        (tilted, "Left", 30.0, 4.0),
    ):
        assert close(
            helix.path_closed_turn_fraction(
                selected_path, hand, math.radians(clock)
            ),
            0.0,
            1e-9,
        )
        turns, _effective, warning = helix.solve_closed_turns_for_pitch(
            selected_path,
            20.0,
            "Average",
            hand,
            math.radians(clock),
            radius,
            radius,
            "Free",
            "Free",
        )
        assert close(turns, round(turns), 1e-9) and "locked" in warning.lower()
        curve = helix.path_helix_points(
            selected_path,
            hand,
            turns,
            math.radians(clock),
            radius,
            radius,
            "Free",
            "Free",
        )
        assert math.dist(curve[0], curve[-1]) < 1e-6, (hand, clock, turns)
        assert all(math.isfinite(c) for point in curve for c in point)

    warning = helix.path_radius_warning(path, 60.0, 60.0, "Free", "Free")
    assert "bend radius" in warning.lower() and "60" in warning, warning
    open_turns, open_warning = helix.solve_turns_for_pitch(
        path, 20.0, "Average", "Right", 0.0, 5.0, 5.0, "Free", "Free"
    )
    assert open_turns > 2.0 and "closed path" not in open_warning.lower(), (
        open_turns,
        open_warning,
    )
    open_stats = helix.path_gap_stats(
        path, "Right", open_turns, 0.0, 5.0, 5.0, "Free", "Free"
    )
    assert open_stats is not None and abs(open_stats["Average"] - 20.0) < 1e-3, open_stats
    open_curve = helix.path_helix_points(
        path, "Right", open_turns, 0.0, 5.0, 5.0, "Free", "Free"
    )
    assert math.dist(open_curve[0], open_curve[-1]) > 1e-3
    huge_turns, huge_warning = helix.solve_turns_for_pitch(
        path, 500.0, "Average", "Right", 0.0, 5.0, 5.0, "Free", "Free"
    )
    assert abs(huge_turns - 2.0) < 1e-9, huge_turns
    assert "closed path allows" in huge_warning.lower(), huge_warning


def test_periodic_cubic_helix_poles():
    count = 12
    points = [
        (
            50.0 * math.cos(2.0 * math.pi * i / count),
            50.0 * math.sin(2.0 * math.pi * i / count),
            5.0 * math.cos(4.0 * math.pi * i / count),
        )
        for i in range(count)
    ]
    samples = helix._closed_uniform_samples(points)
    assert samples is not None and len(samples) == count, samples
    poles = helix.periodic_cubic_poles(points)
    assert poles is not None and len(poles) == count, poles
    for i, point in enumerate(samples):
        for axis in range(3):
            expected = (
                poles[i][axis]
                + 4.0 * poles[(i + 1) % count][axis]
                + poles[(i + 2) % count][axis]
            ) / 6.0
            assert close(expected, point[axis], 1e-9), (i, axis, expected, point[axis])
    uneven = [points[0], points[1], points[3], points[4], points[7], points[11]]
    uneven_poles = helix.periodic_cubic_poles(uneven)
    assert uneven_poles is not None and len(uneven_poles) == len(uneven), uneven_poles
    assert helix.periodic_cubic_poles(points[:3]) is None
    assert helix.periodic_cubic_poles([(0.0, 0.0, 0.0)] * 8) is None


def test_closed_helix_pole_cap_and_deviation_limit():
    smooth = [
        (
            50.0 * math.cos(2.0 * math.pi * i / 1000),
            50.0 * math.sin(2.0 * math.pi * i / 1000),
            5.0 * math.sin(4.0 * math.pi * i / 1000),
        )
        for i in range(1000)
    ]
    poles = helix.closed_helix_poles(smooth)
    assert poles is not None and len(poles) == helix.MAX_CLOSED_HELIX_POLES, poles
    fitted = helix._periodic_cubic_value(poles, 0.0)
    assert close(fitted[0], smooth[0][0], 1e-6), fitted
    assert close(fitted[1], smooth[0][1], 1e-6), fitted
    assert close(fitted[2], smooth[0][2], 1e-6), fitted
    # Wild radial jumps cannot fit in 720 poles within 0.2 mm.
    rough = []
    for i in range(1000):
        angle = 2.0 * math.pi * i / 1000
        radius = 10.0 + (5.0 if i % 2 else -5.0)
        rough.append((radius * math.cos(angle), radius * math.sin(angle), 0.01 * i))
    try:
        helix.closed_helix_poles(rough)
    except helix.HelixError as error:
        text = str(error).lower()
        assert "split the path into multiple sections" in text, text
    else:
        raise AssertionError("accepted a closed helix over the deviation limit")


def test_a_rope_of_tangent_arcs_bends_without_flipping():
    """Dragging a free hint in a tangent arc chain must not turn an arc out."""
    points = [
        (-30.226146698, 27.542783737, 0.0),
        (-32.76852417, -31.920492172, 0.0),
        (-46.992650084, -1.526345496, 0.0),
        (31.214530945, 16.949565887, 0.0),
        (31.638259888, -18.219924927, 0.0),
        (41.300047321, -0.516219819, 0.0),
        (3.7802164, -29.049164042, 0.0),
        (18.297497098, -24.924322395, 0.0),
        (-13.926940713, -37.477386984, 0.0),
        (6.052531194, 30.089510478, 0.0),
        (-12.631164186, 33.403693323, 0.0),
        (14.335009204, 26.144257639, 0.0),
    ]
    arcs = [(0, 2, 1), (3, 5, 4), (4, 7, 6), (6, 8, 1), (0, 10, 9), (9, 11, 3)]
    constraints = [
        {
            "type": "Lock",
            "refs": [0, 2, 1],
            "value": [
                points[0][0], points[0][1], 0.0,
                points[2][0], points[2][1], 0.0,
                points[1][0], points[1][1], 0.0,
            ],
        },
        {
            "type": "Lock",
            "refs": [3, 5, 4],
            "value": [
                points[3][0], points[3][1], 0.0,
                points[5][0], points[5][1], 0.0,
                points[4][0], points[4][1], 0.0,
            ],
        },
    ]
    for first, second in ((5, 1), (4, 0), (4, 5), (1, 2), (0, 3)):
        constraints.append(
            {
                "type": "Tangent",
                "refs": [first, second],
                "kinds": ["Arc", "Arc"],
            }
        )
    for index, constraint in enumerate(constraints):
        if constraint.get("type") != "Tangent":
            continue
        sense = solver.tangent_sense(points, [], arcs, constraints, constraint)
        assert sense in (-1, 1), (index, sense)
        constraints[index] = dict(constraint, sense=sense)

    def normals(state):
        result = []
        for triple in arcs:
            first, middle, last = (state[number] for number in triple)
            result.append(
                geometry.cross(
                    geometry.sub(middle, first), geometry.sub(last, first)
                )
            )
        return result

    start_normals = normals(points)
    for dragged, direction in (
        (6, (1, 0, 0)),
        (10, (1, 0, 0)),
        (8, (0, -1, 0)),
    ):
        target = list(points[dragged])
        target[0] += 30.0 * direction[0]
        target[1] += 30.0 * direction[1]
        report = solver.guide(
            points, [], constraints, {dragged: tuple(target)}, arcs=arcs
        )
        assert report["ok"], report
        moved = report["points"]
        for index, facing in enumerate(normals(moved)):
            assert geometry.dot(facing, start_normals[index]) > 0.0, (
                dragged,
                index,
                facing,
            )
        for other in range(6, 12):
            if other == dragged:
                continue
            shift = geometry.length(geometry.sub(moved[other], points[other]))
            assert shift < 12.0, (dragged, other, shift)


def test_live_drag_follows_a_translated_or_large_dimension_sketch():
    """Live drag slack must depend on the cursor movement, not world scale."""
    translated = [(1e6, 0.0, 0.0), (1e6 + 10.0, 0.0, 0.0)]
    translated_constraints = [
        {"type": "Lock", "refs": [0], "value": list(translated[0])},
        {"type": "Distance", "refs": [0, 1], "value": 10.0},
    ]
    translated_target = (1e6, 10.0, 0.0)
    report = solver.guide(
        translated,
        [],
        translated_constraints,
        {1: translated_target},
        live=True,
    )
    assert report["ok"], report
    assert report["iterations"] > 0, report["iterations"]
    assert (
        geometry.length(geometry.sub(report["points"][1], translated_target))
        < 0.05
    ), report["points"]

    mixed = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (1e6, 0.0, 0.0), (1e6 + 1000.0, 0.0, 0.0)]
    mixed_constraints = [
        {"type": "Lock", "refs": [0], "value": list(mixed[0])},
        {
            "type": "Lock",
            "refs": [2, 3],
            "value": list(mixed[2]) + list(mixed[3]),
        },
        {"type": "Distance", "refs": [0, 1], "value": 10.0},
        {"type": "Distance", "refs": [2, 3], "value": 1000.0},
    ]
    mixed_target = (0.0, 10.0, 0.0)
    report = solver.guide(
        mixed,
        [],
        mixed_constraints,
        {1: mixed_target},
        live=True,
    )
    assert report["ok"], report
    assert report["iterations"] > 0, report["iterations"]
    assert (
        geometry.length(geometry.sub(report["points"][1], mixed_target))
        < 0.05
    ), report["points"]


def test_an_unlocked_tangent_arc_follows_a_drag_without_stalling():
    """Each live cursor step must move an unlocked arc or its control point."""
    base = [
        (-30.226146698, 27.542783737, 0.0),
        (-32.76852417, -31.920492172, 0.0),
        (-46.992650084, -1.526345496, 0.0),
        (31.214530945, 16.949565887, 0.0),
        (31.638259888, -18.219924927, 0.0),
        (41.300047321, -0.516219819, 0.0),
        (3.7802164, -29.049164042, 0.0),
        (18.297497098, -24.924322395, 0.0),
        (-13.926940713, -37.477386984, 0.0),
        (6.052531194, 30.089510478, 0.0),
        (-12.631164186, 33.403693323, 0.0),
        (14.335009204, 26.144257639, 0.0),
    ]
    arcs = [(0, 2, 1), (3, 5, 4), (4, 7, 6), (6, 8, 1), (0, 10, 9), (9, 11, 3)]
    locked = [
        {
            "type": "Lock",
            "refs": list(arcs[number]),
            "value": [c for point in arcs[number] for c in base[point]],
        }
        for number in (0, 1)
    ]
    tangents = []
    for first, second in ((5, 1), (4, 0), (4, 5), (1, 2), (0, 3)):
        row = {
            "type": "Tangent",
            "refs": [first, second],
            "kinds": ["Arc", "Arc"],
        }
        sense = solver.tangent_sense(base, [], arcs, locked + tangents + [row], row)
        assert sense in (-1, 1), (first, second, sense)
        tangents.append(dict(row, sense=sense))
    constraints = locked + tangents

    def run(label, rules, targets, direction, steps, min_grab, max_other, max_error):
        points = [list(point) for point in base]
        start = [tuple(point) for point in base]
        for step in range(1, steps + 1):
            wanted = {
                index: tuple(
                    start[index][axis] + direction[axis] * step
                    for axis in range(3)
                )
                for index in targets
            }
            previous = [tuple(point) for point in points]
            report = solver.guide(
                points,
                [],
                rules,
                wanted,
                arcs=arcs,
                max_iterations=4,
                live=True,
                compute_dof=False,
            )
            assert report["ok"], (label, step, report)
            points = [tuple(point) for point in report["points"]]
            grabbed = max(
                geometry.length(geometry.sub(points[index], previous[index]))
                for index in targets
            )
            other = max(
                (
                    geometry.length(geometry.sub(points[index], previous[index]))
                    for index in range(len(points))
                    if index not in targets
                ),
                default=0.0,
            )
            assert grabbed > min_grab, (label, step, grabbed)
            assert other < max_other, (label, step, other)
        error = max(
            geometry.length(geometry.sub(points[index], wanted[index]))
            for index in targets
        )
        assert error < max_error, (label, error, points)

    for number in (0, 1):
        rules = [row for row in constraints if row is not locked[number]]
        run(
            "unlocked arc {}".format(number),
            rules,
            tuple(arcs[number]),
            (0.0, 1.0, 0.0),
            6,
            0.5,
            1.5,
            1.0,
        )
    unlocked0 = [row for row in constraints if row is not locked[0]]
    run("unlocked control point 1", unlocked0, (1,), (1.0, 0.0, 0.0), 6, 0.5, 1.5, 0.5)
    unlocked1 = [row for row in constraints if row is not locked[1]]
    run("unlocked control point 4", unlocked1, (4,), (1.0, 0.0, 0.0), 6, 0.5, 1.5, 0.5)
    run("locked joint 6", constraints, (6,), (1.0, 0.0, 0.0), 6, 0.5, 1.0, 0.3)
    run("locked arc 2", constraints, (7, 6), (1.0, 0.0, 0.0), 6, 0.5, 1.0, 4.0)

    # The release path must stop early when the constraints resist the target,
    # instead of spending every allowed pass polishing an unreachable point.
    points = [tuple(point) for point in base]
    wanted = {
        index: (base[index][0] + 1.0, base[index][1], base[index][2])
        for index in (7, 6)
    }
    report = solver.guide(points, [], constraints, wanted, arcs=arcs)
    assert report["ok"], report
    assert 0 < report["iterations"] <= 8, report["iterations"]

    # A rope pulled in small live steps must keep every arc on its own side.
    def normals(state):
        return [
            geometry.cross(
                geometry.sub(state[triple[1]], state[triple[0]]),
                geometry.sub(state[triple[2]], state[triple[0]]),
            )
            for triple in arcs
        ]

    start_normals = normals(base)
    points = [tuple(point) for point in base]
    for step in range(1, 9):
        wanted = {8: (base[8][0], base[8][1] - float(step), 0.0)}
        report = solver.guide(
            points,
            [],
            constraints,
            wanted,
            arcs=arcs,
            max_iterations=4,
            live=True,
            compute_dof=False,
            reference_points=base,
        )
        assert report["ok"], (step, report)
        points = [tuple(point) for point in report["points"]]
        for number, facing in enumerate(normals(points)):
            assert geometry.dot(facing, start_normals[number]) > 0.0, (
                step,
                number,
                facing,
            )


def main():
    failures = []
    for name, function in sorted(globals().items()):
        if name.startswith("test_") and callable(function):
            try:
                function()
            except AssertionError as error:
                failures.append("{}: {}".format(name, error))
                print("FAIL {}".format(name), flush=True)
            else:
                print("ok   {}".format(name), flush=True)
    if failures:
        for failure in failures:
            print("  " + failure, flush=True)
        print("\n{} failure(s)".format(len(failures)), flush=True)
        return 1
    print("\nall checks passed", flush=True)
    return 0


# FreeCADCmd executes a script without setting __name__ to "__main__", so the checks
# run unconditionally when this file is used as a script.
sys.exit(main())
