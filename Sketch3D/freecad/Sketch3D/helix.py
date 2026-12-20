"""Pure maths for path helixes and flat spirals.

Nothing here imports FreeCAD or Qt: points are plain ``(x, y, z)`` tuples and
the functions can be tested from a terminal.  The document object in
:mod:`freecad.Sketch3D.core` turns the sampled curves into a real B-spline edge
and keeps the construction geometry that lets the user adjust them.

Conventions
-----------
* A path is an open or closed chain of segments and arcs, or one full circle,
  in order.  Arcs are three points (start, middle, end).  A closed path joins
  its last end to its first start, and a sharp seam uses the same corner blend
  as other joints.
* The frame along a path is parallel-transported: it turns with an arc and
  eases across a sharp joint over a short blend on both sides of the joint,
  so the helix is continuous instead of jumping.  The first normal is the
  world up direction projected across the travel direction (world Y when the
  path runs nearly along world Z), which is 12 o'clock looking along the path.
* A closed helix needs a mother path that forms a circuit or is one circle.
  Its start and end radii and conditions must match, and its turn count is
  locked to values that make the start and end of the curve meet.
* Clock angles are degrees, 0 at 12 o'clock, increasing clockwise looking along
  the travel direction.  A Right-hand helix turns that way; a Left-hand helix
  turns the other way.
* A flat spiral is seen head-on from its plane normal.  Its 12 o'clock is the
  reference direction in the plane, and clock angles increase clockwise in that
  view.  Right hand turns counter-clockwise in that view (clock decreases),
  Left hand turns clockwise.
"""

from __future__ import annotations

import math
from bisect import bisect_right

#: Largest number of turns a helix or spiral may have.
MAX_TURNS = 200.0

#: Samples per turn of the generated curve.
SAMPLES_PER_TURN = 36

#: Hard cap on the samples of one curve.
MAX_SAMPLES = 8192

#: Most poles a smooth closed helix B-spline may carry.  A 60-turn helix with
#: 2160 poles makes Part Sweep fail; 720 poles sweeps as a closed solid.
MAX_CLOSED_HELIX_POLES = 720

#: Largest allowed distance, in model units, between the reduced closed helix
#: curve and its full sample loop.  A larger deviation would change the shape,
#: so the user must split the path into multiple sections.
CLOSED_HELIX_DEVIATION_LIMIT = 0.2

#: Radii below this count as zero.
RADIUS_TOL = 1e-9

#: Pitch values at or below this are refused.
PITCH_TOL = 1e-12

#: Fraction of the shorter adjoining piece used on each side of a sharp joint
#: to blend the frame from the incoming to the outgoing direction.
JOINT_BLEND_FRACTION = 0.25

HANDS = ("Right", "Left")
PITCH_MODES = ("Average", "Minimum", "Maximum")
CONDITIONS = ("Free", "Parallel", "Continuous")


class HelixError(ValueError):
    """A helix or spiral cannot be built from the given parameters."""


# -- small vector helpers ------------------------------------------------------


def _add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _scale(a, factor):
    return (a[0] * factor, a[1] * factor, a[2] * factor)


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _length(a):
    return math.sqrt(_dot(a, a))


def _unit(a):
    size = _length(a)
    if size < 1e-12:
        return (0.0, 0.0, 0.0)
    return _scale(a, 1.0 / size)


def _rotate(vector, axis, angle):
    """Rodrigues rotation of *vector* about *axis* by *angle* radians."""
    axis = _unit(axis)
    if _length(axis) < 1e-12:
        return tuple(vector)
    cosine = math.cos(angle)
    sine = math.sin(angle)
    return _add(
        _add(_scale(vector, cosine), _scale(_cross(axis, vector), sine)),
        _scale(axis, _dot(axis, vector) * (1.0 - cosine)),
    )


def _rotate_pair(first, second, axis, angle):
    """Rotate two vectors about one axis with one unit step and one trig pair."""
    axis = _unit(axis)
    if _length(axis) < 1e-12:
        return tuple(first), tuple(second)
    cosine = math.cos(angle)
    sine = math.sin(angle)
    one_minus = 1.0 - cosine

    def turned(vector):
        return _add(
            _add(_scale(vector, cosine), _scale(_cross(axis, vector), sine)),
            _scale(axis, _dot(axis, vector) * one_minus),
        )

    return turned(first), turned(second)


def _mod360(degrees):
    value = float(degrees) % 360.0
    if value < 1e-9 or value > 360.0 - 1e-9:
        return 0.0
    return value


# -- canonical directions ------------------------------------------------------


def canonical_normal(tangent):
    """12 o'clock normal for a travel direction: world up across *tangent*.

    World Z is used where the path is not nearly vertical; a path running
    nearly along Z falls back to world Y.  The result is a unit vector square
    to *tangent*.
    """
    tangent = _unit(tangent)
    if _length(tangent) < 1e-9:
        return (0.0, 1.0, 0.0)
    up = (0.0, 0.0, 1.0)
    if abs(_dot(tangent, up)) > 0.9:
        up = (0.0, 1.0, 0.0)
    normal = _sub(up, _scale(tangent, _dot(up, tangent)))
    normal = _unit(normal)
    if _length(normal) < 1e-9:
        # Defensive: a direction square to both helpers.
        for helper in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)):
            candidate = _cross(tangent, helper)
            if _length(candidate) > 0.2:
                return _unit(candidate)
        return (0.0, 1.0, 0.0)
    return normal


def plane_reference(normal, up=None):
    """12 o'clock reference in a plane with *normal*: *up* across it.

    Without *up*, world Z is used (world Y when the plane is nearly level).
    A view can pass its own up direction so a rotated view keeps its 12
    o'clock at the top of the screen.
    """
    normal = _unit(normal)
    if _length(normal) < 1e-9:
        return (0.0, 1.0, 0.0)
    if up is not None:
        try:
            candidate_up = _unit(tuple(float(c) for c in up))
        except (TypeError, ValueError):
            candidate_up = (0.0, 0.0, 0.0)
        if _length(candidate_up) > 1e-9:
            reference = _sub(
                candidate_up, _scale(normal, _dot(candidate_up, normal))
            )
            reference = _unit(reference)
            if _length(reference) > 1e-9:
                return reference
    up = (0.0, 0.0, 1.0)
    if abs(_dot(normal, up)) > 0.9:
        up = (0.0, 1.0, 0.0)
    reference = _sub(up, _scale(normal, _dot(up, normal)))
    reference = _unit(reference)
    if _length(reference) < 1e-9:
        for helper in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)):
            candidate = _cross(normal, helper)
            if _length(candidate) > 0.2:
                return _unit(candidate)
        return (0.0, 1.0, 0.0)
    return reference


def path_clock_direction(tangent, clock_degrees, normal=None):
    """Unit direction at *clock_degrees* in the frame across *tangent*."""
    tangent = _unit(tangent)
    if normal is None:
        normal = canonical_normal(tangent)
    else:
        normal = _sub(normal, _scale(tangent, _dot(normal, tangent)))
        normal = _unit(normal)
    right = _cross(tangent, normal)
    angle = math.radians(float(clock_degrees))
    return _add(_scale(normal, math.cos(angle)), _scale(right, math.sin(angle)))


def plane_clock_direction(normal, reference, clock_degrees):
    """Unit direction at *clock_degrees* in the plane with *normal*."""
    normal = _unit(normal)
    reference = _sub(reference, _scale(normal, _dot(reference, normal)))
    reference = _unit(reference)
    right = _cross(normal, reference)
    angle = math.radians(float(clock_degrees))
    return _add(_scale(reference, math.cos(angle)), _scale(right, math.sin(angle)))


def path_clock_angle(direction, tangent, normal=None):
    """Clock angle in degrees of *direction* across *tangent*."""
    tangent = _unit(tangent)
    if normal is None:
        normal = canonical_normal(tangent)
    else:
        normal = _sub(normal, _scale(tangent, _dot(normal, tangent)))
        normal = _unit(normal)
    right = _cross(tangent, normal)
    return _mod360(math.degrees(math.atan2(_dot(direction, right), _dot(direction, normal))))


def plane_clock_angle(direction, normal, reference):
    """Clock angle in degrees of *direction* in the plane with *normal*."""
    normal = _unit(normal)
    reference = _sub(reference, _scale(normal, _dot(reference, normal)))
    reference = _unit(reference)
    right = _cross(normal, reference)
    return _mod360(math.degrees(math.atan2(_dot(direction, right), _dot(direction, reference))))


def hand_sign(hand):
    """+1 for a Right-hand helix, -1 for a Left-hand helix."""
    return 1.0 if str(hand) == "Right" else -1.0


def spiral_clock_sign(hand):
    """Clock-angle change per turn in a flat spiral's head-on view.

    Right hand turns counter-clockwise in that view, so its clock angle
    decreases; Left hand turns clockwise, so its clock angle increases.
    """
    return -1.0 if str(hand) == "Right" else 1.0


# -- easing --------------------------------------------------------------------


def ease(u, start_condition, end_condition):
    """Eased progress for phase and radius.

    Free-Free is linear.  A Parallel or Continuous end eases the turn rate and
    the radius derivative to zero there, so the helix leaves or meets the
    mother line with its tangent parallel to it.
    """
    u = min(1.0, max(0.0, float(u)))
    start_eased = str(start_condition) in ("Parallel", "Continuous")
    end_eased = str(end_condition) in ("Parallel", "Continuous")
    if start_eased and end_eased:
        return 3.0 * u * u - 2.0 * u * u * u
    if start_eased:
        return 2.0 * u * u - u * u * u
    if end_eased:
        return u + u * u - u * u * u
    return u


def inverse_ease(value, start_condition, end_condition):
    """Solve ``ease(u) == value`` for ``u`` in ``[0, 1]``."""
    value = min(1.0, max(0.0, float(value)))
    if value <= 0.0:
        return 0.0
    if value >= 1.0:
        return 1.0
    start_eased = str(start_condition) in ("Parallel", "Continuous")
    end_eased = str(end_condition) in ("Parallel", "Continuous")
    if not start_eased and not end_eased:
        return value
    if not start_eased:
        return 1.0 - inverse_ease(1.0 - value, "Parallel", "Free")
    if not end_eased:
        # ease(u) = 2*u^2 - u^3 for a start-eased end.
        if value < 0.25:
            u = math.sqrt(value * 0.5)
        elif value > 0.75:
            u = 1.0 - (1.0 - value)
        else:
            u = value
        low, high = 0.0, 1.0
        for _ in range(30):
            u = min(high, max(low, u))
            residual = 2.0 * u * u - u * u * u - value
            if abs(residual) <= 1e-14:
                break
            if residual < 0.0:
                low = u
            else:
                high = u
            slope = 4.0 * u - 3.0 * u * u
            step = u - residual / slope if slope > 1e-9 else 0.5 * (low + high)
            if not low < step < high:
                step = 0.5 * (low + high)
            u = step
        return min(1.0, max(0.0, u))
    # Smoothstep 3*u^2 - 2*u^3 is symmetric: ease(1-u) == 1 - ease(u).
    if value > 0.5:
        return 1.0 - inverse_ease(1.0 - value, "Parallel", "Parallel")
    if value < 0.25:
        u = math.sqrt(value / 3.0)
    else:
        u = value
    low, high = 0.0, 1.0
    for _ in range(30):
        u = min(high, max(low, u))
        residual = 3.0 * u * u - 2.0 * u * u * u - value
        if abs(residual) <= 1e-14:
            break
        if residual < 0.0:
            low = u
        else:
            high = u
        slope = 6.0 * u * (1.0 - u)
        step = u - residual / slope if slope > 1e-9 else 0.5 * (low + high)
        if not low < step < high:
            step = 0.5 * (low + high)
        u = step
    return min(1.0, max(0.0, u))


# -- path pieces ---------------------------------------------------------------


def _arc_data(first, middle, last):
    """``(centre, normal, radius, start, across, sweep)`` of an arc, or None."""
    across = _sub(middle, first)
    along = _sub(last, first)
    area_vector = _cross(across, along)
    area = _length(area_vector)
    size = _length(across) * _length(along)
    if area <= 1e-12 * max(1.0, size):
        return None
    normal = _scale(area_vector, 1.0 / area)
    offset = _add(
        _scale(_cross(along, area_vector), _dot(across, across)),
        _scale(_cross(area_vector, across), _dot(along, along)),
    )
    centre = _add(first, _scale(offset, 1.0 / (2.0 * area * area)))
    radius = _length(_sub(first, centre))
    if radius < 1e-12:
        return None
    start = _unit(_sub(first, centre))
    side = _unit(_cross(normal, start))

    def turn(point):
        offset_point = _sub(point, centre)
        return math.atan2(_dot(offset_point, side), _dot(offset_point, start))

    sweep = math.remainder(turn(last), 2.0 * math.pi)
    middle_at = math.remainder(turn(middle), 2.0 * math.pi)
    if sweep > 0.0:
        if not 0.0 < middle_at < sweep:
            sweep -= 2.0 * math.pi
    elif not sweep < middle_at < 0.0:
        sweep += 2.0 * math.pi
    if abs(sweep) < 1e-12:
        return None
    return centre, normal, radius, start, side, sweep


class _Piece:
    """One oriented segment or arc of a path."""

    __slots__ = (
        "kind",
        "index",
        "reverse",
        "start_point",
        "end_point",
        "length",
        "start_position",
        "end_position",
        "start_tangent",
        "end_tangent",
        "_arc",
    )

    def __init__(self, kind, index, reverse, start_point, end_point, start_position,
                 end_position, length, start_tangent, end_tangent, arc=None):
        self.kind = kind
        self.index = index
        self.reverse = bool(reverse)
        self.start_point = start_point
        self.end_point = end_point
        self.start_position = start_position
        self.end_position = end_position
        self.length = length
        self.start_tangent = start_tangent
        self.end_tangent = end_tangent
        self._arc = arc

    def position(self, distance):
        distance = min(self.length, max(0.0, float(distance)))
        if self.kind == "Segment":
            if self.length < 1e-12:
                return self.start_position
            fraction = distance / self.length
            return _add(
                self.start_position,
                _scale(_sub(self.end_position, self.start_position), fraction),
            )
        centre, normal, radius, start, side, sweep = self._arc
        phi = sweep * (distance / self.length)
        return _add(
            centre,
            _add(
                _scale(start, radius * math.cos(phi)),
                _scale(side, radius * math.sin(phi)),
            ),
        )

    def tangent(self, distance):
        if self.kind == "Segment":
            return self.start_tangent
        centre, normal, radius, start, side, sweep = self._arc
        distance = min(self.length, max(0.0, float(distance)))
        phi = sweep * (distance / self.length)
        direction = _add(
            _scale(start, -math.sin(phi)), _scale(side, math.cos(phi))
        )
        if sweep < 0.0:
            direction = _scale(direction, -1.0)
        return _unit(direction)

def _frame_rotation(source_normal, source_binormal, target_normal, target_binormal):
    """``(axis, angle)`` of the rotation between two orthonormal frames."""
    source = (source_normal, source_binormal, _cross(source_normal, source_binormal))
    target = (target_normal, target_binormal, _cross(target_normal, target_binormal))
    matrix = [[0.0, 0.0, 0.0] for _ in range(3)]
    for index in range(3):
        b = target[index]
        a = source[index]
        for row in range(3):
            for column in range(3):
                matrix[row][column] += b[row] * a[column]
    m = matrix
    trace = m[0][0] + m[1][1] + m[2][2]
    if trace > 0.0:
        s = math.sqrt(max(0.0, trace + 1.0)) * 2.0
        w = 0.25 * s
        x = (m[2][1] - m[1][2]) / s
        y = (m[0][2] - m[2][0]) / s
        z = (m[1][0] - m[0][1]) / s
    elif m[0][0] > m[1][1] and m[0][0] > m[2][2]:
        s = math.sqrt(max(0.0, 1.0 + m[0][0] - m[1][1] - m[2][2])) * 2.0
        w = (m[2][1] - m[1][2]) / s
        x = 0.25 * s
        y = (m[0][1] + m[1][0]) / s
        z = (m[0][2] + m[2][0]) / s
    elif m[1][1] > m[2][2]:
        s = math.sqrt(max(0.0, 1.0 + m[1][1] - m[0][0] - m[2][2])) * 2.0
        w = (m[0][2] - m[2][0]) / s
        x = (m[0][1] + m[1][0]) / s
        y = 0.25 * s
        z = (m[1][2] + m[2][1]) / s
    else:
        s = math.sqrt(max(0.0, 1.0 + m[2][2] - m[0][0] - m[1][1])) * 2.0
        w = (m[1][0] - m[0][1]) / s
        x = (m[0][2] + m[2][0]) / s
        y = (m[1][2] + m[2][1]) / s
        z = 0.25 * s
    if w < 0.0:
        w, x, y, z = -w, -x, -y, -z
    size = math.sqrt(w * w + x * x + y * y + z * z)
    if size < 1e-12:
        return (1.0, 0.0, 0.0), 0.0
    w, x, y, z = w / size, x / size, y / size, z / size
    sin_half = math.sqrt(max(0.0, 1.0 - w * w))
    if sin_half < 1e-12:
        return (1.0, 0.0, 0.0), 0.0
    axis = (x / sin_half, y / sin_half, z / sin_half)
    angle = 2.0 * math.atan2(sin_half, w)
    return axis, angle


def _corner_rotation(old_tangent, new_tangent):
    """``(axis, angle, opposite)`` of the frame turn at a joint, or None."""
    old_tangent = _unit(old_tangent)
    new_tangent = _unit(new_tangent)
    if _length(old_tangent) < 1e-9 or _length(new_tangent) < 1e-9:
        return None
    cosine = max(-1.0, min(1.0, _dot(old_tangent, new_tangent)))
    if cosine > 1.0 - 1e-12:
        return None
    axis = _cross(old_tangent, new_tangent)
    if _length(axis) < 1e-9:
        # Opposite directions: turn half a turn about the incoming binormal.
        return None, math.pi, True
    return _unit(axis), math.acos(cosine), False


class _Corner:
    """One sharp joint where the frame turn is spread over a short blend."""

    __slots__ = ("axis", "angle", "opposite", "center", "half")

    def __init__(self, axis, angle, opposite, center, half):
        self.axis = axis
        self.angle = angle
        self.opposite = opposite
        self.center = center
        self.half = half

    def weight(self, distance):
        """Smoothstep of the blend at *distance* along the path."""
        if self.half <= 0.0:
            return 1.0 if distance > self.center else 0.0
        fraction = (distance - (self.center - self.half)) / (2.0 * self.half)
        if fraction <= 0.0:
            return 0.0
        if fraction >= 1.0:
            return 1.0
        return fraction * fraction * (3.0 - 2.0 * fraction)

    def turn(self, weight, normal, binormal, opposite_axis=None):
        """Rotate a frame by the blended share of this corner."""
        axis = self.axis
        if self.opposite:
            axis = binormal if opposite_axis is None else opposite_axis
        return _rotate_pair(normal, binormal, axis, self.angle * weight)


def _rotate_along_piece(piece, distance, normal, binormal):
    """Turn an orthonormal frame with *piece*, without projecting it."""
    if piece.kind == "Segment":
        return normal, binormal
    _centre, arc_normal, _radius, _start, _side, sweep = piece._arc
    distance = min(piece.length, max(0.0, float(distance)))
    phi = sweep * (distance / piece.length)
    if abs(phi) < 1e-15:
        return normal, binormal
    return _rotate_pair(normal, binormal, arc_normal, phi)


class Path:
    """A chain of oriented segments and arcs, or one circle."""

    def __init__(self, pieces):
        self.pieces = list(pieces)
        self.lengths = []
        total = 0.0
        for piece in self.pieces:
            self.lengths.append(total)
            total += piece.length
        self.total_length = total
        self.start_point = self.pieces[0].start_point
        self.end_point = self.pieces[-1].end_point
        self.start_position = self.pieces[0].start_position
        self.end_position = self.pieces[-1].end_position
        self.start_tangent = self.pieces[0].start_tangent
        self.end_tangent = self.pieces[-1].end_tangent
        self.closed = self.start_point == self.end_point
        self._joint_corners = [None] * max(0, len(self.pieces) - 1)
        for index in range(len(self.pieces) - 1):
            piece = self.pieces[index]
            following = self.pieces[index + 1]
            rotation = _corner_rotation(
                piece.end_tangent, following.start_tangent
            )
            if rotation is None:
                continue
            axis, angle, opposite = rotation
            half = JOINT_BLEND_FRACTION * min(piece.length, following.length)
            center = self.lengths[index] + piece.length
            self._joint_corners[index] = _Corner(
                axis, angle, opposite, center, half
            )
        self._frame_cache = {}
        self.sharp_seam = False
        self.seam_tangent = self.start_tangent
        self.seam_normal = canonical_normal(self.start_tangent)
        self.seam_binormal = _cross(self.seam_tangent, self.seam_normal)
        self._seam_window = 0.0
        self._end_axis = (1.0, 0.0, 0.0)
        self._end_angle = 0.0
        if self.closed:
            rotation = _corner_rotation(self.end_tangent, self.start_tangent)
            if rotation is not None:
                self.sharp_seam = True
                first_piece = self.pieces[0]
                last_piece = self.pieces[-1]
                direction = _add(
                    last_piece.end_tangent, first_piece.start_tangent
                )
                if _length(direction) > 1e-9:
                    seam_tangent = _unit(direction)
                else:
                    seam_tangent = _unit(
                        _cross(
                            first_piece.start_tangent,
                            canonical_normal(first_piece.start_tangent),
                        )
                    )
                axis = _cross(
                    first_piece.start_tangent, last_piece.end_tangent
                )
                if _length(axis) > 1e-9:
                    seam_normal = _unit(axis)
                    preferred = canonical_normal(seam_tangent)
                    if _dot(seam_normal, preferred) < -1e-9:
                        seam_normal = _scale(seam_normal, -1.0)
                    seam_normal = _sub(
                        seam_normal,
                        _scale(seam_tangent, _dot(seam_normal, seam_tangent)),
                    )
                    seam_normal = _unit(seam_normal)
                else:
                    seam_normal = canonical_normal(seam_tangent)
                self.seam_tangent = _unit(seam_tangent)
                self.seam_normal = _unit(seam_normal)
                self.seam_binormal = _cross(
                    self.seam_tangent, self.seam_normal
                )
                self._seam_window = (
                    2.0
                    * JOINT_BLEND_FRACTION
                    * min(first_piece.length, last_piece.length)
                )
                normal = self.seam_normal
                binormal = self.seam_binormal
                last_index = len(self.pieces) - 1
                for index, piece in enumerate(self.pieces):
                    normal, binormal = _rotate_along_piece(
                        piece, piece.length, normal, binormal
                    )
                    if index < last_index:
                        corner = self._joint_corners[index]
                        if corner is not None:
                            axis = binormal if corner.opposite else None
                            normal, binormal = corner.turn(
                                1.0, normal, binormal, axis
                            )
                self._end_axis, self._end_angle = _frame_rotation(
                    normal, binormal, self.seam_normal, self.seam_binormal
                )

    def _locate(self, distance):
        distance = min(self.total_length, max(0.0, float(distance)))
        index = len(self.pieces) - 1
        for position, start in enumerate(self.lengths):
            if distance <= start + self.pieces[position].length + 1e-12:
                index = position
                break
        piece = self.pieces[index]
        local = min(piece.length, max(0.0, distance - self.lengths[index]))
        return index, piece, local

    def position(self, distance):
        _index, piece, local = self._locate(distance)
        return piece.position(local)

    def tangent(self, distance):
        _index, piece, local = self._locate(distance)
        return piece.tangent(local)

    def _start_frame(self, initial_normal):
        if self.sharp_seam:
            return self.seam_normal
        first = self.pieces[0]
        tangent = first.start_tangent
        if initial_normal is None:
            normal = canonical_normal(tangent)
        else:
            normal = _unit(
                _sub(initial_normal, _scale(tangent, _dot(initial_normal, tangent)))
            )
            if _length(normal) < 1e-9:
                normal = canonical_normal(tangent)
        return normal

    def _apply_seam_correction(self, normal, binormal, distance):
        if not self.sharp_seam:
            return normal, binormal
        if distance >= self.total_length - 1e-12:
            return self.seam_normal, self.seam_binormal
        if self._end_angle <= 1e-12 or self._seam_window <= 0.0:
            return normal, binormal
        begin = self.total_length - self._seam_window
        if distance <= begin:
            return normal, binormal
        fraction = min(1.0, max(0.0, (distance - begin) / self._seam_window))
        weight = fraction * fraction * (3.0 - 2.0 * fraction)
        angle = self._end_angle * weight
        return (
            _rotate(normal, self._end_axis, angle),
            _rotate(binormal, self._end_axis, angle),
        )

    def _frame_bases(self, normal, binormal):
        """Per-piece transported frames for one start frame, cached."""
        key = (tuple(normal), tuple(binormal))
        cached = self._frame_cache.get(key)
        if cached is not None:
            return cached
        count = len(self.pieces)
        enters = [(normal, binormal)]
        for index in range(1, count):
            step_normal, step_binormal = enters[index - 1]
            if index >= 2:
                corner = self._joint_corners[index - 2]
                if corner is not None:
                    axis = step_binormal if corner.opposite else None
                    step_normal, step_binormal = corner.turn(
                        1.0, step_normal, step_binormal, axis
                    )
            piece = self.pieces[index - 1]
            step_normal, step_binormal = _rotate_along_piece(
                piece, piece.length, step_normal, step_binormal
            )
            enters.append((step_normal, step_binormal))
        full_before = [enters[0]]
        for index in range(1, count):
            corner = self._joint_corners[index - 1]
            if corner is None:
                full_before.append(enters[index])
                continue
            step_normal, step_binormal = enters[index]
            axis = step_binormal if corner.opposite else None
            full_before.append(
                corner.turn(1.0, step_normal, step_binormal, axis)
            )
        cached = (enters, full_before)
        self._frame_cache[key] = cached
        return cached

    def _frame_sample(self, distance, initial_normal=None):
        """``(position, tangent, normal, binormal)`` with a blended frame."""
        distance = min(self.total_length, max(0.0, float(distance)))
        normal = self._start_frame(initial_normal)
        if self.sharp_seam:
            binormal = self.seam_binormal
        else:
            binormal = _cross(self.pieces[0].start_tangent, normal)
        enters, full_before = self._frame_bases(normal, binormal)
        last_index = len(self.pieces) - 1
        index = bisect_right(self.lengths, distance) - 1
        if index < 0:
            index = 0
        elif index > last_index:
            index = last_index
        piece = self.pieces[index]
        local = min(piece.length, max(0.0, distance - self.lengths[index]))
        if index > 0:
            corner = self._joint_corners[index - 1]
            base_normal, base_binormal = enters[index]
            if corner is None:
                normal, binormal = base_normal, base_binormal
            else:
                weight = corner.weight(distance)
                if weight >= 1.0:
                    normal, binormal = full_before[index]
                elif weight <= 0.0:
                    normal, binormal = base_normal, base_binormal
                else:
                    axis = base_binormal if corner.opposite else None
                    normal, binormal = corner.turn(
                        weight, base_normal, base_binormal, axis
                    )
        else:
            normal, binormal = enters[0]
        tangent = piece.tangent(local)
        piece_normal, piece_binormal = normal, binormal
        normal, binormal = _rotate_along_piece(piece, local, normal, binormal)
        if index < last_index:
            corner = self._joint_corners[index]
            if corner is not None:
                weight = corner.weight(distance)
                if weight > 0.0:
                    opposite_axis = None
                    if corner.opposite:
                        _end_normal, opposite_axis = _rotate_along_piece(
                            piece,
                            piece.length,
                            piece_normal,
                            piece_binormal,
                        )
                    normal, binormal = corner.turn(
                        weight, normal, binormal, opposite_axis
                    )
        if index == last_index:
            normal, binormal = self._apply_seam_correction(
                normal, binormal, distance
            )
        return piece.position(local), tangent, normal, binormal

    def sample(self, distance, initial_normal=None):
        """``(position, tangent, normal, binormal)`` at *distance* in one walk."""
        return self._frame_sample(distance, initial_normal)

    def frame(self, distance, initial_normal=None):
        """Smoothed parallel-transported ``(normal, binormal)`` at *distance*."""
        _position, _tangent, normal, binormal = self._frame_sample(
            distance, initial_normal
        )
        return normal, binormal


def _make_piece(
    kind, index, reverse, points, segments, arcs, circles=(), circle_normals=()
):
    """Build one oriented piece, or raise :class:`HelixError`."""
    if kind == "Segment":
        if not 0 <= index < len(segments):
            raise HelixError("The path names a segment that does not exist.")
        first, last = segments[index]
        if not (0 <= first < len(points) and 0 <= last < len(points)):
            raise HelixError("The path names a segment with a missing point.")
        start_point, end_point = (last, first) if reverse else (first, last)
        start_position = tuple(float(c) for c in points[start_point])
        end_position = tuple(float(c) for c in points[end_point])
        delta = _sub(end_position, start_position)
        length = _length(delta)
        if length < 1e-12:
            raise HelixError("A segment on the path has no length.")
        tangent = _unit(delta)
        return _Piece(
            "Segment", index, reverse, start_point, end_point,
            start_position, end_position, length, tangent, tangent,
        )
    if kind == "Arc":
        if not 0 <= index < len(arcs):
            raise HelixError("The path names an arc that does not exist.")
        triple = tuple(int(ref) for ref in arcs[index])
        if len(triple) != 3 or not all(0 <= ref < len(points) for ref in triple):
            raise HelixError("The path names an arc with a missing point.")
        if reverse:
            triple = (triple[2], triple[1], triple[0])
        first, middle, last = (tuple(float(c) for c in points[ref]) for ref in triple)
        data = _arc_data(first, middle, last)
        if data is None:
            raise HelixError("An arc on the path has collapsed to a straight line.")
        centre, normal, radius, start, side, sweep = data
        length = radius * abs(sweep)
        if length < 1e-12:
            raise HelixError("An arc on the path has no length.")
        start_tangent = _unit(_cross(normal, _sub(first, centre)))
        end_tangent = _unit(_cross(normal, _sub(last, centre)))
        return _Piece(
            "Arc", index, reverse, triple[0], triple[2],
            first, last, length, start_tangent, end_tangent, arc=data,
        )
    if kind == "Circle":
        if not 0 <= index < len(circles):
            raise HelixError("The path names a circle that does not exist.")
        try:
            centre_index, rim_index = (int(ref) for ref in circles[index])
        except (TypeError, ValueError):
            raise HelixError("The path names a circle with missing points.")
        if not (
            0 <= centre_index < len(points) and 0 <= rim_index < len(points)
        ):
            raise HelixError("The path names a circle with a missing point.")
        normal = (0.0, 0.0, 1.0)
        if index < len(circle_normals):
            try:
                normal = _unit(
                    tuple(float(c) for c in circle_normals[index])
                )
            except (TypeError, ValueError):
                normal = (0.0, 0.0, 0.0)
        if _length(normal) < 1e-9:
            raise HelixError("The circle on the path has no plane.")
        centre = tuple(float(c) for c in points[centre_index])
        rim = tuple(float(c) for c in points[rim_index])
        offset = _sub(rim, centre)
        across = _sub(offset, _scale(normal, _dot(offset, normal)))
        radius = _length(across)
        if radius < 1e-12:
            raise HelixError("The circle on the path has no radius.")
        start = _unit(across)
        side = _unit(_cross(normal, start))
        start_position = _add(centre, across)
        sweep = -2.0 * math.pi if reverse else 2.0 * math.pi
        tangent = _scale(side, -1.0 if reverse else 1.0)
        length = 2.0 * math.pi * radius
        arc = (centre, normal, radius, start, side, sweep)
        return _Piece(
            "Circle", index, reverse, rim_index, rim_index,
            start_position, start_position, length, tangent, tangent, arc=arc,
        )
    raise HelixError("A path can only use segments, arcs or one circle.")


def order_path_refs(
    points,
    segments,
    arcs,
    segment_indices=(),
    arc_indices=(),
    circle_indices=(),
    circles=(),
    circle_normals=(),
):
    """Order selected segments, arcs or one circle into one path.

    Returns a list of ``[kind, index, reverse]`` entries, where *reverse* is
    true when the piece is traversed from its stored end to its stored start.
    A circuit is allowed: its ordering starts at the first selected piece.  A
    circle is already a closed circuit, so it must be selected alone.
    Raises :class:`HelixError` when the selection is empty, disconnected,
    branched, mixed with a circle, or has a piece with no length.
    """
    selected_circles = []
    for index in circle_indices:
        try:
            index = int(index)
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(circles):
            selected_circles.append(index)
    pieces = []
    for index in segment_indices:
        try:
            index = int(index)
            start, end = segments[index]
        except (IndexError, TypeError, ValueError):
            continue
        pieces.append(("Segment", index, int(start), int(end)))
    for index in arc_indices:
        try:
            index = int(index)
            start, _middle, end = arcs[index]
        except (IndexError, TypeError, ValueError):
            continue
        pieces.append(("Arc", index, int(start), int(end)))
    if selected_circles:
        if pieces:
            raise HelixError(
                "A circle is already a closed path; select the circle alone."
            )
        if len(set(selected_circles)) > 1:
            raise HelixError("Select one circle for the mother path.")
        return [["Circle", int(selected_circles[0]), False]]
    if not pieces:
        raise HelixError(
            "Select a contiguous chain of segments and arcs, or one circle, "
            "or one point for a flat spiral."
        )
    # A piece whose two ends are the same point has no direction and cannot be
    # part of an open chain.
    for kind, index, start, end in pieces:
        if start == end:
            raise HelixError(
                "The selected path has a piece with no length; give it length "
                "or leave it out."
            )
    adjacency = {}
    for position, (kind, index, start, end) in enumerate(pieces):
        adjacency.setdefault(start, []).append((position, end))
        adjacency.setdefault(end, []).append((position, start))
    for point, links in adjacency.items():
        if len(links) > 2:
            raise HelixError(
                "The selected path branches; select one contiguous chain of "
                "segments and arcs."
            )
    ends = [point for point, links in adjacency.items() if len(links) == 1]
    if len(ends) not in (0, 2):
        raise HelixError(
            "The selected path is disconnected; select one contiguous chain of "
            "segments and arcs."
        )
    first = pieces[0]
    if not ends:
        # A circuit starts at the first selected piece and runs around it.
        start_point = first[2]
    elif first[2] in ends:
        start_point = first[2]
    elif first[3] in ends:
        start_point = first[3]
    else:
        start_point = ends[0]
    ordered = []
    used = set()
    current = start_point
    while True:
        step = None
        for position, other in adjacency.get(current, []):
            if position not in used:
                step = (position, other)
                break
        if step is None:
            break
        position, other = step
        used.add(position)
        kind, index, start, end = pieces[position]
        reverse = current == end
        ordered.append([kind, index, bool(reverse)])
        current = other
    if len(ordered) != len(pieces):
        raise HelixError(
            "The selected path is disconnected; select one contiguous chain of "
            "segments and arcs."
        )
    return ordered


def path_from_pieces(
    points, segments, arcs, path_refs, circles=(), circle_normals=()
):
    """Rebuild a stored oriented path, or return ``None`` when it is broken.

    *path_refs* is a list of ``[kind, index, reverse]`` entries in path order.
    The pieces must still meet at shared points; a path whose geometry was
    deleted or pulled apart has no helix to draw.  A circle is a closed path of
    its own, so it cannot mix with other pieces.
    """
    if not path_refs:
        return None
    pieces = []
    try:
        for entry in path_refs:
            kind, index, reverse = entry[0], int(entry[1]), bool(entry[2])
            pieces.append(
                _make_piece(
                    kind, index, reverse, points, segments, arcs,
                    circles, circle_normals,
                )
            )
    except (HelixError, IndexError, TypeError, ValueError):
        return None
    if len(pieces) > 1 and any(piece.kind == "Circle" for piece in pieces):
        return None
    for first, second in zip(pieces, pieces[1:]):
        if first.end_point != second.start_point:
            return None
    return Path(pieces)


# -- validation ----------------------------------------------------------------


def validate_parameters(
    kind,
    hand,
    pitch,
    pitch_mode="Average",
    start_radius=0.0,
    end_radius=0.0,
    start_condition="Free",
    end_condition="Free",
    closed=False,
):
    """Check the dialog values and return them normalised.

    Raises :class:`HelixError` with a message that can be shown to the user.
    """
    closed = bool(closed)
    kind = str(kind)
    if kind not in ("path", "spiral"):
        raise HelixError("Unknown helix kind.")
    hand = str(hand)
    if hand not in HANDS:
        raise HelixError("Hand must be Right or Left.")
    try:
        pitch = float(pitch)
    except (TypeError, ValueError):
        raise HelixError("Pitch must be a number.") from None
    if not math.isfinite(pitch) or pitch <= PITCH_TOL:
        raise HelixError("Pitch must be greater than zero.")
    try:
        start_radius = float(start_radius)
        end_radius = float(end_radius)
    except (TypeError, ValueError):
        raise HelixError("Radii must be numbers.") from None
    if not math.isfinite(start_radius) or not math.isfinite(end_radius):
        raise HelixError("Radii must be finite.")
    if start_radius < 0.0 or end_radius < 0.0:
        raise HelixError("Radii cannot be negative.")
    pitch_mode = str(pitch_mode)
    start_condition = str(start_condition)
    end_condition = str(end_condition)
    if kind == "spiral":
        if closed:
            raise HelixError("Only a helix along a path can be closed.")
        if abs(end_radius - start_radius) <= RADIUS_TOL:
            raise HelixError(
                "A flat spiral needs different start and end radii."
            )
        if start_radius <= RADIUS_TOL and end_radius <= RADIUS_TOL:
            raise HelixError("Start and end radius cannot both be zero.")
        return {
            "kind": kind,
            "hand": hand,
            "pitch": pitch,
            "pitch_mode": "Average",
            "start_radius": start_radius,
            "end_radius": end_radius,
            "start_condition": "Free",
            "end_condition": "Free",
            "closed": False,
        }
    if pitch_mode not in PITCH_MODES:
        raise HelixError("Pitch mode must be Average, Minimum or Maximum.")
    if start_condition not in CONDITIONS:
        raise HelixError("Start condition must be Free, Parallel or Continuous.")
    if end_condition not in CONDITIONS:
        raise HelixError("End condition must be Free, Parallel or Continuous.")
    if start_condition == "Continuous":
        start_radius = 0.0
    if end_condition == "Continuous":
        end_radius = 0.0
    if start_radius <= RADIUS_TOL and end_radius <= RADIUS_TOL:
        raise HelixError("Start and end radius cannot both be zero.")
    if closed:
        if start_condition != end_condition:
            raise HelixError(
                "A closed helix needs the same start and end condition."
            )
        if abs(end_radius - start_radius) > RADIUS_TOL:
            raise HelixError(
                "A closed helix needs the same start and end radius."
            )
    return {
        "kind": kind,
        "hand": hand,
        "pitch": pitch,
        "pitch_mode": pitch_mode,
        "start_radius": start_radius,
        "end_radius": end_radius,
        "start_condition": start_condition,
        "end_condition": end_condition,
        "closed": closed,
    }


# -- curve generation ----------------------------------------------------------


def _sample_count(turns):
    turns = max(0.0, float(turns))
    return min(
        MAX_SAMPLES,
        max(16, int(math.ceil(turns * SAMPLES_PER_TURN)) + 1),
    )


def path_helix_point(
    path,
    u,
    hand,
    turns,
    start_phase,
    start_radius,
    end_radius,
    start_condition,
    end_condition,
    initial_normal=None,
):
    """One point of a path helix at path fraction *u* in ``[0, 1]``."""
    u = min(1.0, max(0.0, float(u)))
    eased = ease(u, start_condition, end_condition)
    distance = path.total_length * u
    position, _tangent, normal, binormal = path.sample(distance, initial_normal)
    phase = float(start_phase) + hand_sign(hand) * 2.0 * math.pi * float(turns) * eased
    radius = float(start_radius) + (float(end_radius) - float(start_radius)) * eased
    direction = _add(
        _scale(normal, math.cos(phase)), _scale(binormal, math.sin(phase))
    )
    return _add(position, _scale(direction, radius))


def path_helix_points(
    path,
    hand,
    turns,
    start_phase,
    start_radius,
    end_radius,
    start_condition,
    end_condition,
    initial_normal=None,
):
    """Sample the helix along *path*."""
    turns = float(turns)
    if turns < 1.0 - 1e-9:
        raise HelixError("A path helix needs at least one turn.")
    if turns > MAX_TURNS + 1e-9:
        raise HelixError(
            "The helix needs more than {} turns; increase the pitch or shorten "
            "the path.".format(int(MAX_TURNS))
        )
    count = _sample_count(turns)
    return [
        path_helix_point(
            path,
            step / (count - 1),
            hand,
            turns,
            start_phase,
            start_radius,
            end_radius,
            start_condition,
            end_condition,
            initial_normal,
        )
        for step in range(count)
    ]


def spiral_points(
    centre,
    normal,
    reference,
    hand,
    turns,
    start_phase,
    start_radius,
    end_radius,
):
    """Sample a flat spiral in the plane with *normal*."""
    turns = float(turns)
    if turns <= 0.0:
        raise HelixError("A flat spiral needs more than zero turns.")
    if turns > MAX_TURNS + 1e-9:
        raise HelixError(
            "The spiral needs more than {} turns; increase the pitch or reduce "
            "the radius difference.".format(int(MAX_TURNS))
        )
    normal = _unit(normal)
    reference = _sub(reference, _scale(normal, _dot(reference, normal)))
    reference = _unit(reference)
    if _length(normal) < 1e-9 or _length(reference) < 1e-9:
        raise HelixError("The spiral plane is not valid.")
    right = _cross(normal, reference)
    centre = tuple(float(c) for c in centre)
    sign = spiral_clock_sign(hand)
    count = _sample_count(turns)
    points = []
    for step in range(count):
        u = step / (count - 1)
        phase = float(start_phase) + sign * 2.0 * math.pi * turns * u
        radius = float(start_radius) + (float(end_radius) - float(start_radius)) * u
        direction = _add(
            _scale(reference, math.cos(phase)), _scale(right, math.sin(phase))
        )
        points.append(_add(centre, _scale(direction, radius)))
    return points


def _gap_at_progress(
    path,
    progress,
    turns,
    hand,
    start_phase,
    start_radius,
    end_radius,
    start_condition,
    end_condition,
    initial_normal,
):
    """Distance between matching points at progress *progress* and +1 turn."""
    s0 = progress / turns
    s1 = (progress + 1.0) / turns
    u0 = inverse_ease(s0, start_condition, end_condition)
    u1 = inverse_ease(s1, start_condition, end_condition)
    length = path.total_length
    p0, _t0, n0, b0 = path.sample(length * u0, initial_normal)
    p1, _t1, n1, b1 = path.sample(length * u1, initial_normal)
    # The two points are one turn apart, so their phase and direction are the
    # same angular value; only the transported frame and radius differ.
    phase = float(start_phase) + hand_sign(hand) * 2.0 * math.pi * float(
        turns
    ) * s0
    cosine = math.cos(phase)
    sine = math.sin(phase)
    radius0 = float(start_radius) + (float(end_radius) - float(start_radius)) * s0
    radius1 = float(start_radius) + (float(end_radius) - float(start_radius)) * s1
    x0 = p0[0] + radius0 * (cosine * n0[0] + sine * b0[0])
    y0 = p0[1] + radius0 * (cosine * n0[1] + sine * b0[1])
    z0 = p0[2] + radius0 * (cosine * n0[2] + sine * b0[2])
    x1 = p1[0] + radius1 * (cosine * n1[0] + sine * b1[0])
    y1 = p1[1] + radius1 * (cosine * n1[1] + sine * b1[1])
    z1 = p1[2] + radius1 * (cosine * n1[2] + sine * b1[2])
    dx = x1 - x0
    dy = y1 - y0
    dz = z1 - z0
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def path_gap_stats(
    path,
    hand,
    turns,
    start_phase,
    start_radius,
    end_radius,
    start_condition,
    end_condition,
    initial_normal=None,
):
    """Gap statistics between matching points on neighbouring turns.

    Matching points have phase progress ``p`` and ``p + 1`` turns.  The phase
    progress runs from 0 to *turns*; the gaps are sampled across the whole
    overlap.  Local extrema between samples are refined, and the boundaries
    between path pieces are probed on both sides so a sharp corner cannot
    hide the true minimum or maximum.  Returns ``{"Average", "Minimum",
    "Maximum", "count"}``.
    """
    turns = float(turns)
    if turns < 1.0 - 1e-9:
        return None
    span = max(0.0, turns - 1.0)

    def gap(progress):
        return _gap_at_progress(
            path,
            progress,
            turns,
            hand,
            start_phase,
            start_radius,
            end_radius,
            start_condition,
            end_condition,
            initial_normal,
        )

    if span <= 1e-12:
        grid = [0.0]
    else:
        count = min(
            MAX_SAMPLES,
            max(2, int(math.ceil(span * SAMPLES_PER_TURN)) + 1),
        )
        grid = [span * step / (count - 1) for step in range(count)]
    grid_gaps = [gap(progress) for progress in grid]
    if len(grid_gaps) > 1:
        average = (
            sum(grid_gaps) - 0.5 * (grid_gaps[0] + grid_gaps[-1])
        ) / (len(grid_gaps) - 1)
    else:
        average = grid_gaps[0]

    values = dict(zip(grid, grid_gaps))
    # A pair can touch a joint in the mother path.  The frame turns quickly
    # near there, so probe both sides of every joint for either point of the pair.
    total = float(getattr(path, "total_length", 0.0) or 0.0)
    if span > 1e-12 and total > 1e-12:
        pieces = list(getattr(path, "pieces", ()) or ())
        cumulative = 0.0
        for piece in pieces[:-1]:
            cumulative += float(piece.length)
            fraction = min(1.0, max(0.0, cumulative / total))
            boundary = turns * ease(fraction, start_condition, end_condition)
            for base in (boundary, boundary - 1.0):
                for offset in (-1e-5, 0.0, 1e-5):
                    candidate = base + offset
                    if 0.0 < candidate < span:
                        if candidate not in values:
                            values[candidate] = gap(candidate)
                    elif candidate <= 0.0 and 0.0 not in values:
                        values[0.0] = gap(0.0)
                    elif candidate >= span and span not in values:
                        values[span] = gap(span)

    def refine(left, right, find_minimum):
        ratio = 0.6180339887498949
        low, high = left, right
        first = high - ratio * (high - low)
        second = low + ratio * (high - low)
        first_value = gap(first)
        second_value = gap(second)
        for _ in range(14):
            if find_minimum:
                if first_value <= second_value:
                    high, second, second_value = second, first, first_value
                    first = high - ratio * (high - low)
                    first_value = gap(first)
                else:
                    low, first, first_value = first, second, second_value
                    second = low + ratio * (high - low)
                    second_value = gap(second)
            else:
                if first_value >= second_value:
                    high, second, second_value = second, first, first_value
                    first = high - ratio * (high - low)
                    first_value = gap(first)
                else:
                    low, first, first_value = first, second, second_value
                    second = low + ratio * (high - low)
                    second_value = gap(second)
        return gap(0.5 * (low + high))

    if len(grid_gaps) >= 3:
        minima = []
        maxima = []
        for index in range(1, len(grid_gaps) - 1):
            if (
                grid_gaps[index] <= grid_gaps[index - 1]
                and grid_gaps[index] <= grid_gaps[index + 1]
            ):
                minima.append((grid_gaps[index], index))
            if (
                grid_gaps[index] >= grid_gaps[index - 1]
                and grid_gaps[index] >= grid_gaps[index + 1]
            ):
                maxima.append((grid_gaps[index], index))
        for _value, index in sorted(minima)[:4]:
            values[("min", index)] = refine(
                grid[index - 1], grid[index + 1], True
            )
        for _value, index in sorted(maxima, reverse=True)[:4]:
            values[("max", index)] = refine(
                grid[index - 1], grid[index + 1], False
            )

    gap_values = [
        value
        for key, value in values.items()
        if isinstance(key, float)
    ]
    refined = [
        value
        for key, value in values.items()
        if not isinstance(key, float)
    ]
    candidates = gap_values + refined
    if not candidates:
        return None
    return {
        "Average": average,
        "Minimum": min(candidates),
        "Maximum": max(candidates),
        "count": len(grid_gaps),
    }


def _straight_constant_path(path, start_radius, end_radius, start_condition, end_condition):
    """Whether every gap is simply ``length / turns``."""
    if str(start_condition) != "Free" or str(end_condition) != "Free":
        return False
    if abs(float(end_radius) - float(start_radius)) > RADIUS_TOL:
        return False
    pieces = list(getattr(path, "pieces", ()) or ())
    if not pieces:
        return False
    first_tangent = pieces[0].start_tangent
    for piece in pieces:
        if piece.kind != "Segment":
            return False
        if _dot(piece.start_tangent, first_tangent) < 1.0 - 1e-9:
            return False
    return True


def solve_turns_for_pitch(
    path,
    pitch,
    pitch_mode,
    hand,
    start_phase,
    start_radius,
    end_radius,
    start_condition,
    end_condition,
    initial_normal=None,
):
    """Find the turn count whose gap statistic matches *pitch*.

    Returns ``(turns, warning)``.  The turn count is at least 1 and at most
    :data:`MAX_TURNS`; an open helix on a closed path uses at least 2 turns so
    consecutive turns do not fall on the same start point.  When the requested
    pitch is larger than the gap of the smallest turn count, that count is used
    and *warning* says so.
    """
    pitch = float(pitch)
    if not math.isfinite(pitch) or pitch <= PITCH_TOL:
        raise HelixError("Pitch must be greater than zero.")
    if pitch_mode not in PITCH_MODES:
        raise HelixError("Pitch mode must be Average, Minimum or Maximum.")
    length = float(getattr(path, "total_length", 0.0) or 0.0)
    if length <= 1e-12:
        raise HelixError("The path is too short for a helix.")

    too_small = (
        "Pitch is too small for this path: it needs more than {} turns. "
        "Increase the pitch or shorten the path."
    ).format(int(MAX_TURNS))
    if _straight_constant_path(
        path, start_radius, end_radius, start_condition, end_condition
    ):
        turns = length / pitch
        if turns <= 1.0 + 1e-9:
            warning = ""
            if length < pitch - 1e-6 * max(1.0, pitch):
                warning = (
                    "Pitch is larger than the path allows for one turn; using "
                    "one turn with a pitch of {:.6g}.".format(length)
                )
            return 1.0, warning
        if turns > MAX_TURNS + 1e-9:
            raise HelixError(too_small)
        return turns, ""

    def statistic(turns):
        stats = path_gap_stats(
            path,
            hand,
            turns,
            start_phase,
            start_radius,
            end_radius,
            start_condition,
            end_condition,
            initial_normal,
        )
        if stats is None:
            raise HelixError("The path is too short for a helix.")
        return stats[pitch_mode]

    closed_path = bool(getattr(path, "closed", False))
    minimum_turns = 2.0 if closed_path else 1.0
    one = statistic(minimum_turns)
    if one <= pitch + 1e-9 * max(1.0, pitch):
        warning = ""
        if one < pitch - 1e-6 * max(1.0, pitch):
            if closed_path:
                warning = (
                    "Pitch is larger than the closed path allows; using "
                    "{:.6g} turns with a pitch of {:.6g}."
                ).format(minimum_turns, one)
            else:
                warning = (
                    "Pitch is larger than the path allows for one turn; using "
                    "one turn with a pitch of {:.6g}."
                ).format(one)
        return minimum_turns, warning
    # Work in x = 1 / turns: the gap is close to linear in x, so an Illinois
    # secant search reaches the root in a few gap evaluations instead of 60.
    x_low, x_high = 1.0 / MAX_TURNS, 1.0 / minimum_turns
    guess = min(MAX_TURNS, max(minimum_turns, length / pitch))
    guess_x = 1.0 / guess
    guess_error = statistic(guess) - pitch
    if abs(guess_error) <= max(1e-5 * pitch, 1e-8):
        return guess, ""
    if guess_error > 0.0:
        x_high, f_high = guess_x, guess_error
        f_low = statistic(MAX_TURNS) - pitch
        if f_low > 1e-9 * max(1.0, pitch):
            raise HelixError(too_small)
    else:
        x_low, f_low = guess_x, guess_error
        f_high = one - pitch
    best_turns = guess
    best_error = abs(guess_error)
    target = max(1e-5 * pitch, 1e-8)
    side = 0
    for _ in range(40):
        denominator = f_high - f_low
        if denominator:
            x = x_low - f_low * (x_high - x_low) / denominator
        else:
            x = 0.5 * (x_low + x_high)
        if not x_low < x < x_high:
            x = 0.5 * (x_low + x_high)
        turns = 1.0 / x
        error = statistic(turns) - pitch
        if abs(error) < best_error:
            best_error = abs(error)
            best_turns = turns
        if abs(error) <= target:
            return turns, ""
        if error > 0.0:
            x_high, f_high = x, error
            if side == 1:
                f_low *= 0.5
            side = 1
        else:
            x_low, f_low = x, error
            if side == -1:
                f_high *= 0.5
            side = -1
        if x_high - x_low <= 1e-11 * max(1.0, x_high):
            break
    return best_turns, ""


def path_closed_turn_fraction(path, hand, start_phase, initial_normal=None):
    """Fraction of a turn needed to close a helix on a closed path.

    This compares the start radial direction with the same world direction at
    the end of the loop.  For a smooth planar loop the fraction is zero, so
    integer turn counts close the curve.  A nonplanar loop can add a twist
    offset; the hand decides the direction of that offset.
    """
    if not getattr(path, "closed", False):
        raise HelixError(
            "A closed helix needs a mother path that forms a circuit."
        )
    if getattr(path, "sharp_seam", False):
        # The seam frame is the same at both ends, so integer turns close the
        # curve for either hand and any start clock.
        return 0.0
    normal_start = path._start_frame(initial_normal)
    tangent_start = path.start_tangent
    binormal_start = _cross(tangent_start, normal_start)
    theta = float(start_phase)
    direction = _add(
        _scale(normal_start, math.cos(theta)),
        _scale(binormal_start, math.sin(theta)),
    )
    normal_end, binormal_end = path.frame(path.total_length, normal_start)
    if abs(_dot(direction, path.end_tangent)) > 1e-6:
        raise HelixError(
            "A closed helix needs a smooth or planar seam at the mother path start."
        )
    phi = math.atan2(
        _dot(direction, binormal_end), _dot(direction, normal_end)
    )
    fraction = (
        hand_sign(hand) * (phi - theta) / (2.0 * math.pi)
    ) % 1.0
    if fraction < 1e-9 or fraction > 1.0 - 1e-9:
        fraction = 0.0
    return fraction


def closed_turn_counts(path, hand, start_phase, initial_normal=None):
    """Turn counts that close a helix on *path*, in ascending order."""
    fraction = path_closed_turn_fraction(
        path, hand, start_phase, initial_normal
    )
    first_k = int(math.ceil(1.0 - fraction - 1e-9))
    last_k = int(math.floor(MAX_TURNS - fraction + 1e-9))
    turns = []
    for k in range(first_k, last_k + 1):
        value = k + fraction
        # Exactly one turn leaves no gap between successive passes.
        if 1.0 + 1e-9 < value <= MAX_TURNS + 1e-9:
            turns.append(value)
    return turns


def solve_closed_turns_for_pitch(
    path,
    pitch,
    pitch_mode,
    hand,
    start_phase,
    start_radius,
    end_radius,
    start_condition,
    end_condition,
    initial_normal=None,
):
    """Find the allowed closed turn count whose pitch is nearest *pitch*.

    Returns ``(turns, effective_pitch, warning)``.  The pitch is locked to a
    discrete set of values because only certain turn counts close the curve.
    """
    pitch = float(pitch)
    if not math.isfinite(pitch) or pitch <= PITCH_TOL:
        raise HelixError("Pitch must be greater than zero.")
    if pitch_mode not in PITCH_MODES:
        raise HelixError("Pitch mode must be Average, Minimum or Maximum.")
    candidates = closed_turn_counts(path, hand, start_phase, initial_normal)
    if not candidates:
        raise HelixError("The closed mother path cannot hold a closed helix.")
    cache = {}

    def measure(index):
        if index in cache:
            return cache[index]
        turns = candidates[index]
        stats = path_gap_stats(
            path,
            hand,
            turns,
            start_phase,
            start_radius,
            end_radius,
            start_condition,
            end_condition,
            initial_normal,
        )
        value = None
        if stats is not None:
            raw = float(stats.get(pitch_mode, 0.0))
            if math.isfinite(raw) and raw > PITCH_TOL:
                value = raw
        cache[index] = value
        return value

    count = len(candidates)
    length = float(getattr(path, "total_length", 0.0) or 0.0)
    estimate = length / pitch if pitch > PITCH_TOL else float(MAX_TURNS)
    low, high = 0, count
    while low < high:
        middle = (low + high) // 2
        if candidates[middle] < estimate:
            low = middle + 1
        else:
            high = middle
    start_index = low
    if start_index >= count:
        start_index = count - 1
    elif start_index > 0 and abs(candidates[start_index - 1] - estimate) <= abs(
        candidates[start_index] - estimate
    ):
        start_index -= 1

    def pick(indices):
        result = None
        for index in indices:
            if not 0 <= index < count:
                continue
            value = measure(index)
            if value is None:
                continue
            error = abs(value - pitch)
            if result is None or error < result[0] - 1e-15:
                result = (error, candidates[index], value)
        return result

    best = None
    start_value = measure(start_index)
    if start_value is not None:
        if abs(start_value - pitch) <= max(1e-6 * max(1.0, pitch), 1e-9):
            best = (abs(start_value - pitch), candidates[start_index], start_value)
        elif start_value > pitch:
            index = start_index
            for _ in range(8):
                if index >= count - 1:
                    best = pick((count - 1,))
                    break
                next_index = index + 1
                next_value = measure(next_index)
                if next_value is None:
                    break
                if next_value <= pitch:
                    best = pick((index, next_index))
                    break
                index = next_index
        else:
            index = start_index
            for _ in range(8):
                if index <= 0:
                    best = pick((0,))
                    break
                previous_index = index - 1
                previous_value = measure(previous_index)
                if previous_value is None:
                    break
                if previous_value > pitch:
                    best = pick((previous_index, index))
                    break
                index = previous_index
    if best is None:
        # Fall back to a full bisection when the estimate was far away or a
        # candidate could not be measured.
        low, high = 0, count
        while low < high:
            middle = (low + high) // 2
            value = measure(middle)
            if value is not None and value > pitch:
                low = middle + 1
            else:
                high = middle
        best = pick(
            (max(0, min(count - 1, low - 1)), max(0, min(count - 1, low)))
        )
    if best is None:
        raise HelixError(
            "The closed mother path has no pitch that closes the helix."
        )
    _error, turns, effective_pitch = best
    warning = ""
    tolerance = max(1e-6 * max(1.0, pitch), 1e-9)
    if abs(effective_pitch - pitch) > tolerance:
        warning = (
            "Pitch is locked for a closed helix: using {:.6g} mm for {:.6g} "
            "turns."
        ).format(effective_pitch, turns)
    return turns, effective_pitch, warning


def path_radius_warning(path, start_radius, end_radius, start_condition, end_condition):
    """Warn when a helix radius is larger than the path's own bend radius."""
    warnings = []
    for piece in path.pieces:
        if piece.kind not in ("Arc", "Circle"):
            continue
        _centre, _normal, bend_radius, _start, _side, _sweep = piece._arc
        if start_condition != "Continuous" and start_radius > bend_radius + 1e-9:
            warnings.append(
                "Start radius {:.6g} is larger than the path bend radius {:.6g}."
                .format(start_radius, bend_radius)
            )
            break
        if end_condition != "Continuous" and end_radius > bend_radius + 1e-9:
            warnings.append(
                "End radius {:.6g} is larger than the path bend radius {:.6g}."
                .format(end_radius, bend_radius)
            )
            break
    return " ".join(warnings)


def _cyclic_tridiagonal_solve(a, b, c, right_sides):
    """Solve cyclic tridiagonal systems with constant coefficients.

    Every row reads ``a * x[i - 1] + b * x[i] + c * x[i + 1] = rhs[i]`` with
    the indices wrapped around.  The returned list holds one solution per
    right-hand side, or is ``None`` when the matrix cannot be factored.
    """
    n = len(right_sides[0])
    if n < 3:
        return None
    gamma = -b
    if abs(gamma) <= 1e-15:
        return None
    diag = [b] * n
    diag[0] = b - gamma
    diag[-1] = b - a * c / gamma
    cp = [0.0] * n
    invden = [0.0] * n
    if abs(diag[0]) <= 1e-15:
        return None
    invden[0] = 1.0 / diag[0]
    cp[0] = c * invden[0]
    for i in range(1, n):
        value = diag[i] - a * cp[i - 1]
        if abs(value) <= 1e-15:
            return None
        invden[i] = 1.0 / value
        cp[i] = c * invden[i] if i < n - 1 else 0.0

    def solve(rhs):
        forward = [0.0] * n
        forward[0] = rhs[0] * invden[0]
        for i in range(1, n):
            forward[i] = (rhs[i] - a * forward[i - 1]) * invden[i]
        solution = [0.0] * n
        solution[-1] = forward[-1]
        for i in range(n - 2, -1, -1):
            solution[i] = forward[i] - cp[i] * solution[i + 1]
        return solution

    corner = [0.0] * n
    corner[0] = gamma
    corner[-1] = a
    z = solve(corner)
    denom = 1.0 + z[0] + (c / gamma) * z[-1]
    if abs(denom) <= 1e-15:
        return None
    solutions = []
    for rhs in right_sides:
        y = solve(rhs)
        factor = (y[0] + (c / gamma) * y[-1]) / denom
        solutions.append([y[i] - factor * z[i] for i in range(n)])
    return solutions


def _closed_loop_data(points):
    """Vectors, cumulative arc lengths and total length of a closed loop."""
    n = len(points)
    if n < 2:
        return None
    vectors = [
        (float(point[0]), float(point[1]), float(point[2]))
        for point in points
    ]
    cumulative = [0.0]
    for i in range(n):
        step = _length(_sub(vectors[(i + 1) % n], vectors[i]))
        cumulative.append(cumulative[-1] + step)
    total = cumulative[-1]
    if total <= 1e-12:
        return None
    return vectors, cumulative, total


def _closed_uniform_samples(points, count=None, data=None):
    """Resample a closed polyline evenly by arc length.

    Returns *count* samples, or one sample per input point when *count* is
    omitted.  *data* may pass in the result of :func:`_closed_loop_data` for
    *points*, so a caller that already measured the loop does not measure it
    again.
    """
    n = len(points)
    if count is None:
        count = n
    try:
        count = int(count)
    except (TypeError, ValueError):
        return None
    if count < 2:
        return None
    if data is None:
        data = _closed_loop_data(points)
    if data is None:
        return None
    vectors, cumulative, total = data
    samples = []
    j = 0
    for k in range(count):
        target = total * k / count
        while j < n - 1 and cumulative[j + 1] < target:
            j += 1
        span = cumulative[j + 1] - cumulative[j]
        fraction = (target - cumulative[j]) / span if span > 1e-15 else 0.0
        start = vectors[j]
        end = vectors[(j + 1) % n]
        samples.append(_add(start, _scale(_sub(end, start), fraction)))
    return samples


def _periodic_cubic_poles_from_samples(samples):
    """Solve periodic cubic poles for already evenly spaced *samples*."""
    n = len(samples)
    if n < 4:
        return None
    sides = [[point[axis] for point in samples] for axis in range(3)]
    solved = _cyclic_tridiagonal_solve(1.0 / 6.0, 2.0 / 3.0, 1.0 / 6.0, sides)
    if solved is None:
        return None
    qx, qy, qz = solved
    return [
        (qx[(i - 1) % n], qy[(i - 1) % n], qz[(i - 1) % n])
        for i in range(n)
    ]


def periodic_cubic_poles(points):
    """Poles of a closed uniform cubic B-spline through *points*.

    The points form a closed loop without a repeated end point.  They are
    resampled evenly along the closed polyline first, so a loop with uneven
    sample spacing still gets a smooth curve.  The spline meets the resampled
    points at its knots and is C2 continuous at the seam, unlike FreeCAD's
    periodic point interpolation whose continuity drops to C1.  Returns a list
    of ``(x, y, z)`` poles, or ``None`` when the loop cannot be fitted.
    """
    samples = _closed_uniform_samples(points)
    if samples is None or len(samples) < 4:
        return None
    return _periodic_cubic_poles_from_samples(samples)


def _periodic_cubic_value(poles, parameter):
    """Point on a periodic uniform cubic B-spline at *parameter* in [0, 1]."""
    n = len(poles)
    if n < 4:
        return None
    scaled = (float(parameter) % 1.0) * n
    span = int(math.floor(scaled))
    s = scaled - span
    k = span % n
    p0 = poles[k]
    p1 = poles[(k + 1) % n]
    p2 = poles[(k + 2) % n]
    p3 = poles[(k + 3) % n]
    w0 = (1.0 - s) ** 3 / 6.0
    w1 = (3.0 * s ** 3 - 6.0 * s * s + 4.0) / 6.0
    w2 = (-3.0 * s ** 3 + 3.0 * s * s + 3.0 * s + 1.0) / 6.0
    w3 = s ** 3 / 6.0
    return (
        w0 * p0[0] + w1 * p1[0] + w2 * p2[0] + w3 * p3[0],
        w0 * p0[1] + w1 * p1[1] + w2 * p2[1] + w3 * p3[1],
        w0 * p0[2] + w1 * p1[2] + w2 * p2[2] + w3 * p3[2],
    )


def check_closed_helix_deviation(deviation, max_poles=None, deviation_limit=None):
    """Raise HelixError when a reduced closed helix deviates too far."""
    if max_poles is None:
        max_poles = MAX_CLOSED_HELIX_POLES
    if deviation_limit is None:
        deviation_limit = CLOSED_HELIX_DEVIATION_LIMIT
    if float(deviation) > float(deviation_limit) + 1e-12:
        raise HelixError(
            "This closed helix needs a shape deviation of {:.4g} mm to fit in "
            "{} poles (limit {:.4g} mm). Split the path into multiple sections."
            .format(float(deviation), max_poles, deviation_limit)
        )


def closed_helix_poles(points, max_poles=None, deviation_limit=None):
    """Poles of the smooth closed-helix B-spline, reduced to a pole cap.

    *points* is the closed loop without a repeated end point.  A loop with no
    more than *max_poles* points keeps the exact periodic cubic fit.  A longer
    loop is resampled evenly by arc length to *max_poles* points and fitted.
    The fit must stay within *deviation_limit* of the original loop at the same
    arc-length position; otherwise a HelixError asks the user to split the path
    into multiple sections.  Returns the pole list, or ``None`` when the loop
    cannot be fitted.
    """
    if max_poles is None:
        max_poles = MAX_CLOSED_HELIX_POLES
    if deviation_limit is None:
        deviation_limit = CLOSED_HELIX_DEVIATION_LIMIT
    try:
        max_poles = int(max_poles)
        deviation_limit = float(deviation_limit)
    except (TypeError, ValueError):
        return None
    if max_poles < 4:
        return None
    n = len(points)
    if n <= max_poles:
        return periodic_cubic_poles(points)
    data = _closed_loop_data(points)
    if data is None:
        return None
    samples = _closed_uniform_samples(points, count=max_poles, data=data)
    if samples is None or len(samples) < 4:
        return None
    poles = _periodic_cubic_poles_from_samples(samples)
    if poles is None:
        return None
    vectors, cumulative, total = data
    max_deviation = 0.0
    for i, point in enumerate(vectors):
        parameter = cumulative[i] / total
        fitted = _periodic_cubic_value(poles, parameter)
        if fitted is None:
            return None
        deviation = _length(_sub(point, fitted))
        if deviation > max_deviation:
            max_deviation = deviation
    check_closed_helix_deviation(max_deviation, max_poles, deviation_limit)
    return poles


def path_twist(path, initial_normal=None):
    """Angle in radians the transported frame turns relative to the canonical end frame.

    A direction at local angle ``theta`` in the transported end frame has
    canonical clock angle ``theta + twist`` (in radians).
    """
    if getattr(path, "sharp_seam", False):
        return 0.0
    tangent = path.end_tangent
    canonical = canonical_normal(tangent)
    side = _cross(tangent, canonical)
    transported, _binormal = path.frame(path.total_length, initial_normal)
    return math.atan2(_dot(transported, side), _dot(transported, canonical))
