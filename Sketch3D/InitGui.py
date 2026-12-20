"""Legacy entry point for FreeCAD versions that load addons from ``InitGui.py``.

FreeCAD 1.1+ finds the namespaced package under ``freecad/Sketch3D/`` on its
own, so this file is redundant there.  Older versions only look for an
``InitGui.py`` (and ``Init.py``) at the top of an addon folder.

FreeCAD 26.3 runs this legacy file without defining ``__file__``.  The
namespaced package is loaded by FreeCAD itself in that case, so the legacy
setup below only runs when ``__file__`` is available.
"""

import os
import sys
import traceback

try:
    _ADDON_ROOT = os.path.dirname(os.path.abspath(__file__))
except NameError:
    _ADDON_ROOT = None

if _ADDON_ROOT is not None:
    if _ADDON_ROOT not in sys.path:
        sys.path.insert(0, _ADDON_ROOT)

    # FreeCAD 1.1+ owns a ``freecad`` package whose search path is shared by
    # every addon; older versions do not, and a plain module on sys.path is
    # enough there.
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
