"""Conditional formatting: colour a row or a cell when its values match a rule.

Rules are plain dicts (so they could later be saved by users), given to the table as
``formats=[...]`` and checked when the table is created:

    {"apply_to": "row", "when": [["status", "=", "OD"]], "fill": "error", "note": "Overdue"}
    {"apply_to": "stock", "when": [["stock", "<", {"field": "reorder_level"}]], "icon": "red"}
    {"apply_to": "due", "when": [["due", "between", [{"today": 0}, {"today": 7}]]], "text": "warning"}
    {"apply_to": "achieved", "bar": "success", "bar_max": 100}

apply_to   "row", or a column name (the cell in that column).
when       conditions that must all match (AND); when_any: at least one must match (OR).
           No conditions: the rule always matches (e.g. a data bar on every row).
           A condition is [field, op, value]; field is any field of the row, shown or not.
           op: = != < <= > >= between in contains blank "not blank" (blank ones take no value).
           value: a fixed value, {"field": name} (another field of the same row) or
           {"today": n} (today plus n days; negative for the past). between takes [low, high],
           in takes a list. Choice columns compare their stored value, not the label.
fill/text  theme colour: error warning success info primary secondary accent neutral.
bold       True for bold text.
icon       a dot before the value: red amber green blue grey (cells only).
bar        a data bar in the cell, a theme colour (cells only, number columns). Full length at
           bar_max, or else at the largest value among all rows that pass the filters.
note       shown when the mouse rests on the row or cell, and in the legend.

The first matching rule wins for each row or cell. Row and cell rules combine, and a cell's
own colour beats its row's. A bar shows alongside a colour rule.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.utils import timezone

THEME_COLOURS = ("error", "warning", "success", "info", "primary", "secondary", "accent", "neutral")
ICON_COLOURS = ("red", "amber", "green", "blue", "grey")
OPERATORS = ("=", "!=", "<", "<=", ">", ">=", "between", "in", "contains", "blank", "not blank")
NO_VALUE = ("blank", "not blank")
STYLE_KEYS = ("fill", "text", "bold", "icon", "note")
RULE_KEYS = {"apply_to", "when", "when_any", "bar", "bar_max", *STYLE_KEYS}


class Formatting:
    """The table's formatting rules, checked once, and worked out for each row on the page."""

    def __init__(self, table, rules):
        self.table = table
        self.rules = [self._check(index, rule) for index, rule in enumerate(rules or ())]
        self._cache: dict = {}  # id(row) -> (row, result); the row is kept so its id stays unique
        self._bar_max: dict = {}

    def add_user_rules(self, rules):
        """The user's highlights (already checked by the table), after the developer's rules so
        those win. Each has a "test" function `row -> bool` in place of when / when_any."""
        self.rules += [{**rule, "user": True} for rule in rules]
        self._cache.clear()

    # ---------- checking the rules ----------

    def _check(self, index, rule):
        def fail(message):
            raise ValueError(f"Table {self.table.table_id}, formats[{index}]: {message}")

        if not isinstance(rule, dict):
            fail("each rule must be a dict")
        unknown = set(rule) - RULE_KEYS
        if unknown:
            fail(f"unknown key {min(unknown)!r} (use {', '.join(sorted(RULE_KEYS))})")
        target = rule.get("apply_to")
        if target != "row" and target not in self.table.by_name:
            fail(f"apply_to must be 'row' or a column name, not {target!r}")
        if not any(key in rule for key in ("bar", *STYLE_KEYS)):
            fail("say how to format: fill, text, bold, icon, bar or note")
        for key in ("fill", "text", "bar"):
            if key in rule and rule[key] not in THEME_COLOURS:
                fail(f"{key} must be one of {', '.join(THEME_COLOURS)}, not {rule[key]!r}")
        if "icon" in rule and rule["icon"] not in ICON_COLOURS:
            fail(f"icon must be one of {', '.join(ICON_COLOURS)}, not {rule['icon']!r}")
        if target == "row" and ("icon" in rule or "bar" in rule):
            fail("icon and bar go on a column, not on the row")
        if "bar_max" in rule and not isinstance(rule["bar_max"], (int, float, Decimal)):
            fail("bar_max must be a number")
        if "when" in rule and "when_any" in rule:
            fail("use when (all must match) or when_any (any one), not both")
        conditions = rule.get("when", rule.get("when_any", []))
        if not isinstance(conditions, (list, tuple)):
            fail("when / when_any must be a list of conditions")
        for condition in conditions:
            self._check_condition(condition, fail)
        return rule

    def _check_condition(self, condition, fail):
        if not isinstance(condition, (list, tuple)) or len(condition) not in (2, 3):
            fail(f"a condition is [field, op, value], not {condition!r}")
        field, op = condition[0], condition[1]
        self._check_field(field, fail)
        if op not in OPERATORS:
            fail(f"unknown operator {op!r} (use {', '.join(OPERATORS)})")
        if (op in NO_VALUE) != (len(condition) == 2):
            fail(f"{op!r} takes {'no value' if op in NO_VALUE else 'a value'}: {condition!r}")
        if op in NO_VALUE:
            return
        value = condition[2]
        if op == "between" and not (isinstance(value, (list, tuple)) and len(value) == 2):
            fail(f"between takes [low, high], not {value!r}")
        if op == "in" and not isinstance(value, (list, tuple)):
            fail(f"in takes a list, not {value!r}")
        for item in value if op in ("between", "in") else [value]:
            if isinstance(item, dict):
                if set(item) == {"field"}:
                    self._check_field(item["field"], fail)
                elif set(item) == {"today"} and isinstance(item["today"], int):
                    pass
                else:
                    fail(f'a value can be {{"field": name}} or {{"today": days}}, not {item!r}')

    def _check_field(self, name, fail):
        if not isinstance(name, str) or not self.table.has_field(name):
            fail(f"unknown field {name!r}")

    # ---------- working out a row ----------

    def for_row(self, row) -> dict:
        """{"row": style, column name: style}; a style is {"classes", "bar", "note"}."""
        cached = self._cache.get(id(row))
        if cached is not None and cached[0] is row:
            return cached[1]
        result: dict = {}
        styled, barred = set(), set()
        for rule in self.rules:
            target = rule["apply_to"]
            wants_style = any(key in rule for key in STYLE_KEYS) and target not in styled
            wants_bar = "bar" in rule and target not in barred
            if not (wants_style or wants_bar) or not self._matches(rule, row):
                continue
            style = result.setdefault(target, {"classes": [], "bar": None, "note": ""})
            if wants_style:
                styled.add(target)
                for key in ("fill", "text", "icon"):
                    if key in rule:
                        style["classes"].append(f"dt-{key}-{rule[key]}")
                if rule.get("bold"):
                    style["classes"].append("dt-bold")
                style["note"] = str(rule.get("note", ""))
            if wants_bar:
                width = self._bar_width(rule, row)
                if width is not None:
                    barred.add(target)
                    style["classes"].append(f"dt-bar-{rule['bar']}")
                    style["bar"] = width
        self._cache[id(row)] = (row, result)
        return result

    def _matches(self, rule, row) -> bool:
        if "test" in rule:
            return rule["test"](row)
        if "when_any" in rule:
            return any(self._test(condition, row) for condition in rule["when_any"])
        return all(self._test(condition, row) for condition in rule.get("when", []))

    def _resolve(self, value, row):
        if isinstance(value, dict):
            if "field" in value:
                return self.table._value(row, value["field"])
            return timezone.localdate() + timedelta(days=value["today"])
        return value

    def _test(self, condition, row) -> bool:
        field, op = condition[0], condition[1]
        cell = self.table._value(row, field)
        if op in NO_VALUE:
            return (cell in (None, "")) == (op == "blank")
        value = condition[2]
        if op == "contains":
            return cell is not None and str(self._resolve(value, row)).lower() in str(cell).lower()
        if op == "in":
            return any(_compare(cell, "=", self._resolve(item, row)) for item in value)
        if op == "between":
            low, high = (self._resolve(item, row) for item in value)
            return _compare(cell, ">=", low) and _compare(cell, "<=", high)
        return _compare(cell, op, self._resolve(value, row))

    # ---------- data bars ----------

    def _bar_width(self, rule, row):
        """Bar length in percent (0-100), or None for no bar (empty, zero or negative)."""
        value = _number(self.table._value(row, rule["apply_to"]))
        if value is None or value <= 0:
            return None
        if "bar_max" in rule:
            top = _number(rule["bar_max"])
        else:
            name = rule["apply_to"]
            if name not in self._bar_max:
                self._bar_max[name] = _number(self.table.largest_value(name))
            top = self._bar_max[name]
        if not top or top <= 0:
            return None
        return round(min(Decimal(100), value / top * 100), 1)

    # ---------- legend ----------

    @property
    def legend(self) -> list[dict]:
        """The developer's rules with a note, as {"classes", "note", "kind"} for the legend above
        the table (the user's highlights are listed by the table, with remove links)."""
        items = []
        for rule in self.rules:
            if not rule.get("note") or rule.get("user"):
                continue
            classes = [
                f"dt-{key}-{rule[key]}" for key in ("fill", "text", "icon", "bar") if key in rule
            ]
            if rule.get("bold"):
                classes.append("dt-bold")
            kind = (
                "icon" if "icon" in rule else "fill" if "fill" in rule or "bar" in rule else "text"
            )
            items.append({"classes": " ".join(classes), "note": str(rule["note"]), "kind": kind})
        return items


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _same_kind(cell, other):
    """Turn the rule's value into the cell's kind, e.g. "2026-01-31" for a date cell, 10 for a
    Decimal cell, "True" for a yes/no cell. Leaves it alone when that is not possible."""
    if isinstance(cell, datetime) and type(other) is date:
        return timezone.localtime(cell).date() if timezone.is_aware(cell) else cell.date(), other
    if isinstance(cell, bool):
        if isinstance(other, str) and other.lower() in ("true", "false"):
            return cell, other.lower() == "true"
        return cell, other
    if isinstance(cell, (Decimal, int, float)) and not isinstance(other, bool):
        a, b = _number(cell), _number(other)
        return (a, b) if a is not None and b is not None else (cell, other)
    if type(cell) is date and isinstance(other, str):
        try:
            return cell, date.fromisoformat(other)
        except ValueError:
            return cell, other
    if isinstance(cell, str) and not isinstance(other, str) and other is not None:
        return cell, str(other)
    return cell, other


def _compare(cell, op, other) -> bool:
    if op in ("=", "!="):
        if cell in (None, "") or other in (None, ""):
            equal = cell in (None, "") and other in (None, "")
        else:
            a, b = _same_kind(cell, other)
            equal = a == b
        return equal == (op == "=")
    if cell in (None, "") or other in (None, ""):
        return False  # an empty cell is never bigger or smaller than anything
    a, b = _same_kind(cell, other)
    try:
        return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
    except TypeError:
        return False
