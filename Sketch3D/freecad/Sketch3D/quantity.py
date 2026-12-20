"""Dimension values with unit suffixes, and the dialog that asks for one.

FreeCAD's own quantity parser does the unit work, so a value typed here means
the same as in the 2D sketcher: ``10 mm``, ``1 in``, ``2"``, ``1/2 in``,
``1 ft``, ``0.5 rad`` and the rest.  Values are kept in the sketch's own units:
millimetres for a length and degrees for an angle.
"""

from __future__ import annotations

import keyword
import math
import os
import re

import FreeCAD as App

try:  # FreeCAD 1.1+ ships Qt6; 1.0 and older ship Qt5.
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:  # pragma: no cover - depends on the FreeCAD build
    from PySide2 import QtCore, QtGui, QtWidgets

#: Unit suffixes offered in a dimension dialog, as ``(suffix, name)`` pairs.
#: The first suffix of each family is its default.  ``"`` and ``'`` are the
#: 2D sketcher's own symbolic suffixes for inches and feet.
LENGTH_UNITS = (
    ("mm", "millimeters"),
    ('"', "inches"),
    ("in", "inches"),
    ("cm", "centimeters"),
    ("m", "meters"),
    ("ft", "feet"),
    ("'", "feet"),
    ("um", "micrometers"),
    ("km", "kilometers"),
    ("yd", "yards"),
    ("mi", "miles"),
    ("nm", "nanometers"),
    ("dm", "decimeters"),
    ("mil", "thousandths of an inch"),
    ("thou", "thousandths of an inch"),
)
ANGLE_UNITS = (
    ("deg", "degrees"),
    ("°", "degrees"),
    ("rad", "radians"),
    ("gon", "gradians"),
)
UNITS = {"Length": LENGTH_UNITS, "Angle": ANGLE_UNITS}

#: Unit suffixes longest first, with their case-folded spelling, so a unit
#: typed after a number is matched without sorting the table on every edit.
_UNIT_MATCHERS = {
    family_name: tuple(
        sorted(
            ((suffix, suffix.casefold()) for suffix, _name in entries),
            key=lambda entry: len(entry[0]),
            reverse=True,
        )
    )
    for family_name, entries in UNITS.items()
}

#: Constraint kinds measured in an angle; other dimensions are lengths.
ANGLE_KINDS = (
    "Angle",
    "AngleAxis",
    "NormalAngleAxis",
    "NormalAngleElement",
    "ClockAngle",
)

_FACTOR_CACHE = {}


def family(kind):
    """``Angle`` or ``Length``: the units a dimension of *kind* is measured in."""
    return "Angle" if str(kind) in ANGLE_KINDS else "Length"


def has_unit(family_name, suffix):
    """Whether *suffix* is one of the suffixes offered for *family_name*."""
    return any(entry[0] == suffix for entry in UNITS.get(family_name, ()))


def _is_length(unit):
    try:
        return unit == App.Units.Length
    except Exception:  # pragma: no cover - defensive
        return False


def _is_angle(unit):
    try:
        return unit == App.Units.Angle
    except Exception:  # pragma: no cover - defensive
        return False


def _is_dimensionless(unit):
    try:
        return unit == App.Units.Unit()
    except Exception:  # pragma: no cover - defensive
        return False


def factor(family_name, suffix):
    """What one *suffix* is worth in model units (mm, or degrees).

    The factor comes from FreeCAD's quantity parser, so it cannot drift from
    the units the 2D sketcher accepts.
    """
    key = (family_name, suffix)
    if key in _FACTOR_CACHE:
        return _FACTOR_CACHE[key]
    if not has_unit(family_name, suffix):
        raise ValueError("Unknown unit suffix: {}".format(suffix))
    quantity = App.Units.Quantity("1 " + suffix)
    value = float(quantity.Value)
    if family_name == "Length":
        if not _is_length(quantity.Unit):
            raise ValueError("{} is not a length unit.".format(suffix))
    else:
        if not _is_angle(quantity.Unit):
            raise ValueError("{} is not an angle unit.".format(suffix))
    _FACTOR_CACHE[key] = value
    return value


def explicit_unit(text, family_name):
    """The unit suffix typed at the end of *text*, or ``None``.

    Only suffixes offered for the family are recognised.  Matching a longer
    suffix first keeps ``mm`` from reading as ``m``.
    """
    raw = str(text).strip().casefold()
    if not raw:
        return None
    for suffix, folded in _UNIT_MATCHERS.get(family_name, ()):
        if raw.endswith(folded):
            return suffix
    return None


def parse_value(text, family_name="Length", default_unit=None):
    """Read dimension *text* as ``(model value, used unit suffix)``.

    FreeCAD's quantity parser accepts a plain number or a number with a unit
    suffix (including fractions such as ``1/2 in``).  A plain number is read in
    *default_unit*.  A value of the wrong kind - an angle for a length, say -
    raises ``ValueError`` with a message that can be shown to the user.
    """
    raw = str(text).strip()
    if not raw:
        raise ValueError("Enter a value.")
    if "[" in raw or "]" in raw:
        # FreeCAD reads bracketed text oddly instead of refusing it.
        raise ValueError("Enter a number, with a unit suffix such as mm or in.")
    try:
        parsed = App.Units.Quantity(raw)
    except Exception:
        raise ValueError(
            "Enter a number, with a unit suffix such as mm, in, \" or °."
        ) from None
    value = float(parsed.Value)
    if not math.isfinite(value):
        raise ValueError("Enter a finite value.")
    used_unit = explicit_unit(raw, family_name)
    if _is_dimensionless(parsed.Unit):
        chosen = default_unit or UNITS[family_name][0][0]
        if not has_unit(family_name, chosen):
            chosen = UNITS[family_name][0][0]
        return value * factor(family_name, chosen), chosen
    if family_name == "Length":
        if not _is_length(parsed.Unit):
            raise ValueError(
                "A length needs a length unit such as mm, in or \"."
            )
        return value, used_unit or default_unit or "mm"
    if not _is_angle(parsed.Unit):
        raise ValueError("An angle needs an angle unit such as deg, ° or rad.")
    return value, used_unit or default_unit or "deg"


def parse_number(text):
    """Read *text* as a plain dimensionless number (no unit suffix)."""
    raw = str(text).strip()
    if not raw:
        raise ValueError("Enter a number.")
    try:
        parsed = App.Units.Quantity(raw)
    except Exception:
        raise ValueError("Enter a plain number without a unit.") from None
    if not _is_dimensionless(parsed.Unit):
        raise ValueError("Enter a plain number without a unit.")
    value = float(parsed.Value)
    if not math.isfinite(value):
        raise ValueError("Enter a finite value.")
    return value


def format_number(value, significant=6):
    """A short, readable number for the dialog's value field."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return str(number)
    text = ("{:." + str(max(1, int(significant))) + "g}").format(number)
    return text if text not in ("", "-0", "-0.0") else "0"


_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_RESERVED_NAMES = frozenset(dir(list)) | {
    "__dict__",
    "__class__",
    "__getstate__",
    "__setstate__",
}


def validate_constraint_name(name, used_names=()):
    """Check a constraint name and return it stripped.

    An empty name is allowed: it means the constraint has no name.  A name has
    to be usable after ``Constraints.`` in an expression, so it starts with a
    letter or underscore and holds only letters, digits and underscores.  It
    cannot be a Python keyword or a list method name, and it cannot repeat a
    name already used by another constraint.
    """
    text = str(name or "").strip()
    if not text:
        return ""
    if not _NAME_PATTERN.match(text):
        raise ValueError(
            "Use letters, digits and underscores, starting with a letter or underscore."
        )
    if keyword.iskeyword(text) or text in _RESERVED_NAMES or text.startswith("__"):
        raise ValueError(
            "The name '{}' is reserved. Choose another name.".format(text)
        )
    used = {
        str(other).strip()
        for other in (used_names or ())
        if str(other or "").strip()
    }
    if text in used:
        raise ValueError(
            "A constraint named '{}' already exists.".format(text)
        )
    return text


def range_message(family_name, minimum, maximum, significant=6):
    """The sentence a dialog shows when a value is outside its range."""
    unit = "mm" if family_name == "Length" else "deg"

    def show(bound):
        return format_number(bound, significant)

    if minimum is not None and maximum is not None:
        return "Enter a value from {} to {} {}.".format(
            show(minimum), show(maximum), unit
        )
    if minimum is not None:
        return "Enter a value of at least {} {}.".format(show(minimum), unit)
    if maximum is not None:
        return "Enter a value up to {} {}.".format(show(maximum), unit)
    return "Enter a value."


class QuantityDialog(QtWidgets.QDialog):
    """Ask for one dimension value, with a pickable or typed unit suffix.

    The value field takes a number or a number with a suffix, like the 2D
    sketcher's quantity field.  The unit list beside it picks the suffix for a
    plain number and shows the names of the units.  ``value`` is always in the
    sketch's own units after the dialog is accepted: millimetres or degrees.
    """

    def __init__(
        self,
        parent,
        title,
        prompt,
        value,
        family_name="Length",
        unit=None,
        minimum=None,
        maximum=None,
        decimals=6,
        name="",
        expression="",
        used_names=(),
        evaluator=None,
        suggestions=(),
    ):
        super().__init__(parent)
        self.family = family_name
        self._minimum = None if minimum is None else float(minimum)
        self._maximum = None if maximum is None else float(maximum)
        self._significant = max(6, int(decimals or 6))
        self._internal = float(value)
        self._unit = unit if has_unit(family_name, unit) else UNITS[family_name][0][0]
        self._used_unit = self._unit
        self._shown_text = ""
        self._shown_unit = self._unit
        self._syncing = False
        self._used_names = tuple(
            str(other).strip()
            for other in (used_names or ())
            if str(other or "").strip()
        )
        self._evaluator = evaluator
        self._suggestions = tuple(suggestions or ())
        self._name = str(name or "").strip()
        self._expression = ""
        self._expression_value = None
        self._expression_pending = False
        self._expression_dialog_open = False

        self.setWindowTitle(title)
        layout = QtWidgets.QVBoxLayout(self)
        self.prompt_label = QtWidgets.QLabel(prompt, self)
        self.prompt_label.setWordWrap(True)
        layout.addWidget(self.prompt_label)

        name_row = QtWidgets.QHBoxLayout()
        name_row.addWidget(QtWidgets.QLabel("Name:", self))
        self.name_edit = QtWidgets.QLineEdit(self)
        self.name_edit.setObjectName("constraintName")
        self.name_edit.setPlaceholderText("Optional name")
        self.name_edit.setToolTip(
            "Optional name for this constraint. Use it as Constraints.<name> "
            "in an expression, or Sketch.Constraints.<name> in another object "
            "or a spreadsheet"
        )
        self.name_edit.setText(self._name)
        name_row.addWidget(self.name_edit, 1)
        layout.addLayout(name_row)

        row = QtWidgets.QHBoxLayout()
        self.value_edit = QtWidgets.QLineEdit(self)
        self.value_edit.setObjectName("dimensionValue")
        self.value_edit.setMinimumWidth(150)
        self.unit_combo = QtWidgets.QComboBox(self)
        self.unit_combo.setObjectName("dimensionUnit")
        self.unit_combo.setToolTip(
            "Unit suffix for the value: mm for millimeters, \" for inches, "
            "and so on"
        )
        for suffix, name in UNITS[family_name]:
            self.unit_combo.addItem(
                "{} ({})".format(suffix, name), suffix
            )
        self.expression_button = QtWidgets.QPushButton("fx", self)
        self.expression_button.setObjectName("dimensionExpressionButton")
        self.expression_button.setToolTip(
            "Open the expression editor (or type = in the value field)"
        )
        self.expression_button.setFixedWidth(34)
        icon_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "Resources",
            "Icons",
            "Sketch3DExpression.svg",
        )
        if os.path.exists(icon_path):
            try:
                self.expression_button.setIcon(QtGui.QIcon(icon_path))
            except Exception:  # pragma: no cover - defensive
                pass
        row.addWidget(self.value_edit, 1)
        row.addWidget(self.unit_combo)
        row.addWidget(self.expression_button)
        layout.addLayout(row)

        expression_row = QtWidgets.QHBoxLayout()
        self.expression_label = QtWidgets.QLabel(self)
        self.expression_label.setObjectName("dimensionExpression")
        self.expression_label.setWordWrap(True)
        self.clear_expression_button = QtWidgets.QPushButton(
            "Clear expression", self
        )
        self.clear_expression_button.setObjectName("dimensionClearExpression")
        self.clear_expression_button.setToolTip(
            "Remove the expression and type a plain value again"
        )
        expression_row.addWidget(self.expression_label, 1)
        expression_row.addWidget(self.clear_expression_button)
        layout.addLayout(expression_row)
        self.expression_label.hide()
        self.clear_expression_button.hide()

        self.hint_label = QtWidgets.QLabel(
            "Type a value, with a suffix if you like (2\" or 10 mm), or click "
            "fx / type = for an expression.",
            self,
        )
        self.hint_label.setObjectName("dimensionHint")
        layout.addWidget(self.hint_label)

        self.error_label = QtWidgets.QLabel(self)
        self.error_label.setObjectName("dimensionError")
        self.error_label.setWordWrap(True)
        try:
            self.error_label.setStyleSheet("color: #b00020;")
        except Exception:  # pragma: no cover - defensive
            pass
        self.error_label.hide()
        layout.addWidget(self.error_label)

        standard = getattr(QtWidgets.QDialogButtonBox, "StandardButton", None)
        if standard is not None:
            ok_flag = standard.Ok
            cancel_flag = standard.Cancel
        else:  # pragma: no cover - the Qt5 spelling
            ok_flag = QtWidgets.QDialogButtonBox.Ok
            cancel_flag = QtWidgets.QDialogButtonBox.Cancel
        buttons = QtWidgets.QDialogButtonBox(ok_flag | cancel_flag, self)
        ok_button = buttons.button(ok_flag)
        if ok_button is not None:
            ok_button.setDefault(True)
        buttons.accepted.connect(self._try_accept)
        buttons.rejected.connect(self.reject)
        self.button_box = buttons
        layout.addWidget(buttons)

        self._show_internal(self._internal, self._unit)

        self.value_edit.textChanged.connect(self._text_changed)
        self.unit_combo.currentIndexChanged.connect(self._unit_changed)
        self.name_edit.textChanged.connect(self._name_changed)
        self.expression_button.clicked.connect(
            lambda _checked=False: self._open_expression_editor()
        )
        self.clear_expression_button.clicked.connect(
            lambda _checked=False: self._clear_expression()
        )
        if str(expression or "").strip():
            self._activate_expression(str(expression).strip())
        if self._expression:
            self.expression_button.setFocus()
        else:
            self.value_edit.setFocus()
            self.value_edit.selectAll()

    # -- public results --------------------------------------------------------

    def value(self):
        """The accepted value in model units (mm or degrees)."""
        return self._internal

    def unit(self):
        """The suffix the accepted value was given in."""
        return self._used_unit

    def name(self):
        """The accepted constraint name, or an empty string."""
        return self._name

    def expression(self):
        """The accepted expression, or an empty string for a plain value."""
        return self._expression

    # -- display and parsing ---------------------------------------------------

    def _show_internal(self, internal, unit):
        self._syncing = True
        try:
            shown = float(internal) / factor(self.family, unit)
            self._shown_text = format_number(shown, self._significant)
            self.value_edit.setText(self._shown_text)
            self._internal = float(internal)
            self._unit = unit
            self._shown_unit = unit
            index = self.unit_combo.findData(unit)
            if index >= 0:
                self.unit_combo.setCurrentIndex(index)
        finally:
            self._syncing = False

    def _text_changed(self, text):
        if self._syncing:
            return
        if text.startswith("="):
            if self._expression_pending or self._expression_dialog_open:
                return
            initial = text[1:].strip()
            self._expression_pending = True
            self._syncing = True
            try:
                self.value_edit.setText("")
            finally:
                self._syncing = False
            self.error_label.hide()
            QtCore.QTimer.singleShot(
                0, lambda value=initial: self._open_expression_editor(value)
            )
            return
        explicit = explicit_unit(text, self.family)
        if explicit:
            index = self.unit_combo.findData(explicit)
            if index >= 0 and index != self.unit_combo.currentIndex():
                self._syncing = True
                try:
                    self.unit_combo.setCurrentIndex(index)
                finally:
                    self._syncing = False
                self._unit = explicit
        self.error_label.hide()

    def _name_changed(self, _text):
        if not self._syncing:
            self.error_label.hide()

    def _unit_changed(self, _index):
        if self._syncing or self._expression:
            return
        new_unit = self.unit_combo.currentData()
        old_unit = self._unit
        if not new_unit or new_unit == old_unit:
            return
        text = self.value_edit.text().strip()
        internal = None
        if text == self._shown_text:
            internal = self._internal
        else:
            try:
                internal, _used = parse_value(text, self.family, old_unit)
            except ValueError:
                internal = None
        self._unit = new_unit
        if internal is not None:
            self._show_internal(internal, new_unit)

    # -- expressions -----------------------------------------------------------

    def _model_literal(self):
        unit = "mm" if self.family == "Length" else "deg"
        return "{} {}".format(
            format_number(self._internal, self._significant), unit
        )

    def _evaluate_expression(self, text, proposed_name):
        if self._evaluator is not None:
            return float(self._evaluator(text, proposed_name))
        raw = str(text or "").strip()
        if raw.startswith("="):
            raw = raw[1:].strip()
        if not raw:
            raise ValueError("Enter an expression.")
        try:
            parsed = App.Units.Quantity(raw)
        except Exception:
            raise ValueError("Enter a valid expression.") from None
        value = float(parsed.Value)
        if not math.isfinite(value):
            raise ValueError("Enter a finite value.")
        if self.family == "Length":
            if not _is_dimensionless(parsed.Unit) and not _is_length(parsed.Unit):
                raise ValueError(
                    "This expression is not a length. Use mm, in or another length unit."
                )
        else:
            if not _is_dimensionless(parsed.Unit) and not _is_angle(parsed.Unit):
                raise ValueError(
                    "This expression is not an angle. Use deg, rad or another angle unit."
                )
        return value

    def _format_model_value(self, value):
        unit = "mm" if self.family == "Length" else "deg"
        return "{} {}".format(format_number(value, self._significant), unit)

    def _activate_expression(self, expression):
        """Show an existing expression, or report why it cannot be evaluated."""
        try:
            value = self._evaluate_expression(
                expression, self.name_edit.text().strip()
            )
        except ValueError as error:
            self._expression = expression
            self._expression_value = self._internal
            self._syncing = True
            try:
                self.value_edit.setEnabled(False)
                self.unit_combo.setEnabled(False)
                self.expression_label.setText(
                    "Expression: {} = ?".format(expression)
                )
                self.expression_label.show()
                self.clear_expression_button.show()
            finally:
                self._syncing = False
            self._show_error(str(error))
            return
        self._set_expression(expression, value)

    def _set_expression(self, expression, value):
        self._expression = str(expression or "").strip()
        self._expression_value = float(value)
        self._internal = float(value)
        self._syncing = True
        try:
            self.value_edit.setEnabled(False)
            self.unit_combo.setEnabled(False)
            self.expression_label.setText(
                "Expression: {} = {}".format(
                    self._expression, self._format_model_value(self._expression_value)
                )
            )
            self.expression_label.show()
            self.clear_expression_button.show()
        finally:
            self._syncing = False
        self._show_internal(self._expression_value, self._unit)
        self.error_label.hide()

    def _clear_expression(self):
        if not self._expression:
            return
        self._expression = ""
        self._expression_value = None
        self._syncing = True
        try:
            self.value_edit.setEnabled(True)
            self.unit_combo.setEnabled(True)
            self.expression_label.hide()
            self.clear_expression_button.hide()
        finally:
            self._syncing = False
        self._show_internal(self._internal, self._unit)
        self.error_label.hide()
        self.value_edit.setFocus()
        self.value_edit.selectAll()

    def _open_expression_editor(self, initial=None):
        self._expression_pending = False
        if self._expression_dialog_open:
            return
        if not self.isVisible():
            return
        if self._expression:
            start = self._expression
        elif initial is None or not str(initial).strip():
            start = self._model_literal()
        else:
            start = str(initial).strip()
        self._expression_dialog_open = True
        try:
            dialog = ExpressionDialog(
                self,
                title="Expression editor",
                prompt="Expression for this constraint:",
                expression=start,
                evaluator=lambda text: self._evaluate_expression(
                    text, self.name_edit.text().strip()
                ),
                suggestions=self._suggestions,
                family_name=self.family,
            )
            accepted = bool(dialog.exec())
            expression = dialog.expression()
            value = dialog.value()
        finally:
            self._expression_dialog_open = False
        if accepted:
            self._set_expression(expression, value)
        elif not self._expression:
            self._show_internal(self._internal, self._unit)

    # -- accepting -------------------------------------------------------------

    def _range_message(self):
        return range_message(
            self.family, self._minimum, self._maximum, self._significant
        )

    def _check_bounds(self, value):
        if self._minimum is not None:
            tolerance = max(1e-12, 1e-9 * abs(self._minimum))
            if value < self._minimum - tolerance:
                raise ValueError(self._range_message())
        if self._maximum is not None:
            tolerance = max(1e-12, 1e-9 * abs(self._maximum))
            if value > self._maximum + tolerance:
                raise ValueError(self._range_message())

    def _show_error(self, message):
        self.error_label.setText(str(message))
        self.error_label.show()

    def _try_accept(self):
        try:
            checked_name = validate_constraint_name(
                self.name_edit.text(), self._used_names
            )
        except ValueError as error:
            self._show_error(str(error))
            self.name_edit.setFocus()
            return
        if self._expression:
            try:
                value = self._evaluate_expression(self._expression, checked_name)
                self._check_bounds(value)
            except ValueError as error:
                self._show_error(str(error))
                self.expression_button.setFocus()
                return
            self._name = checked_name
            self._expression_value = float(value)
            self._internal = float(value)
            self._used_unit = self._unit
            self.accept()
            return
        text = self.value_edit.text().strip()
        unit = self.unit_combo.currentData() or self._unit
        try:
            if text == self._shown_text and unit == self._shown_unit:
                value = float(self._internal)
                used = self._shown_unit
            else:
                value, used = parse_value(text, self.family, unit)
            self._check_bounds(value)
        except ValueError as error:
            self._show_error(str(error))
            self.value_edit.setFocus()
            return
        self._name = checked_name
        self._used_unit = used
        self._internal = float(value)
        self._unit = used
        self.accept()


class ExpressionDialog(QtWidgets.QDialog):
    """The expression editor opened from a dimension dialog.

    The expression is checked as it is typed, with its value shown below the
    field.  The evaluator is supplied by the panel so named constraints,
    spreadsheet aliases and VarSet properties all resolve the same way they do
    when the constraint is accepted.
    """

    def __init__(
        self,
        parent,
        title="Expression editor",
        prompt="Expression:",
        expression="",
        evaluator=None,
        suggestions=(),
        family_name="Length",
    ):
        super().__init__(parent)
        self._evaluator = evaluator
        self._family = family_name
        self._value = None
        self._expression = ""
        self.setWindowTitle(title)
        layout = QtWidgets.QVBoxLayout(self)
        self.prompt_label = QtWidgets.QLabel(prompt, self)
        self.prompt_label.setWordWrap(True)
        layout.addWidget(self.prompt_label)
        self.expression_edit = QtWidgets.QLineEdit(self)
        self.expression_edit.setObjectName("expressionValue")
        self.expression_edit.setMinimumWidth(280)
        self.expression_edit.setText(str(expression or ""))
        layout.addWidget(self.expression_edit)
        suggestions = [str(item) for item in (suggestions or ()) if str(item)]
        if suggestions:
            try:
                completer = QtWidgets.QCompleter(suggestions, self)
                try:
                    completer.setCaseSensitivity(
                        QtCore.Qt.CaseSensitivity.CaseSensitive
                    )
                except AttributeError:  # pragma: no cover - the Qt5 spelling
                    completer.setCaseSensitivity(QtCore.Qt.CaseSensitive)
                self.expression_edit.setCompleter(completer)
            except Exception:  # pragma: no cover - defensive
                pass
            hint_text = "Named constraints: " + ", ".join(suggestions)
        elif family_name == "Number":
            hint_text = (
                "Use plain numbers, functions, spreadsheet aliases, VarSet "
                "properties or Constraints.<name>."
            )
        else:
            hint_text = (
                "Use numbers, units, functions, spreadsheet aliases, VarSet "
                "properties or Constraints.<name>."
            )
        self.hint_label = QtWidgets.QLabel(hint_text, self)
        self.hint_label.setObjectName("expressionHint")
        self.hint_label.setWordWrap(True)
        layout.addWidget(self.hint_label)
        self.preview_label = QtWidgets.QLabel(self)
        self.preview_label.setObjectName("expressionPreview")
        layout.addWidget(self.preview_label)
        self.error_label = QtWidgets.QLabel(self)
        self.error_label.setObjectName("expressionError")
        self.error_label.setWordWrap(True)
        try:
            self.error_label.setStyleSheet("color: #b00020;")
        except Exception:  # pragma: no cover - defensive
            pass
        self.error_label.hide()
        layout.addWidget(self.error_label)
        standard = getattr(QtWidgets.QDialogButtonBox, "StandardButton", None)
        if standard is not None:
            ok_flag = standard.Ok
            cancel_flag = standard.Cancel
        else:  # pragma: no cover - the Qt5 spelling
            ok_flag = QtWidgets.QDialogButtonBox.Ok
            cancel_flag = QtWidgets.QDialogButtonBox.Cancel
        buttons = QtWidgets.QDialogButtonBox(ok_flag | cancel_flag, self)
        ok_button = buttons.button(ok_flag)
        if ok_button is not None:
            ok_button.setDefault(True)
        buttons.accepted.connect(self._try_accept)
        buttons.rejected.connect(self.reject)
        self.button_box = buttons
        layout.addWidget(buttons)
        self.expression_edit.textChanged.connect(self._text_changed)
        self._update_preview()
        self.expression_edit.setFocus()
        self.expression_edit.selectAll()

    def expression(self):
        return self._expression or self.expression_edit.text().strip()

    def value(self):
        return self._value

    def _evaluate(self, text):
        if self._evaluator is None:
            raise ValueError("No expression evaluator is available.")
        return float(self._evaluator(text))

    def _text_changed(self, _text):
        self._update_preview()

    def _update_preview(self):
        text = self.expression_edit.text().strip()
        if not text:
            self._value = None
            self.preview_label.setText("")
            self.error_label.hide()
            return
        try:
            value = self._evaluate(text)
        except ValueError as error:
            self._value = None
            self.preview_label.setText("")
            self.error_label.setText(str(error))
            self.error_label.show()
            return
        self._value = float(value)
        if self._family == "Length":
            unit = "mm"
        elif self._family == "Angle":
            unit = "deg"
        else:
            unit = ""
        shown = format_number(value)
        self.preview_label.setText(
            "= {} {}".format(shown, unit) if unit else "= {}".format(shown)
        )
        self.error_label.hide()

    def _try_accept(self):
        text = self.expression_edit.text().strip()
        if not text:
            self.error_label.setText("Enter an expression.")
            self.error_label.show()
            self.expression_edit.setFocus()
            return
        try:
            value = self._evaluate(text)
        except ValueError as error:
            self.error_label.setText(str(error))
            self.error_label.show()
            self.expression_edit.setFocus()
            return
        self._expression = text
        self._value = float(value)
        self.accept()


class NameDialog(QtWidgets.QDialog):
    """Ask for the optional name of a constraint."""

    def __init__(
        self,
        parent,
        title="Constraint name",
        prompt="Name of the constraint (optional):",
        name="",
        used_names=(),
    ):
        super().__init__(parent)
        self._used_names = tuple(
            str(other).strip()
            for other in (used_names or ())
            if str(other or "").strip()
        )
        self._name = str(name or "").strip()
        self.setWindowTitle(title)
        layout = QtWidgets.QVBoxLayout(self)
        self.prompt_label = QtWidgets.QLabel(prompt, self)
        self.prompt_label.setWordWrap(True)
        layout.addWidget(self.prompt_label)
        self.name_edit = QtWidgets.QLineEdit(self)
        self.name_edit.setObjectName("constraintName")
        self.name_edit.setText(self._name)
        self.name_edit.setPlaceholderText("Optional name")
        layout.addWidget(self.name_edit)
        self.error_label = QtWidgets.QLabel(self)
        self.error_label.setObjectName("constraintError")
        self.error_label.setWordWrap(True)
        try:
            self.error_label.setStyleSheet("color: #b00020;")
        except Exception:  # pragma: no cover - defensive
            pass
        self.error_label.hide()
        layout.addWidget(self.error_label)
        standard = getattr(QtWidgets.QDialogButtonBox, "StandardButton", None)
        if standard is not None:
            ok_flag = standard.Ok
            cancel_flag = standard.Cancel
        else:  # pragma: no cover - the Qt5 spelling
            ok_flag = QtWidgets.QDialogButtonBox.Ok
            cancel_flag = QtWidgets.QDialogButtonBox.Cancel
        buttons = QtWidgets.QDialogButtonBox(ok_flag | cancel_flag, self)
        ok_button = buttons.button(ok_flag)
        if ok_button is not None:
            ok_button.setDefault(True)
        buttons.accepted.connect(self._try_accept)
        buttons.rejected.connect(self.reject)
        self.button_box = buttons
        layout.addWidget(buttons)
        self.name_edit.textChanged.connect(lambda _text: self.error_label.hide())
        self.name_edit.setFocus()
        self.name_edit.selectAll()

    def name(self):
        return self._name

    def _try_accept(self):
        try:
            checked = validate_constraint_name(
                self.name_edit.text(), self._used_names
            )
        except ValueError as error:
            self.error_label.setText(str(error))
            self.error_label.show()
            self.name_edit.setFocus()
            return
        self._name = checked
        self.accept()
