"""Named constraints and expressions for Sketch3D.

A constraint dictionary may carry a ``name`` and, for a valued constraint, an
``expression``.  The expression is evaluated by FreeCAD's own expression engine,
so it can use spreadsheet aliases, ``App::VarSet`` properties, other document
objects and named constraints of the same sketch.  A hidden typed property per
expression gives FreeCAD the dependency links it needs to recompute the sketch
when a source value changes; the constraint dictionary stays the source of the
solved number.
"""

from __future__ import annotations

import math
import re

import FreeCAD as App

from . import quantity

#: Property group of the hidden properties that carry expression dependencies.
EXPRESSION_GROUP = "Expressions"

#: Prefix of those hidden properties.
EXPRESSION_PROPERTY_PREFIX = "ConstraintValue"

#: Prefix of the hidden properties that carry helix parameter expressions.
HELIX_EXPRESSION_PREFIX = "HelixValue"


class NamedConstraints(list):
    """The constraint list, with named valued constraints as attributes.

    FreeCAD's expression engine reads ``Sketch.Constraints.Width`` through
    attribute lookup.  A plain list has no such attributes, so the list stored
    on the sketch is this small subclass.  It saves and restores as a normal
    list of constraint dictionaries.
    """

    def __getattr__(self, name):
        if str(name).startswith("_"):
            raise AttributeError(name)
        for constraint in self:
            if not isinstance(constraint, dict):
                continue
            if str(constraint.get("name") or "").strip() != name:
                continue
            kind = constraint.get("type")
            value = constraint.get("value")
            if (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(float(value))
            ):
                if quantity.family(kind) == "Angle":
                    return App.Units.Quantity("{:.17g} deg".format(float(value)))
                return App.Units.Quantity("{:.17g} mm".format(float(value)))
            raise AttributeError(name)
        raise AttributeError(name)

    def __dir__(self):
        names = list(super().__dir__())
        for constraint in self:
            if not isinstance(constraint, dict):
                continue
            name = str(constraint.get("name") or "").strip()
            if name and name not in names:
                names.append(name)
        return names

    def __getstate__(self):
        return {"items": list(self)}

    def __setstate__(self, state):
        if isinstance(state, dict):
            items = state.get("items", [])
        elif isinstance(state, (list, tuple)):
            items = state
        else:
            items = []
        self[:] = list(items)


def _own_name(obj):
    return str(getattr(obj, "Name", "") or "").strip()


def normalize_expression(obj, expression):
    """Strip a leading ``=`` and make own-object references local.

    ``Sketch.Constraints.Width`` and ``<<Sketch>>.Constraints.Width`` become
    ``Constraints.Width``.  The expression engine accepts both forms, but the
    local form is what the sketch's own evaluator substitutes before asking
    FreeCAD to evaluate the rest.
    """
    text = str(expression or "").strip()
    if text.startswith("="):
        text = text[1:].strip()
    if not text:
        return ""
    own = _own_name(obj)
    if own:
        escaped = re.escape(own)
        pattern = r"(?<![\w.>])(?:<<{}>>|{})\.Constraints\.".format(escaped, escaped)
        text = re.sub(pattern, "Constraints.", text)
    text = re.sub(r"(?<![\w.>])\.Constraints\.", "Constraints.", text)
    return text


def _local_pattern(obj):
    own = _own_name(obj)
    if own:
        escaped = re.escape(own)
        return re.compile(
            r"(?<![\w.>])(?:(?:<<{}>>|{})\.Constraints|\.?Constraints)\.([A-Za-z_][A-Za-z0-9_]*)".format(
                escaped, escaped
            )
        )
    return re.compile(
        r"(?<![\w.>])\.?Constraints\.([A-Za-z_][A-Za-z0-9_]*)"
    )


def rename_local_reference(obj, expression, old_name, new_name):
    """Rewrite local ``Constraints.old`` references to ``Constraints.new``."""
    text = normalize_expression(obj, expression)
    if not text or not old_name or not new_name or old_name == new_name:
        return text
    pattern = _local_pattern(obj)

    def replace(match):
        if match.group(1) == old_name:
            return "Constraints." + new_name
        return match.group(0)

    return pattern.sub(replace, text)


def local_reference_names(obj, expression):
    """Names of local constraints an expression refers to."""
    text = normalize_expression(obj, expression)
    if not text:
        return []
    return [match.group(1) for match in _local_pattern(obj).finditer(text)]


def validate_constraint_name(obj, name, ignore_index=None):
    """Check a constraint name against the sketch's other names."""
    used = []
    for index, constraint in enumerate(getattr(obj, "Constraints", None) or []):
        if index == ignore_index or not isinstance(constraint, dict):
            continue
        other = str(constraint.get("name") or "").strip()
        if other:
            used.append(other)
    return quantity.validate_constraint_name(name, used)


def _clean_error(error):
    text = str(error).strip()
    if not text:
        return "The expression is not valid."
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[0] if lines else "The expression is not valid."


def _expression_family(kind):
    if str(kind) in ("Number", "Turns"):
        return "Number"
    return quantity.family(kind)


def _literal(value, family_name):
    if family_name == "Number":
        return "({:.17g})".format(float(value))
    if family_name == "Angle":
        return "({:.17g} deg)".format(float(value))
    return "({:.17g} mm)".format(float(value))


def _parse_result(result, family_name):
    if isinstance(result, bool):
        raise ValueError("This expression does not give a number.")
    if isinstance(result, (int, float)):
        number = float(result)
    else:
        value = getattr(result, "Value", None)
        unit = getattr(result, "Unit", None)
        if value is None or unit is None:
            raise ValueError("This expression does not give a number.")
        number = float(value)
        if not quantity._is_dimensionless(unit):
            if family_name == "Number":
                raise ValueError(
                    "This expression must be a plain number, without a unit."
                )
            if family_name == "Length":
                if not quantity._is_length(unit):
                    raise ValueError(
                        "This expression is not a length. Use mm, in or another length unit."
                    )
            else:
                if not quantity._is_angle(unit):
                    raise ValueError(
                        "This expression is not an angle. Use deg, rad or another angle unit."
                    )
    if not math.isfinite(number):
        raise ValueError("Enter a finite value.")
    return number


def evaluate_expression(
    obj,
    expression,
    kind,
    *,
    constraints=None,
    ignore_index=None,
    pending_name=None,
):
    """Evaluate *expression* for a constraint of *kind*.

    The result is in the sketch's own units: millimetres for a length and
    degrees for an angle.  Named constraints of the same sketch are resolved
    here, recursively, so a chain of expressions and a loop are both handled
    before FreeCAD's expression engine sees the remaining external references.
    """
    rows = list(
        constraints
        if constraints is not None
        else (getattr(obj, "Constraints", None) or [])
    )
    text = normalize_expression(obj, expression)
    if not text:
        raise ValueError("Enter an expression.")
    target_family = _expression_family(kind)
    target_name = None
    if ignore_index is not None and 0 <= ignore_index < len(rows):
        row = rows[ignore_index]
        if pending_name is not None:
            target_name = str(pending_name or "").strip()
        elif isinstance(row, dict):
            target_name = str(row.get("name") or "").strip()
    elif pending_name is not None:
        target_name = str(pending_name or "").strip()

    named = {}
    for index, row in enumerate(rows):
        if index == ignore_index or not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        if name:
            named[name] = index
    if target_name and ignore_index is not None:
        named[target_name] = ignore_index

    pattern = _local_pattern(obj)

    def resolve(name, stack):
        if name in stack:
            chain = " -> ".join(list(stack) + [name])
            raise ValueError(
                "Expressions cannot refer to each other in a loop: {}.".format(chain)
            )
        if name not in named:
            raise ValueError("There is no named constraint '{}'.".format(name))
        index = named[name]
        if index == ignore_index:
            chain = " -> ".join(list(stack) + [name])
            raise ValueError(
                "Expressions cannot refer to each other in a loop: {}.".format(chain)
            )
        row = rows[index]
        if not isinstance(row, dict):
            raise ValueError("Constraint '{}' has no value to use in an expression.".format(name))
        dep_kind = row.get("type")
        dep_family = quantity.family(dep_kind)
        dep_expression = str(row.get("expression") or "").strip()
        if dep_expression:
            dep_text = normalize_expression(obj, dep_expression)
            value = eval_text(dep_text, stack + [name], dep_family)
        else:
            value = row.get("value")
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
            ):
                raise ValueError(
                    "Constraint '{}' has no value to use in an expression.".format(name)
                )
            value = float(value)
        return value, dep_family

    def eval_text(expression_text, stack, family_name):
        def replace(match):
            name = match.group(1)
            value, dep_family = resolve(name, stack)
            return _literal(value, dep_family)

        substituted = pattern.sub(replace, expression_text)
        try:
            result = obj.evalExpression(substituted)
        except Exception as error:
            raise ValueError(_clean_error(error)) from None
        return _parse_result(result, family_name)

    return eval_text(text, [target_name] if target_name else [], target_family)


def ensure_typed_expression_property(
    obj, existing_prop, property_type, prefix, description
):
    """Return a hidden typed property for an expression, reusing *existing_prop*."""
    prop = str(existing_prop or "")
    if prop and prop in obj.PropertiesList:
        try:
            if obj.getTypeIdOfProperty(prop) == property_type:
                return prop
        except Exception:
            pass
        try:
            obj.clearExpression(prop)
        except Exception:
            pass
        try:
            obj.removeProperty(prop)
        except Exception:
            pass
    existing = set(obj.PropertiesList)
    index = 0
    while "{}{}".format(prefix, index) in existing:
        index += 1
    prop = "{}{}".format(prefix, index)
    obj.addProperty(property_type, prop, EXPRESSION_GROUP, description)
    try:
        obj.setEditorMode(prop, 2)
    except Exception:  # pragma: no cover - an older FreeCAD build
        pass
    return prop


def ensure_expression_property(obj, constraint):
    """Return the hidden typed property that carries this row's expression."""
    kind = constraint.get("type")
    family = quantity.family(kind)
    property_type = (
        "App::PropertyAngle" if family == "Angle" else "App::PropertyLength"
    )
    prop = ensure_typed_expression_property(
        obj,
        constraint.get("expression_property"),
        property_type,
        EXPRESSION_PROPERTY_PREFIX,
        "Value of a constraint expression",
    )
    constraint["expression_property"] = prop
    return prop


def bind_expression_property(obj, prop, expression, value):
    """Bind *expression* to one hidden typed property."""
    normalized = normalize_expression(obj, expression)
    if not normalized:
        raise ValueError("Enter an expression.")
    try:
        setattr(obj, prop, float(value))
        obj.setExpression(prop, normalized)
    except Exception as error:
        try:
            obj.clearExpression(prop)
        except Exception:
            pass
        raise ValueError(_clean_error(error)) from None
    return normalized


def bind_expression(obj, constraint, expression, value):
    """Bind *expression* to the hidden property of *constraint*."""
    normalized = normalize_expression(obj, expression)
    if not normalized:
        raise ValueError("Enter an expression.")
    prop = ensure_expression_property(obj, constraint)
    bind_expression_property(obj, prop, normalized, value)
    constraint["expression"] = normalized
    constraint["expression_property"] = prop
    return prop


def expression_bound(obj, prop, expression):
    """Whether *prop* already carries *expression* in the expression engine."""
    if not prop or prop not in obj.PropertiesList:
        return False
    wanted = normalize_expression(obj, expression)
    if not wanted:
        return False
    try:
        entries = list(obj.ExpressionEngine)
    except Exception:
        return False
    for entry in entries:
        try:
            path, stored = entry[0], entry[1]
        except (IndexError, TypeError):
            continue
        if str(path).lstrip(".") != prop:
            continue
        stored_text = str(stored).strip()
        if stored_text.lstrip(".") == wanted:
            return True
    return False


def release_expression_property(obj, prop):
    """Clear and remove one hidden expression property."""
    if not prop:
        return
    try:
        if prop in obj.PropertiesList:
            try:
                obj.clearExpression(prop)
            except Exception:
                pass
            try:
                obj.removeProperty(prop)
            except Exception:
                pass
    except Exception:
        pass


def prune_expression_properties_with_prefix(obj, prefix, used):
    """Remove hidden expression properties with *prefix* that are not in *used*."""
    used = {str(prop) for prop in (used or ()) if prop}
    try:
        properties = list(obj.PropertiesList)
    except Exception:
        return
    for prop in properties:
        if not str(prop).startswith(prefix):
            continue
        if str(prop) in used:
            continue
        try:
            group = obj.getGroupOfProperty(prop)
        except Exception:
            group = EXPRESSION_GROUP
        if group != EXPRESSION_GROUP:
            continue
        release_expression_property(obj, prop)


def prune_expression_properties(obj, constraints):
    """Remove hidden expression properties no constraint uses any more."""
    used = set()
    for constraint in constraints or []:
        if isinstance(constraint, dict):
            prop = constraint.get("expression_property")
            if prop:
                used.add(str(prop))
    prune_expression_properties_with_prefix(
        obj, EXPRESSION_PROPERTY_PREFIX, used
    )
