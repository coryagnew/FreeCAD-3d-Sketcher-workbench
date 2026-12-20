"""View provider for a 3D sketch.

The scene itself lives in :mod:`freecad.Sketch3D.nodes`; this class only keeps
it in sync with the object and with the selection the task panel reports.

The sketch is registered as the view provider's one display mode, so FreeCAD
draws it and the tree's eye follows the object's visibility: hiding the sketch
from the tree really hides it.  Registration needs a mode list - FreeCAD calls
``getDisplayModes(vobj)`` while attaching, and if that raises or returns nothing
there is no mode for ``addDisplayMode`` to fill, which leaves the provider with
nothing to switch on: the eye then stays crossed however visible the sketch is.

Nothing here touches the camera or the navigation style, so the navigation cube,
the view presets and the other 3D navigation modes keep working while the sketch
is being edited - that is the point of a 3D sketch rather than a 2D one.
"""

from __future__ import annotations

import math
import os
import time

import FreeCAD as App
import FreeCADGui
import pivy.coin as coin

from . import core
from . import geometry
from . import nodes
from . import solver

#: freecad/Sketch3D/viewprovider.py -> addon root (three directories up)
_ADDON_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_ICON = os.path.join(_ADDON_ROOT, "Resources", "Icons", "Sketch3D.svg")

#: The one display mode of the sketch: the whole scene, drawn by FreeCAD.
_DISPLAY_MODE = "Default"

#: Object properties that change what the scene shows.
_WATCHED = (
    "Points",
    "Segments",
    "Arcs",
    "Circles",
    "CircleNormals",
    "Ellipses",
    "Helices",
    "ConstructionPoints",
    "ConstructionSegments",
    "ConstructionArcs",
    "ConstructionCircles",
    "ConstructionEllipses",
    "ConstructionHelices",
    "PlaneOrigin",
    "PlaneNormal",
    "PlaneSize",
    "GridSpacing",
    "ShowPlane",
    "ShowGrid",
    "ShowGlobalPlanes",
    "ShowPlaneXY",
    "ShowPlaneXZ",
    "ShowPlaneYZ",
    "Constraints",
    "FullyConstrained",
)

#: View properties this provider reads back as colours and sizes.
_COLOURS = ("LineColor", "PointColor", "PlaneColor")

#: Pixels across the ring drawn where a snap will put the point.  A marker is a
#: pointer rather than geometry, so it keeps the size of the point markers as
#: the view is zoomed instead of scaling with the sketch.
SNAP_MARKER_PIXELS = 9.0
_SIZES = ("LineWidth", "PointSize")



#: How close (in pixels) a click has to be to select a segment.
PICK_TOLERANCE = 8.0

#: How far (in pixels) the pointer may wander and still count as a click.
CLICK_SLOP = 4.0


def _defer(callback, milliseconds=0):
    """Run *callback* once the event being handled has been dealt with."""
    try:
        from PySide6 import QtCore
    except ImportError:  # pragma: no cover - FreeCAD 1.0 and older ship Qt5
        try:
            from PySide2 import QtCore
        except ImportError:
            callback()
            return
    try:
        QtCore.QTimer.singleShot(int(milliseconds), callback)
    except Exception:  # pragma: no cover - no Qt timer to run it later
        callback()


def _control_down(event=None):
    """Whether Ctrl is held, in the order FreeCAD itself asks the question.

    The Sketcher tests Qt's modifier state, so that is tried first; the click
    event's own flag and the physical key state follow, for the builds where Qt
    has no modifier to report.
    """
    try:
        try:
            from PySide6 import QtCore, QtWidgets
        except ImportError:  # pragma: no cover - FreeCAD 1.0 and older
            from PySide2 import QtCore, QtWidgets
        modifiers = QtWidgets.QApplication.keyboardModifiers()
        try:
            control = QtCore.Qt.KeyboardModifier.ControlModifier
        except AttributeError:  # pragma: no cover - the Qt5 spelling
            control = QtCore.Qt.ControlModifier
        if modifiers & control:
            return True
    except Exception:  # pragma: no cover - no Qt, or no modifiers to read
        pass
    try:
        if event is not None and event.wasCtrlDown():
            return True
    except Exception:  # pragma: no cover - no modifier state on the event
        pass
    try:
        import ctypes

        if ctypes.windll.user32.GetAsyncKeyState(0x11) & 0x8000:
            return True
        if ctypes.windll.user32.GetKeyState(0x11) & 0x8000:
            return True
    except Exception:  # pragma: no cover - not Windows, or no ctypes
        pass
    return False


def _rgb(color, fallback):
    """``App::PropertyColor`` value -> ``(r, g, b)`` floats."""
    try:
        values = tuple(float(channel) for channel in color)
    except (TypeError, ValueError):
        return fallback
    if len(values) < 3:
        return fallback
    return values[:3]


def _number(value, fallback):
    """A positive float, or *fallback* when the property is missing or zero."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    return number if number > 0.0 else fallback


def _merged_indices(primary, secondary):
    """Both index lists in order, without quadratic list membership checks."""
    merged = list(primary)
    seen = set(merged)
    for index in secondary:
        if index not in seen:
            seen.add(index)
            merged.append(index)
    return merged


def _panel_for_sketch(obj):
    """The open task panel editing *obj*, or ``None``."""
    if obj is None:
        return None
    try:
        from . import taskpanel

        panel = taskpanel.current_panel()
    except Exception:  # pragma: no cover - no panel module or no GUI
        return None
    if panel is not None and getattr(panel, "obj", None) is obj:
        return panel
    return None


def _sketch_is_editing(obj):
    """Whether *obj* is open in its task panel."""
    if obj is None:
        return False
    try:
        proxy = getattr(getattr(obj, "ViewObject", None), "Proxy", None)
        if bool(getattr(proxy, "editing", False)):
            return True
    except Exception:  # pragma: no cover - a deleted or half-built object
        pass
    return _panel_for_sketch(obj) is not None


def _say_close_sketch(obj):
    """Tell the open panel why its sketch was not deleted."""
    panel = _panel_for_sketch(obj)
    if panel is None:
        return
    try:
        panel._set_status("Close the sketch before you delete it.")
    except Exception:  # pragma: no cover - no status line to write to
        pass


class ShapeCarrierGuard:
    """Keeps an open sketch's hidden shape mirror from being deleted.

    The carrier is a ``Part::FeaturePython`` so it can carry this small Python
    view provider.  Every method it does not define falls through to FreeCAD's
    normal Part view provider, which draws its hidden shape as before.
    """

    def __init__(self, vobj=None):
        self.Object = None
        if vobj is not None:
            vobj.Proxy = self

    def attach(self, vobj):
        self.Object = getattr(vobj, "Object", None)

    def __getstate__(self):
        return None

    def __setstate__(self, state):
        self.Object = None
        return None

    def dumps(self):
        return None

    def loads(self, state):
        self.Object = None
        return None

    def onDelete(self, vobj, subelements):
        obj = (
            self.Object
            if self.Object is not None
            else getattr(vobj, "Object", None)
        )
        sketch = core.sketch_of_carrier(obj) if obj is not None else None
        if _sketch_is_editing(sketch):
            _say_close_sketch(sketch)
            return False
        return True

    def canDelete(self, obj):
        return True


def _carrier_is_guarded(carrier):
    """Whether *carrier* has its own Python deletion veto."""
    view_object = getattr(carrier, "ViewObject", None)
    return isinstance(getattr(view_object, "Proxy", None), ShapeCarrierGuard)


class ViewProviderSketch:
    """Draws the sketch plane, its origin triad, the segments and the points."""

    def __init__(self, vobj):
        self._reset()
        self._add_properties(vobj)
        # Assigning Proxy calls attach() straight away, so every property this
        # provider reads has to exist before this line runs.
        vobj.Proxy = self

    def _reset(self):
        self.Object = None
        self.nodes = None
        self.switch = None
        self.selected_points = []
        self.selected_segments = []
        self.selected_arcs = []
        self.selected_circles = []
        self.selected_ellipses = []
        self.selected_helices = []
        self.selected_bsplines = []
        self.selected_origin = False
        #: Index of the selected origin axis (0, 1, 2), or ``None``.
        self.selected_axis = None
        #: Segments FreeCAD itself has selected, kept apart from the panel's
        #: own selection but drawn in the same highlight layer.
        self.freecad_segments = []
        #: Whether the task panel is open, which is what the planes belong to.
        self.editing = False
        #: Whether an unguarded legacy shape mirror was hidden from the tree.
        self._hid_carrier_tree = False
        self._carrier_tree_was_shown = True
        #: Whether the working plane is drawn: the Show plane toolbar button.
        #: A view setting of the session, not a property of the sketch.
        self.working_plane = True
        self.freecad_points = []
        #: Arcs FreeCAD itself has selected, kept apart from the panel's own.
        self.freecad_arcs = []
        #: Circles FreeCAD itself has selected, kept apart from the panel's own.
        self.freecad_circles = []
        #: Ellipses FreeCAD itself has selected, kept apart from the panel's own.
        self.freecad_ellipses = []
        #: Helices FreeCAD itself has selected, kept apart from the panel's own.
        self.freecad_helices = []
        #: B-splines FreeCAD itself has selected, kept apart from the panel's own.
        self.freecad_bsplines = []
        #: Curve points of the helix dialog's live preview, or ``None``.
        self.preview_helix = None
        #: ``(points, accepted, kind)`` preview loops of Create silhouette.
        self.preview_silhouette = None
        self._press = None
        self._press_selection = []
        #: Ctrl state of the last click in this view, for the binder observer.
        self._last_click_ctrl = None
        self._last_click_time = 0.0
        #: ``(point index, position)`` of the segment being drawn, if any.
        self.preview = None
        #: ``(centre index, centre, normal, radius)`` of the circle being drawn.
        self.preview_circle = None
        #: ``(left, top, right, bottom, crossing)`` of the box dragged over empty
        #: space to select elements, in view pixels, or ``None``.
        self.selection_box = None
        #: Position where the active snap will put the point, or ``None``.
        self.snap = None
        #: ``(centre, radius, facing)`` of the ring the scene was built with.
        self._snap_shape = None
        #: Whether FreeCAD draws the scene as this provider's display mode.
        self._mode_registered = False
        self._click_handle = None
        self._click_view = None
        self._watching_selection = False
        #: Sensor on the view camera, so the endless axes follow a zoom.
        self._camera_sensor = None
        #: ``(key, fixed geometry)`` kept between refreshes until the
        #: constraints or the shape change.
        self._fixed_cache = None
        #: Whether a drag is moving points, so fixed marks wait for its end.
        self._moving = False
        #: Structure reused by every repaint of one moving drag.
        self._moving_cache = None

    @staticmethod
    def _add_properties(vobj):
        if not hasattr(vobj, "LineColor"):
            vobj.addProperty(
                "App::PropertyColor", "LineColor", "Sketch", "Colour of the sketch lines"
            )
            # Amber, so the geometry is visible on FreeCAD's dark 3D background
            # *and* on a white one - white lines on a white background are
            # invisible, which is what the old default did.
            vobj.LineColor = (0.85, 0.47, 0.10)
        if not hasattr(vobj, "PointColor"):
            vobj.addProperty(
                "App::PropertyColor", "PointColor", "Sketch", "Colour of the sketch points"
            )
            vobj.PointColor = (1.0, 0.62, 0.15)
        if not hasattr(vobj, "PlaneColor"):
            vobj.addProperty(
                "App::PropertyColor", "PlaneColor", "Sketch", "Colour of the sketch plane"
            )
            vobj.PlaneColor = (0.62, 0.66, 0.70)
        if not hasattr(vobj, "LineWidth"):
            vobj.addProperty(
                "App::PropertyFloat", "LineWidth", "Sketch", "Width of the sketch lines"
            )
            vobj.LineWidth = 2.0
        if not hasattr(vobj, "PointSize"):
            vobj.addProperty(
                "App::PropertyFloat", "PointSize", "Sketch", "Size of the sketch points"
            )
            vobj.PointSize = nodes.DEFAULT_POINT_PIXELS

    @staticmethod
    def _lift_point_size(vobj):
        """Raise a sketch saved on the old six-pixel default to ten pixels.

        Every sketch made before the bigger default holds six pixels, which is
        too close to the two-pixel line to pick a point out of it.  The lift
        runs once and leaves a hidden flag, so a size the user chooses
        afterwards stays as it is.  FreeCAD restores a view provider through
        ``attach`` without running ``__init__``, so this runs there rather than
        with the property defaults.
        """
        try:
            size = float(getattr(vobj, "PointSize", None))
        except (TypeError, ValueError):
            return
        if abs(size - 6.0) >= 1e-9:
            return
        if bool(getattr(vobj, "PointSizeLifted", False)):
            return
        if not hasattr(vobj, "PointSizeLifted"):
            vobj.addProperty(
                "App::PropertyBool",
                "PointSizeLifted",
                "Sketch",
                "Internal: the bigger default point size has been applied",
            )
        vobj.PointSizeLifted = True
        try:
            vobj.setPropertyStatus("PointSizeLifted", "Hidden")
        except Exception:  # pragma: no cover - the flag is only a marker
            pass
        vobj.PointSize = nodes.DEFAULT_POINT_PIXELS

    # -- FeaturePython protocol ------------------------------------------------

    def attach(self, vobj):
        self.Object = getattr(vobj, "Object", None)
        self._fixed_cache = None
        self._moving = False
        self._lift_point_size(vobj)
        # Documents saved before the mirror existed get one here, and the Part
        # feature it creates keeps its own display switched off.
        if self.Object is not None:
            try:
                core.ensure_shape_carrier(self.Object)
            except Exception:  # pragma: no cover - never break the view
                pass
        self._ensure_nodes()
        self._register_display_mode(vobj)
        self._watch_clicks()
        self._hook_camera()
        self.refresh()

    # -- FreeCAD's view provider protocol ---------------------------------------

    def getDisplayModes(self, vobj):
        """The display modes FreeCAD may switch this object to.

        ``vobj`` is passed by FreeCAD: a provider that takes no argument here
        raises, and the object is left with no mode at all.
        """
        return [_DISPLAY_MODE]

    def getDefaultDisplayMode(self):
        return _DISPLAY_MODE

    def setDisplayMode(self, mode):
        """One mode is all there is to draw, so switching to it changes nothing."""
        return mode

    def _register_display_mode(self, vobj):
        """Hand the scene to FreeCAD, so it draws the sketch and owns its eye."""
        self._ensure_nodes()
        if self._mode_registered:
            return True
        try:
            vobj.addDisplayMode(self.switch, _DISPLAY_MODE)
            # A provider that takes the call but forgets it would leave the
            # sketch invisible, so ask it what it now has.
            modes = vobj.listDisplayModes() if hasattr(vobj, "listDisplayModes") else None
            detail = "no mode named {!r}".format(_DISPLAY_MODE)
            registered = modes is None or _DISPLAY_MODE in modes
        except Exception as error:  # pragma: no cover - a provider that refuses it
            detail, registered = str(error), False
        if not registered:  # pragma: no cover - no supported provider does this
            App.Console.PrintError(
                "Sketch3D: FreeCAD did not accept the sketch's display mode ({}); "
                "the sketch will not be drawn.\n".format(detail)
            )
            return False
        self._mode_registered = True
        # Documents saved before the sketch had a display mode restore an empty
        # one, which leaves the mode switch off: the sketch would be invisible
        # until the mode was picked by hand.
        try:
            if getattr(vobj, "DisplayMode", None) != _DISPLAY_MODE:
                vobj.DisplayMode = _DISPLAY_MODE
        except Exception:  # pragma: no cover - a provider without the property
            pass

    def updateData(self, obj, prop):
        # During a drag the panel repaints once after each solve, through
        # refresh_moving.  A refresh from a property change would rebuild the
        # scene again, or repaint with the moving cache before the drag ends.
        # set_moving(False) does the full final refresh after the release.
        if self._moving and prop in _WATCHED:
            return
        if prop in _WATCHED:
            self.refresh()

    def getIcon(self):
        return _ICON

    def claimChildren(self):
        if self.Object is None:
            return []
        try:
            return list(core.downgrade_objects(self.Object))
        except Exception:  # pragma: no cover - a deleted or half-built sketch
            return []

    def doubleClicked(self, vobj):
        from . import commands

        commands.open_editor(vobj.Object)
        return True

    def __getstate__(self):
        return None

    def __setstate__(self, state):
        self._reset()
        return None

    def onChanged(self, vobj, prop):
        if prop in _COLOURS or prop in _SIZES:
            self.refresh()

    def _is_open(self):
        """Whether this sketch is open in its task panel."""
        obj = self.Object
        if obj is None:
            return False
        return bool(self.editing) or _panel_for_sketch(obj) is not None

    def onDelete(self, vobj, subelements):
        """Refuse deletion of the open sketch and its tree sub-elements."""
        if self._is_open():
            _say_close_sketch(self.Object)
            return False
        self._unwatch()
        self._unhook_camera()
        if self.Object is not None:
            try:
                core.remove_downgrade_objects(self.Object)
            except Exception:  # pragma: no cover - the document is closing
                pass
            try:
                core.remove_shape_carrier(self.Object)
            except Exception:  # pragma: no cover - the document is closing
                pass
        return True

    def canDelete(self, obj):
        """Check deletion of objects the open sketch owns or references.

        A guarded carrier vetoes its own deletion in ``onDelete``.  Returning
        ``True`` here keeps FreeCAD from showing its dependency warning, whose
        ``Continue`` would force-delete the carrier and skip that veto.  A
        legacy plain carrier has no veto, so warn instead; it is also kept out
        of the tree while the sketch is open.
        """
        if obj is None or not self._is_open():
            return True
        if obj is self.Object:
            return False
        try:
            carrier = core.shape_carrier(self.Object)
        except Exception:  # pragma: no cover - a deleted or half-built object
            carrier = None
        if carrier is not None and obj is carrier:
            return _carrier_is_guarded(carrier)
        try:
            if core.is_downgrade_child(self.Object, obj):
                # These children are rebuilt from the Data tab options, so
                # unchecking an option must be able to remove them at once.
                return True
        except Exception:  # pragma: no cover - a deleted or half-built sketch
            pass
        try:
            if obj in (getattr(self.Object, "OutList", None) or ()):
                return False
        except Exception:  # pragma: no cover - a broken link list
            pass
        return True

    def detach(self):
        """FreeCAD's way out: the document is closing, so drop the camera hook."""
        self._unwatch()
        self._unhook_camera()

    def __del__(self):
        self._unwatch()
        self._unhook_camera()

    # -- scene graph -----------------------------------------------------------

    def _ensure_nodes(self):
        if self.nodes is not None:
            return
        self.nodes = nodes.SketchNodes()
        self.switch = coin.SoSwitch()
        # One child, so the switch is a plain on/off for the whole scene: the
        # pick style below only says the geometry is drawn but never picked, a
        # click becoming a selection of the hidden shape instead.
        frame = coin.SoSeparator()
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        frame.addChild(pick)
        frame.addChild(self.nodes.root)
        self.switch.addChild(frame)
        self.switch.whichChild = 0

    @staticmethod
    def active_view():
        """The active 3D view, or ``None`` without a GUI."""
        try:
            return FreeCADGui.ActiveDocument.ActiveView
        except Exception:  # no GUI document, no view, console build
            return None

    def set_editing(self, editing):
        """Show the planes while the sketch is open, hide them once it is closed."""
        editing = bool(editing)
        if editing == self.editing:
            return
        self.editing = editing
        self._sync_carrier_tree(editing)
        self.refresh()

    def _sync_carrier_tree(self, editing):
        """Hide an unguarded legacy shape mirror from the tree while open.

        New carriers carry a :class:`ShapeCarrierGuard` that vetoes deletion.
        An old plain ``Part::Feature`` carrier has no Python view provider, so
        while the sketch is open the safe place for it is outside the tree.
        """
        obj = self.Object
        if obj is None:
            return
        try:
            carrier = core.shape_carrier(obj)
        except Exception:  # pragma: no cover - a deleted or half-built object
            carrier = None
        if carrier is None or _carrier_is_guarded(carrier):
            return
        view_object = getattr(carrier, "ViewObject", None)
        if view_object is None:
            return
        try:
            if editing:
                if not self._hid_carrier_tree:
                    self._carrier_tree_was_shown = bool(
                        getattr(view_object, "ShowInTree", True)
                    )
                    if self._carrier_tree_was_shown:
                        view_object.ShowInTree = False
                        self._hid_carrier_tree = True
            elif self._hid_carrier_tree:
                if self._carrier_tree_was_shown:
                    view_object.ShowInTree = True
                self._hid_carrier_tree = False
        except Exception:  # pragma: no cover - an old or closed view object
            pass

    def set_working_plane(self, shown):
        """Draw the working plane, or leave it out of the scene.

        Only the sketch plane, its grid and its outline follow this switch.
        The three coloured world planes keep their own toolbar switches.
        """
        shown = bool(shown)
        if shown == self.working_plane:
            return
        self.working_plane = shown
        self.refresh()

    # -- endless axes ----------------------------------------------------------

    def _camera_axes(self):
        """How far the origin axes must reach, and which way the camera looks.

        The 2D sketcher draws its axes from edge to edge of the view, at every
        zoom.  This reads the live camera once: an orthographic camera's
        ``height`` is already the world height of the view, a perspective one is
        measured at the sketch's plane, through its distance and angle.  A
        factor of 2.5 leaves the axes out of the view on every side of an
        off-centre origin.  No view to read gives ``(0.0, None)``, the short
        triad.
        """
        try:
            if self.Object is None:
                return 0.0, None
            document = FreeCADGui.getDocument(self.Object.Document.Name)
            camera = document.ActiveView.getCameraNode()
            if isinstance(camera, coin.SoOrthographicCamera):
                height = float(camera.height.getValue())
            else:
                origin = App.Vector(*self.Object.PlaneOrigin)
                position = App.Vector(*camera.position.getValue())
                distance = (position - origin).Length
                height = 2.0 * distance * math.tan(
                    0.5 * float(camera.heightAngle.getValue())
                )
            # A Coin camera looks down its own -Z axis.
            direction = camera.orientation.getValue().multVec(
                coin.SbVec3f(0.0, 0.0, -1.0)
            )
            values = [float(value) for value in direction]
            length = math.sqrt(sum(value * value for value in values))
            view = (
                tuple(value / length for value in values)
                if length > 1e-12
                else None
            )
            return max(2.5 * height, 1.0), view
        except Exception:  # no GUI view, or a camera without a size
            return 0.0, None

    def _hook_camera(self):
        """Follow the camera, so the open sketch's axes always cross the view."""
        self._unhook_camera()
        try:
            document = FreeCADGui.getDocument(self.Object.Document.Name)
            sensor = coin.SoNodeSensor(self._on_camera_moved, None)
            sensor.attach(document.ActiveView.getCameraNode())
            self._camera_sensor = sensor
        except Exception:  # pragma: no cover - a view without a camera node
            self._camera_sensor = None

    def _unhook_camera(self):
        sensor = getattr(self, "_camera_sensor", None)
        self._camera_sensor = None
        if sensor is not None:
            try:
                sensor.detach()
            except Exception:  # pragma: no cover - interpreter shutdown
                pass

    def _on_camera_moved(self, *_args):
        """Redraw the axes at the new zoom, and nothing else."""
        if self.nodes is None or not self.editing:
            return
        try:
            reach, view = self._camera_axes()
            self.nodes.set_axis_reach(reach, view)
        except Exception:  # pragma: no cover - never break the view
            pass

    # -- picking and FreeCAD selection ------------------------------------------

    def _watch_clicks(self):
        """Listen for clicks, so the sketch's edges can be selected in the 3D view."""
        view = self.active_view()
        if view is None:
            return
        if self._click_handle is not None and self._click_view is view:
            return
        self._unwatch()
        self._click_view = view
        try:
            self._click_handle = view.addEventCallbackPivy(
                coin.SoMouseButtonEvent.getClassTypeId(), self._on_mouse
            )
        except Exception:  # pragma: no cover - a view without callbacks
            self._click_handle = None
        if not self._watching_selection:
            try:
                FreeCADGui.Selection.addObserver(self)
                self._watching_selection = True
            except Exception:  # pragma: no cover - no selection module
                self._watching_selection = False

    def _unwatch(self):
        view = getattr(self, "_click_view", None)
        handle = self._click_handle
        if view is not None and handle is not None:
            try:
                view.removeEventCallbackPivy(
                    coin.SoMouseButtonEvent.getClassTypeId(), handle
                )
            except Exception:
                pass
        self._click_handle = None
        self._click_view = None
        if self._watching_selection:
            try:
                FreeCADGui.Selection.removeObserver(self)
            except Exception:
                pass
            self._watching_selection = False

    def _to_screen(self, position):
        """Where a 3D point lands on screen, or ``None`` when it is behind us."""
        view = self.active_view()
        if view is None:
            return None
        try:
            screen = view.getPointOnScreen(App.Vector(*position))
        except Exception:
            return None
        return (float(screen[0]), float(screen[1]))

    def segment_at(self, position, tolerance=PICK_TOLERANCE):
        """Index of the segment under a screen position, or ``None``."""
        obj = self.Object
        if obj is None:
            return None
        if not bool(getattr(getattr(obj, "ViewObject", None), "Visibility", True)):
            return None
        points = [tuple(point) for point in obj.Points]
        best = None
        best_distance = tolerance
        for index, (start, end) in enumerate(solver.segments_of(obj.Segments)):
            if not (0 <= start < len(points) and 0 <= end < len(points)):
                continue
            first = self._to_screen(points[start])
            second = self._to_screen(points[end])
            if first is None or second is None:
                continue
            distance = geometry.point_segment_distance_2d(position, first, second)
            if distance <= best_distance:
                best, best_distance = index, distance
        return best

    def point_at(self, position, tolerance=PICK_TOLERANCE):
        """Index of the point under a screen position, or ``None``."""
        obj = self.Object
        if obj is None:
            return None
        if not bool(getattr(getattr(obj, "ViewObject", None), "Visibility", True)):
            return None
        best = None
        best_distance = tolerance
        for index, point in enumerate(obj.Points):
            screen = self._to_screen(tuple(point))
            if screen is None:
                continue
            distance = math.hypot(screen[0] - position[0], screen[1] - position[1])
            if distance <= best_distance:
                best, best_distance = index, distance
        return best

    def arc_at(self, position, tolerance=PICK_TOLERANCE):
        """Index of the arc under a screen position, or ``None``."""
        obj = self.Object
        if obj is None:
            return None
        if not bool(getattr(getattr(obj, "ViewObject", None), "Visibility", True)):
            return None
        points = [tuple(point) for point in obj.Points]
        best = None
        best_distance = tolerance
        for index, (start, middle, end) in enumerate(core.arcs(obj)):
            if not all(0 <= ref < len(points) for ref in (start, middle, end)):
                continue
            curve = geometry.arc_polyline(
                points[start], points[middle], points[end]
            )
            if not curve:
                continue
            screen = [self._to_screen(point) for point in curve]
            for first, second in zip(screen, screen[1:]):
                if first is None or second is None:
                    continue
                distance = geometry.point_segment_distance_2d(position, first, second)
                if distance <= best_distance:
                    best, best_distance = index, distance
        return best

    def circle_at(self, position, tolerance=PICK_TOLERANCE):
        """Index of the circle under a screen position, or ``None``."""
        obj = self.Object
        if obj is None:
            return None
        if not bool(getattr(getattr(obj, "ViewObject", None), "Visibility", True)):
            return None
        points = [tuple(point) for point in obj.Points]
        normals = core.circle_normals(obj)
        curves = []
        for index, (centre, rim) in enumerate(core.circles(obj)):
            if not (0 <= centre < len(points) and 0 <= rim < len(points)):
                continue
            normal = normals[index] if index < len(normals) else (0.0, 0.0, 1.0)
            radius = geometry.circle_radius(points[centre], points[rim], normal)
            if radius <= 1e-12:
                # Collapsed onto its centre: there is no curve left to pick,
                # so its centre is where it can still be found and removed.
                screen = self._to_screen(points[centre])
                if screen is not None:
                    curves.append((index, [screen, screen]))
                continue
            curve = geometry.circle_polyline(points[centre], normal, radius)
            if curve:
                curves.append((index, [self._to_screen(point) for point in curve]))
        return geometry.nearest_polyline(position, curves, tolerance)

    def ellipse_at(self, position, tolerance=PICK_TOLERANCE):
        """Index of the ellipse or elliptical arc under a screen position, or ``None``."""
        obj = self.Object
        if obj is None:
            return None
        if not bool(getattr(getattr(obj, "ViewObject", None), "Visibility", True)):
            return None
        curves = []
        for index in range(len(core.ellipses(obj))):
            curve = core.ellipse_curve_points(obj, index)
            if not curve or len(curve) < 2:
                continue
            curves.append((index, [self._to_screen(point) for point in curve]))
        return geometry.nearest_polyline(position, curves, tolerance)

    def helix_at(self, position, tolerance=PICK_TOLERANCE):
        """Index of the helix or spiral curve under a screen position."""
        obj = self.Object
        if obj is None:
            return None
        if not bool(getattr(getattr(obj, "ViewObject", None), "Visibility", True)):
            return None
        curves = []
        for index in range(len(core.helices(obj))):
            curve = core.helix_curve_points(obj, index)
            if not curve or len(curve) < 2:
                continue
            curves.append((index, [self._to_screen(point) for point in curve]))
        return geometry.nearest_polyline(position, curves, tolerance)

    def bspline_at(self, position, tolerance=PICK_TOLERANCE):
        """Index of the B-spline curve under a screen position, or ``None``."""
        obj = self.Object
        if obj is None:
            return None
        if not bool(getattr(getattr(obj, "ViewObject", None), "Visibility", True)):
            return None
        curves = []
        for index in range(len(core.bsplines(obj))):
            curve = core.bspline_curve_points(obj, index)
            if not curve or len(curve) < 2:
                continue
            curves.append((index, [self._to_screen(point) for point in curve]))
        return geometry.nearest_polyline(position, curves, tolerance)

    def sub_element_at(self, position, tolerance=PICK_TOLERANCE):
        """The name of the point, segment, arc, circle or ellipse under a screen position."""
        # Points win over the segments that end in them: they are the smaller
        # target, and a click right on one means the point.  Construction
        # geometry has no name - it is not part of the shape - so a click that
        # lands on a construction point still looks for a segment under it.
        index = self.point_at(position, tolerance)
        if index is not None:
            name = core.vertex_name(self.Object, index)
            if name is not None:
                return name
        index = self.segment_at(position, tolerance)
        if index is not None:
            # A collapsed or construction segment has no edge, so it has no
            # name; keep looking for a curve that does.
            name = core.segment_edge_name(self.Object, index)
            if name is not None:
                return name
        index = self.arc_at(position, tolerance)
        if index is not None:
            # The arcs follow the segments, but only the ones with an edge.
            name = core.arc_edge_name(self.Object, index)
            if name is not None:
                return name
        index = self.circle_at(position, tolerance)
        if index is not None:
            # Circles follow the arcs, but only the ones with an edge.
            name = core.circle_edge_name(self.Object, index)
            if name is not None:
                return name
        index = self.ellipse_at(position, tolerance)
        if index is not None:
            # Ellipses follow the circles, before the B-splines.
            name = core.ellipse_edge_name(self.Object, index)
            if name is not None:
                return name
        index = self.bspline_at(position, tolerance)
        if index is not None:
            # B-splines follow the ellipses, before the helices.
            name = core.bspline_edge_name(self.Object, index)
            if name is not None:
                return name
        index = self.helix_at(position, tolerance)
        if index is not None:
            # Helices follow the B-splines, but only the ones with an edge.
            return core.helix_edge_name(self.Object, index)
        return None

    def _whole_wire(self):
        """Whether a click takes the whole sketch instead of one element.

        With ``SingleWire`` on and a valid wire, the sketch is one path for a
        sweep.  A click then selects the whole shape in one step, so the path
        does not have to be picked edge by edge.  A sketch whose elements do
        not make a wire keeps the per-element clicks.
        """
        if self.Object is None:
            return False
        try:
            if not bool(getattr(self.Object, "SingleWire", False)):
                return False
            return getattr(self.Object.Shape, "ShapeType", "") == "Wire"
        except Exception:  # pragma: no cover - the object is being torn down
            return False

    def _on_mouse(self, info):
        """Select the point or segment under a click, so it can be used elsewhere.

        A plain click replaces the selection.  A Ctrl-click adds the element, or
        takes it out when it was already selected, exactly as when the sketch is
        open.  Clicking empty space clears the selection.

        With ``SingleWire`` on and a valid wire, any click on the sketch selects
        its whole shape, so a sweep path is one click.  The hidden mirror is one
        object with all of the wire's edges, which is what a sweep accepts as a
        complete path.

        While the editing panel is open it owns the clicks, so this keeps quiet
        and lets the panel decide what a click means. The selection is made after
        the click is over: FreeCAD's own pointer pick runs on it and drops
        whatever is selected when nothing it knows is under the cursor - which is
        this geometry - so selecting any earlier unselects itself.
        """
        try:
            event = info.getEvent() if hasattr(info, "getEvent") else info
            state = event.getState()
            button = event.getButton()
            position = event.getPosition()
            point = (float(position[0]), float(position[1]))
        except Exception:  # pragma: no cover - an event shape we do not know
            return
        if button != coin.SoMouseButtonEvent.BUTTON1:
            return
        if state == coin.SoMouseButtonEvent.DOWN:
            self._press = point
            # FreeCAD drops the selection during this same click - sometimes
            # before we hear about the button, sometimes after - so remember
            # what was selected now, to put it back if it goes.
            self._press_selection = self._selection_snapshot()
            return
        if state != coin.SoMouseButtonEvent.UP:
            return
        pressed, self._press = self._press, None
        previous, self._press_selection = self._press_selection, []
        if pressed is None:
            return
        if (
            abs(pressed[0] - point[0]) > CLICK_SLOP
            or abs(pressed[1] - point[1]) > CLICK_SLOP
        ):
            return  # the pointer moved: orbiting or panning, not a click
        if FreeCADGui.Control.activeDialog():
            return

        additive = _control_down(event)
        self._last_click_ctrl = additive
        self._last_click_time = time.monotonic()
        name = self.sub_element_at(point)
        if name is None:
            if not additive:
                try:
                    FreeCADGui.Selection.clearSelection()
                except Exception:  # pragma: no cover - a document that is closing
                    pass
            return
        # A plain click takes the whole path.  With Ctrl held, the user is
        # building a selection element by element, so keep the element name.
        if self._whole_wire() and not additive:
            name = ""
        _defer(lambda: self._select(name, previous, additive))

    def _selection_snapshot(self):
        """What FreeCAD has selected right now, as ``(object, element)`` pairs."""
        pairs = []
        try:
            for item in FreeCADGui.Selection.getSelectionEx():
                elements = list(item.SubElementNames)
                if not elements:
                    pairs.append((item.Object, ""))
                for element in elements:
                    pairs.append((item.Object, element))
        except Exception:  # pragma: no cover - no selection, or no GUI
            return []
        return pairs

    def _select_target(self):
        """The object a click puts in FreeCAD's selection.

        That is the hidden Part feature mirroring the sketch when there is one:
        the Sketcher's external geometry only takes a ``Part::Feature``, so a
        selection of the scripted sketch itself could not be mapped.  The
        sub-element names are the same on both.
        """
        if self.Object is None:
            return None
        carrier = core.shape_carrier(self.Object)
        return carrier if carrier is not None else self.Object

    def _single_wire_binder(self, obj):
        """Whether *obj* is a binder of this sketch's one valid wire."""
        if obj is None or self.Object is None or not self._whole_wire():
            return False
        try:
            if getattr(obj, "TypeId", "") != "PartDesign::SubShapeBinder":
                return False
            if getattr(obj.Shape, "ShapeType", "") != "Wire":
                return False
            carrier = core.shape_carrier(self.Object)
            for support in getattr(obj, "Support", ()) or ():
                linked = support[0] if isinstance(support, tuple) else support
                if linked is self.Object or (carrier is not None and linked is carrier):
                    return True
        except Exception:  # pragma: no cover - a binder being rebuilt
            return False
        return False

    def _promote_binder(self, obj, control=False):
        """Turn one edge pick of a wire binder into one whole-binder pick.

        A SubShapeBinder is a separate object with its own view provider, so a
        click on it selects one edge before this sketch ever sees the click.
        The selection observer sees that edge and puts the whole binder in its
        place, which is the one-click path a PartDesign pipe needs.  Ctrl is
        the exception: the user is choosing single elements, so leave them.
        """
        try:
            if control or not self._single_wire_binder(obj):
                return
            current = self._selection_snapshot()
            if any(other is obj and not element for other, element in current):
                return
            for other, element in current:
                if other is obj and element:
                    FreeCADGui.Selection.removeSelection(other, element)
            FreeCADGui.Selection.addSelection(obj)
        except Exception:  # pragma: no cover - a document that is closing
            pass

    def _select(self, name, previous=(), additive=False):
        """Select the element under the click, or deselect it if it already was."""
        wanted = self._apply_click(name, previous, additive)
        if not wanted:
            return
        # FreeCAD may still be finishing with this click and drop the selection
        # again; a moment later, put the intended one back.
        _defer(lambda: self._verify_selection(wanted), 120)

    def _apply_click(self, name, previous=(), additive=False):
        """Turn one click into a selection, and report what it should be.

        A plain click replaces the selection.  A Ctrl-click adds the element to
        the selection, or takes it out when it was already selected, exactly as
        FreeCAD does elsewhere.

        *previous* is what was selected before the click: FreeCAD's own pick may
        have dropped it in the meantime, so a Ctrl-click starts from that, not
        from nothing.
        """
        if self.Object is None:
            return []
        target = self._select_target()
        if target is None:
            return []
        try:
            selection = FreeCADGui.Selection
            if additive:
                current = set(self._selection_snapshot())
                # A Ctrl pick is an element pick: if the whole target is
                # selected, drop it first, so the selection does not contain
                # both the path and one of its edges.
                if any(obj is target and not element for obj, element in current):
                    selection.removeSelection(target)
                    current = {
                        pair
                        for pair in current
                        if not (pair[0] is target and not pair[1])
                    }
                for obj, element in previous:
                    if obj is target and not element:
                        continue
                    if (obj, element) in current:
                        continue
                    if element:
                        selection.addSelection(obj, element)
                    else:
                        selection.addSelection(obj)
                    current.add((obj, element))
                # Judge by the press-time selection: FreeCAD's own pick may
                # already have added the clicked element to the current one.
                if (target, name) in set(previous):
                    selection.removeSelection(target, name)
                else:
                    selection.addSelection(target, name)
            else:
                selection.clearSelection()
                selection.addSelection(target, name)
        except Exception:  # pragma: no cover - a document that is closing
            return []
        return self._selection_snapshot()

    def _verify_selection(self, wanted):
        """Put a selection back if FreeCAD dropped it while finishing the click."""
        if self.Object is None or not wanted:
            return
        try:
            current = set(self._selection_snapshot())
            if set(wanted) <= current:
                return
            for obj, element in wanted:
                if (obj, element) in current:
                    continue
                if element:
                    FreeCADGui.Selection.addSelection(obj, element)
                else:
                    FreeCADGui.Selection.addSelection(obj)
        except Exception:  # pragma: no cover - a document that is closing
            return

    # FreeCAD calls these observers with four arguments on add and three on
    # remove, so every argument past the object is optional here.

    def addSelection(self, document, object, element="", position=None):
        control = None
        if time.monotonic() - self._last_click_time <= 0.5:
            control = self._last_click_ctrl
        if control is None:
            control = _control_down()
        if element and not control and self._single_wire_binder(object):
            # The binder has its own view provider, so the edge pick is already
            # in FreeCAD's selection.  Put the whole binder there after the
            # selection call has finished, not from inside it.  Ctrl keeps the
            # element pick, so several elements can still be selected.
            _defer(lambda: self._promote_binder(object, control))
        self._read_selection()

    def removeSelection(self, document, object, element=None, position=None):
        self._read_selection()

    def setSelection(self, document):
        self._read_selection()

    def clearSelection(self, document=None):
        self._read_selection()

    def _read_selection(self):
        """Follow what FreeCAD has selected, so it is highlighted."""
        edges, points, arcs, circles, ellipses, helices, bsplines = [], [], [], [], [], [], []
        try:
            carrier = core.shape_carrier(self.Object) if self.Object is not None else None
            for item in FreeCADGui.Selection.getSelectionEx():
                if item.Object is not self.Object and item.Object is not carrier:
                    continue
                if not item.SubElementNames and self._whole_wire():
                    # The whole shape is selected: light up every element of it.
                    edges = list(range(len(core.usable_segments(self.Object))))
                    points = list(range(len(core.usable_points(self.Object))))
                    arcs = list(range(len(core.usable_arcs(self.Object))))
                    circles = list(range(len(core.usable_circles(self.Object))))
                    ellipses = list(range(len(core.usable_ellipses(self.Object))))
                    helices = list(range(len(core.usable_helices(self.Object))))
                    bsplines = list(range(len(core.usable_bsplines(self.Object))))
                    continue
                for name in item.SubElementNames:
                    try:
                        if name.startswith("Edge"):
                            number = int(name[4:]) - 1
                            target = None
                            for finder, bucket in (
                                (core.segment_of_edge, edges),
                                (core.arc_of_edge, arcs),
                                (core.circle_of_edge, circles),
                                (core.ellipse_of_edge, ellipses),
                                (core.bspline_of_edge, bsplines),
                                (core.helix_of_edge, helices),
                            ):
                                raw = finder(self.Object, number)
                                if raw is not None:
                                    target, index = bucket, raw
                                    break
                            if target is None:
                                continue
                        elif name.startswith("Vertex"):
                            raw = core.point_of_vertex(
                                self.Object, int(name[6:]) - 1
                            )
                            if raw is None:
                                continue
                            target, index = points, raw
                        else:
                            continue
                    except ValueError:
                        continue
                    if index not in target:
                        target.append(index)
        except Exception:  # pragma: no cover - no selection, or no GUI
            edges, points, arcs, circles, ellipses, helices, bsplines = [], [], [], [], [], [], []
        if (
            sorted(edges) != sorted(self.freecad_segments)
            or sorted(points) != sorted(self.freecad_points)
            or sorted(arcs) != sorted(self.freecad_arcs)
            or sorted(circles) != sorted(self.freecad_circles)
            or sorted(ellipses) != sorted(self.freecad_ellipses)
            or sorted(helices) != sorted(self.freecad_helices)
            or sorted(bsplines) != sorted(self.freecad_bsplines)
        ):
            self.freecad_segments = edges
            self.freecad_points = points
            self.freecad_arcs = arcs
            self.freecad_circles = circles
            self.freecad_ellipses = ellipses
            self.freecad_helices = helices
            self.freecad_bsplines = bsplines
            self.refresh()

    # -- drawing ---------------------------------------------------------------

    def set_preview(self, start=None, position=None, middle=None, circle=None):
        """Show the segment from point *start* to *position* before it exists.

        This is the rubber band of the drawing tools: it follows the cursor so
        the next segment is visible while it is being placed.  With a *middle*
        point the preview is the arc through the three points instead, which is
        how the three-point arc tool shows the arc it is about to make.          With a *circle* - ``(centre, normal, radius)`` - the preview is the whole
        circle, with a radius line from point *start* when one is given.  The
        three-point circle has no point of the sketch at its centre yet, so it
        passes ``None`` and the curve is drawn on its own.
        """
        cleared_helix = self.preview_helix is not None
        if cleared_helix:
            self.preview_helix = None
        if circle is not None:
            try:
                centre, normal, radius = circle
                wanted = (
                    None if start is None else int(start),
                    tuple(float(c) for c in centre),
                    tuple(float(c) for c in normal),
                    float(radius),
                )
            except (TypeError, ValueError):
                wanted = None
            if wanted == self.preview_circle and self.preview is None:
                if cleared_helix:
                    self.refresh()
                return
            self.preview_circle = wanted
            self.preview = None
            self.refresh()
            return
        preview = None
        if start is not None and position is not None:
            try:
                preview = (int(start), tuple(float(c) for c in position))
                if middle is not None:
                    preview = preview + (tuple(float(c) for c in middle),)
            except (TypeError, ValueError):
                preview = None
        if preview == self.preview and self.preview_circle is None:
            if cleared_helix:
                self.refresh()
            return
        self.preview = preview
        self.preview_circle = None
        self.refresh()

    def set_selection_box(self, box=None):
        """Show or hide the box dragged across empty space to select elements.

        *box* is ``None`` or ``(left, top, right, bottom, crossing)`` in view
        pixels; *crossing* is true for a right-to-left drag that also selects
        touching elements.  The box is drawn on the camera-facing plane through
        the sketch, so it covers the dragged screen rectangle in any view.
        """
        wanted = None
        if box is not None:
            try:
                left, top, right, bottom, crossing = box
                x1, x2 = sorted((float(left), float(right)))
                y1, y2 = sorted((float(top), float(bottom)))
                wanted = (x1, y1, x2, y2, bool(crossing))
            except (TypeError, ValueError):
                wanted = None
        if wanted == self.selection_box:
            return
        self.selection_box = wanted
        self.refresh()

    def set_snap(self, position=None):
        """Show a ring where the active snap will put the point, or hide it.

        The panel calls this while a point is being placed or dragged, so the
        snapped spot is visible before the click or the release rather than
        only after it.
        """
        snap = None
        if position is not None:
            try:
                snap = tuple(float(c) for c in position)
            except (TypeError, ValueError):
                snap = None
        if snap is None or self.nodes is None or self.Object is None:
            if snap != self.snap:
                self.snap = snap
                self._snap_shape = None
            if self.nodes is not None and snap is None:
                self.nodes.set_snap(None)
            return
        if snap != self.snap:
            self.snap = snap
            self._snap_shape = None
        # Only the marker layer is rebuilt, not the whole sketch: the ring is a
        # separate root, and a full refresh for every move of the cursor is what
        # made a hover cost two scene rebuilds.  It is rebuilt every time, not
        # only when the spot changed, because the view may have been zoomed
        # since and a ring is sized in pixels.
        shape = self._snap_marker(snap, float(self.Object.PlaneSize))
        if shape == self._snap_shape:
            return
        self._snap_shape = shape
        self.nodes.set_snap(shape)

    @classmethod
    def _snap_marker(cls, position, size):
        """Centre, radius and facing of the ring drawn at *position*.

        The radius spans a fixed number of pixels, measured by projecting a
        one-millimetre step at the snap itself, and the ring faces the camera
        so it stays a circle from any direction.  Without a view (the console
        build) the ring falls back to a size that follows the sketch, so the
        marker is still there.
        """
        centre = tuple(float(c) for c in position)
        radius = max(min(float(size) * 0.02, 2.5), 0.5)
        facing = (0.0, 0.0, 1.0)
        view = cls.active_view()
        if view is None:
            return centre, radius, facing
        try:
            direction = view.getViewDirection()
            length = math.sqrt(sum(float(c) ** 2 for c in direction)) or 1.0
            facing = tuple(float(c) / length for c in direction)
            # A step along the world axis the view shows the most: its length
            # on screen is what a model unit is worth here.
            # Two world axes the view shows best, averaged: a non-square
            # viewport scales across and up differently, and one axis alone
            # would draw the ring as an oval.
            here = view.getPointOnScreen(App.Vector(*centre))
            scales = []
            for axis in sorted(range(3), key=lambda a: abs(facing[a]))[:2]:
                step = [0.0, 0.0, 0.0]
                step[axis] = 1.0
                there = view.getPointOnScreen(
                    App.Vector(*[centre[i] + step[i] for i in range(3)])
                )
                scales.append(math.hypot(there[0] - here[0], there[1] - here[1]))
            pixels = sum(scales) / len(scales)
            if pixels > 1e-9:
                radius = SNAP_MARKER_PIXELS / pixels
        except Exception:  # pragma: no cover - a marker must never break drawing
            pass
        return centre, radius, facing

    def set_selection(
        self,
        points=(),
        segments=(),
        arcs=(),
        origin=False,
        circles=(),
        axis=None,
        helices=(),
        bsplines=(),
        ellipses=(),
        refresh=True,
    ):
        """Highlight the given point, segment, arc, circle, ellipse, helix and B-spline indices, the origin, and the axis."""
        self.selected_points = list(points)
        self.selected_segments = list(segments)
        self.selected_arcs = list(arcs)
        self.selected_circles = list(circles)
        self.selected_ellipses = list(ellipses)
        self.selected_helices = list(helices)
        self.selected_bsplines = list(bsplines)
        self.selected_origin = bool(origin)
        self.selected_axis = axis if axis in (0, 1, 2) else None
        if refresh:
            self.refresh()

    def refresh_moving(self):
        """Refresh the scene after a drag moves points, reusing its structure.

        The drag changes only point positions.  The segment and curve indices,
        construction flags, group membership and fixed marks are the same for
        every mouse movement, so the repaint keeps them cached instead of
        reading and padding them again on each move.
        """
        self.refresh()

    def set_selection_moving(
        self,
        points=(),
        segments=(),
        arcs=(),
        origin=False,
        circles=(),
        axis=None,
        helices=(),
        bsplines=(),
        ellipses=(),
    ):
        """Store the selection and repaint once for the current drag move."""
        self.set_selection(
            points,
            segments,
            arcs,
            origin,
            circles=circles,
            axis=axis,
            helices=helices,
            bsplines=bsplines,
            ellipses=ellipses,
            refresh=False,
        )
        self.refresh_moving()

    def set_preview_helix(self, points=None):
        """Show or clear the helix dialog's live preview curve."""
        wanted = None
        if points:
            try:
                wanted = [tuple(float(c) for c in point) for point in points]
            except (TypeError, ValueError):
                wanted = None
        if wanted == self.preview_helix:
            return
        self.preview_helix = wanted
        self.refresh()

    def set_preview_silhouette(self, loops=None):
        """Show or clear the silhouette review preview loops."""
        wanted = None
        if loops:
            entries = []
            for entry in loops:
                try:
                    if isinstance(entry, dict):
                        points = entry.get("polyline") or entry.get("points") or ()
                        accepted = bool(entry.get("accepted", True))
                        kind = str(entry.get("kind") or "outer")
                    else:
                        points, accepted, kind = entry
                        accepted = bool(accepted)
                        kind = str(kind)
                    clean = tuple(tuple(float(c) for c in point) for point in points)
                except (TypeError, ValueError):
                    continue
                if len(clean) >= 2 or (kind == "scale" and len(clean) == 1):
                    entries.append((clean, accepted, kind))
            if entries:
                wanted = tuple(entries)
        if wanted == self.preview_silhouette:
            return
        self.preview_silhouette = wanted
        self.refresh()

    def set_moving(self, moving):
        """Mark the start or end of a drag that moves sketch points.

        A drag repaints the scene on every mouse event.  The constraints do not
        change during a drag, so the fixed geometry measured at the press is
        kept while the points move.  At the end the marks are measured again at
        the final positions, so a move into a pose where a constraint loses its
        hold updates the colours at once.
        """
        moving = bool(moving)
        if moving == self._moving:
            return
        self._moving = moving
        self._moving_cache = None
        if not moving:
            self.refresh()

    def _fixed_geometry(self):
        """Points and elements the constraints hold in place, cached.

        The key holds the point coordinates too, so a move outside a drag takes
        a stale green mark back at once.  Inside a drag the constraints do not
        change, so the answer measured at the press is reused and repainting
        does not run a new constraint Jacobian on every mouse move.
        """
        if self._moving and self._fixed_cache is not None:
            # The fixed answer measured at the press stays valid while the
            # drag moves points.  Do not pay for a full mobility key on every
            # mouse movement just to throw its change away.
            return self._fixed_cache[1]
        try:
            key = core.mobility_key(self.Object)
        except Exception as error:  # pragma: no cover - never break drawing
            App.Console.PrintWarning(
                "Sketch3D: could not read the sketch for fixed marks: {}\n".format(
                    error
                )
            )
            return (), (), (), (), (), ()
        if self._fixed_cache is None or self._fixed_cache[0] != key:
            try:
                fixed = tuple(core.fixed_elements(self.Object))
                if len(fixed) < 6:
                    fixed = fixed + ((),) * (6 - len(fixed))
                self._fixed_cache = (key, fixed[:6])
            except Exception as error:  # pragma: no cover - never break drawing
                App.Console.PrintWarning(
                    "Sketch3D: could not measure the fixed geometry: {}\n".format(
                        error
                    )
                )
                return (), (), (), (), (), ()
        return self._fixed_cache[1]

    def refresh(self):
        obj = self.Object
        if obj is None or not hasattr(obj, "Points"):
            return

        # FreeCAD draws the scene as this provider's display mode, and follows
        # Visibility itself, so there is nothing to hide here.
        self._ensure_nodes()
        self._watch_clicks()

        # Topology and per-element flags do not change while a drag moves
        # points, but reading and padding them for every layer was a large
        # part of each repaint.  Cache them for the whole drag.
        cache = self._moving_cache if self._moving else None
        if self._moving and cache is None:
            cache = {
                "segments": solver.segments_of(obj.Segments),
                "arcs": core.arcs(obj),
                "construction": {
                    kind: core.construction(obj, kind)
                    for kind in (
                        "Point",
                        "Segment",
                        "Arc",
                        "Circle",
                        "Ellipse",
                        "Helix",
                        "BSpline",
                    )
                },
                "groups": {
                    kind: core.group_membership(obj, kind)
                    for kind in (
                        "Point",
                        "Segment",
                        "Arc",
                        "Circle",
                        "Ellipse",
                        "Helix",
                        "BSpline",
                    )
                },
                "circles": core.circles(obj),
                "helix_count": len(core.helices(obj)),
                "bspline_count": len(core.bsplines(obj)),
                "ellipse_count": len(core.ellipses(obj)),
            }
            self._moving_cache = cache

        vobj = getattr(obj, "ViewObject", None)
        colors = {
            "line": _rgb(getattr(vobj, "LineColor", None), nodes.COLORS["line"]),
            "point": _rgb(getattr(vobj, "PointColor", None), nodes.COLORS["point"]),
            "plane": _rgb(getattr(vobj, "PlaneColor", None), nodes.COLORS["plane"]),
        }
        line_width = _number(getattr(vobj, "LineWidth", None), 2.0)
        point_size = _number(
            getattr(vobj, "PointSize", None), nodes.DEFAULT_POINT_PIXELS
        )

        # The panel's selection and FreeCAD's own are drawn the same way.
        selected_segments = _merged_indices(
            self.selected_segments, self.freecad_segments
        )
        selected_arcs = _merged_indices(self.selected_arcs, self.freecad_arcs)
        selected_circles = _merged_indices(
            self.selected_circles, self.freecad_circles
        )
        selected_ellipses = _merged_indices(
            self.selected_ellipses, self.freecad_ellipses
        )
        selected_helices = _merged_indices(
            self.selected_helices, self.freecad_helices
        )
        selected_bsplines = _merged_indices(
            self.selected_bsplines, self.freecad_bsplines
        )
        selected_points = _merged_indices(
            self.selected_points, self.freecad_points
        )

        # What the constraint layer draws: a drop line per point-to-plane
        # distance, a dimension line per point-to-point distance, an arc per
        # angle, a box per locked point.
        marks = []
        sketch_marks = []
        distances = []
        angles = []
        locked = []
        points = [tuple(float(c) for c in point) for point in obj.Points]
        origin = tuple(obj.PlaneOrigin)

        # The rubber band of the drawing tools: the segment being placed is a
        # temporary point at the cursor, chained to the last placed point.
        scene_points = list(points)
        trailing = None
        if self.preview is not None:
            start, position = self.preview[:2]
            if 0 <= start < len(scene_points):
                if len(self.preview) == 2:
                    scene_points.append(position)
                    trailing = (start, len(scene_points) - 1)
                else:
                    # The arc about to be drawn: sampled along its true circle
                    # and previewed as a polyline, exactly as it will be drawn.
                    curve = geometry.arc_polyline(
                        scene_points[start], self.preview[2], position
                    )
                    if curve:
                        base = len(scene_points)
                        scene_points.extend(curve)
                        trailing = [
                            (base + step, base + step + 1)
                            for step in range(len(curve) - 1)
                        ]

        if self.preview_circle is not None:
            # The circle about to be drawn, previewed exactly as it will be.
            # Its radius line is drawn from a sketch point when there is one
            # (the two-click circle's centre); a circle through three rim points
            # has no centre point yet, so it shows the curve alone.
            start, loop_centre, loop_normal, loop_radius = self.preview_circle
            curve = geometry.circle_polyline(loop_centre, loop_normal, loop_radius)
            if curve:
                base = len(scene_points)
                scene_points.extend(curve)
                trailing = []
                if start is not None:
                    trailing.append((start, base))
                trailing.extend(
                    (base + step, base + step + 1)
                    for step in range(len(curve) - 1)
                )

        # The box dragged over empty space: its screen corners are turned into
        # world points under the same camera, so the drawn quad covers exactly
        # the dragged screen rectangle from any view.
        selection_box = None
        if self.selection_box is not None:
            left, top, right, bottom, crossing = self.selection_box
            view = self.active_view()
            if view is not None:
                corners = []
                for x, y in (
                    (left, top),
                    (right, top),
                    (right, bottom),
                    (left, bottom),
                ):
                    try:
                        point = view.getPoint(int(round(x)), int(round(y)))
                        corners.append(tuple(float(c) for c in point))
                    except Exception:
                        corners = []
                        break
                if len(corners) == 4:
                    selection_box = (crossing, corners)

        # Circles are resolved once here: the scene only draws them, and one
        # with no radius draws nothing at all.
        if cache is not None:
            construction_flags = cache["construction"]
            circle_flags = construction_flags["Circle"]
            circle_entries = cache["circles"]
            helix_flags = construction_flags["Helix"]
            helix_count = cache["helix_count"]
            bspline_flags = construction_flags["BSpline"]
            bspline_count = cache["bspline_count"]
            ellipse_flags = construction_flags["Ellipse"]
            ellipse_count = cache["ellipse_count"]
        else:
            construction_flags = None
            circle_flags = core.construction(obj, "Circle")
            circle_entries = core.circles(obj)
            helix_flags = core.construction(obj, "Helix")
            helix_count = len(core.helices(obj))
            bspline_flags = core.construction(obj, "BSpline")
            bspline_count = len(core.bsplines(obj))
            ellipse_flags = core.construction(obj, "Ellipse")
            ellipse_count = len(core.ellipses(obj))
        circle_normals = core.circle_normals(obj)
        circles = []
        for index in range(len(circle_flags)):
            centre, rim = circle_entries[index]
            normal = circle_normals[index]
            if 0 <= centre < len(points) and 0 <= rim < len(points):
                radius = geometry.circle_radius(points[centre], points[rim], normal)
                position = points[centre]
            else:
                radius = 0.0
                position = (0.0, 0.0, 0.0)
            circles.append((position, normal, radius))
        # The points above are read once for the whole list: reading them again
        # for every circle made a redraw cost grow with the sketch's size.

        # Helices and spirals are sampled curves; the scene draws each as a
        # polyline, and a construction helix only while the panel is open.
        helices = []
        for index in range(helix_count):
            curve = core.helix_curve_points(obj, index)
            helices.append(curve if curve and len(curve) >= 2 else [])

        # B-splines are real curves in the shape; the scene draws a fine
        # polyline along each one, at the current pole positions.
        bspline_curves = []
        for index in range(bspline_count):
            curve = core.bspline_curve_points(obj, index)
            bspline_curves.append(curve if curve and len(curve) >= 2 else [])

        # Ellipses and elliptical arcs are real curves too; the scene draws
        # sampled points along each one.
        ellipse_curves = []
        for index in range(ellipse_count):
            curve = core.ellipse_curve_points(obj, index)
            ellipse_curves.append(curve if curve and len(curve) >= 2 else [])

        # The ring that says where the active snap will put the point.
        snap = None
        if self.snap is not None:
            snap = self._snap_marker(self.snap, float(obj.PlaneSize))
        self._snap_shape = snap

        def place(ref):
            """Where a constraint reference is, or ``None`` if it is missing."""
            if ref == solver.ORIGIN:
                return origin
            if 0 <= ref < len(points):
                return points[ref]
            return None

        for constraint in getattr(obj, "Constraints", None) or []:
            try:
                kind = constraint.get("type")
                refs = constraint.get("refs") or []
            except AttributeError:
                continue
            plane = solver.PLANE_DISTANCE.get(kind)
            if plane is not None:
                if len(refs) != 1:
                    continue
                position = place(refs[0])
                if position is not None:
                    marks.append((position, plane))
            elif kind == "OnPlane":
                # A point held off the sketch plane gets the drop line a global
                # plane distance draws, to its foot on the sketch plane.
                if len(refs) != 1:
                    continue
                position = place(refs[0])
                if position is None:
                    continue
                offset = core.sketch_plane_distance(obj, position)
                if abs(offset) < 1e-9:
                    continue
                normal = geometry.unit(obj.PlaneNormal)
                foot = geometry.sub(position, geometry.scale(normal, offset))
                sketch_marks.append((position, foot))
            elif kind == "Distance":
                if len(refs) != 2:
                    continue
                start = place(refs[0])
                end = place(refs[1])
                if start is not None and end is not None:
                    distances.append((start, end, constraint.get("value")))
            elif kind == "Angle":
                if len(refs) != 2:
                    continue
                # Two lines that do not meet have no corner to draw the arc at,
                # unless the row names the corner a fillet kept: the arms were
                # trimmed away from it, and the angle is measured there.
                corner = core.segment_angle(obj, refs[0], refs[1])
                if corner is None and constraint.get("corner") is not None:
                    corner = core.segment_corner(obj, refs[0], refs[1])
                if corner is None:
                    continue
                degrees, index, other_a, other_b = corner
                if index < len(points) and other_a < len(points) and other_b < len(points):
                    angles.append(
                        (
                            points[index],
                            points[other_a],
                            points[other_b],
                            constraint.get("value"),
                        )
                    )
            elif kind == "Lock":
                # A box per pinned point: one for a point, two for a segment,
                # three for an arc.
                for ref in refs:
                    position = place(ref)
                    if position is not None:
                        locked.append(position)

        # One camera read for both halves of the endless axes, so the length
        # and the direction can never come from two different camera states.
        axis_reach, axis_view = (
            self._camera_axes() if self.editing else (0.0, None)
        )
        (
            fixed_points,
            fixed_segments,
            fixed_arcs,
            fixed_circles,
            fixed_bsplines,
            fixed_ellipses,
        ) = self._fixed_geometry()
        if cache is not None:
            segments = cache["segments"]
            arcs = cache["arcs"]
            construction_points = construction_flags["Point"]
            construction_segments = construction_flags["Segment"]
            construction_arcs = construction_flags["Arc"]
            groups = cache["groups"]
        else:
            segments = solver.segments_of(obj.Segments)
            arcs = core.arcs(obj)
            construction_points = core.construction(obj, "Point")
            construction_segments = core.construction(obj, "Segment")
            construction_arcs = core.construction(obj, "Arc")
            groups = None
        if groups is None:
            group_points = core.group_membership(obj, "Point")
            group_segments = core.group_membership(obj, "Segment")
            group_arcs = core.group_membership(obj, "Arc")
            group_circles = core.group_membership(obj, "Circle")
            group_helices = core.group_membership(obj, "Helix")
            group_bsplines = core.group_membership(obj, "BSpline")
            group_ellipses = core.group_membership(obj, "Ellipse")
        else:
            group_points = groups["Point"]
            group_segments = groups["Segment"]
            group_arcs = groups["Arc"]
            group_circles = groups["Circle"]
            group_helices = groups["Helix"]
            group_bsplines = groups["BSpline"]
            group_ellipses = groups["Ellipse"]
        try:
            self.nodes.update(
                points=scene_points,
                trailing=trailing,
                selection_box=selection_box,
                segments=segments,
                arcs=arcs,
                construction_points=construction_points,
                construction_segments=construction_segments,
                construction_arcs=construction_arcs,
                circles=circles,
                selected_circles=selected_circles,
                construction_circles=circle_flags,
                helices=helices,
                selected_helices=selected_helices,
                construction_helices=helix_flags,
                bsplines=bspline_curves,
                selected_bsplines=selected_bsplines,
                construction_bsplines=bspline_flags,
                ellipses=ellipse_curves,
                selected_ellipses=selected_ellipses,
                construction_ellipses=ellipse_flags,
                group_points=group_points,
                group_segments=group_segments,
                group_arcs=group_arcs,
                group_circles=group_circles,
                group_helices=group_helices,
                group_bsplines=group_bsplines,
                group_ellipses=group_ellipses,
                preview_helix=self.preview_helix,
                preview_silhouette=self.preview_silhouette,
                point_count=len(obj.Points),
                plane_origin=tuple(obj.PlaneOrigin),
                plane_normal=tuple(obj.PlaneNormal),
                plane_size=float(obj.PlaneSize),
                grid_spacing=float(obj.GridSpacing),
                show_plane=bool(obj.ShowPlane),
                show_grid=bool(obj.ShowGrid),
                working_plane=self.working_plane,
                line_width=line_width,
                point_size=point_size,
                selected_points=selected_points,
                selected_segments=selected_segments,
                selected_arcs=selected_arcs,
                selected_origin=self.selected_origin,
                selected_axis=self.selected_axis,
                show_global_planes=bool(getattr(obj, "ShowGlobalPlanes", True)),
                plane_visibility={
                    "XY": bool(getattr(obj, "ShowPlaneXY", True)),
                    "XZ": bool(getattr(obj, "ShowPlaneXZ", True)),
                    "YZ": bool(getattr(obj, "ShowPlaneYZ", True)),
                },
                editing=self.editing,
                axis_reach=axis_reach,
                axis_view=axis_view,
                fixed_points=fixed_points,
                fixed_segments=fixed_segments,
                fixed_arcs=fixed_arcs,
                fixed_circles=fixed_circles,
                fixed_bsplines=fixed_bsplines,
                fixed_ellipses=fixed_ellipses,
                plane_distances=marks,
                sketch_plane_distances=sketch_marks,
                distances=distances,
                angles=angles,
                locked=locked,
                colors=colors,
                snap=snap,
            )
        except Exception as error:  # never let drawing break the document
            App.Console.PrintError(
                "Sketch3D: could not update the view: {}\n".format(error)
            )


def restore_view_provider(obj):
    """Attach the sketch view to a document saved without its GUI data.

    A document saved by the console build holds no ``GuiDocument.xml``.  The
    GUI then gives its objects plain view providers with no proxy, so the
    sketch has nothing to draw and its eye icon cannot show it.  The saved
    proxy is the usual road back; this is the fallback when it is missing, as
    the Draft workbench does it.  A view that already has this sketch's view
    provider is left as it is, so a normal document restore attaches nothing
    twice; any other view provider is replaced.
    """
    view_object = getattr(obj, "ViewObject", None)
    if view_object is None:
        return
    if isinstance(getattr(view_object, "Proxy", None), ViewProviderSketch):
        return
    try:
        ViewProviderSketch(view_object)
    except Exception as error:  # pragma: no cover - a view that cannot attach
        App.Console.PrintWarning(
            "Sketch3D: could not restore the sketch view: {}\n".format(error)
        )
