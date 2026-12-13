"""Legacy entry point for FreeCAD versions that load addons from ``InitGui.py``.

FreeCAD 1.1+ finds the namespaced package under ``freecad/Sketch3D/`` on its
own, so this file is redundant there.  Older versions only look for an
``InitGui.py`` (and ``Init.py``) at the top of an addon folder.

Python caches imported modules, so whichever loader runs first registers the
workbench and the other one reuses it; the workbench is registered exactly once.
"""

import os
import sys
import traceback

_ADDON_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ADDON_ROOT not in sys.path:
    sys.path.insert(0, _ADDON_ROOT)

# FreeCAD 1.1+ owns a ``freecad`` package whose search path is shared by every
# addon; older versions do not, and a plain module on sys.path is enough there.
try:
    import freecad as _freecad_package
except ImportError:
    _freecad_package = None
else:
    _SHARED = os.path.join(_ADDON_ROOT, "freecad")
    if _SHARED not in _freecad_package.__path__:
        _freecad_package.__path__.append(_SHARED)

try:
    from freecad.Sketch3D import init_gui  # noqa: F401
except Exception:
    import FreeCAD

    FreeCAD.Console.PrintError(
        "Sketch3D: the addon could not be loaded:\n" + traceback.format_exc()
    )
