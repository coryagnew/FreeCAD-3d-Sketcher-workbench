"""Numerical constraint solver for the 3D sketch.

The sketch is a set of free points in space (three degrees of freedom each) and
segments that only reference those points.  A constraint is therefore just a
function of the point coordinates that must evaluate to zero; the solver drives
all residuals to zero with a damped Gauss-Newton (Levenberg-Marquardt) step.

Nothing here imports FreeCAD: points are accepted as anything indexable with
three items (``App.Vector``, tuple, list) and returned as plain tuples.  That
keeps the whole solver testable from a terminal.

Supported constraint dictionaries (``refs`` are point indices, except for the
segment constraints, which use segment indices)::

    {"type": "Coincident",    "refs": [p, q]}
    {"type": "Distance",      "refs": [p, q], "value": 12.5}
    {"type": "Lock",          "refs": [p, q], "value": [x, y, z, u, v, w]}
                                  # one value triple per reference: a Lock
                                  # pins every point it names, so one can hold
                                  # a whole segment or arc in place
    {"type": "AlignX",        "refs": [p, q]}
    {"type": "AlignY",        "refs": [p, q]}
    {"type": "AlignZ",        "refs": [p, q]}
    {"type": "Symmetric",     "refs": [p, q, centre]}
                                  # the centre is the midpoint of the other
                                  # two: the 2D sketcher's point symmetry.  The
                                  # centre may be ORIGIN, which is fixed
    {"type": "SymmetricLine", "refs": [p, q], "line": s}
                                  # p and q are mirror images across the line
                                  # through segment s: their midpoint is on the
                                  # line and their chord is square to it
    {"type": "SymmetricAxis", "refs": [p, q], "axis": "X"}
                                  # p and q are mirror images across the global
                                  # X, Y or Z axis through the sketch plane
                                  # origin: their midpoint is on the axis and
                                  # their chord is square to it
    {"type": "Parallel",      "refs": [s, t]}
    {"type": "Collinear",     "refs": [s, t]}
                                  # two segments lie on one endless line: they
                                  # are parallel, and the gap from one to the
                                  # other runs along that line rather than
                                  # across it.  The panel adds this row from
                                  # the Tangent button when the two lines have
                                  # no joint, as the 2D sketcher does
    {"type": "Perpendicular", "refs": [s, t], "meet": true}
                                  # two segments are square; with ``meet``, two
                                  # that do not share a point are also moved
                                  # until their endless lines cross, so they aim
                                  # at one point (core gives a free pair this
                                  # flag; a row without it holds only the
                                  # directions)
    {"type": "Angle",         "refs": [s, t], "value": 90.0, "meet": true}
                                  # degrees: at the corner the two segments
                                  # share, or between two that do not; with
                                  # ``meet`` those two are moved until their
                                  # endless lines cross and the angle is held
                                  # there (a joint exactly in line opens in the
                                  # sketch plane; 0 and 180 leave parallel
                                  # lines apart, since they never cross).  A row
                                  # with "corner": p is measured at point p
                                  # instead: a fillet that keeps its corner
                                  # trims the arms away from it, and the row
                                  # still measures the angle the legs make
                                  # there rather than its supplement
    {"type": "EqualLength",   "refs": [s, t, ...],
                               "kinds": ["Segment", "Arc", ...]}
                                  # two or more segments, arcs or circles have
                                  # the same length: each one after the first is
                                  # held to the first one's length.  A segment's
                                  # length is its straight length, an arc's is
                                  # the length along its curve, and a circle's
                                  # is its circumference.  ``kinds`` says which
                                  # list each is in and defaults to all segments
    {"type": "EqualRadius",   "refs": [e, f, ...],
                               "kinds": ["Arc", "Circle", ...]}
                                  # two or more arcs, circles, or a mix of
                                  # them have the same radius; each one after
                                  # the first is held to the first one's
                                  # radius, and their diameters follow because
                                  # a diameter is twice the radius.  ``kinds``
                                  # says which list each is in and defaults to
                                  # all arcs
    {"type": "Radius",        "refs": [e], "kinds": ["Arc"], "value": 12.5}
                                  # the size of one arc or one circle: an arc's
                                  # radius is the circle through its three
                                  # points, a circle's is what its plane shows
    {"type": "Diameter",      "refs": [e], "kinds": ["Circle"], "value": 25.0}
                                  # the same measurement held as twice the
                                  # radius; ``kinds`` says which list the
                                  # reference is in and defaults to an arc
    {"type": "OnCircle",      "refs": [p, c], "kinds": ["Point", "Circle"]}
                                  # the point lies on circle c: in the circle's
                                  # plane and at its radius from its centre,
                                  # so it rides the circle as it moves or grows
    {"type": "Tangent",       "refs": [e, f], "kinds": ["Segment", "Circle"]}
                                  # two elements joined at one point, or by a
                                  # Coincident between two of their points, leave
                                  # that joint as one line: their tangents there
                                  # lie on one another.  A pair with a circle has
                                  # no joint: a line lies in the circle's plane
                                  # one radius from its centre, or two round
                                  # elements touch outside (mode "External") or
                                  # inside ("Internal") in one plane.  The two
                                  # planes are made one, but that shared plane is
                                  # free to turn: the pair pitches and rolls as a
                                  # whole, which is what dragging a circle's
                                  # points does.  ``kinds``
                                  # says which list each reference is in, and
                                  # defaults to two segments when it is missing
    {"type": "ArcMid",       "refs": [a], "kinds": ["Arc"]}
                                  # the arc's middle point lies halfway between
                                  # its two ends: it sits in the perpendicular
                                  # bisector plane of the chord, so it cannot
                                  # slide round the circle and change the span
    {"type": "PerpendicularJoint", "refs": [e, f], "kinds": ["Arc", "Segment"]}
                                  # two elements joined at one point, or by a
                                  # Coincident between two of their points, cross
                                  # there at a right angle: their tangents are
                                  # square.  The joint is the point they use or
                                  # the two points a Coincident joins; the row
                                  # acts there, so an arc uses the point it meets
                                  # the other element at (usually an end)
    {"type": "PerpendicularPlane", "refs": [s, c],
                               "kinds": ["Segment", "Circle"]}
                                  # a segment square to a circle's plane: its
                                  # direction lies along the plane normal, so
                                  # its endless line pierces the plane.  Only
                                  # the direction is held, so the segment keeps
                                  # its length and may slide anywhere in the
                                  # plane, or along the normal
    {"type": "ParallelPlane", "refs": [s, c],
                               "kinds": ["Segment", "Circle"]}
                                  # a segment parallel to a circle's plane: its
                                  # direction has no part along the plane
                                  # normal, so both ends stay the same distance
                                  # from the plane.  Only the direction is
                                  # held, so the line may slide in the plane or
                                  # along the normal, and the circle keeps its
                                  # roll around the line
    {"type": "OnPlane",       "refs": [p], "value": 0.0}
                                  # the sketch plane's own normal: a signed
                                  # distance along it, and 0 is on the plane
    {"type": "PlaneDistanceXY", "refs": [p], "value": 12.5}   # signed, same for XZ/YZ
    {"type": "OnAxis",        "refs": [p], "axis": "Z"}
                                  # the point sits on the global Z axis through
                                  # the sketch plane origin; the axis is "X",
                                  # "Y", "Z" (or 0, 1, 2 for the three)
    {"type": "AxisDistance",  "refs": [p], "axis": "X", "value": 12.5}
                                  # the point's distance from that axis line
    {"type": "ParallelAxis",  "refs": [s], "axis": "X"}
    {"type": "PerpendicularAxis", "refs": [s], "axis": "X"}
    {"type": "AngleAxis",     "refs": [s], "axis": "X", "value": 30.0}
                                  # degrees between the segment and the axis
    {"type": "NormalAngleAxis", "refs": [e], "kinds": ["Circle"],
                               "axis": "X", "value": 30.0}
                                  # degrees between the plane normal of a circle
                                  # or arc and the axis; the document turns a
                                  # circle rigidly before the solve, and an arc's
                                  # plane turns with its three points here
    {"type": "NormalAngleElement", "refs": [e, f],
                               "kinds": ["Circle", "Arc"], "value": 30.0}
                                  # degrees between the plane normals of two
                                  # circles, two arcs, or one of each; the first
                                  # element is the one the document turns, the
                                  # second is its reference
"""

from __future__ import annotations

import math

import numpy as np

#: Pseudo point reference for the sketch origin (the plane origin).  It is fixed,
#: so a constraint may reference it but the solver never moves it.
ORIGIN = -1

#: Residual below which the sketch counts as solved (model units).
TOLERANCE = 1e-9

#: Smallest turn given to a joint whose arms are exactly in line, in radians.
_OPEN_ANGLE = math.radians(0.01)

#: The turn given where the residual has a peak rather than a line: a Parallel
#: between arms exactly at right angles has no slope at all there, so a decisive
#: nudge is needed before the solve can pull the pair together.
_BREAK_ANGLE = math.radians(5.0)

#: Finite-difference step for the numeric Jacobian.
_EPSILON = 1e-7

#: Largest movement one solve step may make, and the whole solve, as a multiple
#: of the sketch's own size.  A set of angles that is nearly, but not quite,
#: satisfiable has directions the residual hardly sees, and the least-squares
#: step along one of them can be enormous: without these bounds a sketch of three
#: angled lines could march millions of units away while its residual crept down
#: by a hair.
_STEP_LIMIT = 1.0
_TRAVEL_LIMIT = 10.0

#: A solve whose residual shrinks by less than this fraction for this many steps
#: in a row is not going to settle: the rows left cannot all hold at that
#: geometry, and the remaining iterations only burn time.  A healthy solve cuts
#: the residual by a good fraction at every step, so this never stops one early.
_STALL_IMPROVEMENT = 1e-6
_STALL_LIMIT = 12

#: How many reflections of one segment across a neighbour are tried when a
#: solve stops on an Angle.  The first branch that solves wins, so a small cap
#: keeps a conflict from turning into a long search.
_BRANCH_LIMIT = 8

#: The turn given to a reflected branch so it does not start exactly on the
#: fold where the Angle rows are dependent.  It is the same decisive turn a
#: stationary Parallel gets in :func:`_open_straight_joints`.
_BRANCH_TURN = _BREAK_ANGLE

#: Singular values below this fraction of the largest are treated as directions
#: the constraints do not really measure, and left alone.
_NULL_SPACE = 1e-10

_AXIS = {"AlignX": 0, "AlignY": 1, "AlignZ": 2}

#: Names of the global axes, in index order.
AXIS_NAMES = ("X", "Y", "Z")

#: Constraint types this solver knows how to evaluate.
TYPES = (
    "Coincident",
    "Distance",
    "Lock",
    "AlignX",
    "AlignY",
    "AlignZ",
    "Symmetric",
    "SymmetricLine",
    "SymmetricAxis",
    "Parallel",
    "Collinear",
    "Perpendicular",
    "Angle",
    "EqualLength",
    "EqualRadius",
    "Tangent",
    "ArcMid",
    "PerpendicularJoint",
    "PerpendicularPlane",
    "ParallelPlane",
    "Radius",
    "Diameter",
    "OnCircle",
    "OnSegment",
    "OnArc",
    "OnPlane",
    "PlaneDistanceXY",
    "PlaneDistanceXZ",
    "PlaneDistanceYZ",
    "OnAxis",
    "AxisDistance",
    "ParallelAxis",
    "PerpendicularAxis",
    "AngleAxis",
    "NormalAngleAxis",
    "NormalAngleElement",
    "ClockAngle",
)

#: Global planes a distance constraint can reference: name -> coordinate axis the
#: signed distance is measured along (the plane through the world origin).
PLANE_AXES = {"XY": 2, "XZ": 1, "YZ": 0}

#: Constraints that hold a plane normal at an angle to a global axis.
NORMAL_AXIS_CONSTRAINTS = ("NormalAngleAxis",)

#: Constraints that hold one plane normal at an angle to another element's.
NORMAL_ELEMENT_CONSTRAINTS = ("NormalAngleElement",)

#: Every constraint that holds a plane normal at an angle.
NORMAL_CONSTRAINTS = NORMAL_AXIS_CONSTRAINTS + NORMAL_ELEMENT_CONSTRAINTS

#: Constraint type -> global plane, for the three plane-distance constraints.
PLANE_DISTANCE = {
    "PlaneDistanceXY": "XY",
    "PlaneDistanceXZ": "XZ",
    "PlaneDistanceYZ": "YZ",
}

#: ``refs`` entries may be point indices or :data:`ORIGIN`, which is fixed.


def segments_of(segments):
    """Flattened ``[i, j, i, j, ...]`` -> ``[(i, j), ...]``."""
    flat = [int(value) for value in segments]
    return [(flat[k], flat[k + 1]) for k in range(0, len(flat) - 1, 2)]


def point_at(pts, index, origin):
    """Position of a point reference; :data:`ORIGIN` is the (fixed) plane origin."""
    if index == ORIGIN:
        return np.asarray(origin, dtype=float)
    if index < 0:
        raise IndexError("bad point reference")
    return pts[index]


def axis_index(constraint):
    """The global axis a constraint names, as ``0``, ``1``, ``2`` or ``None``.

    A hand-written sketch may say ``"X"`` where the panel stores ``0``; both
    are read the same, so the rest of the code only sees the number.
    """
    try:
        axis = constraint.get("axis", 0)
        if isinstance(axis, str):
            return AXIS_NAMES.index(axis.strip().upper())
        return int(axis)
    except (AttributeError, TypeError, ValueError, IndexError):
        return None


def axis_unit(axis):
    """Unit vector of the global *axis*, or ``None`` when it is not one."""
    try:
        unit = np.zeros(3)
        unit[int(axis)] = 1.0
        return unit
    except (TypeError, ValueError, IndexError):
        return None


def off_axis(position, origin, axis):
    """The part of *position* across the global *axis* line through *origin*.

    What is left of the way from *origin* to *position* once the run along the
    axis is taken out.  Its length is the distance from the line; the vector
    itself says which way, which is what a point-on-axis constraint holds.
    """
    delta = np.asarray(position, dtype=float) - np.asarray(origin, dtype=float)
    unit = axis_unit(axis)
    if unit is None:
        return None  # an unknown axis must not act like one it is not
    return delta - float(np.dot(delta, unit)) * unit


def all_points(points):
    """Point list -> ``(n, 3)`` float array, tolerant of ``App.Vector``."""
    return np.array([[float(p[0]), float(p[1]), float(p[2])] for p in points], dtype=float)


def _cross(a, b):
    """Cross product of two 3-item vectors.

    The solver evaluates this tens of thousands of times per solve, on three
    numbers at a time, and ``np.cross`` spends most of its call checking its
    arguments.  The product is written out here instead, which is many times
    faster and gives exactly the same numbers.
    """
    ax, ay, az = float(a[0]), float(a[1]), float(a[2])
    bx, by, bz = float(b[0]), float(b[1]), float(b[2])
    return np.array((ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx))


def _dot3(a, b):
    """Dot product of two 3-item vectors, without numpy's call overhead."""
    return float(a[0]) * float(b[0]) + float(a[1]) * float(b[1]) + float(
        a[2]
    ) * float(b[2])


def _length3(vector):
    """Length of a 3-item vector, without numpy's call overhead."""
    x, y, z = float(vector[0]), float(vector[1]), float(vector[2])
    return math.sqrt(x * x + y * y + z * z)


def _unit(vector):
    """The unit vector along *vector*, tolerant of a tuple or a ``Vector``."""
    x, y, z = float(vector[0]), float(vector[1]), float(vector[2])
    length = math.sqrt(x * x + y * y + z * z)
    if length < 1e-12:
        return np.zeros(3)
    return np.array((x / length, y / length, z / length))

def _arms(segs, refs):
    """``(corner, far_a, far_b)`` of an Angle constraint, or ``None``.

    The two segments of the constraint have to meet at exactly one point: two
    lines crossing in space have no single corner to measure at.
    """
    pair_a = segs[refs[0]]
    pair_b = segs[refs[1]]
    shared = set(pair_a) & set(pair_b)
    if len(shared) != 1:
        return None
    corner = shared.pop()
    far_a = pair_a[0] if pair_a[1] == corner else pair_a[1]
    far_b = pair_b[0] if pair_b[1] == corner else pair_b[1]
    return corner, far_a, far_b


def _corner_directions(pts, segs, first, second):
    """Directions of two segments, both leaving the corner they share.

    Returns ``(corner, direction_a, direction_b)``, or three ``None``s when the
    two segments do not meet at exactly one point or one of them has no length.
    """
    arms = _arms(segs, [first, second])
    if arms is None:
        return None, None, None
    corner, far_a, far_b = arms
    try:
        direction_a = pts[far_a] - pts[corner]
        direction_b = pts[far_b] - pts[corner]
    except (IndexError, TypeError):
        return None, None, None
    if min(_length3(direction_a), _length3(direction_b)) < 1e-12:
        return None, None, None
    return corner, direction_a, direction_b


def _named_corner(pts, constraint):
    """The point an Angle row is measured at, or ``None``.

    A fillet or chamfer that keeps its corner trims both arms away from it, so
    the two segments no longer share the corner point.  The row stores that
    point in ``corner``, so the angle is still read at the corner instead of
    between the stored directions of the trimmed arms - the supplement of the
    angle the corner has, which a solve would report as a conflict.
    """
    try:
        corner = int(constraint.get("corner"))
    except (TypeError, ValueError):
        return None
    if 0 <= corner < len(pts):
        return corner
    return None


def _named_arms(pts, segs, refs, corner):
    """``(corner, far_a, far_b)`` read from a named corner point, or ``None``.

    Each arm runs along the endless line through *corner*, so its direction is
    read from there along the end that lies farther from it: the trim cut the
    arm back to its arc, and the corner sits past that end.  An arm whose two
    ends lie on opposite sides of the point runs through it and has no one
    direction to read, so that case is refused rather than guessed at.
    """
    try:
        here = pts[corner]
        pairs = [segs[int(refs[0])], segs[int(refs[1])]]
    except (IndexError, TypeError, ValueError):
        return None
    far = []
    for start, end in pairs:
        try:
            from_start = pts[int(start)] - here
            from_end = pts[int(end)] - here
        except (IndexError, TypeError):
            return None
        if _dot3(from_start, from_end) < 0.0:
            return None
        far.append(
            int(end) if _length3(from_end) >= _length3(from_start) else int(start)
        )
    if min(_length3(pts[far[0]] - here), _length3(pts[far[1]] - here)) < 1e-12:
        return None
    return corner, far[0], far[1]


def _line_directions(pts, segs, refs):
    """The stored directions of two segments, or two ``None``s.

    A segment's direction runs from its first point to its second: that is the
    heading an Angle between two lines that do not meet is measured from, the
    same way the 2D sketcher measures the angle between two separate lines.
    """
    try:
        pair_a = segs[refs[0]]
        pair_b = segs[refs[1]]
        direction_a = pts[pair_a[1]] - pts[pair_a[0]]
        direction_b = pts[pair_b[1]] - pts[pair_b[0]]
    except (IndexError, TypeError):
        return None, None
    if min(_length3(direction_a), _length3(direction_b)) < 1e-12:
        return None, None
    return direction_a, direction_b


def _angle_between(direction_a, direction_b):
    """Angle between two vectors in radians, in ``[0, pi]``.

    ``atan2`` of the cross and dot products stays accurate near 0 and pi, where
    ``acos`` of the normalised dot product loses precision.
    """
    return math.atan2(
        _length3(_cross(direction_a, direction_b)),
        _dot3(direction_a, direction_b),
    )


def _aim_rows(pts, segs, refs, direction_a, direction_b):
    """Residuals that make two separate lines cross at one point.

    Two lines share a point when the gap between them has no component along
    their common normal: the residual is that signed gap, which is zero exactly
    when they are coplanar.  Two non-parallel lines that lie in one plane cross
    somewhere, so zero here means one point of convergence - the crossing may
    sit past the ends of either segment, which is the point the lines aim at.

    Segments that already share a point need no row.  Parallel directions span
    no common normal and their gap never reaches zero, so they are left alone;
    an angle of 0 or 180 degrees is such a pair.  An empty list is returned
    when there is nothing to add.
    """
    try:
        pair_a = segs[refs[0]]
        pair_b = segs[refs[1]]
    except (IndexError, TypeError):
        return []
    if set(pair_a) & set(pair_b):
        return []  # the two lines already meet at a shared point
    normal = _cross(_unit(direction_a), _unit(direction_b))
    span = _length3(normal)
    if span < 1e-9:
        return []  # parallel lines have no single crossing point
    try:
        offset = pts[pair_b[0]] - pts[pair_a[0]]
    except (IndexError, TypeError):
        return []
    return [np.array([float(np.dot(offset, normal)) / span])]


def _element_points(segs, arcs, ref, kind):
    """The point indices of one Tangent element, or ``None``.

    A Tangent names elements rather than points: ``refs`` are indices into the
    segment list or the arc list, and ``kinds`` says which.  A reference that no
    longer resolves - the element it named was deleted - gives ``None``, so the
    constraint is skipped rather than aimed at whatever took the index.
    """
    try:
        if kind == "Arc":
            return tuple(int(index) for index in arcs[ref])
        if kind == "Segment":
            return tuple(int(index) for index in segs[ref])
    except (IndexError, TypeError, ValueError):
        return None
    return None


def _arc_centre(pts, triple):
    """Centre of the circle three points carry, or ``None`` in one line.

    A three-point arc is the circle through its start, middle and end, so its
    centre is the point of their plane that is the same distance from all
    three.  Tangency and a Radius are both measured against the radius from
    there, so the centre has to be found even though the arc only stores its
    points.  The offset is written with the cross product of the two sides
    rather than by solving for their lengths: a nearly flat arc is exactly
    where those lengths cancel out and lose the little area it has, and here
    the cross product keeps that area to the last bits, so a very large radius
    is still measured.  ``None`` covers both a straight line and a side of no
    length, where no circle can be drawn.
    """
    try:
        first = pts[triple[0]]
        across = pts[triple[1]] - first
        along = pts[triple[2]] - first
    except (IndexError, TypeError, ValueError):
        return None
    normal = _cross(across, along)
    area = _length3(normal)
    size = _length3(across) * _length3(along)
    if area <= 1e-12 * max(1.0, size):
        return None
    offset = (
        _dot3(across, across) * _cross(along, normal)
        + _dot3(along, along) * _cross(normal, across)
    ) / (2.0 * area * area)
    return first + offset


def _arc_frame(pts, triple, cache=None):
    """Centre and unit plane normal of an arc, cached for one evaluation.

    A tangent chain measures the same arc from both of its ends, and the
    orientation row reads its plane too.  Finding the centre once for each
    throwaway finite-difference state removes that repeated work.
    """
    try:
        key = tuple(int(index) for index in triple)
    except (TypeError, ValueError):
        key = None
    if cache is not None and key is not None and key in cache:
        return cache[key]
    try:
        centre = _arc_centre(pts, triple)
        if centre is None:
            result = None
        else:
            first = pts[int(triple[0])]
            middle = pts[int(triple[1])]
            last = pts[int(triple[2])]
            plane = _cross(middle - first, last - first)
            length = _length3(plane)
            if length < 1e-12:
                result = None
            else:
                result = (centre, plane / length)
    except (IndexError, TypeError, ValueError):
        result = None
    if cache is not None and key is not None:
        cache[key] = result
    return result


def _tangent_direction(pts, points, kind, corner, cache=None):
    """The direction an element runs in at *corner*, or ``None``.

    A segment runs along itself.  An arc runs across its radius there, inside
    its own plane: its tangent is the radius turned a quarter turn, which is
    why an arc needs all three of its points and a segment only one other.
    """
    try:
        if kind == "Arc":
            frame = _arc_frame(pts, points, cache)
            if frame is None:
                return None
            centre, plane = frame
            radius = pts[corner] - centre
            if _length3(radius) < 1e-12:
                return None
            return _cross(plane, radius)
        other = [index for index in points if index != corner]
        if len(other) != 1:
            return None
        direction = pts[other[0]] - pts[corner]
        if _length3(direction) < 1e-12:
            return None
        return direction
    except (IndexError, TypeError, ValueError):
        return None


def _rotation_vector(direction, target):
    """Rotation vector taking unit *direction* to unit *target*.

    Zero when they agree; its length is the angle between them and its axis is
    their cross product.  At the opposite direction the axis is chosen square
    to the direction, so the row still has a slope there.
    """
    direction = _unit(direction)
    target = _unit(target)
    if _length3(direction) < 1e-9 or _length3(target) < 1e-9:
        return np.zeros(3)
    cross = _cross(direction, target)
    sine = _length3(cross)
    cosine = max(-1.0, min(1.0, _dot3(direction, target)))
    if sine > 1e-9:
        angle = math.atan2(sine, cosine)
        return cross * (angle / sine)
    if cosine >= 0.0:
        return np.zeros(3)
    helper = np.array([1.0, 0.0, 0.0])
    if abs(float(np.dot(direction, helper))) > 0.9:
        helper = np.array([0.0, 1.0, 0.0])
    axis = _unit(_cross(direction, helper))
    return axis * math.pi


def _clock_target(pts, segs, arcs, circles, constraint):
    """Unit direction a ClockAngle row holds its radial segment along.

    A path row names the path piece and which end of it the radial line sits
    at; the target is measured in the canonical 12 o'clock frame of that
    piece's travel direction.  A flat-spiral row carries its own plane normal
    and 12 o'clock reference.  ``None`` means the row cannot be measured
    (a missing piece, a collapsed arc or circle or segment, or a bad plane).
    """
    try:
        angle = math.radians(float(constraint.get("value", 0.0)))
    except (TypeError, ValueError):
        return None
    if "normal" in constraint and "reference" in constraint:
        try:
            normal = _unit(np.array(constraint["normal"], dtype=float))
            reference = np.array(constraint["reference"], dtype=float)
        except (TypeError, ValueError):
            return None
        if _length3(normal) < 1e-9:
            return None
        reference = reference - _dot3(reference, normal) * normal
        reference = _unit(reference)
        if _length3(reference) < 1e-9:
            return None
        right = _cross(normal, reference)
        return math.cos(angle) * reference + math.sin(angle) * right
    kind = str(constraint.get("path_kind") or "")
    try:
        ref = int(constraint.get("path_ref", -1))
        end = int(constraint.get("path_end", 0))
        sign = -1.0 if int(constraint.get("path_sign", 1)) < 0 else 1.0
    except (TypeError, ValueError):
        return None
    tangent = None
    if kind == "Segment":
        if not 0 <= ref < len(segs):
            return None
        start, last = segs[ref]
        try:
            tangent = pts[last] - pts[start]
        except (IndexError, TypeError):
            return None
    elif kind == "Arc":
        if not 0 <= ref < len(arcs):
            return None
        triple = arcs[ref]
        try:
            corner = triple[0] if end == 0 else triple[2]
        except (IndexError, TypeError):
            return None
        tangent = _tangent_direction(pts, triple, "Arc", corner)
        if tangent is None:
            return None
    elif kind == "Circle":
        if not 0 <= ref < len(circles):
            return None
        try:
            centre, rim, facing = circles[ref]
            centre_position = pts[int(centre)]
            rim_position = pts[int(rim)]
            normal = _unit(np.array(facing, dtype=float))
        except (IndexError, TypeError, ValueError):
            return None
        if _length3(normal) < 1e-9:
            return None
        offset = rim_position - centre_position
        across = offset - _dot3(offset, normal) * normal
        if _length3(across) < 1e-12:
            return None
        tangent = _cross(normal, across)
    else:
        return None
    tangent = _unit(tangent)
    if _length3(tangent) < 1e-9:
        return None
    tangent = tangent * sign
    up = np.array([0.0, 0.0, 1.0])
    if abs(float(np.dot(tangent, up))) > 0.9:
        up = np.array([0.0, 1.0, 0.0])
    normal = up - float(np.dot(up, tangent)) * tangent
    normal = _unit(normal)
    if _length3(normal) < 1e-9:
        return None
    right = _cross(tangent, normal)
    return math.cos(angle) * normal + math.sin(angle) * right


def _tangent_references(constraint):
    """``(refs, kinds)`` of a Tangent, with the kinds defaulted and as ints."""
    refs = [int(ref) for ref in list(constraint.get("refs") or [])]
    kinds = list(constraint.get("kinds") or ())
    if len(kinds) != len(refs):
        kinds = ["Segment"] * len(refs)
    return refs, kinds


def _tangent_remote_pair(constraint):
    """The two elements of a remote Tangent, or ``None``.

    A remote Tangent has no joint: a segment and a circle, a circle and an arc,
    or two circles touch along their shapes.  A pair of segments and arcs keeps
    the joint rule, and a malformed row is skipped rather than aimed at another
    list.
    """
    try:
        refs, kinds = _tangent_references(constraint)
    except (IndexError, TypeError, ValueError):
        return None
    if len(refs) != 2 or len(kinds) != 2:
        return None
    pair = []
    for ref, kind in zip(refs, kinds):
        kind = str(kind)
        if kind not in ("Segment", "Arc", "Circle"):
            return None
        try:
            pair.append((kind, int(ref)))
        except (TypeError, ValueError):
            return None
    if not any(kind == "Circle" for kind, _number in pair):
        return None
    return tuple(pair)


def _tangent_pair(segs, arcs, constraints, constraint):
    """The two elements of a joint row, the point each uses, and their kinds.

    One owner for the rule the rest of the solver relies on: ``refs`` are
    element indices, ``kinds`` says which list each is in - two segments when it
    is missing - and the pair has to meet at exactly one joint.  A joint is one
    point both elements use, or two points tied by a Coincident row.  ``None``
    means no single joint: a dangling reference, a pair that does not meet, a
    pair that shares both ends, or more than one Coincident pair.
    """
    try:
        refs, kinds = _tangent_references(constraint)
    except (IndexError, TypeError, ValueError):
        return None
    if len(refs) != 2 or len(kinds) != 2:
        return None
    first = _element_points(segs, arcs, refs[0], kinds[0])
    second = _element_points(segs, arcs, refs[1], kinds[1])
    if first is None or second is None:
        return None
    shared = set(first) & set(second)
    if len(shared) > 1:
        return None
    joints = []
    if len(shared) == 1:
        corner = shared.pop()
        joints.append((corner, corner))
    coincident = set()
    for row in constraints or ():
        if row.get("type") != "Coincident":
            continue
        row_refs = list(row.get("refs") or [])
        if len(row_refs) != 2:
            continue
        try:
            point_a, point_b = int(row_refs[0]), int(row_refs[1])
        except (TypeError, ValueError):
            continue
        if point_a == point_b:
            continue
        if point_a in first and point_b in second:
            coincident.add((point_a, point_b))
        elif point_b in first and point_a in second:
            coincident.add((point_b, point_a))
    if len(coincident) > 1:
        return None
    if coincident:
        joints.append(coincident.pop())
    if len(joints) != 1:
        return None
    corner_a, corner_b = joints[0]
    return first, second, corner_a, corner_b, kinds


def joint_pair(segments, arcs, constraints, constraint):
    """The two elements of a joint row and the point each uses, or ``None``.

    A shared point gives the same corner twice; two points joined by a
    Coincident give one corner on each element.  Core asks this when the panel
    adds a Tangent or PerpendicularJoint, so the panel and the solve read the
    same joint.
    """
    return _tangent_pair(segments, arcs, constraints, constraint)


def _tangent_has_no_direction(pts, segs, arcs, constraints, constraint):
    """Whether a joint constraint has a joint but no direction there."""
    pair = _tangent_pair(segs, arcs, constraints, constraint)
    if pair is None:
        return False
    first, second, corner_a, corner_b, kinds = pair
    return (
        _tangent_direction(pts, first, kinds[0], corner_a) is None
        or _tangent_direction(pts, second, kinds[1], corner_b) is None
    )


def _joint_has_no_corner(segs, arcs, constraints, constraint):
    """Whether both elements resolve but do not meet at exactly one joint.

    A dangling reference is a row left behind by a deleted element, which is
    skipped like any other; it is not a joint fault.  When both elements are
    there but do not use one point, or have no Coincident that joins their
    points, a Tangent or PerpendicularJoint has nowhere to act, so the solve
    reports it instead of passing it as satisfied.
    """
    try:
        refs, kinds = _tangent_references(constraint)
    except (IndexError, TypeError, ValueError):
        return False
    if len(refs) != 2 or len(kinds) != 2:
        return False
    first = _element_points(segs, arcs, refs[0], kinds[0])
    second = _element_points(segs, arcs, refs[1], kinds[1])
    if first is None or second is None:
        return False
    return _tangent_pair(segs, arcs, constraints, constraint) is None


def tangent_mode(points, arcs, circles, constraint):
    """``"External"`` or ``"Internal"`` for a circle Tangent, or ``None``.

    A line and a circle have one answer.  Two round elements can touch with the
    second element on the far side of the contact from the first centre
    (outside) or back towards that centre (inside).  Both answers are measured
    as the distance in the shared plane between the centres the two touching
    places would need, so the branch nearest the geometry drawn is picked.
    Core asks this when the panel adds the row, so the row starts on the branch
    nearest what the user drew.  A stored mode is kept as it is.
    """
    stored = str(constraint.get("mode") or "").strip().lower()
    if stored in ("external", "internal"):
        return stored.title()
    pair = _tangent_remote_pair(constraint)
    if pair is None:
        return None
    if pair[0][0] == "Segment" or pair[1][0] == "Segment":
        return None
    pts = all_points([[float(c) for c in point] for point in points])
    arc_rows = [tuple(int(index) for index in triple) for triple in arcs or ()]
    circle_rows = []
    for entry in circles or ():
        centre, rim = int(entry[0]), int(entry[1])
        facing = entry[2] if len(entry) > 2 else (0.0, 0.0, 1.0)
        circle_rows.append((centre, rim, tuple(float(c) for c in facing)))
    first_shape, first_resolves = _round_shape(
        pts, arc_rows, circle_rows, pair[0]
    )
    second_shape, second_resolves = _round_shape(
        pts, arc_rows, circle_rows, pair[1]
    )
    if not (first_resolves and second_resolves):
        return "External"
    if first_shape is None or second_shape is None:
        return "External"
    if abs(first_shape[2] - second_shape[2]) < 1e-12:
        return "External"
    # The pair is held in one plane, so the branch is measured there as well:
    # the row and the solve must agree.
    plane = _tangent_plane(first_shape, second_shape, (pair[0][0], pair[1][0]))
    outside = _plane_tangent_gap(first_shape, second_shape, False, plane)
    inside = _plane_tangent_gap(first_shape, second_shape, True, plane)
    return "Internal" if inside < outside else "External"


def tangent_sense(points, segments, arcs, constraints, constraint):
    """The side a joint Tangent keeps, as ``1`` or ``-1``, or ``None``.

    Two elements tangent at a joint share one tangent line, but an arc can
    meet its neighbour on either side of that line: its middle point can cross
    its chord and turn the arc inside out while still touching the neighbour.
    The sense records whether their tangent directions point the same way
    (``1``) or opposite ways (``-1``), so a later solve keeps the branch the
    row was drawn on instead of flipping the arc.  Pairs with a circle have a
    stored mode instead, and two segments already meet head to tail.
    """
    try:
        flat = [int(value) for value in segments or ()]
        pts = all_points([[float(c) for c in point] for point in points])
        segs = segments_of(flat)
        arc_rows = [tuple(int(index) for index in triple) for triple in arcs or ()]
        pair = _tangent_pair(segs, arc_rows, constraints, constraint)
    except (IndexError, TypeError, ValueError):
        return None
    if pair is None or _tangent_remote_pair(constraint) is not None:
        return None
    first, second, corner_a, corner_b, kinds = pair
    if kinds[0] == "Segment" and kinds[1] == "Segment":
        return None
    direction_a = _tangent_direction(pts, first, kinds[0], corner_a)
    direction_b = _tangent_direction(pts, second, kinds[1], corner_b)
    if direction_a is None or direction_b is None:
        return None
    dot = float(np.dot(_unit(direction_a), _unit(direction_b)))
    return 1 if dot >= 0.0 else -1


def tangent_has_no_direction(points, segments, arcs, constraint, constraints=()):
    """Whether a Tangent has a joint but no direction to measure there.

    A segment of no length runs nowhere, and an arc whose three points are in a
    line has no circle to leave along, so neither has a tangent at the joint.
    Core asks this when the panel adds a Tangent, so a pair the panel lets in is
    a pair the solve can measure: one rule, in one place.  *segments* is a list
    of ``(start, end)`` pairs, the shape the document stores; *constraints* lets
    a Coincident pair count as a joint.
    """
    flat = [int(index) for pair in segments or () for index in pair]
    return _tangent_has_no_direction(
        all_points([[float(c) for c in point] for point in points]),
        segments_of(flat),
        [tuple(int(index) for index in triple) for triple in arcs or ()],
        constraints,
        constraint,
    )


#: Constraint types that keep one size of one element: its radius, or its
#: diameter, which is the same measurement held as twice the radius.
SIZE_CONSTRAINTS = ("Radius", "Diameter")


def _size_element(constraint):
    """The ``(kind, index)`` element a Radius or Diameter names, or ``None``.

    ``refs`` is one element index and ``kinds`` says which list it is in, the
    way a Tangent names its two; a row without kinds is an arc, which is the
    element a radius reads as most often.
    """
    refs = list(constraint.get("refs") or [])
    kinds = list(constraint.get("kinds") or ())
    if len(refs) != 1:
        return None
    kind = kinds[0] if len(kinds) == 1 else "Arc"
    try:
        return str(kind), int(refs[0])
    except (TypeError, ValueError):
        return None


def _equal_length_elements(constraint):
    """The ``(kind, index)`` elements an EqualLength names, or ``None``.

    ``refs`` are two or more element indices and ``kinds`` says which list each
    is in: a segment, an arc or a circle.  A row without kinds is all segments,
    as every EqualLength row was before lines and arcs could be mixed.  A
    malformed row, or one with fewer than two elements, gives ``None`` so the
    solver skips it.
    """
    refs = list(constraint.get("refs") or [])
    kinds = list(constraint.get("kinds") or ())
    if len(refs) < 2:
        return None
    if len(kinds) != len(refs):
        kinds = ["Segment"] * len(refs)
    elements = []
    for kind, ref in zip(kinds, refs):
        kind = str(kind)
        if kind not in ("Segment", "Arc", "Circle"):
            return None
        try:
            elements.append((kind, int(ref)))
        except (TypeError, ValueError):
            return None
    return tuple(elements)


def _radius_elements(constraint):
    """The ``(kind, index)`` elements an EqualRadius names, or ``None``.

    ``refs`` are two or more element indices and ``kinds`` says which list each
    is in, an arc or a circle.  A row without kinds is all arcs, the way a
    Radius without kinds is an arc.  A malformed row, or one with fewer than
    two elements, gives ``None`` so the solver skips it rather than aiming at
    the wrong list.
    """
    refs = list(constraint.get("refs") or [])
    kinds = list(constraint.get("kinds") or ())
    if len(refs) < 2:
        return None
    if len(kinds) != len(refs):
        kinds = ["Arc"] * len(refs)
    elements = []
    for kind, ref in zip(kinds, refs):
        kind = str(kind)
        if kind not in ("Arc", "Circle"):
            return None
        try:
            elements.append((kind, int(ref)))
        except (TypeError, ValueError):
            return None
    return tuple(elements)


def _radius_of_element(pts, arcs, circles, element, cache=None):
    """``(radius, resolvable)`` for one arc or circle element.

    *resolvable* is false when the element it names is gone: a dangling row is
    skipped like every other one, rather than reported as unmeasurable.
    """
    kind, number = element
    if kind == "Arc":
        if not 0 <= number < len(arcs):
            return None, False
        return _arc_radius(pts, arcs[number], cache), True
    if kind == "Circle":
        if not 0 <= number < len(circles):
            return None, False
        return _circle_radius_of(pts, circles[number]), True
    return None, False


def _arc_radius(pts, triple, cache=None):
    """The radius of the circle through an arc's three points, or ``None``.

    ``None`` means the three points are in a line: the arc has collapsed to a
    straight edge and has no radius to hold.  The centre comes from the helper
    Tangency uses too, so the two constraints agree on when an arc can be
    measured.  When *cache* is given, a frame already found for this
    evaluation is reused instead of solving for the centre again.
    """
    try:
        if cache is None:
            centre = _arc_centre(pts, triple)
        else:
            frame = _arc_frame(pts, triple, cache)
            centre = None if frame is None else frame[0]
        if centre is None:
            return None
        return _length3(pts[triple[0]] - centre)
    except (IndexError, TypeError):
        return None


def _arc_length(pts, triple):
    """Length along the arc through three points, or ``None`` in one line.

    The arc runs from its first point to its last through its middle point,
    the same way it is drawn: the sweep is the turn about the circle's centre
    that passes the middle point.  The length is the radius times that sweep in
    radians, so it matches the curve of the drawn edge.  ``None`` covers a
    flat arc and one with no radius, which have no curved length to compare.
    """
    try:
        first = pts[int(triple[0])]
        middle = pts[int(triple[1])]
        last = pts[int(triple[2])]
    except (IndexError, TypeError, ValueError):
        return None
    centre = _arc_centre(pts, triple)
    if centre is None:
        return None
    radius = _length3(first - centre)
    if radius <= 1e-12:
        return None
    plane = _cross(middle - first, last - first)
    area = _length3(plane)
    if area <= 1e-12:
        return None
    normal = plane / area
    start = (first - centre) / radius
    across = _unit(_cross(normal, start))
    if _length3(across) < 1e-12:
        return None

    def turn(point):
        offset = point - centre
        return math.atan2(_dot3(offset, across), _dot3(offset, start))

    sweep = math.remainder(turn(last), 2.0 * math.pi)
    middle_at = math.remainder(turn(middle), 2.0 * math.pi)
    # Take the way round the circle that passes the middle point.
    if sweep > 0.0:
        if not 0.0 < middle_at < sweep:
            sweep -= 2.0 * math.pi
    elif not sweep < middle_at < 0.0:
        sweep += 2.0 * math.pi
    return radius * abs(sweep)


def _circle_shape(pts, circle):
    """``(centre, normal, radius)`` of a circle row, or ``None`` with no radius.

    A circle is stored as its centre, a rim point and the normal of its plane.
    Only the part of the rim offset that lies in the plane counts, exactly as it
    does when the circle is drawn, so a rim point dragged off the plane does not
    give a size the drawn edge does not have.  A missing normal is taken as the
    sketch plane's, as an old file's circle would be, and a rim point sitting on
    the centre gives no circle at all.
    """
    try:
        centre, rim, facing = circle
        centre_position = np.asarray(pts[int(centre)], dtype=float)
        offset = np.asarray(pts[int(rim)], dtype=float) - centre_position
        normal = np.asarray(facing, dtype=float)
    except (IndexError, TypeError, ValueError):
        return None
    length = _length3(normal)
    if length < 1e-12:
        normal = np.array([0.0, 0.0, 1.0])
    else:
        normal = normal / length
    across = offset - _dot3(offset, normal) * normal
    radius = _length3(across)
    if radius <= 1e-12:
        return None
    return centre_position, normal, radius


def _circle_radius_of(pts, circle):
    """The radius a circle has in its own plane, or ``None`` when it has none."""
    shape = _circle_shape(pts, circle)
    return None if shape is None else shape[2]


def _arc_normal(pts, triple):
    """Unit normal of the plane an arc's three points span, or ``None``.

    ``None`` means the points are in a line: the arc has collapsed to a straight
    edge and has no plane of its own.  The area check is the one ``_arc_centre``
    uses, so an arc has a normal exactly when it has a centre and a radius.
    """
    try:
        first = pts[int(triple[0])]
        across = pts[int(triple[1])] - first
        along = pts[int(triple[2])] - first
    except (IndexError, TypeError, ValueError):
        return None
    normal = _cross(across, along)
    area = _length3(normal)
    size = _length3(across) * _length3(along)
    if area <= 1e-12 * max(1.0, size):
        return None
    return normal / area


def _round_shape(pts, arcs, circles, element):
    """``(shape, resolvable)`` for one arc or circle.

    *shape* is ``(centre, unit normal, radius)``.  An arc is the circle through
    its three points; a circle is its centre, rim and stored plane.  A dangling
    reference resolves false, so a stale row is skipped; an element that is
    there but has no radius resolves true with ``None``, so the solve reports it
    instead of passing it as satisfied.
    """
    kind, number = element
    if kind == "Arc":
        if not 0 <= number < len(arcs):
            return None, False
        triple = arcs[number]
        centre = _arc_centre(pts, triple)
        normal = _arc_normal(pts, triple)
        radius = _arc_radius(pts, triple)
        if centre is None or normal is None or radius is None:
            return None, True
        return (centre, normal, radius), True
    if kind == "Circle":
        if not 0 <= number < len(circles):
            return None, False
        shape = _circle_shape(pts, circles[number])
        return (None, True) if shape is None else (shape, True)
    return None, False


def _normal_element(constraint):
    """The ``(kind, index)`` a normal-axis row names, or ``None``.

    ``kinds`` says which list the one reference is in.  A row without it cannot
    be aimed at a segment by mistake, so it is skipped instead.
    """
    refs = list(constraint.get("refs") or [])
    kinds = list(constraint.get("kinds") or ())
    if len(refs) != 1 or len(kinds) != 1:
        return None
    kind = str(kinds[0])
    if kind not in ("Arc", "Circle"):
        return None
    try:
        return kind, int(refs[0])
    except (TypeError, ValueError):
        return None


def element_pair(constraint, default=None):
    """The two ``(kind, index)`` Arc/Circle elements a row names, or ``None``.

    *default* fills a missing ``kinds`` list, so a row saved without one can be
    read as two arcs.  A malformed row, or one that names something without a
    plane normal, gives ``None`` so the solver skips it rather than aiming at
    the wrong list.
    """
    refs = list(constraint.get("refs") or [])
    kinds = list(constraint.get("kinds") or ())
    if len(refs) != 2:
        return None
    if len(kinds) != 2:
        if default is None:
            return None
        kinds = [default, default]
    pair = []
    for kind, ref in zip(kinds, refs):
        kind = str(kind)
        if kind not in ("Arc", "Circle"):
            return None
        try:
            pair.append((kind, int(ref)))
        except (TypeError, ValueError):
            return None
    return tuple(pair)


def normal_pair(constraint):
    """The two ``(kind, index)`` elements a normal-element row names, or ``None``.

    The first element is the one that is turned; the second is its reference.
    """
    return element_pair(constraint)


def _normal_elements(constraint):
    """Every element a normal-angle row names, as ``(kind, index)`` pairs."""
    if constraint.get("type") == "NormalAngleAxis":
        element = _normal_element(constraint)
        return () if element is None else (element,)
    pair = normal_pair(constraint)
    return () if pair is None else pair


def _plane_normal(pts, arcs, circles, element):
    """The plane normal of an arc or circle, or ``None`` when it has none."""
    kind, number = element
    if kind == "Arc":
        if not 0 <= number < len(arcs):
            return None
        return _arc_normal(pts, arcs[number])
    if not 0 <= number < len(circles):
        return None
    try:
        facing = np.asarray(circles[number][2], dtype=float)
    except (IndexError, TypeError, ValueError):
        facing = np.array([0.0, 0.0, 1.0])
    length = float(np.linalg.norm(facing))
    if length < 1e-12:
        return np.array([0.0, 0.0, 1.0])
    return facing / length


def _normal_axis_rows(pts, arcs, circles, constraint):
    """Residual of a plane normal held at an angle to a global axis.

    A circle's normal lives in its stored facing, which a rigid group leaves
    free for the solve; an arc's normal comes from its three points.
    """
    element = _normal_element(constraint)
    if element is None:
        return []
    facing = _plane_normal(pts, arcs, circles, element)
    unit = axis_unit(axis_index(constraint))
    if facing is None or unit is None:
        return []
    try:
        value = float(constraint.get("value"))
    except (TypeError, ValueError):
        return []
    return [np.array([_angle_between(facing, unit) - math.radians(value)])]


def _normal_element_rows(pts, arcs, circles, constraint):
    """Residual of one plane normal held at an angle to another element's.

    Both normals are read from the current geometry.  A circle's is stored and
    turned rigidly by the document; an arc's comes from its points, so this row
    keeps the angle as the solve moves either element.
    """
    pair = normal_pair(constraint)
    if pair is None:
        return []
    first = _plane_normal(pts, arcs, circles, pair[0])
    second = _plane_normal(pts, arcs, circles, pair[1])
    if first is None or second is None:
        return []
    try:
        value = float(constraint.get("value"))
    except (TypeError, ValueError):
        return []
    return [np.array([_angle_between(first, second) - math.radians(value)])]


def circle_radius(points, entry, normal):
    """The radius a circle has in its plane, or ``None`` when it has none.

    *entry* is ``(centre, rim)`` and *normal* is the circle's plane, exactly as
    the document stores them.  Core asks this when the panel offers a Radius or
    Diameter, so the panel and the solve read the same size - a rim point off
    the plane counts only for the part of the offset that lies in it.
    """
    pts = all_points([[float(c) for c in point] for point in points])
    try:
        centre, rim = int(entry[0]), int(entry[1])
    except (IndexError, TypeError, ValueError):
        return None
    return _circle_radius_of(pts, (centre, rim, normal))


def arc_radius(points, triple):
    """The radius of the circle through an arc's three points, or ``None``.

    ``None`` means the three points are in a line: the arc has collapsed to a
    straight edge and has no radius to hold or to show.  Core asks this when the
    panel offers a Radius or Diameter, so the number the dialog offers is the
    number the solve measures.
    """
    pts = all_points([[float(c) for c in point] for point in points])
    return _arc_radius(pts, tuple(int(index) for index in triple))


def arc_length(points, triple):
    """The length along the arc through three points, or ``None`` in a line.

    ``None`` means the arc has collapsed to a straight edge and has no curved
    length to hold.  Core asks this when the panel sets a line equal to an arc
    or a circle, so the panel and the solve read the same measurement.
    """
    pts = all_points([[float(c) for c in point] for point in points])
    return _arc_length(pts, tuple(int(index) for index in triple))


def _size_radius(pts, arcs, circles, constraint, cache=None):
    """``(radius, resolvable)`` for the element a Radius or Diameter names.

    *resolvable* is false when the element it names is gone: a dangling row is
    skipped like every other one, rather than reported as unmeasurable.
    """
    element = _size_element(constraint)
    if element is None:
        return None, False
    return _radius_of_element(pts, arcs, circles, element, cache)


def _size_value(pts, arcs, circles, constraint, cache=None):
    """The size a Radius or Diameter row measures right now, or ``None``.

    A diameter is measured as twice the radius, so this is the number the row
    holds, not the radius itself.  ``None`` covers an element with no radius and
    one that is gone.
    """
    radius, resolvable = _size_radius(pts, arcs, circles, constraint, cache)
    if not resolvable or radius is None:
        return None
    if constraint.get("type") == "Diameter":
        return 2.0 * radius
    return radius


def _size_rows(pts, arcs, circles, constraint, cache=None):
    """Residual of a Radius or Diameter: the element must have that size.

    A diameter is twice the radius, so its row holds ``2 * radius - value``.  A
    row whose element has no radius, names an unknown kind or has no usable
    value produces nothing here; :func:`_unmeasurable` reports the first of
    those instead of letting it pass as satisfied.
    """
    radius, resolvable = _size_radius(pts, arcs, circles, constraint, cache)
    if not resolvable or radius is None:
        return []
    try:
        value = float(constraint.get("value"))
    except (TypeError, ValueError):
        return []
    if constraint.get("type") == "Diameter":
        return [np.array([2.0 * radius - value])]
    return [np.array([radius - value])]


def _length_of_element(pts, segs, arcs, circles, element):
    """``(length, resolvable)`` for one segment, arc or circle element.

    A segment is measured by its straight length, an arc by its length along
    the curve, and a circle by its circumference.  *resolvable* is false when
    the element it names is gone: a dangling row is skipped like every other
    one.  ``None`` with resolvable true means the element is there but has no
    length to compare: a segment of no length, an arc whose points are in a
    line, or a circle whose rim point sits on its centre.
    """
    kind, number = element
    if kind == "Segment":
        if not 0 <= number < len(segs):
            return None, False
        try:
            start, end = segs[number]
            length = _length3(pts[end] - pts[start])
        except (IndexError, TypeError):
            return None, False
        return (None if length < 1e-12 else length), True
    if kind == "Arc":
        if not 0 <= number < len(arcs):
            return None, False
        length = _arc_length(pts, arcs[number])
        if length is None or length < 1e-12:
            return None, True
        return length, True
    if kind == "Circle":
        if not 0 <= number < len(circles):
            return None, False
        radius = _circle_radius_of(pts, circles[number])
        if radius is None or radius < 1e-12:
            return None, True
        return 2.0 * math.pi * radius, True
    return None, False


def _equal_length_impossible(segs, arcs, elements):
    """Whether a line and an arc in the row share both ends.

    A segment's length is its chord, and an arc's curve between those same two
    points is always longer while it has any bend at all.  They can never be
    equal without the arc collapsing to a straight edge, so the row has no
    length to hold.
    """
    segment_ends = []
    arc_ends = []
    for kind, number in elements:
        try:
            if kind == "Segment":
                start, end = segs[number]
                segment_ends.append({int(start), int(end)})
            elif kind == "Arc":
                triple = arcs[number]
                arc_ends.append({int(triple[0]), int(triple[2])})
        except (IndexError, TypeError, ValueError):
            continue
    return any(
        len(ends) == 2 and any(ends == other for other in arc_ends)
        for ends in segment_ends
    )


def _equal_length_rows(pts, segs, arcs, circles, constraint):
    """Residuals of an EqualLength: every length must match the first.

    The first element is the reference; each other element adds one row, so a
    selection of N elements holds N-1 conditions.  A segment is its straight
    length, an arc is the length along its curve, and a circle is its
    circumference.  Elements whose reference is gone are skipped; if fewer
    than two lengths remain, or one that is there has no length, no row is
    produced.  :func:`_unmeasurable` reports the latter, and a dangling row is
    skipped like every other.
    """
    elements = _equal_length_elements(constraint)
    if elements is None or _equal_length_impossible(segs, arcs, elements):
        return []
    lengths = []
    for element in elements:
        length, resolvable = _length_of_element(
            pts, segs, arcs, circles, element
        )
        if not resolvable:
            continue
        if length is None:
            return []
        lengths.append(float(length))
    if len(lengths) < 2:
        return []
    reference = lengths[0]
    return [np.array([length - reference]) for length in lengths[1:]]


def _equal_radius_rows(pts, arcs, circles, constraint):
    """Residuals of an EqualRadius: every radius must match the first.

    The first element is the reference; each other element adds one row, so a
    selection of N elements holds N-1 conditions.  An arc and a circle with
    the same radius have the same diameter too.  Elements whose arc or circle
    is gone are skipped; if fewer than two radii remain, or one that is there
    has no radius, no row is produced.  :func:`_unmeasurable` reports the
    latter, and a dangling row is skipped like every other.
    """
    elements = _radius_elements(constraint)
    if elements is None:
        return []
    radii = []
    for element in elements:
        radius, resolvable = _radius_of_element(pts, arcs, circles, element)
        if not resolvable:
            continue
        if radius is None:
            return []
        radii.append(float(radius))
    if len(radii) < 2:
        return []
    reference = radii[0]
    return [np.array([radius - reference]) for radius in radii[1:]]


def _open_remote_sizes(pts, arcs, constraints, pinned):
    """Move a nearly flat arc's bulge to the size its Radius asks for.

    An arc's radius grows without bound as its three points come into line, so
    a size far from the one the arc has is a very steep slope: a Gauss-Newton
    step there is spent on the two ends, which hardly change the radius, and the
    bulge only creeps.  Here the bulge is put straight where the radius is the
    size asked for - its place along the chord is kept, only its height changes
    - and the solve polishes from there.  An arc that is pinned, one with no
    measurable radius, and a size the chord is too short to express are left
    alone, so the solve reports what it can and cannot do.
    """
    moved = pts.copy()
    for constraint in constraints:
        if constraint.get("type") not in SIZE_CONSTRAINTS:
            continue
        element = _size_element(constraint)
        if element is None:
            continue
        kind, number = element
        if kind != "Arc" or not 0 <= number < len(arcs):
            continue
        triple = arcs[number]
        try:
            first, middle, last = (moved[index] for index in triple)
            value = float(constraint.get("value"))
        except (IndexError, TypeError, ValueError):
            continue
        if not math.isfinite(value) or value <= 0.0:
            continue
        if any(index in pinned for index in triple):
            continue
        target = value / 2.0 if constraint.get("type") == "Diameter" else value
        chord = last - first
        length = _length3(chord)
        if length < 1e-12 or target < 0.5 * length:
            continue  # the ends are further apart than the size allows
        current = _arc_radius(moved, triple)
        if current is None or current <= 4.0 * length:
            continue  # a flat arc is the hard case; an ordinary one is fine
        if abs(current - target) <= 0.01 * target:
            continue
        # The small root of s^2 - 2Rs + L^2/4 = 0, written so that a big R does
        # not cancel away the answer.
        sagitta = 0.25 * length * length / (
            target + math.sqrt(max(0.0, target * target - 0.25 * length * length))
        )
        if sagitta < 1e-13 * length:
            continue  # that flat, the arc has no radius to measure
        plane = _cross(chord, middle - first)
        if _length3(plane) < 1e-12 * max(1.0, length):
            continue
        axis = _unit(chord)
        inward = _unit(_cross(_unit(plane), axis))
        height = _dot3(middle - 0.5 * (first + last), inward)
        if height < 0.0:
            inward = -inward
            height = -height
        candidate = moved.copy()
        candidate[triple[1]] = middle + (sagitta - height) * inward
        if _arc_radius(candidate, triple) is None:
            continue  # that flat, the arc would have no radius at all
        moved = candidate
    return moved


def _open_normal_arcs(pts, arcs, circles, constraints, pinned=()):
    """Tilt an arc whose plane is exactly along or against its reference.

    The angle between two directions has a peak at 0 and 180 degrees: a central
    difference there is zero, so the solve cannot see which way to turn.  An arc
    whose normal starts on the reference gets its middle point lifted a
    thousandth of its own size along that normal; the plane is then a hair off
    the peak and the solve can take over.  The lift is far too small to see and
    is undone when the constraints cannot all hold.
    """
    moved = pts.copy()
    for constraint in constraints:
        kind = constraint.get("type")
        if kind not in NORMAL_CONSTRAINTS:
            continue
        if kind == "NormalAngleAxis":
            element = _normal_element(constraint)
            unit = axis_unit(axis_index(constraint))
        else:
            pair = normal_pair(constraint)
            if pair is None:
                continue
            element = pair[0]
            unit = _plane_normal(moved, arcs, circles, pair[1])
        if element is None or element[0] != "Arc":
            continue
        number = element[1]
        if not 0 <= number < len(arcs):
            continue
        normal = _arc_normal(moved, arcs[number])
        if unit is None or normal is None:
            continue
        try:
            target = math.radians(float(constraint.get("value")))
        except (TypeError, ValueError):
            continue
        current = _angle_between(normal, unit)
        if abs(current - target) < 1e-9:
            continue
        if min(current, math.pi - current) > 1e-4:
            continue  # the angle has a slope here; no nudge is needed
        triple = arcs[number]
        try:
            first = moved[triple[0]]
            middle = moved[triple[1]]
            last = moved[triple[2]]
        except (IndexError, TypeError):
            continue
        size = max(
            float(np.linalg.norm(middle - first)),
            float(np.linalg.norm(last - first)),
            1.0,
        )
        # Lift a point that is free; a locked one must stay where it is.
        lift = next(
            (index for index in (triple[1], triple[2], triple[0]) if index not in pinned),
            None,
        )
        if lift is None:
            continue
        moved[lift] = moved[lift] + normal * (1e-3 * size)
    return moved



def _open_normal_circles(x, point_count, arcs, circles, constraints, free, pinned=()):
    """Tilt a free circle normal off a flat spot of its angle row.

    An angle row has a peak when its two directions line up or oppose: the
    slope there is zero, so a central difference cannot see which way to turn.
    A circle whose normal the solve may turn (one in a rigid group) gets its
    free normal tilted a thousandth of a radian away from the peak; the normal
    angle row and the rigid group rows then both have a slope and the solve can
    take over.  A failed solve puts the geometry back from its own copy.
    """
    if not free:
        return x
    points, circle_rows = _state_circles(x, point_count, circles, free)
    moved = x.copy()
    changed = False
    for constraint in constraints:
        kind = constraint.get("type")
        if kind not in NORMAL_CONSTRAINTS:
            continue
        if kind == "NormalAngleAxis":
            element = _normal_element(constraint)
            unit = axis_unit(axis_index(constraint))
        else:
            pair = normal_pair(constraint)
            if pair is None:
                continue
            element = pair[0]
            unit = _plane_normal(points, arcs, circle_rows, pair[1])
        if element is None or element[0] != "Circle" or unit is None:
            continue
        number = element[1]
        offset = free.get(number)
        if offset is None or not 0 <= number < len(circle_rows):
            continue
        facing = _plane_normal(points, arcs, circle_rows, element)
        if facing is None:
            continue
        try:
            target = math.radians(float(constraint.get("value")))
        except (TypeError, ValueError):
            continue
        current = _angle_between(facing, unit)
        if abs(current - target) < 1e-9:
            continue
        if min(current, math.pi - current) > 1e-4:
            continue  # the angle already has a slope here
        helper = np.array([0.0, 0.0, 1.0])
        if abs(float(np.dot(helper, unit))) > 0.9:
            helper = np.array([1.0, 0.0, 0.0])
        across = helper - float(np.dot(helper, unit)) * unit
        span = float(np.linalg.norm(across))
        if span < 1e-12:
            continue
        across = across / span
        start = 3 * point_count + offset
        raw = moved[start : start + 3]
        length = float(np.linalg.norm(raw))
        base = raw / length if length > 1e-12 else facing
        moved[start : start + 3] = base + 1e-3 * across
        changed = True
    return moved if changed else x


def _row_tolerance(constraint):
    """How far a row may be off before it counts as unsatisfied.

    A length is measured against its own size: a radius of 10 000 that is off by
    a thousandth of a unit is as good as a radius of 1 that is off by a
    millionth, and the residual of a big circle is worked out from coordinates
    that big.  Everything else keeps the flat millionth.
    """
    kind = constraint.get("type")
    if kind == "RigidGroup":
        try:
            frame = [abs(float(value)) for value in constraint.get("frame") or []]
        except (TypeError, ValueError):
            frame = []
        return 1e-6 * max([1.0] + frame)
    if kind not in (
        ("Distance", "AxisDistance", "OnPlane")
        + tuple(PLANE_DISTANCE)
        + SIZE_CONSTRAINTS
    ):
        return 1e-6
    try:
        value = abs(float(constraint.get("value")))
    except (TypeError, ValueError):
        return 1e-6
    return 1e-6 * max(1.0, value)


def _symmetric_line(segs, constraint):
    """The mirror segment's two ends, or ``None`` when the row cannot resolve."""
    try:
        index = int(constraint.get("line"))
    except (TypeError, ValueError):
        return None
    if not 0 <= index < len(segs):
        return None
    return segs[index]


def _tangent_remote_unmeasurable(pts, segs, arcs, circles, constraint):
    """Whether a circle Tangent has an element with no shape to measure.

    A dangling reference is skipped like every other stale row.  A segment with
    no length, or an arc or circle with no radius, has nothing for the shape
    relation to use, so the solve reports it instead of passing it.
    """
    pair = _tangent_remote_pair(constraint)
    if pair is None:
        return False
    for kind, number in pair:
        if kind == "Segment":
            if not 0 <= number < len(segs):
                return False
            try:
                start, end = segs[number]
                span = _length3(pts[end] - pts[start])
            except (IndexError, TypeError):
                return False
            if span < 1e-12:
                return True
            continue
        shape, resolves = _round_shape(pts, arcs, circles, (kind, number))
        if resolves and shape is None:
            return True
    return False


def _unmeasurable(pts, segs, arcs, circles, constraints):
    """Indices of constraints that have a subject but nothing to measure on it.

    A Tangent or PerpendicularJoint with no joint, or with no direction at the
    joint when one element is a segment of no length or an arc whose points are
    in a line, has nothing to hold; a circle Tangent has the same fault when a
    line has no length or an arc or circle has no radius.  A PerpendicularPlane
    or ParallelPlane has no direction to hold on a segment of no length.  A
    Radius or Diameter on such an arc, or on a circle whose rim point sits on
    its centre, has no radius, and an EqualRadius on any of them has nothing to
    compare.  An EqualLength with a segment of no length has no size to compare.
    A SymmetricLine whose mirror segment has no length has no line to
    mirror about.  None of those rows can produce a residual, so the solve
    reports them as not satisfied rather than passing them silently.
    """
    loose = []
    for index, constraint in enumerate(constraints):
        if constraint.get("helix_grouped_skip"):
            continue
        kind = constraint.get("type")
        if kind in ("Tangent", "PerpendicularJoint"):
            if kind == "Tangent" and _tangent_remote_pair(constraint) is not None:
                if _tangent_remote_unmeasurable(
                    pts, segs, arcs, circles, constraint
                ):
                    loose.append(index)
                continue
            if _tangent_has_no_direction(
                pts, segs, arcs, constraints, constraint
            ) or _joint_has_no_corner(segs, arcs, constraints, constraint):
                loose.append(index)
        elif kind == "Collinear":
            # A row whose two lines have no direction has nothing to hold:
            # _unit would read a segment of no length as no direction at all,
            # and both residuals would sit at zero as if it were satisfied.
            try:
                first = segs[int(constraint["refs"][0])]
                second = segs[int(constraint["refs"][1])]
                spans = [
                    _length3(pts[first[1]] - pts[first[0]]),
                    _length3(pts[second[1]] - pts[second[0]]),
                ]
            except (IndexError, TypeError, ValueError, KeyError):
                continue
            if min(spans) < 1e-12:
                loose.append(index)
        elif kind in ("PerpendicularPlane", "ParallelPlane"):
            parts = _plane_segment_parts(constraint)
            if parts is None:
                continue
            segment, circle = parts
            try:
                start, end = segs[segment]
                span = _length3(pts[end] - pts[start])
            except (IndexError, TypeError, ValueError):
                continue
            if not 0 <= circle < len(circles):
                continue  # the circle it named is gone
            if span < 1e-12:
                loose.append(index)
        elif kind in SIZE_CONSTRAINTS:
            radius, resolvable = _size_radius(pts, arcs, circles, constraint)
            if resolvable and radius is None:
                loose.append(index)
        elif kind == "ClockAngle":
            refs = list(constraint.get("refs") or [])
            if len(refs) != 1:
                continue
            try:
                segment = segs[int(refs[0])]
                start, end = segment
                radial = pts[end] - pts[start]
            except (IndexError, TypeError, ValueError):
                continue
            if _length3(radial) < 1e-12:
                loose.append(index)
                continue
            if _clock_target(pts, segs, arcs, circles, constraint) is None:
                loose.append(index)
        elif kind == "ArcMid":
            refs = list(constraint.get("refs") or [])
            kinds = list(constraint.get("kinds") or ())
            if len(refs) != 1 or (kinds and str(kinds[0]) != "Arc"):
                continue
            try:
                number = int(refs[0])
            except (TypeError, ValueError):
                continue
            if not 0 <= number < len(arcs):
                continue  # the arc it named is gone
            triple = arcs[number]
            try:
                first, _middle, last = (pts[index] for index in triple)
            except (IndexError, TypeError, ValueError):
                continue
            if _length3(last - first) < 1e-12:
                loose.append(index)
        elif kind == "EqualLength":
            elements = _equal_length_elements(constraint)
            if elements is None:
                continue
            if _equal_length_impossible(segs, arcs, elements):
                loose.append(index)
                break
            for element in elements:
                length, resolvable = _length_of_element(
                    pts, segs, arcs, circles, element
                )
                if resolvable and length is None:
                    loose.append(index)
                    break
        elif kind == "EqualRadius":
            elements = _radius_elements(constraint)
            if elements is None:
                continue
            for element in elements:
                radius, resolvable = _radius_of_element(
                    pts, arcs, circles, element
                )
                if resolvable and radius is None:
                    loose.append(index)
                    break
        elif kind == "SymmetricLine":
            mirror = _symmetric_line(segs, constraint)
            if mirror is None:
                continue
            try:
                first, second = mirror
                span = _length3(pts[second] - pts[first])
            except (IndexError, TypeError):
                continue
            if span < 1e-12:
                loose.append(index)
        elif kind in NORMAL_CONSTRAINTS:
            for kind_name, number in _normal_elements(constraint):
                if kind_name != "Arc" or not 0 <= number < len(arcs):
                    continue
                # A circle has a stored normal even with no rim; an arc's
                # normal comes from its points, and a line has no plane.
                if _arc_normal(pts, arcs[number]) is None:
                    loose.append(index)
                    break
        elif kind == "OnCircle":
            refs = list(constraint.get("refs") or [])
            if len(refs) != 2:
                continue
            try:
                circle = circles[int(refs[1])]
            except (IndexError, TypeError, ValueError):
                continue
            if _circle_shape(pts, circle) is None:
                loose.append(index)
        elif kind == "OnSegment":
            refs = list(constraint.get("refs") or [])
            if len(refs) != 2:
                continue
            try:
                start, end = segs[int(refs[1])]
            except (IndexError, TypeError, ValueError):
                continue
            if _length3(pts[end] - pts[start]) < 1e-12:
                loose.append(index)
        elif kind == "OnArc":
            refs = list(constraint.get("refs") or [])
            if len(refs) != 2:
                continue
            try:
                shape, resolves = _round_shape(
                    pts, arcs, circles, ("Arc", int(refs[1]))
                )
            except (TypeError, ValueError):
                continue
            if resolves and shape is None:
                loose.append(index)
    return loose


def _hold_tangent_joints(pts, moved, segs, arcs, constraints, pinned):
    """Put each joint constraint's joint back where it was, with its elements.

    A step that makes a joint smooth or square can slide the joint, because
    moving the joint changes both directions at once and is the cheapest way for
    the least-squares step to turn them.  The joint is the one place the two
    elements meet, or the two points a Coincident joins, so it is the one place
    a Tangent or PerpendicularJoint should not move: both elements are moved back
    by the same offset, which leaves their directions - and so the constraint -
    exactly as the step had them.  A joint with a pinned point is left alone, and
    so is one whose elements the step could not identify.

    Joints that share an element are held as one group.  A chain of tangent
    segments has several joints, and moving each pair back on its own would
    stretch the shared element: one common offset for the whole group keeps
    every element rigid.  The group's first joint is the one put back; the
    others stay where the step left them, because one translation cannot put
    several moved joints back at once.
    """
    rows = []
    for constraint in constraints:
        if constraint.get("type") not in ("Tangent", "PerpendicularJoint"):
            continue
        pair = _tangent_pair(segs, arcs, constraints, constraint)
        if pair is None:
            continue
        first, second, corner_a, corner_b, _ = pair
        rows.append((sorted(set(first) | set(second)), corner_a, corner_b))
    if not rows:
        return

    parent = {}

    def find(index):
        parent.setdefault(index, index)
        root = index
        while parent[root] != root:
            root = parent[root]
        while parent[index] != root:
            nxt = parent[index]
            parent[index] = root
            index = nxt
        return root

    def union(first, second):
        root = find(first)
        other = find(second)
        if root != other:
            parent[other] = root

    for points, _corner_a, _corner_b in rows:
        for index in points:
            parent.setdefault(index, index)
        for index in points[1:]:
            union(points[0], index)

    groups = {}
    for points, corner_a, corner_b in rows:
        groups.setdefault(find(points[0]), []).append(
            (points, corner_a, corner_b)
        )
    for group in groups.values():
        points = sorted(
            {
                index
                for row_points, _corner_a, _corner_b in group
                for index in row_points
            }
        )
        if any(index in pinned for index in points):
            continue
        _row_points, corner_a, corner_b = group[0]
        try:
            offset = 0.5 * (pts[corner_a] + pts[corner_b]) - 0.5 * (
                moved[corner_a] + moved[corner_b]
            )
        except (IndexError, TypeError):
            continue
        if float(np.linalg.norm(offset)) < 1e-12:
            continue
        for index in points:
            moved[index] = moved[index] + offset


def _perpendicular_joint_rows(pts, segs, arcs, constraints, constraint):
    """Residual of two elements crossing at their joint at a right angle.

    The segment runs along itself and the arc across its radius.  They cross at
    a right angle when those two directions have no part along each other, so
    their dot product is the residual.  A pair with no single joint, or an
    element with no direction there, has nothing to measure: the panel refuses
    such a pair and the solve reports it as broken.
    """
    pair = _tangent_pair(segs, arcs, constraints, constraint)
    if pair is None:
        return []
    first, second, corner_a, corner_b, kinds = pair
    direction_a = _tangent_direction(pts, first, kinds[0], corner_a)
    direction_b = _tangent_direction(pts, second, kinds[1], corner_b)
    if direction_a is None or direction_b is None:
        return []
    return [np.array([float(np.dot(_unit(direction_a), _unit(direction_b)))])]


def _plane_segment_parts(constraint):
    """The segment and the circle a plane row names, or ``None``.

    ``refs`` are a segment index and a circle index, and ``kinds`` says which
    list each is in: the segment first, then the circle whose plane it is held
    square to (PerpendicularPlane) or across (ParallelPlane).  A malformed row
    gives ``None`` so the solve skips it rather than aiming at the wrong list.
    """
    refs = list(constraint.get("refs") or [])
    kinds = list(constraint.get("kinds") or ())
    if len(refs) != 2 or len(kinds) != 2:
        return None
    if str(kinds[0]) != "Segment" or str(kinds[1]) != "Circle":
        return None
    try:
        return int(refs[0]), int(refs[1])
    except (TypeError, ValueError):
        return None


def _plane_relation_rows(pts, segs, circles, constraint):
    """Residual of a segment square or parallel to a circle's plane.

    PerpendicularPlane runs the line along the plane normal, so its endless
    line pierces the plane.  ParallelPlane runs it across the normal, so both
    ends stay the same signed distance from the plane.  Only the direction is
    held: the line keeps its length and may slide in the plane, or along its
    normal, and the circle is not turned.  A segment of no length has no
    direction, so the row produces nothing here and :func:`_unmeasurable`
    reports it.
    """
    parts = _plane_segment_parts(constraint)
    if parts is None:
        return []
    segment, circle = parts
    try:
        start, end = segs[segment]
        offset = pts[end] - pts[start]
    except (IndexError, TypeError, ValueError):
        return []
    if float(np.linalg.norm(offset)) < 1e-12:
        return []
    facing = _plane_normal(pts, (), circles, ("Circle", circle))
    if facing is None:
        return []
    if constraint.get("type") == "ParallelPlane":
        return [np.array([float(np.dot(_unit(offset), facing))])]
    return [_cross(_unit(offset), facing)]


def _line_circle_tangent_rows(pts, segs, circles, segment, circle):
    """Residuals of a line tangent to a circle: one line, one plane, one gap."""
    try:
        start, end = segs[segment]
        shape = _circle_shape(pts, circles[circle])
        offset = pts[end] - pts[start]
    except (IndexError, TypeError, ValueError):
        return []
    if shape is None:
        return []
    if float(np.linalg.norm(offset)) < 1e-12:
        return []
    centre, normal, radius = shape
    direction = _unit(offset)
    from_centre = pts[start] - centre
    facing = _unit(normal)
    return [
        np.array([float(np.dot(direction, facing))]),
        np.array([float(np.dot(from_centre, facing))]),
        np.array(
            [
                float(np.linalg.norm(_cross(from_centre, direction)))
                - float(radius)
            ]
        ),
    ]


def _tangent_plane(first_shape, second_shape, kinds):
    """The plane a pair of round elements is measured in: the circle's own.

    An arc's plane is not stored: its three points carry it, and a solve turns
    the arc by moving them.  Holding the pair in the circle's plane keeps the
    arc on the smooth part of its own shape when the two planes start apart.
    Both ends then share the one plane the tangent holds them in.
    """
    if kinds[0] == "Circle":
        return _unit(first_shape[1])
    if kinds[1] == "Circle":
        return _unit(second_shape[1])
    return _unit(first_shape[1])


def _plane_tangent_gap(first_shape, second_shape, internal, plane):
    """How far the touching distance is off, measured across one plane.

    The gap across the plane is not part of this number; the solve holds it
    separately.  This is the distance in the plane from the touching distance,
    so ``tangent_mode`` can compare the outside and inside branches exactly the
    way the solve measures them.
    """
    offset = second_shape[0] - first_shape[0]
    depth = _dot3(offset, plane)
    flat = offset - depth * plane
    target = (
        abs(first_shape[2] - second_shape[2])
        if internal
        else first_shape[2] + second_shape[2]
    )
    return abs(_length3(flat) - float(target))


def _circle_tangent_rows(pts, segs, arcs, circles, constraint):
    """Residuals of a Tangent on a circle and a line, arc or circle.

    A line is tangent to a circle when its endless line lies in the circle's
    plane and its distance from the centre is the radius, and a line and an arc
    are measured the same way.  Two round elements are tangent when their whole
    circles touch in one plane: the planes are one, the centres are in that
    plane, and the centre distance in it is the sum of the radii (outside) or
    their difference (inside).  That one plane is not fixed - the solve may
    turn it, so the pair pitches and rolls as a whole - and the mode is stored
    with the row, so the solve does not jump between the two answers.
    """
    if "_remote" in constraint:
        pair = constraint.get("_remote")
    else:
        pair = _tangent_remote_pair(constraint)
    if pair is None:
        return []
    first, second = pair
    if first[0] == "Segment" or second[0] == "Segment":
        if first[0] == "Segment" and second[0] == "Circle":
            return _line_circle_tangent_rows(pts, segs, circles, first[1], second[1])
        if second[0] == "Segment" and first[0] == "Circle":
            return _line_circle_tangent_rows(pts, segs, circles, second[1], first[1])
        return []
    first_shape, first_resolves = _round_shape(pts, arcs, circles, first)
    second_shape, second_resolves = _round_shape(pts, arcs, circles, second)
    if not (first_resolves and second_resolves):
        return []
    if first_shape is None or second_shape is None:
        return []
    centre_a, normal_a, radius_a = first_shape
    centre_b, normal_b, radius_b = second_shape
    plane = _tangent_plane(first_shape, second_shape, (first[0], second[0]))
    offset = centre_b - centre_a
    depth = float(np.dot(offset, plane))
    flat = offset - depth * plane
    if str(constraint.get("mode") or "").strip().lower() == "internal":
        target = abs(radius_a - radius_b)
    else:
        target = radius_a + radius_b
    return [
        _cross(_unit(normal_a), _unit(normal_b)),
        np.array([depth]),
        np.array([float(np.linalg.norm(flat)) - float(target)]),
    ]


def _tangent_rim_rows(pts, circles, constraint):
    """Keep each circle a Tangent names with its rim point in its own plane.

    A circle's rim point is how its radius is measured, and only the part of
    that offset which lies in the plane counts.  Holding the rim in the plane
    keeps the control point on the circle, and makes a drag of that point turn
    the plane instead of sliding the point off the edge it belongs to.
    """
    if "_remote" in constraint:
        pair = constraint.get("_remote")
    else:
        pair = _tangent_remote_pair(constraint)
    if pair is None or not all(kind in ("Circle", "Arc") for kind, _ in pair):
        return []
    rows = []
    for kind, number in pair:
        if kind != "Circle" or not 0 <= number < len(circles):
            continue
        centre, rim, facing = circles[number]
        try:
            offset = pts[int(rim)] - pts[int(centre)]
        except (IndexError, TypeError, ValueError):
            continue
        rows.append(np.array([float(np.dot(offset, _unit(facing)))]))
    return rows


def _tangent_rows(
    pts, segs, arcs, circles, constraints, constraint, arc_cache=None
):
    """Residuals of a Tangent at a joint, or on a circle's shape.

    Two elements with a joint are tangent when they run in the same direction
    there: a segment along itself, an arc across its radius.  A pair with no
    single joint - a line and an arc that merely cross, a pair that shares both
    ends, or two separate points with no Coincident - has no place to be tangent
    at, so it produces no residual rather than one measured somewhere else; the
    same goes for an element with no direction there, which the solve reports
    separately.  A pair with a circle has no joint to use, so it is measured on
    the shapes instead.  Directions are held on one line however each element is
    drawn, which is what makes a joint smooth: the two can run the same way or
    opposite ways.
    """
    if "_remote" in constraint:
        if constraint.get("_remote") is not None:
            return _circle_tangent_rows(pts, segs, arcs, circles, constraint)
        pair = constraint.get("_joint")
    else:
        if _tangent_remote_pair(constraint) is not None:
            return _circle_tangent_rows(pts, segs, arcs, circles, constraint)
        pair = _tangent_pair(segs, arcs, constraints, constraint)
    if pair is None:
        return []
    first, second, corner_a, corner_b, kinds = pair
    direction_a = _tangent_direction(
        pts, first, kinds[0], corner_a, arc_cache
    )
    direction_b = _tangent_direction(
        pts, second, kinds[1], corner_b, arc_cache
    )
    if direction_a is None or direction_b is None:
        return []
    unit_a = _unit(direction_a)
    unit_b = _unit(direction_b)
    if kinds[0] == "Segment" and kinds[1] == "Segment":
        # Two segments leave the point as one line that carries on: the arms
        # point away from each other.  A Parallel holds them the same way round
        # instead, which folds one on top of the other, so the two are not the
        # same constraint at a shared corner.
        return [unit_a + unit_b]
    # A segment and an arc, or two arcs: the tangent lines coincide.  With a
    # stored sense, the directions also keep the way round they were drawn, so
    # an arc cannot flip its middle point across its chord to the other branch.
    try:
        sense = int(constraint.get("sense"))
    except (TypeError, ValueError):
        sense = 0
    if sense in (-1, 1):
        target = unit_b if sense > 0 else -unit_b
        return [_rotation_vector(unit_a, target)]
    return [_cross(unit_a, unit_b)]


def _rigid_group_rows(pts, arcs, circles, constraint):
    """Residuals that keep one rigid group's points and circle normals rigid.

    The anchors are chosen by the document from the group's affine dimension:
    one anchor for coincident points, two for a line, three for a plane and
    four for a solid frame.  Only the anchor lengths and angles and each other
    point's coordinates in that frame are held, which gives a rigid body's 6
    degrees of freedom (or 5 for collinear points) without the redundant rows
    of a complete distance graph.
    """
    try:
        dimension = int(constraint.get("dimension", -1))
        anchors = [int(index) for index in constraint.get("anchors") or []]
        frame = [float(value) for value in constraint.get("frame") or []]
    except (TypeError, ValueError):
        return []
    if not anchors or any(not 0 <= index < len(pts) for index in anchors):
        return []
    origin = pts[anchors[0]]
    parts = []

    def facing_of(circle_index):
        if not 0 <= circle_index < len(circles):
            return None
        try:
            facing = np.asarray(circles[circle_index][2], dtype=float)
        except (IndexError, TypeError, ValueError):
            return None
        length = float(np.linalg.norm(facing))
        if length < 1e-12:
            return None
        return facing / length

    def normal_rows(facing, target, basis):
        """Two independent rows holding *facing* along *target* in the frame.

        The two rows are projections on an orthonormal pair across *target*,
        built from *basis* so they turn with the group.  Two rows suffice for a
        unit normal's two tangent directions; a third row would only repeat the
        radial direction and leave a near-zero singular value.
        """
        length = float(np.linalg.norm(target))
        if length < 1e-12:
            return None
        direction = target / length
        helper = basis[0]
        best = abs(float(np.dot(direction, helper)))
        for candidate in basis[1:]:
            value = abs(float(np.dot(direction, candidate)))
            if value < best:
                best = value
                helper = candidate
        across = np.cross(direction, helper)
        span = float(np.linalg.norm(across))
        if span < 1e-12:
            return None
        first = across / span
        second = np.cross(direction, first)
        return np.array(
            [float(np.dot(facing, first)), float(np.dot(facing, second))]
        )

    def member_parts(members, terms):
        """One vectorised offset block for the valid *members* of this group."""
        indices = []
        coefficients = []
        for member in members:
            index = int(member[0])
            if not 0 <= index < len(pts):
                continue
            coeffs = list(member[1] or [])
            row = []
            for depth in range(len(terms)):
                row.append(
                    float(coeffs[depth]) if len(coeffs) > depth else 0.0
                )
            indices.append(index)
            coefficients.append(row)
        if not indices:
            return None
        offsets = pts[indices] - origin
        for depth, term in enumerate(terms):
            alpha = np.asarray(coefficients, dtype=float)[:, depth : depth + 1]
            offsets = offsets - alpha * term
        return offsets.ravel()

    try:
        if dimension == 0:
            indices = []
            for member in constraint.get("members") or []:
                index = int(member[0])
                if 0 <= index < len(pts):
                    indices.append(index)
            if indices:
                parts.append((pts[indices] - origin).ravel())
        elif dimension == 1:
            if len(anchors) < 2 or len(frame) < 1:
                return []
            u = pts[anchors[1]] - origin
            length_u = float(np.linalg.norm(u))
            if length_u < 1e-12:
                return []
            parts.append(np.array([length_u - frame[0]]))
            block = member_parts(
                constraint.get("members") or [], [u]
            )
            if block is not None:
                parts.append(block)
            unit_u = u / length_u
            for normal_row in constraint.get("normals") or []:
                try:
                    circle_index = int(normal_row.get("circle"))
                    dot_value = float(normal_row.get("dot", 0.0))
                except (AttributeError, TypeError, ValueError):
                    continue
                facing = facing_of(circle_index)
                if facing is None:
                    continue
                parts.append(
                    np.array([float(np.dot(facing, unit_u)) - dot_value])
                )
        elif dimension == 2:
            if len(anchors) < 3 or len(frame) < 3:
                return []
            u = pts[anchors[1]] - origin
            v = pts[anchors[2]] - origin
            length_u = float(np.linalg.norm(u))
            length_v = float(np.linalg.norm(v))
            if length_u < 1e-12 or length_v < 1e-12:
                return []
            parts.append(
                np.array(
                    [
                        length_u - frame[0],
                        length_v - frame[1],
                        float(np.dot(u, v) / (length_u * length_v)) - frame[2],
                    ]
                )
            )
            block = member_parts(constraint.get("members") or [], [u, v])
            if block is not None:
                parts.append(block)
            w = np.cross(u, v)
            for normal_row in constraint.get("normals") or []:
                try:
                    circle_index = int(normal_row.get("circle"))
                    coeffs = [
                        float(value) for value in normal_row.get("coeffs") or []
                    ]
                except (AttributeError, TypeError, ValueError):
                    continue
                facing = facing_of(circle_index)
                if facing is None or len(coeffs) < 3:
                    continue
                target = coeffs[0] * u + coeffs[1] * v + coeffs[2] * w
                extra = normal_rows(facing, target, [u, v, w])
                if extra is not None:
                    parts.append(extra)
        elif dimension == 3:
            if len(anchors) < 4 or len(frame) < 6:
                return []
            u = pts[anchors[1]] - origin
            v = pts[anchors[2]] - origin
            w = pts[anchors[3]] - origin
            length_u = float(np.linalg.norm(u))
            length_v = float(np.linalg.norm(v))
            length_w = float(np.linalg.norm(w))
            if min(length_u, length_v, length_w) < 1e-12:
                return []
            parts.append(
                np.array(
                    [
                        length_u - frame[0],
                        length_v - frame[1],
                        length_w - frame[2],
                        float(np.dot(u, v) / (length_u * length_v)) - frame[3],
                        float(np.dot(u, w) / (length_u * length_w)) - frame[4],
                        float(np.dot(v, w) / (length_v * length_w)) - frame[5],
                    ]
                )
            )
            block = member_parts(
                constraint.get("members") or [], [u, v, w]
            )
            if block is not None:
                parts.append(block)
            for normal_row in constraint.get("normals") or []:
                try:
                    circle_index = int(normal_row.get("circle"))
                    coeffs = [
                        float(value) for value in normal_row.get("coeffs") or []
                    ]
                except (AttributeError, TypeError, ValueError):
                    continue
                facing = facing_of(circle_index)
                if facing is None or len(coeffs) < 3:
                    continue
                target = coeffs[0] * u + coeffs[1] * v + coeffs[2] * w
                extra = normal_rows(facing, target, [u, v, w])
                if extra is not None:
                    parts.append(extra)
        else:
            return []
    except (IndexError, TypeError, ValueError):
        return []
    if not parts:
        return []
    # One flat row keeps the step fast to assemble; _residuals expands its
    # owners by the row's length, so every scalar keeps its constraint owner.
    if len(parts) == 1:
        return [parts[0]]
    return [np.concatenate(parts)]


def _residuals(pts, segs, constraints, origin, normal, arcs=(), circles=()):
    """Residuals and, for each residual row, the constraint that produced it."""
    rows = []
    owners = []
    arc_cache = {}

    for index, constraint in enumerate(constraints):
        if constraint.get("helix_grouped_skip"):
            continue
        kind = constraint.get("type")
        refs = list(constraint.get("refs") or [])
        value = constraint.get("value")
        produced = []

        try:
            if kind == "Coincident":
                first, second = refs[0], refs[1]
                produced.append(
                    point_at(pts, first, origin) - point_at(pts, second, origin)
                )

            elif kind == "Distance":
                first, second = refs[0], refs[1]
                delta = point_at(pts, first, origin) - point_at(pts, second, origin)
                if float(value) == 0.0:
                    # A distance of zero *is* a coincidence: the length residual
                    # has no slope once the points touch, so hold the vector
                    # instead and the three directions stay constrained.
                    produced.append(delta)
                else:
                    produced.append(
                        np.array([float(np.linalg.norm(delta)) - float(value)])
                    )

            elif kind == "Lock":
                # One value triple per reference, in order: every point the
                # Lock names is pinned where its own triple says.
                for offset, ref in enumerate(refs):
                    base = 3 * offset
                    produced.append(
                        point_at(pts, ref, origin)
                        - np.array(value[base : base + 3], dtype=float)
                    )

            elif kind in _AXIS:
                first, second = refs[0], refs[1]
                axis = _AXIS[kind]
                produced.append(
                    np.array(
                        [
                            point_at(pts, first, origin)[axis]
                            - point_at(pts, second, origin)[axis]
                        ]
                    )
                )

            elif kind == "Symmetric":
                # The third point is the midpoint of the other two: the 2D
                # sketcher's point symmetry, which in space pins all three
                # coordinates.  The centre may be the (fixed) origin, so two
                # points can straddle it.
                first, second, centre = refs[0], refs[1], refs[2]
                produced.append(
                    point_at(pts, first, origin)
                    + point_at(pts, second, origin)
                    - 2.0 * point_at(pts, centre, origin)
                )

            elif kind == "SymmetricLine":
                # Two points are mirror images across a line when their
                # midpoint lies on it and their chord is square to it.  The
                # line is infinite, so the segment only gives a point and a
                # direction.  A mirror segment of no length has nothing to
                # measure, which :func:`_unmeasurable` reports.
                first, second = refs[0], refs[1]
                mirror = _symmetric_line(segs, constraint)
                if mirror is None:
                    continue
                start, end = mirror
                direction = pts[end] - pts[start]
                span = float(np.linalg.norm(direction))
                if span < 1e-12:
                    continue
                unit = direction / span
                midpoint = (
                    0.5 * (point_at(pts, first, origin) + point_at(pts, second, origin))
                    - pts[start]
                )
                produced.append(_cross(midpoint, unit))
                produced.append(
                    np.array(
                        [
                            float(
                                np.dot(
                                    point_at(pts, first, origin)
                                    - point_at(pts, second, origin),
                                    unit,
                                )
                            )
                        ]
                    )
                )

            elif kind == "SymmetricAxis":
                # Two points are mirror images across a global axis through
                # the sketch plane origin when their midpoint lies on the axis
                # and their chord is square to it.  The pair is free to move
                # along the axis and to orbit it in opposite positions.
                first, second = refs[0], refs[1]
                unit = axis_unit(axis_index(constraint))
                if unit is None:
                    continue
                here = point_at(pts, first, origin) - origin
                there = point_at(pts, second, origin) - origin
                produced.append(
                    here + there - 2.0 * float(np.dot(here, unit)) * unit
                )

            elif kind in ("Parallel", "Perpendicular"):
                first = segs[refs[0]]
                second = segs[refs[1]]
                direction_a = pts[first[0]] - pts[first[1]]
                direction_b = pts[second[0]] - pts[second[1]]
                if kind == "Parallel":
                    produced.append(_cross(_unit(direction_a), _unit(direction_b)))
                else:
                    produced.append(
                        np.array(
                            [float(np.dot(_unit(direction_a), _unit(direction_b)))]
                        )
                    )
                    if constraint.get("meet"):
                        # The row aims the two lines at one point as well as
                        # holding their directions square.
                        produced.extend(
                            _aim_rows(pts, segs, refs, direction_a, direction_b)
                        )

            elif kind == "EqualLength":
                # Segments, arcs and circles share one length: a selection of N
                # elements holds N-1 conditions, one per element after the
                # first.  A segment is measured by its straight length, an arc
                # by its length along the curve, and a circle by its
                # circumference.
                produced.extend(
                    _equal_length_rows(pts, segs, arcs, circles, constraint)
                )

            elif kind == "Collinear":
                # Two segments on one endless line: their directions agree, and
                # the gap between them has no part across the first line, so
                # it runs along the line they share.  Both readings are taken
                # against the first line's direction; that leaves the pair
                # free to slide along the line and to roll round it.
                try:
                    first = segs[int(refs[0])]
                    second = segs[int(refs[1])]
                    direction_a = pts[first[0]] - pts[first[1]]
                    direction_b = pts[second[0]] - pts[second[1]]
                except (IndexError, TypeError, ValueError):
                    continue
                if min(_length3(direction_a), _length3(direction_b)) < 1e-12:
                    continue
                unit_a = _unit(direction_a)
                produced.append(_cross(unit_a, _unit(direction_b)))
                produced.append(
                    _cross(unit_a, pts[second[0]] - pts[first[0]])
                )

            elif kind == "EqualRadius":
                # Two arcs, circles, or one of each share one radius; the
                # diameter follows from it.
                produced.extend(
                    _equal_radius_rows(pts, arcs, circles, constraint)
                )

            elif kind == "Angle":
                # The angle two segments make: at the corner they share, at
                # the corner point the row names, or between the directions of
                # two that do not meet, with an optional aim row that makes
                # those two endless lines cross.
                corner, direction_a, direction_b = _corner_directions(
                    pts, segs, refs[0], refs[1]
                )
                if corner is None:
                    named = _named_corner(pts, constraint)
                    arms = (
                        _named_arms(pts, segs, refs, named)
                        if named is not None
                        else None
                    )
                    if arms is not None:
                        corner, far_a, far_b = arms
                        direction_a = pts[far_a] - pts[corner]
                        direction_b = pts[far_b] - pts[corner]
                    else:
                        direction_a, direction_b = _line_directions(
                            pts, segs, refs
                        )
                if direction_a is None:
                    continue
                produced.append(
                    np.array(
                        [
                            _angle_between(direction_a, direction_b)
                            - math.radians(float(value))
                        ]
                    )
                )
                if (
                    corner is None
                    and constraint.get("meet")
                    and abs(math.sin(math.radians(float(value)))) > 1e-9
                ):
                    # Separate lines are also brought together, so the angle is
                    # held where they cross instead of only in their headings.
                    # A 0 or 180 degree target asks for parallel directions,
                    # which have no single crossing point to aim at.
                    produced.extend(
                        _aim_rows(pts, segs, refs, direction_a, direction_b)
                    )

            elif kind == "Tangent":
                # Two elements joined at a joint leave it as one line; a pair
                # with a circle instead holds the shape relation, because a
                # circle has no end to meet at.  A circle the row names also
                # keeps its rim point in its own plane, so that control point
                # turns the plane rather than leaving the rim behind.
                produced.extend(
                    _tangent_rows(
                        pts,
                        segs,
                        arcs,
                        circles,
                        constraints,
                        constraint,
                        arc_cache,
                    )
                )
                produced.extend(_tangent_rim_rows(pts, circles, constraint))

            elif kind == "ArcMid":
                # The middle point of an arc sits halfway between its two ends:
                # the chord's perpendicular bisector runs through it.  An arc
                # is three free points - the circle they carry has a size and a
                # plane - so without this row the middle can slide round the
                # circle and draw the long way instead of the short one.  A
                # fillet adds this row to pin that slide.
                try:
                    refs = [int(ref) for ref in list(constraint.get("refs") or [])]
                except (TypeError, ValueError):
                    continue
                kinds = list(constraint.get("kinds") or ())
                if len(refs) != 1:
                    continue
                kind = str(kinds[0]) if kinds else "Arc"
                if kind != "Arc":
                    continue
                triple = _element_points(segs, arcs, refs[0], kind)
                if triple is None:
                    continue
                first_at, middle_at, last_at = (
                    pts[index] for index in triple
                )
                chord = last_at - first_at
                span = float(np.linalg.norm(chord))
                if span < 1e-12:
                    continue
                offset = middle_at - 0.5 * (first_at + last_at)
                produced.append(
                    np.array([float(np.dot(offset, chord / span))])
                )

            elif kind == "PerpendicularJoint":
                # Two elements joined at a joint cross there at a right angle,
                # so the tangents they leave the joint along are square.
                produced.extend(
                    _perpendicular_joint_rows(
                        pts, segs, arcs, constraints, constraint
                    )
                )

            elif kind in ("PerpendicularPlane", "ParallelPlane"):
                # A segment held square to a circle's plane runs along its
                # normal; one held parallel runs across it, so both ends stay
                # the same distance from the plane.  The circle is not turned.
                produced.extend(
                    _plane_relation_rows(pts, segs, circles, constraint)
                )

            elif kind in SIZE_CONSTRAINTS:
                # One size, held on the arc or circle it names: a radius as it
                # is, a diameter as twice it.
                produced.extend(
                    _size_rows(pts, arcs, circles, constraint, arc_cache)
                )

            elif kind == "OnCircle":
                # A point held on a circle's edge: it lies in the circle's
                # plane, and its distance from the centre is the radius.  Both
                # rows are needed for a point in space to be on the circle and
                # not merely at its radius somewhere off the plane.
                if len(refs) != 2:
                    continue
                circle_ref = int(refs[1])
                if not 0 <= circle_ref < len(circles):
                    continue
                shape = _circle_shape(pts, circles[circle_ref])
                if shape is None:
                    continue
                centre_position, facing, radius = shape
                offset = point_at(pts, refs[0], origin) - centre_position
                depth = float(np.dot(offset, facing))
                produced.append(np.array([depth]))
                across = offset - depth * facing
                produced.append(
                    np.array([float(np.linalg.norm(across)) - radius])
                )
                if constraint.get("quarter"):
                    # A quarter-turn point is held square to the rim as well, so
                    # it cannot slide round the circle: three rows on three
                    # unknowns leave it where the circle put it, and a drag of
                    # it cannot take the centre or the radius with it.
                    try:
                        rim_position = point_at(
                            pts, int(circles[circle_ref][1]), origin
                        )
                    except (IndexError, TypeError, ValueError):
                        continue
                    produced.append(
                        np.array(
                            [
                                float(
                                    np.dot(across, rim_position - centre_position)
                                )
                            ]
                        )
                    )

            elif kind == "OnSegment":
                # A point held on the endless line through a segment: the part
                # of the point's offset that runs across the line is zero.  A
                # point past the segment's end is still on the line, as in the
                # 2D sketcher's point-on-line constraint.
                if len(refs) != 2:
                    continue
                segment_ref = int(refs[1])
                if not 0 <= segment_ref < len(segs):
                    continue
                start, end = segs[segment_ref]
                direction = _unit(pts[end] - pts[start])
                produced.append(
                    _cross(point_at(pts, refs[0], origin) - pts[start], direction)
                )

            elif kind == "OnArc":
                # A point held on an arc's circle.  The drawn span is not an
                # equality the solver can hold, so this is the supporting
                # circle: the point may sit outside the drawn part, the way a
                # remote Tangent measures an arc as its whole circle.
                if len(refs) != 2:
                    continue
                shape, resolves = _round_shape(
                    pts, arcs, circles, ("Arc", int(refs[1]))
                )
                if shape is None:
                    continue
                centre_position, facing, radius = shape
                offset = point_at(pts, refs[0], origin) - centre_position
                depth = float(np.dot(offset, facing))
                produced.append(np.array([depth]))
                across = offset - depth * facing
                produced.append(
                    np.array([float(np.linalg.norm(across)) - radius])
                )

            elif kind in PLANE_DISTANCE:
                # Signed distance from a global plane through the world origin,
                # which is just the matching coordinate.
                first = refs[0]
                axis = PLANE_AXES[PLANE_DISTANCE[kind]]
                produced.append(
                    np.array([point_at(pts, first, origin)[axis] - float(value)])
                )

            elif kind == "OnPlane":
                # On the sketch plane, or a signed distance from it along the
                # plane normal.  A row without a value is an older on-the-plane
                # row, and 0 is the same thing said with a number.
                first = refs[0]
                offset = float(
                    np.dot(point_at(pts, first, origin) - origin, normal)
                )
                produced.append(np.array([offset - float(value or 0.0)]))

            elif kind == "OnAxis":
                # The point lies on a global axis through the plane origin:
                # the part of it across that line is held at zero.
                first = refs[0]
                offset = off_axis(
                    point_at(pts, first, origin), origin, axis_index(constraint)
                )
                if offset is not None:  # a bad axis is no constraint at all
                    produced.append(offset)

            elif kind == "AxisDistance":
                # How far the point is from that axis line.  A distance of zero
                # is the point-on-axis case, held as the offset vector itself:
                # the length residual has no slope once the point is on the
                # line, and the vector does.
                first = refs[0]
                offset = off_axis(
                    point_at(pts, first, origin), origin, axis_index(constraint)
                )
                if offset is None:
                    continue
                if float(value) == 0.0:
                    produced.append(offset)
                else:
                    produced.append(
                        np.array([float(np.linalg.norm(offset)) - float(value)])
                    )

            elif kind in NORMAL_CONSTRAINTS:
                # A circle's or arc's plane, held at one angle to a global
                # axis or to another element's plane.  The normal is the
                # direction the plane faces: a circle turns its stored normal,
                # an arc turns the plane its three points span.
                if kind == "NormalAngleAxis":
                    produced.extend(
                        _normal_axis_rows(pts, arcs, circles, constraint)
                    )
                else:
                    produced.extend(
                        _normal_element_rows(pts, arcs, circles, constraint)
                    )

            elif kind == "RigidGroup":
                # Hidden row of a rigid group: anchor lengths and angles plus
                # member coordinates in that frame, and circle facings in it.
                produced.extend(
                    _rigid_group_rows(pts, arcs, circles, constraint)
                )

            elif kind == "ArcOrientation":
                # A drag-only row: keep an arc from flattening through its
                # chord or turning inside out.  The signed sine of the triangle
                # the three points span changes smoothly through zero, so a
                # step that nearly flips a flat arc still has a slope to bring
                # it back.  A normal dot product, by contrast, jumps between
                # +1 and -1 and has no slope at the flipped side.
                numbers = [int(ref) for ref in refs]
                if len(numbers) != 1 or not 0 <= numbers[0] < len(arcs):
                    continue
                try:
                    first = pts[arcs[numbers[0]][0]]
                    across = pts[arcs[numbers[0]][1]] - first
                    along = pts[arcs[numbers[0]][2]] - first
                except (IndexError, TypeError, ValueError):
                    continue
                sides = _length3(across) * _length3(along)
                if sides < 1e-12:
                    continue
                try:
                    wanted = np.asarray(constraint.get("normal"), dtype=float)
                except (TypeError, ValueError):
                    continue
                length = float(np.linalg.norm(wanted))
                if length < 1e-12:
                    continue
                wanted = wanted / length
                signed = float(_dot3(_cross(across, along), wanted)) / sides
                margin = float(constraint.get("margin", 0.0))
                deficit = margin - signed
                produced.append(np.array([deficit if deficit > 0.0 else 0.0]))

            elif kind == "ClockAngle":
                # A radial construction line held at a clock angle around the
                # mother path or spiral centre.  Only its direction is held;
                # its length stays free so the radius can be dragged.  The
                # residual is the rotation vector from the radial direction to
                # the target: unlike a plain unit-vector difference it stays
                # well conditioned at every angle, including a quarter turn.
                if len(refs) != 1:
                    continue
                segment = segs[int(refs[0])]
                radial = pts[segment[1]] - pts[segment[0]]
                target = _clock_target(pts, segs, arcs, circles, constraint)
                if target is None:
                    continue
                produced.append(_rotation_vector(_unit(radial), target))

            elif kind in ("ParallelAxis", "PerpendicularAxis", "AngleAxis"):
                # A segment held against one global axis: along it, square to
                # it, or at one angle to it.  The angle follows the segment's
                # own start-to-end direction, the way it was drawn, so it is
                # the angle the panel shows and the one the user typed.
                first = segs[refs[0]]
                direction = _unit(pts[first[1]] - pts[first[0]])
                unit = axis_unit(axis_index(constraint))
                if unit is None:
                    continue
                if kind == "ParallelAxis":
                    produced.append(_cross(direction, unit))
                elif kind == "PerpendicularAxis":
                    produced.append(np.array([float(np.dot(direction, unit))]))
                else:
                    produced.append(
                        np.array(
                            [
                                _angle_between(direction, unit)
                                - math.radians(float(value))
                            ]
                        )
                    )

            else:
                # Unknown type: ignore it rather than fail the whole solve.
                continue

        except (IndexError, TypeError, ValueError):
            # A dangling reference (a deleted point, say) must not break solving.
            continue

        for row in produced:
            row = np.atleast_1d(np.asarray(row, dtype=float))
            rows.append(row)
            owners.extend([index] * row.size)

    if not rows:
        return np.zeros(0), []
    return np.concatenate(rows), owners


#: How far a coincident pair is pulled apart before the solve starts, in model
#: units, and the gap that still counts as coincident.
_TIE_STEP = 1e-6
_TIE_EPSILON = 1e-9


def _separate_tied_distances(pts, constraints, normal, pinned, origin):
    """Give two points that meet a direction to grow a positive distance in.

    The length residual has no slope at contact, so a Distance of 25 between two
    points that already touch could never pull them apart, and a Distance edited
    back up from zero would be stuck.  One free point is moved by a millionth of
    a unit inside the sketch plane before the solve starts: far too small to
    see, and enough for the constraint to follow.
    """
    moved = pts.copy()
    for constraint in constraints:
        if constraint.get("type") != "Distance":
            continue
        try:
            refs = [int(ref) for ref in list(constraint.get("refs") or [])]
            first, second = refs[0], refs[1]
            value = float(constraint.get("value"))
        except (IndexError, TypeError, ValueError):
            continue
        if value <= 0.0:
            continue
        if not (0 <= first < len(moved) and 0 <= second < len(moved)):
            continue
        if float(np.linalg.norm(moved[first] - moved[second])) > _TIE_EPSILON:
            continue
        axis = np.array([1.0, 0.0, 0.0])
        if abs(float(np.dot(axis, normal))) > 0.9:
            axis = np.array([0.0, 1.0, 0.0])
        aside = _unit(_cross(normal, axis))
        for index in (second, first):
            if index in pinned:
                continue
            moved[index] = moved[index] + aside * _TIE_STEP
            break
    # An axis distance from a point that sits exactly on the line has the same
    # trouble: its length has no slope there.  A millionth across the axis
    # gives it one, and is far too small to see.
    for constraint in constraints:
        if constraint.get("type") != "AxisDistance":
            continue
        try:
            refs = [int(ref) for ref in list(constraint.get("refs") or [])]
            ref = refs[0]
            value = float(constraint.get("value"))
        except (IndexError, TypeError, ValueError):
            continue
        axis = axis_index(constraint)
        if value <= 0.0 or axis is None or ref in pinned:
            continue
        if not 0 <= ref < len(moved):
            continue
        offset = off_axis(moved[ref], origin, axis)
        if offset is None:
            continue
        if float(np.linalg.norm(offset)) > _TIE_EPSILON:
            continue
        aside = np.zeros(3)
        aside[(axis + 1) % 3] = 1.0
        moved[ref] = moved[ref] + aside * _TIE_STEP
    return moved


def _turned(offset, axis, angle):
    """*offset* turned about *axis* by *angle*, by Rodrigues' formula."""
    cosine = math.cos(angle)
    sine = math.sin(angle)
    return (
        offset * cosine
        + _cross(axis, offset) * sine
        + axis * float(np.dot(axis, offset)) * (1.0 - cosine)
    )


def _turn_about_middle(moved, segs, index, normal, pinned, angle=_OPEN_ANGLE):
    """Turn one segment a little about its middle, by *angle*.

    The nudge a line needs when its angle has no slope and it has no corner to
    turn about: both ends move, so the middle stays put.  A line with a pinned
    end turns about that end instead, and one with both ends held does not move
    at all.  A stale segment entry is ignored.  Returns whether it could turn
    the line.
    """
    try:
        start, end = segs[index]
        moved[start], moved[end]  # a stale index must not raise
    except (IndexError, TypeError):
        return False
    if start in pinned and end in pinned:
        return False
    if start in pinned or end in pinned:
        anchor, tip = (start, end) if start in pinned else (end, start)
        offset = moved[tip] - moved[anchor]
        if float(np.linalg.norm(offset)) < 1e-12:
            return False
        moved[tip] = moved[anchor] + _turned(offset, normal, angle)
        return True
    anchor = 0.5 * (moved[start] + moved[end])
    for tip in (start, end):
        offset = moved[tip] - anchor
        if float(np.linalg.norm(offset)) < 1e-12:
            continue
        moved[tip] = anchor + _turned(offset, normal, angle)
    return True


def _lines_normal(moved, segs, refs, direction_a, direction_b, fallback):
    """The normal of the plane two whole lines share, or *fallback*.

    Turning a line about this normal changes the angle between the two inside
    the plane they already share, instead of tilting one of them out of it.  A
    pair of directions that are exactly in line span no plane on their own, so
    the line joining the two segments is used: the plane through that and their
    direction holds both of them.  *fallback* (the sketch normal) is used when
    the lines lie on one another.
    """
    normal = _cross(direction_a, direction_b)
    size = float(np.linalg.norm(normal))
    if size > 1e-12:
        return normal / size
    try:
        middle_a = 0.5 * (moved[segs[refs[0]][0]] + moved[segs[refs[0]][1]])
        middle_b = 0.5 * (moved[segs[refs[1]][0]] + moved[segs[refs[1]][1]])
    except (IndexError, TypeError):
        return fallback
    normal = _cross(direction_a, middle_b - middle_a)
    size = float(np.linalg.norm(normal))
    if size < 1e-12:
        return fallback
    return normal / size


def _open_clock_angles(pts, segs, arcs, circles, constraints, pinned):
    """Turn a radial helper a little when it sits exactly opposite its target.

    The rotation-vector residual has no single axis at half a turn, so a
    five-degree turn about any square axis gives the solve a direction to
    follow.  A pinned helper is left alone.
    """
    moved = pts.copy()
    for constraint in constraints:
        if constraint.get("helix_grouped_skip"):
            continue
        if constraint.get("type") != "ClockAngle":
            continue
        refs = list(constraint.get("refs") or [])
        if len(refs) != 1:
            continue
        try:
            segment = segs[int(refs[0])]
            mother, helper = int(segment[0]), int(segment[1])
            radial = moved[helper] - moved[mother]
        except (IndexError, TypeError, ValueError):
            continue
        if helper in pinned or _length3(radial) < 1e-12:
            continue
        target = _clock_target(moved, segs, arcs, circles, constraint)
        if target is None:
            continue
        direction = _unit(radial)
        if _dot3(direction, target) > -0.99:
            continue
        helper_axis = np.array([1.0, 0.0, 0.0])
        if abs(float(np.dot(direction, helper_axis))) > 0.9:
            helper_axis = np.array([0.0, 1.0, 0.0])
        axis = _unit(_cross(direction, helper_axis))
        if _length3(axis) < 1e-9:
            continue
        moved[helper] = moved[mother] + _turned(
            radial, axis, math.radians(5.0)
        )
    return moved


def _open_collinear_lines(pts, segs, constraints, pinned):
    """Put the second line of a Collinear row onto the first, keeping length.

    A Collinear row between two lines has no joint to use and no small turn to
    make: the second line has to reach the first line's endless line.  Left to
    the least-squares step, the solver would rather stretch the lines there
    than slide and turn them.  So the second line is turned to the first line's
    direction about its own middle, then slid straight across, which leaves both
    lines on one line with their lengths as they were.  A line with a pinned end
    stays and the other moves; a row with both lines pinned, a row whose lines
    share a point, and a line of no length are all left to the solve.
    """
    moved = pts.copy()
    for constraint in constraints:
        if constraint.get("type") != "Collinear":
            continue
        try:
            refs = list(constraint.get("refs") or [])
            first = [int(index) for index in segs[int(refs[0])]]
            second = [int(index) for index in segs[int(refs[1])]]
        except (IndexError, TypeError, ValueError):
            continue
        if set(first) & set(second):
            continue
        if any(index in pinned for index in first):
            if any(index in pinned for index in second):
                continue
        elif any(index in pinned for index in second):
            first, second = second, first
        try:
            direction = moved[first[1]] - moved[first[0]]
            away = moved[second[1]] - moved[second[0]]
            middle = 0.5 * (moved[second[0]] + moved[second[1]])
        except (IndexError, TypeError):
            continue
        span = float(np.linalg.norm(direction))
        half = 0.5 * float(np.linalg.norm(away))
        if span < 1e-12 or half < 1e-12:
            continue
        unit = direction / span
        if float(np.dot(away, unit)) < 0.0:
            unit = -unit
        moved[second[0]] = middle - half * unit
        moved[second[1]] = middle + half * unit
        gap = moved[second[0]] - moved[first[0]]
        across = gap - float(np.dot(gap, unit)) * unit
        for index in second:
            moved[index] = moved[index] - across
    return moved


def _open_straight_joints(pts, segs, constraints, normal, pinned):
    """Give a joint whose arms are in one line a direction to open in.

    The unsigned angle has no slope at 0 and 180 degrees, and in three dimensions
    there is no direction to turn in there either, so a solve that started from
    exactly in line could not move.  One arm is turned by a hundredth of a degree
    about the sketch normal before the solve starts: far too small to see, in the
    plane the user is drawing on, and enough for the constraint to follow.  Two
    lines that do not meet are turned the same way - the second, about its own
    middle, and about the normal of the plane the two lines share, so a pair in
    a tilted plane stays in it - since they have no corner to turn about.

    A Parallel between arms exactly at right angles, and a Perpendicular between
    arms exactly in line, are the same kind of stationary point: the cross
    product is at its peak in the first, the dot product in the second, so
    neither has any slope to follow.  There the turn is a decisive five degrees,
    since a slope that grows from nothing needs room to grow, and the solve then
    pulls the pair together.
    """
    moved = pts.copy()
    for constraint in constraints:
        kind = constraint.get("type")
        if kind not in ("Angle", "Parallel", "Perpendicular"):
            continue
        try:
            refs = list(constraint.get("refs") or [])
            target = (
                math.radians(float(constraint.get("value")))
                if kind == "Angle"
                else 0.0
            )
            arms = _arms(segs, refs)
        except (IndexError, TypeError, ValueError):
            continue
        if arms is None:
            named = _named_corner(moved, constraint)
            if named is not None:
                arms = _named_arms(moved, segs, refs, named)
        if arms is None:
            direction_a, direction_b = _line_directions(moved, segs, refs)
            if direction_a is None:
                continue
        else:
            corner, far_a, far_b = arms
            try:
                direction_a = moved[far_a] - moved[corner]
                direction_b = moved[far_b] - moved[corner]
            except (IndexError, TypeError):
                continue
        measured = _angle_between(direction_a, direction_b)
        if kind == "Angle":
            if math.sin(measured) > 1e-9 or abs(measured - target) < 1e-9:
                continue
        elif kind == "Parallel":
            if abs(math.cos(measured)) > 1e-9:
                continue
        elif math.sin(measured) > 1e-9:
            continue
        angle = _OPEN_ANGLE if kind == "Angle" else _BREAK_ANGLE
        if arms is None:
            axis = _lines_normal(moved, segs, refs, direction_a, direction_b, normal)
            if not _turn_about_middle(moved, segs, refs[1], axis, pinned, angle):
                # The second line is held at both ends: turn the first instead.
                _turn_about_middle(moved, segs, refs[0], axis, pinned, angle)
            continue
        for far in (far_a, far_b):
            if far in pinned:
                continue
            try:
                offset = moved[far] - moved[corner]
            except (IndexError, TypeError):
                continue
            span = float(np.linalg.norm(offset))
            if span < 1e-12:
                continue
            axis = normal
            if float(np.linalg.norm(_cross(normal, offset))) < 1e-9 * span:
                # The arm lies along the sketch normal: turn it about another one.
                axis = _unit(_cross(offset, np.array([1.0, 0.0, 0.0])))
            moved[far] = moved[corner] + _turned(offset, axis, angle)
            break
    return moved


def _turn_element(moved, points, corner, axis, pinned):
    """Turn one element about *corner* by the break angle, or return ``False``.

    A segment turns by moving its far end.  An arc keeps its shape: its other
    two points turn with it, so the radius at the corner changes direction while
    the arc stays the circle it was.  An element with a pinned tip is left where
    it is, so a Locked element is never dragged by a guess.
    """
    tips = [index for index in points if index != corner]
    if not tips or any(index in pinned for index in tips):
        return False
    try:
        anchor = moved[corner]
        offsets = [moved[tip] - anchor for tip in tips]
    except (IndexError, TypeError):
        return False
    if any(float(np.linalg.norm(offset)) < 1e-12 for offset in offsets):
        return False
    for tip, offset in zip(tips, offsets):
        moved[tip] = anchor + _turned(offset, axis, _BREAK_ANGLE)
    return True


def _open_plane_relations(pts, segs, circles, constraints, pinned, normal):
    """Tilt a segment at the flat spot of a plane relation.

    A PerpendicularPlane is at its peak when the line lies in the plane, and a
    ParallelPlane is at its peak when the line stands square to it: in both
    cases the first derivative of the residual is zero, so the solve cannot see
    which way to turn.  The segment is turned five degrees about its middle, or
    about its pinned end: toward the normal for a square row, across the normal
    for a parallel one.  A line already at the answer is left alone, and a
    segment held at both ends cannot be turned.
    """
    moved = pts.copy()
    for constraint in constraints:
        kind = constraint.get("type")
        if kind not in ("PerpendicularPlane", "ParallelPlane"):
            continue
        parts = _plane_segment_parts(constraint)
        if parts is None:
            continue
        segment, circle = parts
        try:
            start, end = segs[segment]
            offset = moved[end] - moved[start]
        except (IndexError, TypeError, ValueError):
            continue
        span = float(np.linalg.norm(offset))
        if span < 1e-12:
            continue
        facing = _plane_normal(moved, (), circles, ("Circle", circle))
        if facing is None:
            continue
        unit = offset / span
        cosine = float(np.dot(unit, facing))
        if kind == "PerpendicularPlane":
            if abs(cosine) > 1e-9:
                continue  # the line already has a slope away from the plane
            axis = _cross(unit, facing)
        else:
            if abs(cosine) < 1.0 - 1e-9:
                continue  # the line already has a slope toward the plane
            axis = _cross(unit, normal)
            if float(np.linalg.norm(axis)) < 1e-12:
                axis = _cross(unit, np.array([1.0, 0.0, 0.0]))
            if float(np.linalg.norm(axis)) < 1e-12:
                axis = _cross(unit, np.array([0.0, 1.0, 0.0]))
        length = float(np.linalg.norm(axis))
        if length < 1e-12:
            continue
        _turn_about_middle(
            moved, segs, segment, axis / length, pinned, _BREAK_ANGLE
        )
    return moved


def _open_flat_perpendicular_joints(pts, segs, arcs, constraints, normal, pinned):
    """Turn one element where a PerpendicularJoint has no slope at all.

    The row holds the two tangents square, so their dot product is zero at the
    answer and at its peak - one line, or opposite lines - when the joint is
    smooth.  That peak has no slope for a Gauss-Newton step to follow, and a
    segment drawn along an arc's tangent there is the common case.  One element
    is turned five degrees about its own point at the joint: a segment moves its
    far end, an arc turns its other two points and keeps its shape.  The turn
    stays in the arc's plane where there is one, so the drawing does not tip out
    of the plane the user is working in.  An element that cannot turn because
    its points are pinned leaves the other one to move.
    """
    moved = pts.copy()
    for constraint in constraints:
        if constraint.get("type") != "PerpendicularJoint":
            continue
        pair = _tangent_pair(segs, arcs, constraints, constraint)
        if pair is None:
            continue
        first, second, corner_a, corner_b, kinds = pair
        direction_a = _tangent_direction(moved, first, kinds[0], corner_a)
        direction_b = _tangent_direction(moved, second, kinds[1], corner_b)
        if direction_a is None or direction_b is None:
            continue
        cosine = float(np.dot(_unit(direction_a), _unit(direction_b)))
        if abs(abs(cosine) - 1.0) > 1e-9:
            continue  # only a smooth joint has no slope to follow
        attempts = [
            (first, kinds[0], corner_a),
            (second, kinds[1], corner_b),
        ]
        if kinds[0] == "Arc" and kinds[1] == "Segment":
            # The segment is the element that should give way: an arc turned
            # away from its plane would move all three of its points.
            attempts.reverse()
        arc_normal = None
        for element, kind in ((first, kinds[0]), (second, kinds[1])):
            if kind != "Arc":
                continue
            facing = _arc_normal(moved, element)
            if facing is not None:
                arc_normal = facing
                break
        for element, kind, corner in attempts:
            direction = _tangent_direction(moved, element, kind, corner)
            if direction is None:
                continue
            if kind == "Arc":
                axis = _arc_normal(moved, element)
            else:
                axis = arc_normal
            if axis is None:
                axis = normal
            unit = _unit(direction)
            if abs(float(np.dot(axis, unit))) > 1.0 - 1e-9:
                # An axis along the element cannot turn it; take one across.
                axis = _cross(unit, np.array([1.0, 0.0, 0.0]))
                if float(np.linalg.norm(axis)) < 1e-9:
                    axis = _cross(unit, np.array([0.0, 1.0, 0.0]))
            axis = _unit(axis)
            if _turn_element(moved, element, corner, axis, pinned):
                break
    return moved


def _open_tangent_chains(pts, segs, arcs, constraints, pinned):
    """Turn each open chain of joint Tangents onto one smooth path.

    A chain of Tangent rows has many joints and no single pair to nudge.  The
    least-squares step would rather slide the joints than turn the elements, so
    it can crawl or stall.  Each open chain is walked from one end: every next
    element is turned about its joint until its tangent meets the previous
    element's tangent, and a Coincident joint is then slid back together.  The
    turn is rigid, so lengths, radii and shapes stay as they are.  A closed
    chain, a branch, a pinned element, or an element with no tangent there is
    left to the solve.
    """
    moved = pts.copy()
    nodes = {}
    edges = {}
    for constraint in constraints:
        if constraint.get("type") != "Tangent":
            continue
        if _tangent_remote_pair(constraint) is not None:
            continue
        pair = _tangent_pair(segs, arcs, constraints, constraint)
        if pair is None:
            continue
        first, second, corner_a, corner_b, kinds = pair
        entries = []
        for element, kind, corner in (
            (first, kinds[0], corner_a),
            (second, kinds[1], corner_b),
        ):
            if kind not in ("Segment", "Arc"):
                continue
            if kind == "Arc" and corner not in (element[0], element[2]):
                continue
            key = (kind, tuple(element))
            if key not in nodes:
                nodes[key] = {"element": element, "kind": kind}
                edges[key] = []
            entries.append((key, corner))
        if len(entries) == 2:
            (first_key, first_corner), (second_key, second_corner) = entries
            if first_key != second_key:
                edges[first_key].append(
                    (second_key, first_corner, second_corner)
                )
                edges[second_key].append(
                    (first_key, second_corner, first_corner)
                )

    def node_order(key):
        return (key[0], key[1])

    seen = set()
    for key in sorted(nodes, key=node_order):
        if key in seen:
            continue
        component = []
        stack = [key]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            component.append(current)
            for neighbour, _here, _there in edges[current]:
                if neighbour not in seen:
                    stack.append(neighbour)
        if len(component) < 2:
            continue
        if any(len(edges[node]) > 2 for node in component):
            continue
        ends = [node for node in component if len(edges[node]) == 1]
        if len(ends) != 2:
            continue
        start = min(ends, key=node_order)
        order = [(start, None, None)]
        current = start
        previous = None
        while True:
            options = [
                edge for edge in edges[current] if edge[0] != previous
            ]
            if not options:
                break
            neighbour, corner_here, corner_there = options[0]
            order.append((neighbour, corner_there, corner_here))
            previous, current = current, neighbour
        if len(order) != len(component):
            continue

        trial = moved.copy()
        aligned = True
        for slot in range(1, len(order)):
            previous_key = order[slot - 1][0]
            key, corner, previous_corner = order[slot]
            previous_entry = nodes[previous_key]
            entry = nodes[key]
            previous_direction = _tangent_direction(
                trial,
                previous_entry["element"],
                previous_entry["kind"],
                previous_corner,
            )
            element = entry["element"]
            if any(index in pinned for index in element if index != corner):
                aligned = False
                break
            if corner in pinned and previous_corner != corner:
                aligned = False
                break
            if previous_corner == corner:
                # The previous element turned about this shared point, so the
                # point moved.  Carry the next element with it before reading
                # its direction: otherwise the shared point would stretch the
                # next element instead of moving its whole shape.
                shift = trial[corner] - pts[corner]
                if float(np.linalg.norm(shift)) > 1e-12:
                    for index in element:
                        if index != corner:
                            trial[index] = trial[index] + shift
            direction = _tangent_direction(
                trial, element, entry["kind"], corner
            )
            if previous_direction is None or direction is None:
                aligned = False
                break
            previous_unit = _unit(previous_direction)
            unit = _unit(direction)
            if (
                previous_entry["kind"] == "Segment"
                and entry["kind"] == "Segment"
            ):
                target = -previous_unit
            elif float(np.dot(unit, previous_unit)) >= 0.0:
                target = previous_unit
            else:
                target = -previous_unit
            axis = _cross(unit, target)
            size = float(np.linalg.norm(axis))
            angle = 0.0
            if size >= 1e-12:
                axis = axis / size
                angle = math.acos(
                    max(-1.0, min(1.0, float(np.dot(unit, target))))
                )
            if angle >= 1e-12:
                anchor = trial[corner]
                for index in element:
                    if index == corner:
                        continue
                    trial[index] = anchor + _turned(
                        trial[index] - anchor, axis, angle
                    )
            if previous_corner != corner:
                offset = trial[previous_corner] - trial[corner]
                for index in element:
                    trial[index] = trial[index] + offset
        if aligned:
            moved = trial
    return moved


def _open_flat_tangents(pts, segs, arcs, constraints, normal, pinned):
    """Turn one element a little where a Tangent has no slope at all.

    A Tangent holds the two elements' directions on one line, so it is at its
    furthest from zero exactly when those directions are square: a segment
    aimed straight at an arc's centre, two segments meeting at right angles, two
    arcs meeting at right angles.  A Gauss-Newton step has nothing to follow
    there, so one element is turned five degrees about the point the joint uses
    on it - the same decisive turn a Parallel at right angles gets - and an
    element whose other points are pinned is left alone while the other one
    turns.  A pair already in one line is the answer, not a stationary spot, and
    is not turned.
    """
    moved = pts.copy()
    for constraint in constraints:
        if constraint.get("type") != "Tangent":
            continue
        pair = _tangent_pair(segs, arcs, constraints, constraint)
        if pair is None:
            continue
        first, second, corner_a, corner_b, kinds = pair
        direction_a = _tangent_direction(moved, first, kinds[0], corner_a)
        direction_b = _tangent_direction(moved, second, kinds[1], corner_b)
        if direction_a is None or direction_b is None:
            continue
        cosine = float(np.dot(_unit(direction_a), _unit(direction_b)))
        if kinds == ["Segment", "Segment"]:
            # The straight joint is the answer and has a slope to follow.  The
            # flat spot is the folded pair, which is the furthest from it.
            if cosine < 1.0 - 1e-9:
                continue
        elif abs(cosine) > 1e-9:
            continue  # only a square pair has no slope to follow
        axis = _cross(direction_a, direction_b)
        if float(np.linalg.norm(axis)) < 1e-9 * max(
            1.0, float(np.linalg.norm(direction_a)) * float(np.linalg.norm(direction_b))
        ):
            # Exactly square: any axis across the first element will do.
            axis = _cross(direction_a, normal)
            if float(np.linalg.norm(axis)) < 1e-12:
                axis = _cross(direction_a, np.array([1.0, 0.0, 0.0]))
            if float(np.linalg.norm(axis)) < 1e-12:
                axis = _cross(direction_a, np.array([0.0, 1.0, 0.0]))
        axis = _unit(axis)
        for points, corner in ((first, corner_a), (second, corner_b)):
            if _turn_element(moved, points, corner, axis, pinned):
                break
    return moved


def _open_remote_tangents(pts, segs, arcs, circles, constraints, pinned):
    """Move a circle Tangent off a flat spot with no slope to follow.

    A line through the centre of a circle is tangent nowhere, and the distance
    row has a kink there: a central difference sees the same value on both
    sides.  The line is moved one hundredth of the radius to one side, inside
    the circle's plane, so the solve can follow the distance out to the radius.
    Two round elements with the same centre have the same kink; one of them is
    moved a little across the other's plane.  A pinned element is left alone,
    and a pair that is not at its flat spot is not touched.
    """
    moved = pts.copy()
    for constraint in constraints:
        if constraint.get("type") != "Tangent":
            continue
        pair = _tangent_remote_pair(constraint)
        if pair is None:
            continue
        segment = next(
            (number for kind, number in pair if kind == "Segment"), None
        )
        if segment is not None:
            circle = next(
                (number for kind, number in pair if kind == "Circle"), None
            )
            if circle is None:
                continue
            if not (0 <= segment < len(segs) and 0 <= circle < len(circles)):
                continue
            shape = _circle_shape(moved, circles[circle])
            if shape is None:
                continue
            start, end = segs[segment]
            direction = moved[end] - moved[start]
            span = float(np.linalg.norm(direction))
            if span < 1e-12:
                continue
            unit = direction / span
            centre, normal, radius = shape
            distance = float(np.linalg.norm(_cross(moved[start] - centre, unit)))
            if distance > 1e-6 * max(1.0, radius):
                continue
            side = _cross(normal, unit)
            if float(np.linalg.norm(side)) < 1e-9:
                side = _cross(unit, np.array([1.0, 0.0, 0.0]))
            if float(np.linalg.norm(side)) < 1e-9:
                side = _cross(unit, np.array([0.0, 1.0, 0.0]))
            if float(np.linalg.norm(side)) < 1e-12:
                continue
            shift = side / float(np.linalg.norm(side))
            shift = shift * (0.01 * max(1.0, float(radius)))
            if start not in pinned and end not in pinned:
                moved[start] = moved[start] + shift
                moved[end] = moved[end] + shift
                continue
            circle_points = list(circles[circle][:2])
            if any(index in pinned for index in circle_points):
                continue
            for index in circle_points:
                moved[index] = moved[index] + shift
        first_shape, first_resolves = _round_shape(moved, arcs, circles, pair[0])
        second_shape, second_resolves = _round_shape(moved, arcs, circles, pair[1])
        if not (first_resolves and second_resolves):
            continue
        if first_shape is None or second_shape is None:
            continue
        centre_a, normal_a, radius_a = first_shape
        centre_b, _normal_b, radius_b = second_shape
        distance = float(np.linalg.norm(centre_b - centre_a))
        if distance > 1e-6 * max(1.0, radius_a, radius_b):
            continue
        internal = str(constraint.get("mode") or "").strip().lower() == "internal"
        target = abs(radius_a - radius_b) if internal else radius_a + radius_b
        if target <= 1e-12:
            continue
        for element, normal in ((pair[1], normal_a), (pair[0], _normal_b)):
            kind, number = element
            if kind == "Arc":
                if not 0 <= number < len(arcs):
                    continue
                points = list(arcs[number])
            else:
                if not 0 <= number < len(circles):
                    continue
                points = list(circles[number][:2])
            if any(index in pinned for index in points):
                continue
            axis = _cross(normal, np.array([1.0, 0.0, 0.0]))
            if float(np.linalg.norm(axis)) < 1e-9:
                axis = _cross(normal, np.array([0.0, 1.0, 0.0]))
            if float(np.linalg.norm(axis)) < 1e-12:
                continue
            shift = axis / float(np.linalg.norm(axis))
            shift = shift * (0.01 * max(1.0, radius_a, radius_b))
            for index in points:
                moved[index] = moved[index] + shift
            break
    return moved


def locked_points(constraints):
    """Indices of every point a Lock constraint pins in place.

    Core uses this too, so "which points are pinned" is answered in one place.
    """
    pinned = set()
    for constraint in constraints:
        if constraint.get("type") != "Lock":
            continue
        # Every reference is pinned: a Lock over a segment's two ends holds
        # both, so neither can be pulled away by a turn or a drag.  A Lock the
        # solver would skip as malformed pins nothing, so it is not counted.
        refs = list(constraint.get("refs") or [])
        try:
            values = list(constraint.get("value") or [])
        except TypeError:
            continue
        if len(values) < 3 * len(refs):
            continue
        for ref in refs:
            try:
                index = int(ref)
            except (TypeError, ValueError):
                continue
            if index >= 0:
                pinned.add(index)
    return pinned


def _keep_length(pts, moved, start, end, pinned):
    """Scale one segment back to its length in *pts*, keeping its direction.

    The step turned the segment; this turns it back into a pure turn, so the
    line does not grow.  It is scaled about its middle, or about a pinned end,
    and a segment with both ends held, or a stale segment entry, is left alone.
    """
    if start in pinned and end in pinned:
        return
    try:
        original = pts[end] - pts[start]
        moved_start = moved[start]
        moved_end = moved[end]
    except (IndexError, TypeError):
        return
    if start in pinned or end in pinned:
        anchor, tip = (start, end) if start in pinned else (end, start)
        radius = float(np.linalg.norm(original))
        offset = moved[tip] - moved[anchor]
        span = float(np.linalg.norm(offset))
        if radius < 1e-12 or span < 1e-12:
            return
        moved[tip] = moved[anchor] + offset * (radius / span)
        return
    middle = 0.5 * (moved_start + moved_end)
    radius = 0.5 * float(np.linalg.norm(original))
    for tip in (start, end):
        offset = moved[tip] - middle
        span = float(np.linalg.norm(offset))
        if radius < 1e-12 or span < 1e-12:
            continue
        moved[tip] = middle + offset * (radius / span)


def _turn_not_stretch(pts, candidate, segs, constraints, pinned=(), arcs=()):
    """*candidate*, with each constrained arm turned, not stretched.

    A Gauss-Newton step on an angle residual is a chord, so it also changes the
    radius of the arm it turns: a 60 degree turn of a free arm would leave it
    about 50% longer.  Here the directions the step produced are kept and every
    arm an Angle, Parallel, Perpendicular or Collinear constraint names is
    scaled back to the length it has in *pts*, which turns the geometry instead
    of resizing it.  A PerpendicularPlane's or ParallelPlane's segment is held
    the same way,
    unless a Distance dimensions it: the line turns to the plane and keeps its
    length.  Two lines that do not meet are held to their length the same way,
    each about
    its own middle.  A Tangent is held the same way: each of its segments keeps
    its length, so a smooth joint is made by turning the elements rather than
    growing them, and the group's first joint is put back where it was, so the
    chain does not slide away as a whole.  An arm whose far end is
    pinned by a Lock is left alone, so the other arm turns instead of dragging
    the pinned point, and an arm a Distance dimensions is left to the Distance,
    so its partner still turns in place.  The caller keeps the plain step when
    keeping the arms makes other constraints worse.
    """
    moved = candidate.reshape(-1, 3).copy()
    dimensioned = set()
    for constraint in constraints:
        if constraint.get("type") != "Distance":
            continue
        try:
            refs = list(constraint.get("refs") or [])
            dimensioned.add(frozenset((int(refs[0]), int(refs[1]))))
        except (IndexError, TypeError, ValueError):
            continue
    # A tangent chain names the same segment in two joints.  Scaling each
    # segment once about one end is not enough: moving that end changes the
    # direction of the next segment, so the solve would trade the turn for a
    # stretch.  Walk each connected group from an end instead, and put every
    # segment back on the direction the step gave it.  The joint with the
    # previous segment is the anchor, so the next segment starts from the place
    # the previous one left it.
    tangent_nodes = {}
    tangent_edges = {}
    for constraint in constraints:
        if constraint.get("type") not in ("Tangent", "PerpendicularJoint"):
            continue
        pair = _tangent_pair(segs, arcs, constraints, constraint)
        if pair is None:
            continue
        first, second, corner_a, corner_b, kinds = pair
        entries = []
        for element, kind, corner in (
            (first, kinds[0], corner_a),
            (second, kinds[1], corner_b),
        ):
            if kind != "Segment":
                continue
            tips = [index for index in element if index != corner]
            if not tips:
                continue
            tip = tips[0]
            key = frozenset(element)
            if key not in tangent_nodes:
                try:
                    direction = moved[tip] - moved[corner]
                    span = float(np.linalg.norm(direction))
                    length = float(np.linalg.norm(pts[tip] - pts[corner]))
                except (IndexError, TypeError):
                    continue
                if span < 1e-12 or length < 1e-12:
                    continue
                tangent_nodes[key] = {
                    "element": element,
                    "default_corner": corner,
                    "direction": direction / span,
                    "length": length,
                }
                tangent_edges[key] = []
            entries.append((key, corner))
        if len(entries) == 2:
            (first_key, first_corner), (second_key, second_corner) = entries
            if first_key != second_key:
                tangent_edges[first_key].append((second_key, first_corner))
                tangent_edges[second_key].append((first_key, second_corner))

    def node_order(key):
        return tuple(sorted(key))

    seen = set()
    for key in sorted(tangent_nodes, key=node_order):
        if key in seen:
            continue
        component = []
        stack = [key]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            component.append(current)
            for neighbour, _corner in tangent_edges[current]:
                if neighbour not in seen:
                    stack.append(neighbour)
        starts = [
            node for node in component if len(tangent_edges[node]) <= 1
        ]
        start = min(starts or component, key=node_order)
        order = []
        visited = set()
        current = start
        previous = None
        anchor = None
        while current not in visited:
            visited.add(current)
            order.append((current, anchor))
            options = [
                (neighbour, corner)
                for neighbour, corner in tangent_edges[current]
                if neighbour != previous
            ]
            if not options:
                break
            neighbour, _corner = min(
                options, key=lambda item: node_order(item[0])
            )
            anchor = next(
                corner
                for other, corner in tangent_edges[neighbour]
                if other == current
            )
            previous, current = current, neighbour
        for node in component:
            if node not in visited:
                order.append((node, None))
        for node, anchor_corner in order:
            entry = tangent_nodes[node]
            corner = (
                anchor_corner
                if anchor_corner is not None
                else entry["default_corner"]
            )
            tips = [index for index in entry["element"] if index != corner]
            if not tips:
                continue
            tip = tips[0]
            if tip in pinned or frozenset((corner, tip)) in dimensioned:
                continue
            moved[tip] = moved[corner] + entry["direction"] * entry["length"]
    _hold_tangent_joints(pts, moved, segs, arcs, constraints, pinned)
    for constraint in constraints:
        if constraint.get("type") not in ("PerpendicularPlane", "ParallelPlane"):
            continue
        parts = _plane_segment_parts(constraint)
        if parts is None:
            continue
        segment, _circle = parts
        try:
            start, end = segs[segment]
        except (IndexError, TypeError):
            continue
        if frozenset((start, end)) not in dimensioned:
            _keep_length(pts, moved, start, end, pinned)
    for constraint in constraints:
        if constraint.get("type") not in (
            "Angle",
            "Parallel",
            "Perpendicular",
            "Collinear",
        ):
            continue
        try:
            refs = list(constraint.get("refs") or [])
            arms = _arms(segs, refs)
        except (IndexError, TypeError):
            continue
        if arms is None:
            try:
                start_a, end_a = segs[refs[0]]
                start_b, end_b = segs[refs[1]]
            except (IndexError, TypeError, ValueError):
                continue
            if frozenset((start_a, end_a)) not in dimensioned:
                _keep_length(pts, moved, start_a, end_a, pinned)
            if frozenset((start_b, end_b)) not in dimensioned:
                _keep_length(pts, moved, start_b, end_b, pinned)
            continue
        corner, far_a, far_b = arms
        for far in (far_a, far_b):
            if far in pinned or frozenset((corner, far)) in dimensioned:
                continue
            try:
                radius = float(np.linalg.norm(pts[far] - pts[corner]))
                offset = moved[far] - moved[corner]
            except (IndexError, TypeError):
                continue
            span = float(np.linalg.norm(offset))
            if radius < 1e-12 or span < 1e-12:
                continue
            moved[far] = moved[corner] + offset * (radius / span)
    return moved.ravel()


def _solve_scale(pts, constraints, origin=None):
    """A length all the movement of a solve should stay within reach of.

    The sketch's own extent, how far its points are from the world origin, and
    the lengths its constraints ask for - added up, since ten segments each
    dimensioned 100 reach a thousand units between them - so a Distance of 1000
    can legitimately move a ten-unit sketch a thousand units, and a point at
    (10, 20, 30) can be pulled back to a sketch origin at (4, 5, 6), while
    nothing in that sketch has reason to move it a million.
    """
    reach = 0.0
    if pts.size:
        reach = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0)))
        reach = max(reach, float(np.linalg.norm(pts, axis=1).max()))
    if origin is not None:
        reach = max(reach, float(np.linalg.norm(np.asarray(origin, dtype=float))))
    asked = 0.0
    for constraint in constraints:
        kind = constraint.get("type")
        try:
            value = constraint.get("value")
            if (
                kind == "Distance"
                or kind in PLANE_DISTANCE
                or kind in SIZE_CONSTRAINTS
            ):
                # A size is a length the solve may have to reach, so the reach
                # it is allowed to move grows with it.
                asked += abs(float(value))
            elif kind == "Lock":
                reach = max(
                    [reach] + [abs(float(entry)) for entry in value or []]
                )
        except (TypeError, ValueError):
            continue
    return max(reach, asked, 1.0)



def _free_circle_normals(constraints, circles):
    """The circles whose plane the solve may turn, as ``index -> x offset``.

    A Tangent between two round elements holds them in one plane, and that
    plane is not fixed: the pair is free to pitch and roll as a whole, which is
    what dragging a circle's points does.  A circle such a row names therefore
    has its normal solved, and the row's cross product keeps the two normals
    together.  Every other circle keeps the plane it was drawn in.  A circle an
    angle row names keeps its plane as well, because that row already says which
    way it faces; if the angle cannot hold together with the tangency, the solve
    says so rather than quietly dropping one.
    """
    held = set()
    for constraint in constraints:
        if constraint.get("type") in NORMAL_CONSTRAINTS:
            kinds = constraint.get("kinds") or []
            refs = constraint.get("refs") or []
            for index, kind in zip(refs, kinds):
                if kind == "Circle":
                    held.add(int(index))
    free = {}
    for constraint in constraints:
        if constraint.get("type") != "RigidGroup":
            continue
        for normal_row in constraint.get("normals") or []:
            try:
                number = int(normal_row.get("circle"))
            except (AttributeError, TypeError, ValueError):
                continue
            if 0 <= number < len(circles) and number not in free:
                free[number] = 3 * len(free)
    for constraint in constraints:
        if constraint.get("type") != "Tangent":
            continue
        pair = _tangent_remote_pair(constraint)
        if pair is None or not all(kind in ("Circle", "Arc") for kind, _ in pair):
            continue
        for kind, number in pair:
            if (
                kind != "Circle"
                or number in held
                or not 0 <= number < len(circles)
            ):
                continue
            if number not in free:
                free[number] = 3 * len(free)
    return free


def _state_points(x, point_count):
    """The point array at the start of the solver's state vector."""
    return np.asarray(x, dtype=float)[: 3 * point_count].reshape(-1, 3)


def _state_circles(x, point_count, circles, free):
    """The circle rows at the current state, with free normals read from *x*.

    A free normal is kept as three raw components and normalised here, so the
    length is never a degree of freedom: the directions across the unit sphere
    are the only ones the Jacobian can see, and the least-norm step leaves the
    radial component where it was.
    """
    points = _state_points(x, point_count)
    rows = []
    for number, entry in enumerate(circles):
        centre, rim, facing = entry
        offset = free.get(number)
        if offset is not None:
            start = 3 * point_count + offset
            raw = np.asarray(x[start : start + 3], dtype=float)
            length = float(np.linalg.norm(raw))
            if length < 1e-12:
                facing = np.array([0.0, 0.0, 1.0])
            else:
                facing = raw / length
        rows.append((centre, rim, facing))
    return points, rows


def _evaluate(x, point_count, segs, constraints, origin, normal, arcs, circles, free):
    """Residuals of a solver state that may hold normal variables after the points."""
    points, circle_rows = _state_circles(x, point_count, circles, free)
    return _residuals(
        points, segs, constraints, origin, normal, arcs, circle_rows
    )


def _rigid_group_analytic_block(x, point_count, constraint):
    """Analytic Jacobian block of a rigid group without circle normals.

    The frame rows only measure anchor lengths and angles, and every member row
    is linear in its own point and the anchor points.  Building the block from
    those formulas avoids the repeated full-group evaluations a numeric
    Jacobian would do.  ``None`` leaves the numeric path for a group with
    circle normal rows or an unexpected shape.
    """
    try:
        dimension = int(constraint.get("dimension", -1))
        anchors = [int(index) for index in constraint.get("anchors") or []]
        frame = [float(value) for value in constraint.get("frame") or []]
    except (TypeError, ValueError):
        return None
    if constraint.get("normals"):
        return None
    if not anchors or any(not 0 <= index < point_count for index in anchors):
        return None
    if dimension == 0:
        if len(anchors) < 1:
            return None
    elif dimension == 1:
        if len(anchors) < 2 or len(frame) < 1:
            return None
    elif dimension == 2:
        if len(anchors) < 3 or len(frame) < 3:
            return None
    elif dimension == 3:
        if len(anchors) < 4 or len(frame) < 6:
            return None
    else:
        return None

    def unit_and_length(vector):
        length = float(np.linalg.norm(vector))
        if length < 1e-12:
            return None, length
        return vector / length, length

    def add_gradient(block, row, point, gradient):
        if not 0 <= point < point_count:
            return
        column = 3 * point
        block[row, column : column + 3] += gradient

    def start_block(rows):
        return np.zeros((rows, x.size), dtype=float)

    def member_data():
        indices = []
        coefficients = []
        for member in constraint.get("members") or []:
            try:
                index = int(member[0])
            except (IndexError, TypeError, ValueError):
                return None, None
            if not 0 <= index < point_count:
                continue
            raw = list(member[1] or [])
            row = []
            for depth in range(3):
                try:
                    row.append(float(raw[depth]) if len(raw) > depth else 0.0)
                except (TypeError, ValueError):
                    return None, None
            indices.append(index)
            coefficients.append(row)
        return indices, np.asarray(coefficients, dtype=float)

    try:
        indices, coefficients = member_data()
        if indices is None:
            return None
        member_count = len(indices)
        origin_index = anchors[0]
        if dimension == 0:
            block = start_block(3 * member_count)
            cursor = 0
            for index in indices:
                for axis in range(3):
                    block[cursor + axis, 3 * index + axis] += 1.0
                    block[cursor + axis, 3 * origin_index + axis] -= 1.0
                cursor += 3
            return block

        if dimension == 1:
            u = x[3 * anchors[1] : 3 * anchors[1] + 3] - x[
                3 * origin_index : 3 * origin_index + 3
            ]
            unit_u, length_u = unit_and_length(u)
            if unit_u is None:
                return None
            block = start_block(1 + 3 * member_count)
            add_gradient(block, 0, anchors[1], unit_u)
            add_gradient(block, 0, origin_index, -unit_u)
            cursor = 1
            for slot, index in enumerate(indices):
                alpha = coefficients[slot, 0]
                for axis in range(3):
                    block[cursor + axis, 3 * index + axis] += 1.0
                    block[cursor + axis, 3 * anchors[1] + axis] -= alpha
                    block[cursor + axis, 3 * origin_index + axis] -= 1.0 - alpha
                cursor += 3
            return block

        if dimension == 2:
            origin = x[3 * origin_index : 3 * origin_index + 3]
            u = x[3 * anchors[1] : 3 * anchors[1] + 3] - origin
            v = x[3 * anchors[2] : 3 * anchors[2] + 3] - origin
            unit_u, length_u = unit_and_length(u)
            unit_v, length_v = unit_and_length(v)
            if unit_u is None or unit_v is None:
                return None
            block = start_block(3 + 3 * member_count)
            cosine = float(np.dot(u, v) / (length_u * length_v))
            # Row 0: |u|.
            add_gradient(block, 0, anchors[1], unit_u)
            add_gradient(block, 0, origin_index, -unit_u)
            # Row 1: |v|.
            add_gradient(block, 1, anchors[2], unit_v)
            add_gradient(block, 1, origin_index, -unit_v)
            # Row 2: cos(angle between u and v).
            grad_u = unit_v / length_u - cosine * unit_u / length_u
            grad_v = unit_u / length_v - cosine * unit_v / length_v
            add_gradient(block, 2, anchors[1], grad_u)
            add_gradient(block, 2, anchors[2], grad_v)
            add_gradient(block, 2, origin_index, -(grad_u + grad_v))
            cursor = 3
            for slot, index in enumerate(indices):
                alpha = coefficients[slot, 0]
                beta = coefficients[slot, 1]
                for axis in range(3):
                    block[cursor + axis, 3 * index + axis] += 1.0
                    block[cursor + axis, 3 * anchors[1] + axis] -= alpha
                    block[cursor + axis, 3 * anchors[2] + axis] -= beta
                    block[cursor + axis, 3 * origin_index + axis] -= (
                        1.0 - alpha - beta
                    )
                cursor += 3
            return block

        origin = x[3 * origin_index : 3 * origin_index + 3]
        u = x[3 * anchors[1] : 3 * anchors[1] + 3] - origin
        v = x[3 * anchors[2] : 3 * anchors[2] + 3] - origin
        w = x[3 * anchors[3] : 3 * anchors[3] + 3] - origin
        unit_u, length_u = unit_and_length(u)
        unit_v, length_v = unit_and_length(v)
        unit_w, length_w = unit_and_length(w)
        if unit_u is None or unit_v is None or unit_w is None:
            return None
        block = start_block(6 + 3 * member_count)
        add_gradient(block, 0, anchors[1], unit_u)
        add_gradient(block, 0, origin_index, -unit_u)
        add_gradient(block, 1, anchors[2], unit_v)
        add_gradient(block, 1, origin_index, -unit_v)
        add_gradient(block, 2, anchors[3], unit_w)
        add_gradient(block, 2, origin_index, -unit_w)

        def cosine_gradients(
            first, second, unit_first, unit_second, length_first, length_second
        ):
            value = float(np.dot(first, second) / (length_first * length_second))
            grad_first = unit_second / length_first - value * unit_first / length_first
            grad_second = unit_first / length_second - value * unit_second / length_second
            return grad_first, grad_second

        grad_u, grad_v = cosine_gradients(
            u, v, unit_u, unit_v, length_u, length_v
        )
        add_gradient(block, 3, anchors[1], grad_u)
        add_gradient(block, 3, anchors[2], grad_v)
        add_gradient(block, 3, origin_index, -(grad_u + grad_v))
        grad_u, grad_w = cosine_gradients(
            u, w, unit_u, unit_w, length_u, length_w
        )
        add_gradient(block, 4, anchors[1], grad_u)
        add_gradient(block, 4, anchors[3], grad_w)
        add_gradient(block, 4, origin_index, -(grad_u + grad_w))
        grad_v, grad_w = cosine_gradients(
            v, w, unit_v, unit_w, length_v, length_w
        )
        add_gradient(block, 5, anchors[2], grad_v)
        add_gradient(block, 5, anchors[3], grad_w)
        add_gradient(block, 5, origin_index, -(grad_v + grad_w))
        cursor = 6
        for slot, index in enumerate(indices):
            alpha = coefficients[slot, 0]
            beta = coefficients[slot, 1]
            gamma = coefficients[slot, 2]
            for axis in range(3):
                block[cursor + axis, 3 * index + axis] += 1.0
                block[cursor + axis, 3 * anchors[1] + axis] -= alpha
                block[cursor + axis, 3 * anchors[2] + axis] -= beta
                block[cursor + axis, 3 * anchors[3] + axis] -= gamma
                block[cursor + axis, 3 * origin_index + axis] -= (
                    1.0 - alpha - beta - gamma
                )
            cursor += 3
        return block
    except (IndexError, TypeError, ValueError):
        return None


def _rigid_group_jacobian_rows(
    x, point_count, arcs, circles, free, constraint
):
    """The Jacobian rows of one rigid-group constraint, or ``None``.

    A rigid group's member rows are linear in their own member point, and its
    frame and normal rows depend only on its handful of anchor points and free
    circle normals.  Building this block with those few finite differences and
    an identity block for every member avoids re-evaluating the whole group for
    every coordinate of the sketch, which is what made dragging a large group
    slow.  ``None`` leaves the general finite-difference path to handle a row
    that cannot be read this way.
    """
    free = free or {}
    size = x.size
    analytic = _rigid_group_analytic_block(x, point_count, constraint)
    if analytic is not None:
        return analytic
    try:
        dimension = int(constraint.get("dimension", -1))
        anchors = [int(index) for index in constraint.get("anchors") or []]
    except (TypeError, ValueError):
        return None
    frame_rows = {0: 0, 1: 1, 2: 3, 3: 6}.get(dimension)
    if frame_rows is None:
        return None
    if not anchors or any(not 0 <= index < point_count for index in anchors):
        return None
    points, circle_rows = _state_circles(x, point_count, circles, free)

    def as_vector(rows):
        if not rows:
            return np.zeros(0, dtype=float)
        return np.concatenate(
            [np.atleast_1d(np.asarray(row, dtype=float)) for row in rows]
        )

    base_rows = _rigid_group_rows(points, arcs, circle_rows, constraint)
    if not base_rows:
        return None
    base = as_vector(base_rows)
    rows = base.size
    block = np.zeros((rows, size), dtype=float)

    # Anchor lengths, angles and member offsets depend on the anchor points
    # only: at most four points, so twelve variables, not the whole group.
    try:
        for point in sorted(set(anchors)):
            for axis in range(3):
                column = 3 * point + axis
                step = _EPSILON * max(1.0, abs(float(x[column])))
                forward = points.copy()
                forward[point, axis] += step
                backward = points.copy()
                backward[point, axis] -= step
                plus_rows = _rigid_group_rows(
                    forward, arcs, circle_rows, constraint
                )
                minus_rows = _rigid_group_rows(
                    backward, arcs, circle_rows, constraint
                )
                if len(plus_rows) != len(base_rows) or len(minus_rows) != len(base_rows):
                    return None
                plus = as_vector(plus_rows)
                minus = as_vector(minus_rows)
                if plus.size != rows or minus.size != rows:
                    return None
                block[:, column] += (plus - minus) / (2.0 * step)
    except (IndexError, TypeError, ValueError):
        return None

    # A circle whose normal the solve may turn adds variables after the point
    # coordinates.  The group's normal rows depend on those three components
    # through the normalised facing the state already uses.
    normal_circles = set()
    for normal_row in constraint.get("normals") or []:
        try:
            circle_index = int(normal_row.get("circle"))
        except (AttributeError, TypeError, ValueError):
            continue
        if circle_index in free:
            normal_circles.add(circle_index)
    for circle_index in sorted(normal_circles):
        offset = 3 * point_count + int(free[circle_index])
        for component in range(3):
            column = offset + component
            if column >= size:
                return None
            step = _EPSILON * max(1.0, abs(float(x[column])))
            forward = x.copy()
            forward[column] += step
            backward = x.copy()
            backward[column] -= step
            plus_points, plus_circles = _state_circles(
                forward, point_count, circles, free
            )
            minus_points, minus_circles = _state_circles(
                backward, point_count, circles, free
            )
            plus_rows = _rigid_group_rows(
                plus_points, arcs, plus_circles, constraint
            )
            minus_rows = _rigid_group_rows(
                minus_points, arcs, minus_circles, constraint
            )
            if len(plus_rows) != len(base_rows) or len(minus_rows) != len(base_rows):
                return None
            plus = as_vector(plus_rows)
            minus = as_vector(minus_rows)
            if plus.size != rows or minus.size != rows:
                return None
            block[:, column] += (plus - minus) / (2.0 * step)

    # Every member's three offset rows contain its own coordinates with an
    # identity block; the anchor differences already added the anchor terms.
    cursor = frame_rows
    for member in constraint.get("members") or []:
        try:
            index = int(member[0])
        except (IndexError, TypeError, ValueError):
            return None
        if not 0 <= index < point_count:
            continue
        if cursor + 3 > rows:
            return None
        for axis in range(3):
            block[cursor + axis, 3 * index + axis] += 1.0
        cursor += 3
    return block


def _constraint_dependency_points(constraint, segs, arcs, circles, point_count):
    """The points a constraint's residuals can depend on.

    Every integer in the constraint is treated as a possible reference, which
    over-approximates point, segment, arc and circle references safely: a few
    extra points only make the finite difference do a little more work, while
    missing one would give a wrong Jacobian.  The ``value`` and vector fields
    are numbers, not references, and are skipped so a large dimension does not
    add unrelated points.
    """
    points = set()

    def add_point(raw):
        try:
            point = int(raw)
        except (TypeError, ValueError, OverflowError):
            return
        if 0 <= point < point_count:
            points.add(point)

    def add_reference(raw):
        try:
            reference = int(raw)
        except (TypeError, ValueError, OverflowError):
            return
        if 0 <= reference < point_count:
            points.add(reference)
        if 0 <= reference < len(segs):
            try:
                start, end = segs[reference]
            except (TypeError, ValueError):
                pass
            else:
                add_point(start)
                add_point(end)
        if 0 <= reference < len(arcs):
            try:
                arc_points = arcs[reference]
            except (TypeError, IndexError):
                arc_points = ()
            for point in arc_points:
                add_point(point)
        if 0 <= reference < len(circles):
            try:
                centre, rim = circles[reference][:2]
            except (TypeError, ValueError, IndexError):
                pass
            else:
                add_point(centre)
                add_point(rim)

    def scan(value, key=None):
        if key in ("value", "normal", "reference"):
            return
        if isinstance(key, str) and key.startswith("_"):
            return
        if isinstance(value, bool) or value is None or isinstance(value, str):
            return
        if isinstance(value, (int, np.integer)):
            add_reference(int(value))
            return
        if isinstance(value, (float, np.floating)):
            number = float(value)
            if math.isfinite(number) and number.is_integer():
                add_reference(int(number))
            return
        if isinstance(value, dict):
            for child_key, child in value.items():
                scan(child, child_key)
            return
        if isinstance(value, (list, tuple, set)):
            for child in value:
                scan(child)

    scan(constraint)
    return points


def _finite_difference_columns(
    x,
    size,
    point_count,
    segs,
    constraints,
    origin,
    normal,
    arcs,
    circles,
    free,
    base_size,
    owners=None,
    pinned=None,
    one_sided=False,
    base_rows=None,
):
    """Difference columns of *constraints* for the variables they touch.

    A perturbed point only reaches the constraints that name it, so each
    column evaluates just those rows and puts them back in their place in the
    full residual.  Pinned points are skipped: their Lock rows stay the exact
    identity and only free coordinates move, which keeps the allowed motions
    the same at a small part of the cost.
    """
    if not constraints or base_size == 0:
        return np.zeros((base_size, size), dtype=float)
    if owners is None or base_rows is None:
        base_rows, owners = _evaluate(
            x,
            point_count,
            segs,
            constraints,
            origin,
            normal,
            arcs,
            circles,
            free,
        )
    pinned = set(int(point) for point in (pinned or ()))
    point_constraints = {}
    for index, constraint in enumerate(constraints):
        if not isinstance(constraint, dict):
            continue
        for point in _constraint_dependency_points(
            constraint, segs, arcs, circles, point_count
        ):
            point_constraints.setdefault(int(point), []).append(index)
    variables = set()
    for point in point_constraints:
        if point in pinned:
            continue
        variables.update((3 * point, 3 * point + 1, 3 * point + 2))
    # A free circle normal lives after the point coordinates and can move a
    # Tangent row; there are only a few of them, so keep them all.
    if size > 3 * point_count:
        variables.update(range(3 * point_count, size))
    if not variables:
        jacobian = np.zeros((base_size, size), dtype=float)
    else:
        jacobian = np.zeros((base_size, size), dtype=float)
        owner_rows = {}
        for row, owner in enumerate(owners):
            owner_rows.setdefault(int(owner), []).append(row)
        coincident = {
            index
            for index, constraint in enumerate(constraints)
            if isinstance(constraint, dict)
            and constraint.get("type") == "Coincident"
        }
        all_indices = list(range(len(constraints)))
        for variable in sorted(variables):
            step = _EPSILON * max(1.0, abs(float(x[variable])))
            forward = x.copy()
            forward[variable] += step
            if not one_sided:
                backward = x.copy()
                backward[variable] -= step
            if variable < 3 * point_count:
                point = variable // 3
                dependency = point_constraints.get(point, [])
                if not dependency:
                    continue
                if coincident and any(
                    isinstance(constraints[index], dict)
                    and constraints[index].get("type")
                    in ("Tangent", "PerpendicularJoint")
                    for index in dependency
                ):
                    dependency = sorted(set(dependency) | coincident)
            else:
                dependency = all_indices
            if len(dependency) == len(constraints):
                plus, _ = _evaluate(
                    forward,
                    point_count,
                    segs,
                    constraints,
                    origin,
                    normal,
                    arcs,
                    circles,
                    free,
                )
                if plus.size != base_size:
                    continue
                if one_sided:
                    jacobian[:, variable] = (plus - base_rows) / step
                    continue
                minus, _ = _evaluate(
                    backward,
                    point_count,
                    segs,
                    constraints,
                    origin,
                    normal,
                    arcs,
                    circles,
                    free,
                )
                if minus.size != base_size:
                    continue
                jacobian[:, variable] = (plus - minus) / (2.0 * step)
                continue
            subset = [constraints[index] for index in dependency]
            plus_rows, plus_owners = _evaluate(
                forward,
                point_count,
                segs,
                subset,
                origin,
                normal,
                arcs,
                circles,
                free,
            )
            plus_groups = {}
            for row, owner in enumerate(plus_owners):
                plus_groups.setdefault(int(owner), []).append(row)
            minus_rows = None
            minus_groups = {}
            if not one_sided:
                minus_rows, minus_owners = _evaluate(
                    backward,
                    point_count,
                    segs,
                    subset,
                    origin,
                    normal,
                    arcs,
                    circles,
                    free,
                )
                for row, owner in enumerate(minus_owners):
                    minus_groups.setdefault(int(owner), []).append(row)
            valid = True
            for local_index, original in enumerate(dependency):
                target_rows = owner_rows.get(original, [])
                plus_local = plus_groups.get(local_index, [])
                if len(target_rows) != len(plus_local):
                    valid = False
                    break
                if not one_sided and len(target_rows) != len(
                    minus_groups.get(local_index, [])
                ):
                    valid = False
                    break
            if not valid:
                continue
            for local_index, original in enumerate(dependency):
                target_rows = owner_rows.get(original, [])
                if not target_rows:
                    continue
                plus_local = plus_groups.get(local_index, [])
                if one_sided:
                    jacobian[target_rows, variable] = (
                        plus_rows[plus_local] - base_rows[target_rows]
                    ) / step
                else:
                    minus_local = minus_groups.get(local_index, [])
                    jacobian[target_rows, variable] = (
                        plus_rows[plus_local] - minus_rows[minus_local]
                    ) / (2.0 * step)
    if pinned and owners is not None:
        owner_rows = {}
        for row, owner in enumerate(owners):
            owner_rows.setdefault(int(owner), []).append(row)
        for owner, row_indices in owner_rows.items():
            if not 0 <= owner < len(constraints):
                continue
            constraint = constraints[owner]
            if not isinstance(constraint, dict):
                continue
            if constraint.get("type") != "Lock":
                continue
            refs = list(constraint.get("refs") or [])
            for position, row in enumerate(row_indices):
                ref_index = position // 3
                axis = position % 3
                if ref_index >= len(refs):
                    continue
                try:
                    point = int(refs[ref_index])
                except (TypeError, ValueError):
                    continue
                if point in pinned and 0 <= point < point_count:
                    jacobian[row, 3 * point + axis] = 1.0
    return jacobian


def _jacobian(
    x,
    point_count,
    segs,
    constraints,
    origin,
    normal,
    arcs=(),
    circles=(),
    free=None,
    pinned=None,
    one_sided=False,
    base=None,
    owners=None,
):
    """Jacobian of the residual vector, differences except rigid groups.

    Central differences are the default.  ``one_sided`` uses only the forward
    samples, which halves the cost of the drag guide's Jacobian; its line
    search checks the real residual after every step.  A caller that already
    evaluated *x* may pass ``base`` and ``owners`` from :func:`_evaluate`, so
    the same residual is not computed twice for one solve step.
    """
    free = free or {}
    pinned = set(int(point) for point in (pinned or ()))
    size = x.size
    if base is None or owners is None:
        base, owners = _evaluate(
            x, point_count, segs, constraints, origin, normal, arcs, circles, free
        )
    if base.size == 0:
        return np.zeros((0, size), dtype=float)

    rigid_owners = {
        index: []
        for index, constraint in enumerate(constraints)
        if constraint.get("type") == "RigidGroup"
    }
    if rigid_owners:
        for row, owner in enumerate(owners):
            if owner in rigid_owners:
                rigid_owners[owner].append(row)
        other_constraints = [
            constraint
            for constraint in constraints
            if constraint.get("type") != "RigidGroup"
        ]
        other_rows = [
            row
            for row, owner in enumerate(owners)
            if constraints[owner].get("type") != "RigidGroup"
        ]
        if other_constraints:
            other_base, _other_owners = _evaluate(
                x,
                point_count,
                segs,
                other_constraints,
                origin,
                normal,
                arcs,
                circles,
                free,
            )
        else:
            other_base = np.zeros(0, dtype=float)
        if other_base.size == len(other_rows):
            blocks = {}
            for owner, rows in rigid_owners.items():
                if not rows:
                    continue
                block = _rigid_group_jacobian_rows(
                    x,
                    point_count,
                    arcs,
                    circles,
                    free,
                    constraints[owner],
                )
                if block is None or block.shape[0] != len(rows):
                    blocks = None
                    break
                blocks[owner] = block
        else:
            blocks = None
        if blocks is not None:
            jacobian = np.zeros((base.size, size), dtype=float)
            if other_rows:
                jacobian[other_rows, :] = _finite_difference_columns(
                    x,
                    size,
                    point_count,
                    segs,
                    other_constraints,
                    origin,
                    normal,
                    arcs,
                    circles,
                    free,
                    other_base.size,
                    owners=_other_owners,
                    pinned=pinned,
                    one_sided=one_sided,
                    base_rows=other_base,
                )
            for owner, block in blocks.items():
                jacobian[rigid_owners[owner], :] = block
        else:
            jacobian = _finite_difference_columns(
                x,
                size,
                point_count,
                segs,
                constraints,
                origin,
                normal,
                arcs,
                circles,
                free,
                base.size,
                owners=owners,
                pinned=pinned,
                one_sided=one_sided,
                base_rows=base,
            )
    else:
        jacobian = _finite_difference_columns(
            x,
            size,
            point_count,
            segs,
            constraints,
            origin,
            normal,
            arcs,
            circles,
            free,
            base.size,
            owners=owners,
            pinned=pinned,
            one_sided=one_sided,
            base_rows=base,
        )

    # A size changes very fast next to a nearly flat arc: the usual step is as
    # big as the bulge itself, so the two samples land on either side of the
    # flat spot and the slope comes out wrong.  Each size row is redone with a
    # step that shrinks until both samples give a radius, which keeps the slope
    # honest and the solve converging when the size is changed a lot.
    for row, owner in enumerate(owners):
        if not 0 <= owner < len(constraints):
            continue
        constraint = constraints[owner]
        if constraint.get("type") not in SIZE_CONSTRAINTS:
            continue
        # Only the coordinates this size row measures can change its value.
        # Every other column already has its right difference from the pass
        # above; redoing the whole state here cost one full arc reading per
        # radius row and coordinate on every Jacobian.
        variables = []
        for point in sorted(
            _constraint_dependency_points(
                constraint, segs, arcs, circles, point_count
            )
        ):
            if point in pinned:
                continue
            for axis in range(3):
                variable = 3 * point + axis
                if 0 <= variable < size:
                    variables.append(variable)
        if size > 3 * point_count:
            variables.extend(range(3 * point_count, size))
        for variable in variables:
            step = _EPSILON * max(1.0, abs(float(x[variable])))
            while step >= 1e-15:
                forward = x.copy()
                forward[variable] += step
                backward = x.copy()
                backward[variable] -= step
                plus_points, plus_circles = _state_circles(
                    forward, point_count, circles, free
                )
                minus_points, minus_circles = _state_circles(
                    backward, point_count, circles, free
                )
                plus = _size_value(
                    plus_points, arcs, plus_circles, constraint
                )
                minus = _size_value(
                    minus_points, arcs, minus_circles, constraint
                )
                if plus is not None and minus is not None:
                    jacobian[row, variable] = (plus - minus) / (2.0 * step)
                    break
                step *= 0.1

    # A ClockAngle row turns the radial helper point about its mother point.
    # The residual names both ends, so without this the least-norm step would
    # also drag the mother point (and collapse the radial line); zeroing the
    # mother's columns keeps the mother where it is and turns only the helper.
    for row, owner in enumerate(owners):
        if not 0 <= owner < len(constraints):
            continue
        constraint = constraints[owner]
        if constraint.get("type") != "ClockAngle":
            continue
        refs = list(constraint.get("refs") or [])
        if len(refs) != 1:
            continue
        try:
            segment = segs[int(refs[0])]
            mother = int(segment[0])
        except (IndexError, TypeError, ValueError):
            continue
        for offset in range(3):
            column = 3 * mother + offset
            if 0 <= column < jacobian.shape[1]:
                jacobian[row, column] = 0.0
    return jacobian


#: Relative size below which a Jacobian direction counts as no direction at all.
#: The finite differences leave about 1e-9 of noise on a direction the
#: constraints do not hold, while a real constraint moves the geometry by order
#: one, so 1e-6 keeps the two apart.
_RANK_TOLERANCE = 1e-6


def _singular_rank(singular):
    """How many singular values *singular* hold a direction."""
    if not singular.size:
        return 0
    return int(np.sum(singular > _RANK_TOLERANCE * float(singular[0])))


def _matrix_rank(matrix):
    """How many rows of *matrix* are independent.

    The finite differences leave about 1e-9 of noise on a direction the
    constraints do not hold, while a real constraint moves the geometry by
    order one, so only singular values above :data:`_RANK_TOLERANCE` of the
    largest count.  An empty matrix, or one with no rows, holds nothing.
    """
    matrix = np.asarray(matrix, dtype=float)
    if matrix.size == 0 or not matrix.shape[0]:
        return 0
    try:
        singular = np.linalg.svd(matrix, compute_uv=False)
    except np.linalg.LinAlgError:  # pragma: no cover - defensive
        return 0
    return _singular_rank(singular)


def _rigid_reduction(point_count, size, constraints, free=None):
    """A reduced variable map for solving rigid groups, or ``None``.

    Every member of a rigid group is an affine combination of the group's
    anchor points.  Solving in anchor coordinates instead of all point
    coordinates gives the same rigid-body degrees of freedom and the same
    constraint manifold, with a Jacobian that is a few columns wide per group
    instead of one column per point.  This is what keeps a large group from
    costing a dense least-squares solve over all of its points.  ``None``
    leaves the full-coordinate solver in charge for a malformed row.
    """
    groups = [
        constraint
        for constraint in constraints
        if constraint.get("type") == "RigidGroup"
    ]
    if not groups:
        return None
    member_links = {}
    for constraint in groups:
        try:
            dimension = int(constraint.get("dimension", -1))
            anchors = [int(index) for index in constraint.get("anchors") or []]
        except (TypeError, ValueError):
            return None
        if dimension not in (0, 1, 2, 3):
            return None
        anchor_count = dimension + 1
        if len(anchors) < anchor_count:
            return None
        anchors = anchors[:anchor_count]
        if any(not 0 <= index < point_count for index in anchors):
            return None
        if len(set(anchors)) != len(anchors):
            return None
        for member in constraint.get("members") or []:
            try:
                index = int(member[0])
            except (IndexError, TypeError, ValueError):
                return None
            if not 0 <= index < point_count:
                continue
            if index in anchors or index in member_links:
                return None
            raw = list(member[1] or [])
            coefficients = []
            for depth in range(dimension):
                try:
                    coefficients.append(
                        float(raw[depth]) if len(raw) > depth else 0.0
                    )
                except (TypeError, ValueError):
                    return None
            links = [(anchors[0], 1.0 - sum(coefficients))]
            for depth, coefficient in enumerate(coefficients):
                links.append((anchors[depth + 1], coefficient))
            member_links[index] = links
    identity_points = [
        index for index in range(point_count) if index not in member_links
    ]
    column_of = {
        point: 3 * position for position, point in enumerate(identity_points)
    }
    free_count = max(0, size - 3 * point_count)
    reduced_size = 3 * len(identity_points) + free_count
    if reduced_size >= size:
        return None
    matrix = np.zeros((size, reduced_size), dtype=float)
    for point, column in column_of.items():
        base = 3 * point
        for axis in range(3):
            matrix[base + axis, column + axis] = 1.0
    for offset in range(free_count):
        matrix[3 * point_count + offset, 3 * len(identity_points) + offset] = 1.0
    for point, links in member_links.items():
        base = 3 * point
        for anchor, coefficient in links:
            column = column_of.get(anchor)
            if column is None:
                return None
            for axis in range(3):
                matrix[base + axis, column + axis] += coefficient
    return matrix, reduced_size


def _rigid_reduction_holds(x, reduction):
    """Whether *x* still lies in the rigid-motion space of *reduction*.

    The openers move individual points to start a solve from a better shape.
    That can pull a rigid group apart, and a reduced step can only move every
    member rigidly, so it could never repair the group rows.  When this is
    false the solve falls back to the full coordinates for that solve.
    """
    matrix, _reduced_size = reduction
    try:
        reduced = np.linalg.lstsq(matrix, x, rcond=None)[0]
        rebuilt = matrix @ reduced
    except np.linalg.LinAlgError:  # pragma: no cover - defensive
        return False
    scale = max(1.0, float(np.max(np.abs(x)))) if x.size else 1.0
    return float(np.max(np.abs(rebuilt - x))) <= 1e-9 * scale


def _degrees_of_freedom(
    x,
    point_count,
    segs,
    constraints,
    origin,
    normal,
    arcs=(),
    circles=(),
    free=None,
    reduction=None,
    pinned=None,
):
    """Coordinates still free at *x*: what the constraints do not hold in place.

    The Jacobian has one row per constraint equation and one column per point
    coordinate, so its rank is the number of directions the constraints hold:
    three per point minus that rank is what is left to move.  A constraint that
    repeats another adds no rank, so a duplicated dimension does not pretend to
    constrain more than it does.

    A free plane normal is three raw components in the state, but only the two
    directions across the unit sphere can move, so the radial null direction is
    taken back off for each free circle.
    """
    free = free or {}
    if x.size == 0:
        return 0
    columns = x.size
    jacobian = _jacobian(
        x,
        point_count,
        segs,
        constraints,
        origin,
        normal,
        arcs,
        circles,
        free,
        pinned=pinned,
    )
    if reduction is not None:
        matrix, columns = reduction
        jacobian = jacobian @ matrix
    if jacobian.size == 0 or not jacobian.shape[0]:
        return int(max(0, columns - len(free)))
    return int(max(0, columns - _matrix_rank(jacobian) - len(free)))


def _solver_state(
    pts, segments, constraints, plane_origin, plane_normal, arcs, circles
):
    """The arrays a solve works on and the state vector it starts from.

    *pts* is already a coordinate array.  A circle whose plane a Tangent leaves
    free has three variables after the points, so the state vector then runs
    past three numbers per point; ``free`` says where each normal starts.  Any
    other normal is a rigid turn of the circle, which the document applies
    before the solve.
    """
    segs = segments_of(segments)
    arcs = [tuple(int(index) for index in triple) for triple in arcs or ()]
    # A circle is its centre, a rim point and the normal of its plane; an entry
    # without a normal is taken to lie in the sketch plane, as an old file's
    # circle would.
    circle_rows = []
    for entry in circles or ():
        centre, rim = int(entry[0]), int(entry[1])
        facing = entry[2] if len(entry) > 2 else (0.0, 0.0, 1.0)
        circle_rows.append((centre, rim, tuple(float(c) for c in facing)))
    origin = np.array(plane_origin, dtype=float)
    normal = _unit(np.array(plane_normal, dtype=float))
    free = _free_circle_normals(constraints, circle_rows)
    x = pts.ravel().copy()
    if free:
        tail = np.zeros(3 * len(free), dtype=float)
        for number, offset in free.items():
            tail[offset : offset + 3] = circle_rows[number][2]
        x = np.concatenate([x, tail])
    return segs, arcs, circle_rows, origin, normal, free, x


def _constraint_rows(
    points, segments, constraints, plane_origin, plane_normal, arcs, circles
):
    """The Jacobian of every constraint row, and the constraint each row is from.

    ``None, None`` when there is nothing to measure.  Building this Jacobian is
    the expensive half of a redundancy check, so the two checks below share it.
    """
    pts = all_points(points)
    if pts.size == 0 or not constraints:
        return None, None
    segs, arcs, circles, origin, normal, free, x = _solver_state(
        pts, segments, constraints, plane_origin, plane_normal, arcs, circles
    )
    point_count = len(pts)
    _rows, owners = _evaluate(
        x, point_count, segs, constraints, origin, normal, arcs, circles, free
    )
    if not owners:
        return None, None
    jacobian = _jacobian(
        x, point_count, segs, constraints, origin, normal, arcs, circles, free
    )
    if not jacobian.size:
        return None, None
    return jacobian, owners


def fixed_points(
    points,
    segments,
    constraints,
    plane_origin=(0.0, 0.0, 0.0),
    plane_normal=(0.0, 0.0, 1.0),
    arcs=(),
    circles=(),
):
    """Indices of the points the constraints hold completely in place.

    Every direction the constraints leave free is a null-space direction of
    the constraint Jacobian.  A point is fixed when none of those directions
    moves any of its three coordinates, so dragging it could only make the
    solver put it back.  The rank cutoff is the same one the DoF count uses
    (:data:`_RANK_TOLERANCE`), and a sketch with no constraint rows fixes
    nothing.
    """
    pts = all_points(points)
    count = len(pts)
    if count == 0 or not constraints:
        return set()
    segs, arcs, circles, origin, normal, free, x = _solver_state(
        pts, segments, constraints, plane_origin, plane_normal, arcs, circles
    )
    if x.size == 0:
        return set()
    reduction = _rigid_reduction(count, x.size, constraints, free)
    jacobian = _jacobian(
        x, count, segs, constraints, origin, normal, arcs, circles, free
    )
    if jacobian.size == 0 or not jacobian.shape[0]:
        return set()
    if reduction is not None:
        matrix, reduced_size = reduction
        reduced_jacobian = jacobian @ matrix
        try:
            _left, singular, vt = np.linalg.svd(
                reduced_jacobian, full_matrices=True
            )
        except np.linalg.LinAlgError:  # pragma: no cover - defensive
            return set()
        if not singular.size:
            return set()
        rank = _singular_rank(singular)
        if rank >= reduced_size:
            return set(range(count))
        null_basis = vt[rank:].T
        full_null = matrix @ null_basis
        point_null = full_null[: 3 * count, :]
        if not point_null.size:
            return set(range(count))
        try:
            point_null, _triangular = np.linalg.qr(point_null, mode="reduced")
        except np.linalg.LinAlgError:  # pragma: no cover - defensive
            return set()
        moved = np.sum(point_null ** 2, axis=1)
        fixed = set()
        for index in range(count):
            column = 3 * index
            if float(np.max(moved[column : column + 3])) <= _RANK_TOLERANCE ** 2:
                fixed.add(index)
        return fixed
    try:
        _left, singular, vt = np.linalg.svd(jacobian, full_matrices=False)
    except np.linalg.LinAlgError:  # pragma: no cover - defensive
        return set()
    if not singular.size:
        return set()
    rank = _singular_rank(singular)
    # The rows of vt that the constraints hold span their row space.  A point
    # coordinate is held when its unit vector lies wholly in that space, so
    # the part of it the null space can still move is zero.
    held = (
        np.sum(vt[:rank] ** 2, axis=0)
        if rank
        else np.zeros(x.size, dtype=float)
    )
    fixed = set()
    for index in range(count):
        column = 3 * index
        if float(np.max(1.0 - held[column : column + 3])) <= _RANK_TOLERANCE ** 2:
            fixed.add(index)
    return fixed


#: How many nearby placements a redundancy check reads before it trusts a
#: locally dependent row.  A row can look dependent at one placement only
#: because the geometry is degenerate there, such as two points lined up along
#: a direction the other rows already hold; a nearby generic placement shows
#: the direction the row really adds.
_REDUNDANCY_PROBES = 2


def _probe_points(points, trial):
    """A nearby generic copy of *points* for checking a local dependency."""
    pts = all_points(points)
    if pts.size == 0:
        return pts
    span = float(np.max(np.ptp(pts, axis=0))) if pts.shape[0] > 1 else 0.0
    magnitude = float(np.max(np.abs(pts)))
    scale = max(span, 1e-3 * magnitude, 1.0)
    amplitude = 1e-3 * scale
    state = (0x9E3779B9 + 0x85EBCA6B * (trial + 1)) & 0xFFFFFFFF
    offsets = np.empty(pts.size, dtype=float)
    for position in range(pts.size):
        state = (1664525 * state + 1013904223) & 0xFFFFFFFF
        offsets[position] = (state / 2147483647.5 - 1.0) * amplitude
    return pts + offsets.reshape(pts.shape)


def _adds_no_rank(jacobian, owners, index, earlier_only=False):
    """Whether constraint *index* adds no rank to its baseline rows."""
    rows = [row for row, owner in enumerate(owners) if owner == index]
    active = [
        row
        for row in rows
        if float(np.linalg.norm(jacobian[row])) > _RANK_TOLERANCE
    ]
    if not active:
        # Every row here has no slope: the constraint names a fault, not a
        # repeat.
        return False
    if earlier_only:
        baseline = [row for row, owner in enumerate(owners) if owner < index]
    else:
        baseline = [row for row, owner in enumerate(owners) if owner != index]
    if not baseline:
        return False
    return _matrix_rank(jacobian[baseline + active]) <= _matrix_rank(
        jacobian[baseline]
    )


def constraint_adds_nothing(
    points,
    segments,
    constraints,
    index,
    plane_origin=(0.0, 0.0, 0.0),
    plane_normal=(0.0, 0.0, 1.0),
    arcs=(),
    circles=(),
):
    """Whether constraint *index* re-measures what the other rows already hold.

    The same question :func:`redundant_constraints` answers for the whole list,
    asked about one row and answered with two rank readings instead of one per
    constraint.  Adding a constraint to a long list therefore pays for the
    Jacobian once, not for a scan of every row in the sketch.  The reading uses
    the rows that have a slope: a row that is always zero, like the run along
    the axis a point-on-axis row holds, adds no direction and must not hide
    that its constraint repeats one.

    A row that looks dependent at the current placement is checked again at a
    few nearby generic placements.  Two points lined up along a direction the
    other rows already hold can make a real measurement look dependent there;
    the nearby placements show the direction it adds, so it is not dropped.
    """
    if not 0 <= index < len(constraints):
        return False
    jacobian, owners = _constraint_rows(
        points, segments, constraints, plane_origin, plane_normal, arcs, circles
    )
    if jacobian is None:
        return False
    if not _adds_no_rank(jacobian, owners, index):
        return False
    for trial in range(_REDUNDANCY_PROBES):
        probe = _probe_points(points, trial)
        probe_jacobian, probe_owners = _constraint_rows(
            probe, segments, constraints, plane_origin, plane_normal, arcs, circles
        )
        if probe_jacobian is None:
            continue
        if not _adds_no_rank(probe_jacobian, probe_owners, index):
            return False
    return True


def redundant_constraints(
    points,
    segments,
    constraints,
    plane_origin=(0.0, 0.0, 0.0),
    plane_normal=(0.0, 0.0, 1.0),
    arcs=(),
    circles=(),
):
    """Indices of the constraints the sketch already holds without.

    The Jacobian rows are read constraint by constraint, in list order.  A
    constraint whose rows add no direction the rows before it do not already
    hold repeats a measurement that is there: removing it leaves every shape
    the sketch can take exactly as it is.  That is the redundancy the 2D
    sketcher reports, and drops for a new constraint when its "Auto remove
    redundants" option is on.

    A constraint that produces no residual at all - a Tangent with no joint, a
    Radius on an arc with no circle - is left out of the count: it is already
    reported as having nothing to measure, and calling it redundant would drop
    the row that names the fault.  A row that is always zero, such as the run
    along the axis a point-on-axis row holds, carries no direction either; it
    is left out of its constraint's reading, so an axis row a Lock already
    holds is still seen as the repeat it is.  A dependency that appears only
    at a degenerate placement is checked again at nearby generic placements,
    so a real measurement is not dropped there either.
    """
    jacobian, owners = _constraint_rows(
        points, segments, constraints, plane_origin, plane_normal, arcs, circles
    )
    if jacobian is None:
        return []
    probes = []
    for trial in range(_REDUNDANCY_PROBES):
        probe = _probe_points(points, trial)
        probe_jacobian, probe_owners = _constraint_rows(
            probe, segments, constraints, plane_origin, plane_normal, arcs, circles
        )
        if probe_jacobian is not None:
            probes.append((probe_jacobian, probe_owners))
    repeated = []
    for owner in sorted(set(int(owner) for owner in owners)):
        if not _adds_no_rank(jacobian, owners, owner, earlier_only=True):
            continue
        if all(
            _adds_no_rank(probe_jacobian, probe_owners, owner, earlier_only=True)
            for probe_jacobian, probe_owners in probes
        ):
            repeated.append(owner)
    return repeated


def _solve_once(
    points,
    segments,
    constraints,
    plane_origin=(0.0, 0.0, 0.0),
    plane_normal=(0.0, 0.0, 1.0),
    max_iterations=200,
    tolerance=TOLERANCE,
    arcs=(),
    circles=(),
):
    """Solve the sketch and return the moved points plus a report.

    The returned dict has ``points`` (list of ``(x, y, z)``), ``ok``,
    ``residual`` (norm of the whole residual vector), ``max_residual`` (the
    worst single constraint), ``problems`` (``(constraint_index, residual)`` for
    every constraint still violated), ``broken`` (the indices of constraints with
    nothing to measure there: a Tangent with no direction at its joint or no
    circle shape, a Radius
    or Diameter on an element with no radius, a PerpendicularPlane or
    ParallelPlane on a segment of no length), ``iterations`` and ``dof`` (the
    degrees of freedom the constraints leave: zero means nothing is left to
    constrain).
    """
    pts = all_points(points)
    report = {
        "points": [tuple(float(c) for c in row) for row in pts],
        "ok": True,
        "residual": 0.0,
        "max_residual": 0.0,
        "problems": [],
        "broken": [],
        "iterations": 0,
        "dof": int(pts.size),
    }
    if pts.size == 0 or not constraints:
        return report

    # A circle's plane is a variable of its own when a Tangent holds it against
    # another round element: the two share one plane, and that plane is free to
    # turn, so the pair can be pitched and rolled by dragging its points.
    segs, arcs, circles, origin, normal, free, x = _solver_state(
        pts, segments, constraints, plane_origin, plane_normal, arcs, circles
    )
    point_count = len(pts)
    reduction = _rigid_reduction(point_count, x.size, constraints, free)
    reduction_start = x.copy() if reduction is not None else None

    def point_part(state):
        return _state_points(state, point_count)

    def with_points(state, moved):
        return np.concatenate(
            [
                np.asarray(moved, dtype=float).ravel(),
                state[3 * point_count :],
            ]
        )

    pinned = locked_points(constraints)
    x = with_points(
        x,
        _separate_tied_distances(
            point_part(x), constraints, normal, pinned, origin
        ),
    )
    opens = any(
        constraint.get("type")
        in (
            "Angle",
            "Parallel",
            "Collinear",
            "Perpendicular",
            "Tangent",
            "PerpendicularJoint",
            "PerpendicularPlane",
            "ParallelPlane",
            "ClockAngle",
        )
        + NORMAL_CONSTRAINTS
        for constraint in constraints
    )
    sized = any(
        constraint.get("type") in SIZE_CONSTRAINTS for constraint in constraints
    )
    before_nudge = x.copy()
    if opens:
        x = with_points(
            x,
            _open_clock_angles(
                point_part(x), segs, arcs, circles, constraints, pinned
            ),
        )
        x = with_points(
            x,
            _open_straight_joints(
                point_part(x), segs, constraints, normal, pinned
            ),
        )
        x = with_points(
            x,
            _open_collinear_lines(point_part(x), segs, constraints, pinned),
        )
        x = with_points(
            x,
            _open_remote_tangents(
                point_part(x), segs, arcs, circles, constraints, pinned
            ),
        )
        x = with_points(
            x,
            _open_tangent_chains(
                point_part(x), segs, arcs, constraints, pinned
            ),
        )
        x = with_points(
            x,
            _open_flat_tangents(
                point_part(x), segs, arcs, constraints, normal, pinned
            ),
        )
        x = with_points(
            x,
            _open_flat_perpendicular_joints(
                point_part(x), segs, arcs, constraints, normal, pinned
            ),
        )
        x = with_points(
            x,
            _open_plane_relations(
                point_part(x), segs, circles, constraints, pinned, normal
            ),
        )
        x = with_points(
            x,
            _open_normal_arcs(point_part(x), arcs, circles, constraints, pinned),
        )
        x = _open_normal_circles(
            x, point_count, arcs, circles, constraints, free, pinned
        )
    if sized:
        x = with_points(
            x, _open_remote_sizes(point_part(x), arcs, constraints, pinned)
        )
        if reduction is not None:
            if not reduction_start.shape == x.shape or not np.array_equal(
                x, reduction_start
            ):
                if not _rigid_reduction_holds(x, reduction):
                    reduction = None
    elif reduction is not None and not np.array_equal(x, reduction_start):
        if not _rigid_reduction_holds(x, reduction):
            reduction = None
    # The constraints may only move the geometry so far: a step is bounded by the
    # sketch's own size, and so is the whole solve, so a set of angles that
    # cannot all hold stops and reports the conflict instead of dragging the
    # sketch out of sight.
    scale = _solve_scale(pts, constraints, origin)
    start = x.copy()
    travel = _TRAVEL_LIMIT * scale
    best_x = x.copy()
    best_norm = math.inf
    iterations = 0
    previous_norm = math.inf
    stalled = 0

    for iteration in range(max_iterations):
        iterations = iteration + 1
        residual, residual_owners = _evaluate(
            x, point_count, segs, constraints, origin, normal, arcs, circles, free
        )
        norm = float(np.linalg.norm(residual))
        if norm < best_norm:
            best_norm = norm
            best_x = x.copy()
        if residual.size == 0 or norm <= tolerance:
            break
        if norm < previous_norm * (1.0 - _STALL_IMPROVEMENT):
            stalled = 0
        else:
            stalled += 1
        previous_norm = norm
        if stalled >= _STALL_LIMIT:
            # The last steps moved the residual by almost nothing, so the rows
            # that are left cannot all hold at this geometry.  Report them with
            # the best shape found, instead of grinding through the rest of the
            # iterations on a sketch that will not settle.
            break

        jac = _jacobian(
            x,
            point_count,
            segs,
            constraints,
            origin,
            normal,
            arcs,
            circles,
            free,
            pinned=pinned,
            base=residual,
            owners=residual_owners,
        )
        if reduction is not None:
            jac = jac @ reduction[0]
        if jac.size == 0:
            break

        # Minimum-norm least squares: a solution that leaves unconstrained
        # directions alone, which is what an under-constrained sketch wants.
        # Constraints that say nearly the same thing - an Angle of 90 and a
        # Perpendicular on the same corner, a Lock and a Parallel that half
        # agree - give almost parallel rows, and inverting that pair exactly
        # turns a small residual into a step of 1e9 in a direction the rows
        # hardly see.  Dropping those directions keeps the step to the part the
        # constraints actually measure, so the solve works in a few iterations
        # instead of being reported as over-constrained when it is not.
        cutoff = _NULL_SPACE
        try:
            delta = np.linalg.lstsq(jac, -residual, rcond=cutoff)[0]
        except np.linalg.LinAlgError:
            break
        if reduction is not None:
            delta = reduction[0] @ delta
        step = float(np.linalg.norm(delta))
        if step > _STEP_LIMIT * scale:
            delta = delta * (_STEP_LIMIT * scale / step)

        step_taken = False
        for _attempt in range(16):
            candidate = x + delta
            candidate_residual, _ = _evaluate(
                candidate,
                point_count,
                segs,
                constraints,
                origin,
                normal,
                arcs,
                circles,
                free,
            )
            candidate_norm = float(np.linalg.norm(candidate_residual))
            if candidate_norm < norm:
                if float(np.linalg.norm(candidate - start)) > travel:
                    # The constraints are pulling the geometry far past its own
                    # size: nothing sane is left to try, so report the conflict
                    # with the best geometry found.
                    break
                if opens or sized:
                    current_points, current_circles = _state_circles(
                        x, point_count, circles, free
                    )
                    candidate_points, candidate_circles = _state_circles(
                        candidate, point_count, circles, free
                    )
                    if len(
                        _unmeasurable(
                            candidate_points,
                            segs,
                            arcs,
                            candidate_circles,
                            constraints,
                        )
                    ) > len(
                        _unmeasurable(
                            current_points,
                            segs,
                            arcs,
                            current_circles,
                            constraints,
                        )
                    ):
                        # A step that flattens an arc past the point where its
                        # Tangent, Radius or normal can be measured is not
                        # progress, however short it makes the residual vector:
                        # those rows vanish, they do not shrink.
                        delta = delta * 0.5
                        continue
                if opens:
                    turned_points = _turn_not_stretch(
                        point_part(x),
                        point_part(candidate),
                        segs,
                        constraints,
                        pinned,
                        arcs,
                    )
                    turned = with_points(candidate, turned_points)
                    turned_residual, _ = _evaluate(
                        turned,
                        point_count,
                        segs,
                        constraints,
                        origin,
                        normal,
                        arcs,
                        circles,
                        free,
                    )
                    # The turned step is the same step with the arms held at
                    # their length: floating-point dust must not hand the solve
                    # back the stretching one.  The caller still keeps the plain
                    # step when the turn makes another constraint worse.
                    if float(np.linalg.norm(turned_residual)) <= candidate_norm + (
                        1e-9 * max(1.0, candidate_norm)
                    ) and (
                        reduction is None
                        or _rigid_reduction_holds(turned, reduction)
                    ):
                        candidate = turned
                x = candidate
                step_taken = True
                break
            delta = delta * 0.5
        if not step_taken:
            break

    def measure(candidate):
        rows, owners = _evaluate(
            candidate,
            point_count,
            segs,
            constraints,
            origin,
            normal,
            arcs,
            circles,
            free,
        )
        totals = {}
        for row, owner in enumerate(owners):
            totals[owner] = totals.get(owner, 0.0) + float(rows[row] ** 2)
        unmet = [
            (index, math.sqrt(total))
            for index, total in sorted(totals.items())
            if math.sqrt(total) > _row_tolerance(constraints[index])
        ]
        return rows, totals, unmet

    final, per_constraint, problems = measure(best_x)
    if (opens or sized) and problems:
        # The nudge was a guess at which way to turn, or how far to bulge.  When
        # the constraints cannot all be met, the geometry the user has is left
        # exactly as it was rather than showing the guess and a half-turned
        # sketch.
        best_x = before_nudge
        final, per_constraint, problems = measure(best_x)

    # A Tangent with no direction at its joint, a Radius or Diameter on an
    # element with no radius, or a normal angle on an arc whose points are in a
    # line has no residual to measure at all, so it cannot show up in
    # ``problems``: report it as it is instead of counting the sketch as
    # satisfied.
    final_points, final_circles = _state_circles(
        best_x, point_count, circles, free
    )
    broken = _unmeasurable(final_points, segs, arcs, final_circles, constraints)

    report.update(
        points=[tuple(float(c) for c in row) for row in final_points],
        residual=float(np.linalg.norm(final)) if final.size else 0.0,
        max_residual=max((math.sqrt(v) for v in per_constraint.values()), default=0.0),
        problems=problems,
        broken=broken,
        iterations=iterations,
        ok=not problems and not broken,
        circle_normals=[
            tuple(float(component) for component in row[2])
            for row in final_circles
        ],
        dof=_degrees_of_freedom(
            best_x,
            point_count,
            segs,
            constraints,
            origin,
            normal,
            arcs,
            circles,
            free,
            reduction=reduction,
            pinned=pinned,
        ),
    )
    return report


def _reflected_branch(pts, segs, target, anchor, pinned, turn):
    """*pts* with one segment reflected across a neighbour, or ``None``.

    Two Angle rows that share a segment can hold the same unsigned angle on
    either side of it.  When a solve stops at one side and the other side is
    the only one that lets the rest hold, a small step cannot cross the fold:
    the rows are dependent there.  Reflecting one segment across a neighbour
    keeps its length - and a shared corner stays put - but changes the side,
    which gives the solve a branch to follow.

    The exact reflection is itself a dependent spot, so *turn* also turns the
    reflected direction a little inside the plane it shares with the anchor.
    That moves the start off the fold and lets the solve pick a side.

    The moving end is the one the anchor does not share.  Without a shared
    point the segment turns about its first point.  A pinned moving end is left
    alone, and a reflection that changes nothing is skipped.
    """
    try:
        start, end = segs[target]
        anchor_start, anchor_end = segs[anchor]
        pts[start], pts[end]  # a stale index must not raise
        axis = pts[anchor_end] - pts[anchor_start]
    except (IndexError, TypeError, ValueError):
        return None
    span = float(np.linalg.norm(axis))
    if span < 1e-12:
        return None
    axis = axis / span
    shared = {start, end} & {anchor_start, anchor_end}
    if len(shared) >= 2:
        return None
    if shared:
        pivot = next(iter(shared))
        moving = end if pivot == start else start
    else:
        pivot = start
        moving = end
    if moving in pinned:
        return None
    try:
        direction = pts[moving] - pts[pivot]
    except (IndexError, TypeError):
        return None
    size = float(np.linalg.norm(direction))
    if size < 1e-12:
        return None
    reflected = 2.0 * float(np.dot(direction, axis)) * axis - direction
    normal = _cross(reflected, axis)
    normal_size = float(np.linalg.norm(normal))
    if normal_size < 1e-9 * size:
        return None
    reflected = _turned(reflected, normal / normal_size, turn)
    if float(np.linalg.norm(reflected - direction)) < 1e-9 * size:
        return None
    moved = pts.copy()
    moved[moving] = pts[pivot] + reflected
    return moved


def _angle_branch_starts(points, segments, constraints, report):
    """Starting geometries that put one Angle on its other side.

    Only a segment named by an Angle row that the solve left unsatisfied is
    moved, and only across a segment it shares a row with.  When no Angle row
    is in ``problems``, no branch is tried.  The list is deterministic and
    capped by ``_BRANCH_LIMIT``.
    """
    pts = all_points(points)
    segs = segments_of(segments)
    pinned = locked_points(constraints)
    neighbours = {}
    rows = []
    for index, constraint in enumerate(constraints):
        if constraint.get("type") != "Angle":
            continue
        if _named_corner(pts, constraint) is not None:
            # A row measured at a corner point has no fold between its two
            # arms to reflect across: its conflict is real, not a branch.
            continue
        try:
            refs = [int(ref) for ref in list(constraint.get("refs") or [])]
        except (TypeError, ValueError):
            continue
        if len(refs) != 2 or any(not 0 <= ref < len(segs) for ref in refs):
            continue
        rows.append((index, refs))
        for ref in refs:
            neighbours.setdefault(ref, set()).update(refs)
    if not rows:
        return []
    stuck = {index for index, _residual in report.get("problems") or ()}
    chosen = [row for row in rows if row[0] in stuck]
    if not chosen:
        return []
    starts = []
    seen = set()
    for _index, refs in chosen:
        for target in refs:
            for anchor in sorted(neighbours.get(target, ())):
                for turn in (_BRANCH_TURN, -_BRANCH_TURN):
                    if (target, anchor, turn) in seen:
                        continue
                    seen.add((target, anchor, turn))
                    moved = _reflected_branch(
                        pts, segs, target, anchor, pinned, turn
                    )
                    if moved is not None:
                        starts.append(moved)
                    if len(starts) >= _BRANCH_LIMIT:
                        return starts
    return starts


def _prepared_tangent_constraints(segs, arcs, constraints):
    """Copies of Tangent rows with their joint or remote pair found once.

    Every residual evaluation and finite-difference sample reads a Tangent
    the same way: a remote pair with a circle, or the two elements and corner
    of a joint.  Finding that on each call scans the whole constraint list, so
    the solve marks the answer on a private copy of the row and evaluation
    uses it directly.  Other rows pass through unchanged.
    """
    prepared = []
    for constraint in constraints:
        if (
            not isinstance(constraint, dict)
            or constraint.get("type") != "Tangent"
            or "_remote" in constraint
        ):
            prepared.append(constraint)
            continue
        row = dict(constraint)
        remote = _tangent_remote_pair(row)
        row["_remote"] = remote
        row["_joint"] = (
            None
            if remote is not None
            else _tangent_pair(segs, arcs, constraints, row)
        )
        prepared.append(row)
    return prepared


def solve(
    points,
    segments,
    constraints,
    plane_origin=(0.0, 0.0, 0.0),
    plane_normal=(0.0, 0.0, 1.0),
    max_iterations=200,
    tolerance=TOLERANCE,
    arcs=(),
    circles=(),
):
    """Solve the sketch and return the moved points plus a report.

    The first attempt is a direct solve.  If it stops with an Angle still
    unsatisfied, one segment is reflected across a neighbour and the solve is
    tried again from that branch.  The first branch that solves is returned;
    when none does, the first report stands, so a real conflict still shows the
    user's geometry and the same rows as before.
    """
    constraints = _prepared_tangent_constraints(
        segments_of(segments),
        [tuple(int(index) for index in triple) for triple in arcs or ()],
        constraints,
    )
    first = _solve_once(
        points,
        segments,
        constraints,
        plane_origin,
        plane_normal,
        max_iterations,
        tolerance,
        arcs,
        circles,
    )
    if first.get("ok") or not first.get("problems"):
        return first

    for start in _angle_branch_starts(points, segments, constraints, first):
        attempt = _solve_once(
            start,
            segments,
            constraints,
            plane_origin,
            plane_normal,
            max_iterations,
            tolerance,
            arcs,
            circles,
        )
        if attempt.get("ok"):
            return attempt
    return first


#: Relative singular-value cutoff when the guide target picks a motion along
#: the constraint manifold.  A direction that moves the grabbed point by less
#: than a hundredth of the best one cannot help the drag, and using it would
#: only inflate the step into a near-singular twist.
_GUIDE_TARGET_CUTOFF = 3e-3
#: Fraction of the sketch size one guided drag step may move a point.
_GUIDE_STEP_FRACTION = 0.5
#: Hard-constraint residual within which a guided step counts as feasible.
_GUIDE_FEASIBLE = 1e-7
#: Most the other points may move in one direct step for one unit of target
#: trial shift.
_GUIDE_OTHER_RATIO = 2.0
#: During a live drag the grabbed point may rest within this fraction of the
#: movement requested at the start of the call from the cursor.  It is far
#: below one screen pixel, and it does not depend on the sketch's distance from
#: the origin or on an unrelated large dimension.
_GUIDE_LIVE_TARGET = 3e-3
#: Absolute slack in model units, used only when it is smaller than a quarter
#: of the requested movement.  It stops tiny corrections from paying for a
#: polish the cursor cannot show.
_GUIDE_LIVE_FLOOR = 0.02
#: Fraction of the sketch size a direct guide step may move the target points.
#: A small cap stops a resisted point from throwing the rest of the chain far
#: while its target stays behind.
_GUIDE_DIRECT_STEP = 0.01
#: Direct passes per live event and per release, so an unreachable target ends
#: quickly instead of polishing up to the full iteration budget.
_GUIDE_DIRECT_LIVE_ITERATIONS = 3
_GUIDE_DIRECT_RELEASE_ITERATIONS = 8
#: An arc flatter than this sine may bend through flat without a fold.
_GUIDE_FLAT_SINE = 0.05


def _guide_twist(points, displacement):
    """Fit a rigid twist ``(center, omega, v)`` to point displacements."""
    p = np.asarray(points, dtype=float)
    d = np.asarray(displacement, dtype=float)
    if p.size == 0:
        return None
    center = p.mean(axis=0)
    rel = p - center
    count = p.shape[0]
    a = np.zeros((3 * count, 6), dtype=float)
    omega_block = a[:, :3].reshape(count, 3, 3)
    rx, ry, rz = rel[:, 0], rel[:, 1], rel[:, 2]
    omega_block[:, 0, 1] = rz
    omega_block[:, 0, 2] = -ry
    omega_block[:, 1, 0] = -rz
    omega_block[:, 1, 2] = rx
    omega_block[:, 2, 0] = ry
    omega_block[:, 2, 1] = -rx
    a[:, 3:] = np.tile(np.eye(3, dtype=float), (count, 1))
    try:
        solution = np.linalg.lstsq(a, d.ravel(), rcond=None)[0]
    except np.linalg.LinAlgError:  # pragma: no cover - defensive
        return None
    return center, solution[:3], solution[3:]


def _guide_rotate_points(points, center, omega, v):
    """Apply the finite rigid motion of a twist to *points*."""
    pts = np.asarray(points, dtype=float)
    theta = float(np.linalg.norm(omega))
    if theta < 1e-12:
        return pts + v
    axis = omega / theta
    along = float(np.dot(v, axis))
    perpendicular = v - along * axis
    pivot = np.asarray(center, dtype=float) + np.cross(omega, perpendicular) / (
        theta * theta
    )
    cos_t = math.cos(theta)
    sin_t = math.sin(theta)
    rel = pts - pivot
    rotated = (
        rel * cos_t
        + np.cross(axis, rel) * sin_t
        + np.outer(rel @ axis, axis) * (1.0 - cos_t)
    )
    return rotated + pivot + along * axis


def _guide_rotate_vector(vector, omega):
    """Turn a direction vector by the rotational part of a twist."""
    raw = np.asarray(vector, dtype=float)
    theta = float(np.linalg.norm(omega))
    if theta < 1e-12:
        return raw.copy()
    axis = omega / theta
    cos_t = math.cos(theta)
    sin_t = math.sin(theta)
    return (
        raw * cos_t
        + np.cross(axis, raw) * sin_t
        + axis * float(np.dot(raw, axis)) * (1.0 - cos_t)
    )


def guide(
    points,
    segments,
    constraints,
    targets,
    plane_origin=(0.0, 0.0, 0.0),
    plane_normal=(0.0, 0.0, 1.0),
    max_iterations=40,
    tolerance=TOLERANCE,
    arcs=(),
    circles=(),
    compute_dof=True,
    live=False,
    reference_points=None,
):
    """Solve a drag toward *targets*, staying on the constraints.

    Unlike :func:`solve`, which moves the geometry the least amount needed to
    satisfy the rows, this moves it as near the cursor targets as the rows
    allow.  A plain translation of the whole rigid group is cancelled by a
    Lock or Distance row, so the ordinary solver barely turns the group when
    one point is held.  Here a tangent step along the constraint manifold
    asks for the best motion of the rigid groups toward the grabbed point,
    retracts each group rigidly, and projects back onto the hard rows.  Every
    step is checked against the hard constraints, so a failed step leaves the
    last feasible shape in place.

    *targets* maps point index to its wanted ``(x, y, z)`` position.
    """
    pts = all_points(points)
    report = {
        "points": [tuple(float(c) for c in row) for row in pts],
        "ok": True,
        "residual": 0.0,
        "max_residual": 0.0,
        "problems": [],
        "broken": [],
        "iterations": 0,
        "dof": int(pts.size),
    }
    point_count = len(pts)
    if point_count == 0 or not constraints:
        return report

    segs, arcs, circles, origin, normal, free, x = _solver_state(
        pts, segments, constraints, plane_origin, plane_normal, arcs, circles
    )
    reduction = _rigid_reduction(point_count, x.size, constraints, free)
    if reduction is None:
        # A group whose points are all anchors (a two-point line, a three-point
        # triangle, a circle) needs no member columns, so the reduction has
        # nothing to drop.  Work in full coordinates; the group twist still
        # keeps those points rigid.  A sketch with no hidden group at all also
        # lands here, and the same projected step follows its free points.
        matrix = np.eye(x.size, dtype=float)
        reduced_size = x.size
    else:
        matrix, reduced_size = reduction

    # Groups apply their twist to every member, including the anchors.  The
    # reduced coordinates hold the anchors and the ungrouped points; a twist
    # keeps the group rows exact without rebuilding them each iteration.
    groups = []
    grouped_points = set()
    member_points = set()
    for constraint in constraints:
        if constraint.get("type") != "RigidGroup":
            continue
        try:
            anchors = [int(value) for value in constraint.get("anchors") or []]
            members = [int(row[0]) for row in constraint.get("members") or []]
        except (IndexError, TypeError, ValueError):
            continue
        ids = sorted(
            {index for index in anchors + members if 0 <= index < point_count}
        )
        if not ids:
            continue
        offsets = []
        for row in constraint.get("normals") or []:
            try:
                circle_index = int(row.get("circle"))
            except (AttributeError, TypeError, ValueError):
                continue
            offset = free.get(circle_index)
            if offset is not None and offset not in offsets:
                offsets.append(offset)
        groups.append((ids, offsets))
        grouped_points.update(ids)
        member_points.update(
            index for index in members if 0 <= index < point_count
        )
    if reduction is None:
        member_points = set()
    identity_points = [
        index for index in range(point_count) if index not in member_points
    ]
    ungrouped_points = [
        index for index in identity_points if index not in grouped_points
    ]

    # Member rows are affine combinations of the anchors, so they are zero
    # for every state the reduction can make.  Only the frame rows (and any
    # circle normal rows) add equations in reduced coordinates; removing the
    # member rows keeps the Jacobian small even for a large group.
    frame_constraints = []
    for constraint in constraints:
        if constraint.get("type") == "RigidGroup":
            frame = dict(constraint)
            frame["members"] = []
            frame_constraints.append(frame)
        else:
            frame_constraints.append(constraint)
    pinned = set() if groups else locked_points(frame_constraints)
    frame_constraints = _prepared_tangent_constraints(
        segs, arcs, frame_constraints
    )

    target_rows = []
    target_values = []
    target_entries = []
    for index in sorted(targets):
        if not 0 <= index < point_count:
            continue
        target = targets[index]
        target_entries.append(
            (index, tuple(float(target[axis]) for axis in range(3)))
        )
        for axis in range(3):
            target_rows.append(3 * index + axis)
            target_values.append(float(target[axis]))
    target_values = np.asarray(target_values, dtype=float)
    target_row_set = set(target_rows)
    other_rows = [
        row
        for row in range(3 * point_count)
        if row not in target_row_set
    ]
    other_point_indices = sorted({int(row) // 3 for row in other_rows})

    def largest_point_move(displacement, indices):
        if not indices:
            return 0.0
        rows = np.asarray(displacement).reshape(-1, 3)[indices]
        return float(np.max(np.linalg.norm(rows, axis=1)))

    y = np.zeros(reduced_size, dtype=float)
    for position, index in enumerate(identity_points):
        y[3 * position : 3 * position + 3] = x[3 * index : 3 * index + 3]
    free_start = 3 * len(identity_points)
    if x.size > 3 * point_count:
        y[free_start:] = x[3 * point_count :]

    scale = _solve_scale(pts, constraints, origin)
    if target_rows:
        g_rows = matrix[target_rows, :]
    else:
        g_rows = np.zeros((0, reduced_size), dtype=float)
    other_ratio = _GUIDE_OTHER_RATIO
    target_value_vector = target_values

    def hard_evaluate(state_y):
        state_x = matrix @ state_y
        rows, _owners = _evaluate(
            state_x,
            point_count,
            segs,
            frame_constraints,
            origin,
            normal,
            arcs,
            circles,
            free,
        )
        return rows, float(np.linalg.norm(rows))

    def guide_vector(state_y):
        if not target_rows:
            return np.zeros(0, dtype=float)
        return g_rows @ state_y - target_value_vector

    def jacobian_reduced(state_y):
        state_x = matrix @ state_y
        jacobian = _jacobian(
            state_x,
            point_count,
            segs,
            frame_constraints,
            origin,
            normal,
            arcs,
            circles,
            free,
            pinned=pinned,
            one_sided=True,
        )
        if jacobian.size == 0:
            return np.zeros((0, reduced_size), dtype=float)
        return jacobian @ matrix

    def retract(state_y, delta_y):
        state_x = matrix @ state_y
        full_delta = matrix @ delta_y
        points_now = state_x[: 3 * point_count].reshape(-1, 3)
        point_delta = full_delta[: 3 * point_count].reshape(-1, 3)
        new_points = points_now.copy()
        normal_updates = {}
        for ids, offsets in groups:
            twist = _guide_twist(points_now[ids], point_delta[ids])
            if twist is None:
                new_points[ids] = points_now[ids] + point_delta[ids]
                continue
            center, omega, v = twist
            new_points[ids] = _guide_rotate_points(
                points_now[ids], center, omega, v
            )
            for offset in offsets:
                start = 3 * point_count + offset
                normal_updates[offset] = _guide_rotate_vector(
                    state_x[start : start + 3], omega
                )
        for index in ungrouped_points:
            new_points[index] = points_now[index] + point_delta[index]
        result = np.empty_like(state_y)
        for position, index in enumerate(identity_points):
            result[3 * position : 3 * position + 3] = new_points[index]
        if state_y.size > free_start:
            result[free_start:] = (
                state_y[free_start:] + full_delta[3 * point_count :]
            )
            for offset, rotated in normal_updates.items():
                start = free_start + offset
                result[start : start + 3] = rotated
        return result

    def project_hard(start_y, max_steps=12, initial_jacobian=None, max_move=None):
        current = start_y.copy()
        residual, norm = hard_evaluate(current)
        steps = 0
        jacobian = initial_jacobian
        fresh_failed = initial_jacobian is None
        anchor_points = None
        if max_move is not None:
            anchor_x = matrix @ start_y
            anchor_points = anchor_x[: 3 * point_count]
        while norm > max(tolerance, _GUIDE_FEASIBLE) and steps < max_steps:
            steps += 1
            if jacobian is None:
                jacobian = jacobian_reduced(current)
            if not jacobian.shape[0] or not jacobian.shape[1]:
                break
            try:
                delta = np.linalg.lstsq(
                    jacobian, -residual, rcond=_NULL_SPACE
                )[0]
            except np.linalg.LinAlgError:  # pragma: no cover - defensive
                break
            accepted = False
            alpha = 1.0
            for _attempt in range(10):
                candidate = retract(current, delta * alpha)
                if max_move is not None:
                    candidate_x = matrix @ candidate
                    moved = float(
                        np.linalg.norm(
                            candidate_x[: 3 * point_count] - anchor_points
                        )
                    )
                    if moved > max_move:
                        alpha *= 0.5
                        continue
                candidate_residual, candidate_norm = hard_evaluate(candidate)
                if candidate_norm < norm:
                    current = candidate
                    residual = candidate_residual
                    norm = candidate_norm
                    accepted = True
                    fresh_failed = False
                    break
                alpha *= 0.5
            if accepted:
                continue
            # Keep the same Jacobian while it keeps lowering the residual, and
            # rebuild it once when it stalls.  A projection trial that has to
            # rebuild for every Newton step costs more than the drag step it
            # repairs; the line search still refuses a step that goes astray.
            if fresh_failed:
                break
            fresh_failed = True
            jacobian = None
        return current, norm, steps

    projected, initial_hard, _steps = project_hard(y, max_steps=20)
    if initial_hard <= _GUIDE_FEASIBLE:
        y = projected
    else:
        # The constraints cannot be met even after moving toward the current
        # targets' start.  Report the geometry as it is; core.solve writes no
        # points for a failed solve.
        y = np.zeros(reduced_size, dtype=float)
        for position, index in enumerate(identity_points):
            y[3 * position : 3 * position + 3] = x[3 * index : 3 * index + 3]
        if x.size > 3 * point_count:
            y[free_start:] = x[3 * point_count :]

    initial_guide = (
        float(np.linalg.norm(guide_vector(y))) if target_rows else 0.0
    )
    best_y = y.copy()
    best_guide = initial_guide if initial_hard <= _GUIDE_FEASIBLE else math.inf
    iterations = 0
    guide_tolerance = (-1.0)
    if live:
        # Slack is a small part of this cursor movement, with a floor well
        # below a screen pixel.  The floor stops tiny corrections from paying
        # for a polish the cursor cannot show, while a tiny movement still
        # keeps at least three quarters of its way.
        guide_tolerance = max(
            _GUIDE_LIVE_TARGET * initial_guide,
            min(_GUIDE_LIVE_FLOOR, 0.25 * initial_guide),
        )

    # Ungrouped geometry (an arc chain) follows the cursor by moving the
    # grabbed points a small step toward their targets and projecting back
    # onto the hard rows.  The step is capped so one event cannot cross a
    # folded branch, and the other points may move at most _GUIDE_OTHER_RATIO
    # times that step.  Live drags take three such passes per event; the
    # release solve stops early and has its own pass cap.  An arc that starts
    # nearly flat may bend through flat, where its signed area is too small to
    # be a reliable side test.  The panel passes the drag start as
    # *reference_points* so the side test holds for the whole gesture.
    orientation_guard = []
    orientation_reference = pts
    if reference_points is not None:
        try:
            candidate_reference = all_points(reference_points)
        except (TypeError, ValueError):
            candidate_reference = None
        if candidate_reference is not None and len(candidate_reference) == point_count:
            orientation_reference = candidate_reference
    if not groups:
        for triple in arcs:
            first = orientation_reference[triple[0]]
            across = orientation_reference[triple[1]] - first
            along = orientation_reference[triple[2]] - first
            area = _dot3(_cross(across, along), normal)
            sides = _length3(across) * _length3(along)
            if sides < 1e-12 or abs(area) <= _GUIDE_FLAT_SINE * sides:
                continue
            orientation_guard.append((triple, 1.0 if area > 0.0 else -1.0))

    def orientation_preserved(state_y):
        if not orientation_guard:
            return True
        state_pts = (matrix @ state_y)[: 3 * point_count].reshape(-1, 3)
        for triple, sign in orientation_guard:
            first = state_pts[triple[0]]
            across = state_pts[triple[1]] - first
            along = state_pts[triple[2]] - first
            area = _dot3(_cross(across, along), normal)
            if sign * area <= 0.0:
                return False
        return True

    direct = not groups
    if direct and target_rows and initial_hard <= _GUIDE_FEASIBLE:
        if not live:
            guide_tolerance = max(
                tolerance, min(_GUIDE_LIVE_FLOOR, 0.1 * initial_guide)
            )
    if (
        direct
        and target_rows
        and initial_hard <= _GUIDE_FEASIBLE
        and initial_guide > 0.0
    ):
        step_cap = max(0.5, _GUIDE_DIRECT_STEP * scale)
        direct_jacobian = None
        direct_iterations = max_iterations
        if live:
            direct_iterations = min(
                direct_iterations, _GUIDE_DIRECT_LIVE_ITERATIONS
            )
        else:
            direct_iterations = min(
                direct_iterations, _GUIDE_DIRECT_RELEASE_ITERATIONS
            )
        for iteration in range(direct_iterations):
            iterations = iteration + 1
            gvec = guide_vector(y)
            gnorm = float(np.linalg.norm(gvec))
            if gnorm < best_guide:
                best_y = y.copy()
                best_guide = gnorm
            if guide_tolerance >= 0.0 and gnorm <= guide_tolerance:
                break
            q0 = gnorm * gnorm
            chosen = None
            chosen_q = q0
            # Try a fresh Jacobian first.  If that candidate fails, retry with
            # the cached one, then with a half step and a fresh Jacobian.
            for alpha, fresh in ((1.0, True), (1.0, False), (0.5, True)):
                if not fresh and direct_jacobian is None:
                    direct_jacobian = jacobian_reduced(y)
                    if not direct_jacobian.shape[0] or not direct_jacobian.shape[1]:
                        break
                trial = y.copy()
                applied = 0.0
                for index, target in target_entries:
                    base = 3 * index
                    current = trial[base : base + 3]
                    delta = np.asarray(target, dtype=float) - current
                    size = float(np.linalg.norm(delta))
                    if size <= 0.0:
                        continue
                    step = min(size, step_cap) * alpha
                    trial[base : base + 3] = current + delta * (step / size)
                    applied = max(applied, step)
                if applied <= 1e-12:
                    break
                trust = 2.5 * applied + 2e-4 * scale
                candidate, hard_after, _project_steps = project_hard(
                    trial,
                    initial_jacobian=None if fresh else direct_jacobian,
                    max_move=trust,
                )
                if hard_after > _GUIDE_FEASIBLE:
                    continue
                if not orientation_preserved(candidate):
                    continue
                move = (matrix @ (candidate - y))[: 3 * point_count]
                other_step = largest_point_move(move, other_point_indices)
                limit = other_ratio * applied + 1e-6 * scale
                if (
                    other_rows
                    and math.isfinite(other_ratio)
                    and other_step > limit
                ):
                    continue
                candidate_guide = float(
                    np.linalg.norm(guide_vector(candidate))
                )
                candidate_q = candidate_guide * candidate_guide
                if candidate_q < q0 - 1e-9 * max(1.0, q0):
                    chosen = candidate
                    chosen_q = candidate_q
                    break
            if chosen is None or chosen_q >= q0 - 1e-9 * max(1.0, q0):
                break
            y = chosen
        _rows, final_hard = hard_evaluate(y)
        final_guide = float(np.linalg.norm(guide_vector(y)))
        if final_hard <= _GUIDE_FEASIBLE and final_guide < best_guide:
            best_y = y.copy()
            best_guide = final_guide

    if (
        not direct
        and target_rows
        and initial_hard <= _GUIDE_FEASIBLE
        and initial_guide > 0.0
    ):
        for iteration in range(max_iterations):
            iterations = iteration + 1
            _rows, hard_norm = hard_evaluate(y)
            gvec = guide_vector(y)
            gnorm = float(np.linalg.norm(gvec))
            if hard_norm <= _GUIDE_FEASIBLE and gnorm < best_guide:
                best_y = y.copy()
                best_guide = gnorm
            if guide_tolerance >= 0.0 and gnorm <= guide_tolerance:
                break
            jacobian = jacobian_reduced(y)
            if not jacobian.shape[0] or not jacobian.shape[1]:
                break
            try:
                _left, singular, vt = np.linalg.svd(
                    jacobian, full_matrices=True
                )
            except np.linalg.LinAlgError:  # pragma: no cover - defensive
                break
            columns = jacobian.shape[1]
            if not singular.size:
                break
            rank = int(
                np.sum(singular > _NULL_SPACE * float(singular[0]))
            )
            if rank >= columns:
                break
            z_basis = vt[rank:].T
            gz = g_rows @ z_basis
            if gz.size == 0 or float(np.max(np.abs(gz))) <= 1e-9 * max(
                1.0, scale
            ):
                break
            try:
                z = np.linalg.lstsq(
                    gz, -gvec, rcond=_GUIDE_TARGET_CUTOFF
                )[0]
            except np.linalg.LinAlgError:  # pragma: no cover - defensive
                break
            delta = z_basis @ z
            if float(np.linalg.norm(delta)) <= 1e-11 * scale:
                break
            full_delta = matrix @ delta
            point_delta = full_delta[: 3 * point_count]
            tan_size = float(
                np.linalg.norm(full_delta[: 3 * point_count])
            )
            limit = _GUIDE_STEP_FRACTION * scale
            if tan_size > limit:
                delta = delta * (limit / tan_size)
            q0 = gnorm * gnorm
            step_vector = g_rows @ delta
            linear_q = float(
                np.dot(gvec + step_vector, gvec + step_vector)
            )
            if q0 - linear_q <= 1e-8 * max(1.0, q0):
                break

            def attempt(alpha):
                trial = retract(y, delta * alpha)
                trial_move = float(
                    np.linalg.norm((matrix @ (trial - y))[: 3 * point_count])
                )
                trust = 2.0 * trial_move + 1e-4 * scale
                candidate, hard_after, _project_steps = project_hard(
                    trial, initial_jacobian=jacobian, max_move=trust
                )
                if hard_after > _GUIDE_FEASIBLE:
                    return None, math.inf
                candidate_guide = float(
                    np.linalg.norm(guide_vector(candidate))
                )
                return candidate, candidate_guide * candidate_guide

            best_state = None
            best_q = q0
            alpha = 1.0
            for _attempt in range(2):
                candidate, candidate_q = attempt(alpha)
                if candidate is not None:
                    if candidate_q < best_q:
                        best_q = candidate_q
                        best_state = candidate
                    if best_state is not None:
                        break
                elif candidate_q is None:
                    if alpha > 0.5:
                        alpha *= 0.5
                        continue
                    break
                alpha *= 0.5
            if best_state is None or best_q >= q0 - 1e-9 * max(1.0, q0):
                break
            y = best_state

        _rows, final_hard = hard_evaluate(y)
        final_guide = float(np.linalg.norm(guide_vector(y)))
        if final_hard <= _GUIDE_FEASIBLE and final_guide < best_guide:
            best_y = y.copy()
            best_guide = final_guide

    final_x = matrix @ best_y
    final_points, final_circles = _state_circles(
        final_x, point_count, circles, free
    )
    final_rows, final_owners = _evaluate(
        final_x,
        point_count,
        segs,
        constraints,
        origin,
        normal,
        arcs,
        circles,
        free,
    )
    totals = {}
    for row, owner in enumerate(final_owners):
        totals[owner] = totals.get(owner, 0.0) + float(final_rows[row] ** 2)
    problems = [
        (index, math.sqrt(total))
        for index, total in sorted(totals.items())
        if math.sqrt(total) > _row_tolerance(constraints[index])
    ]
    broken = _unmeasurable(
        final_points, segs, arcs, final_circles, constraints
    )
    report.update(
        points=[tuple(float(c) for c in row) for row in final_points],
        residual=float(np.linalg.norm(final_rows)) if final_rows.size else 0.0,
        max_residual=max(
            (math.sqrt(value) for value in totals.values()), default=0.0
        ),
        problems=problems,
        broken=broken,
        iterations=iterations,
        ok=not problems and not broken,
        circle_normals=[
            tuple(float(component) for component in row[2])
            for row in final_circles
        ],
        dof=(
            _degrees_of_freedom(
                final_x,
                point_count,
                segs,
                constraints,
                origin,
                normal,
                arcs,
                circles,
                free,
                reduction=reduction,
                pinned=pinned,
            )
            if compute_dof
            else int(pts.size)
        ),
    )
    return report
