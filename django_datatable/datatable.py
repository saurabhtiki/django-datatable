"""Reusable server-side table: a filter on each column, sort, pages and CSV download.

How to use it in a view:

    table = DataTable(
        request.GET,
        Item.objects.filter(company=company),
        [Column("code", "Item code"), Column("uom", "UoM", type=CHOICE)],
        table_id="item-table",
        default_sort=("code",),
        base_url=request.path,
    )
    if table.wants_csv:
        return table.csv_response()

Everything the user picks lives in the page URL, e.g.
``?uom=KG&uom=PCS&erp_qty_min=10&sort=-erp_value&per_page=50&page=2``,
so refresh, Back and shared links all show the same rows.
"""

import csv
import logging
import operator
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from functools import reduce
from urllib.parse import urlencode

from django.core.exceptions import FieldDoesNotExist
from django.core.paginator import Paginator
from django.db import models
from django.db.models import Count, Max, Q
from django.db.models.functions import Lower
from django.http import HttpRequest, StreamingHttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.functional import cached_property

from .formatting import Formatting

logger = logging.getLogger(__name__)

TEXT, CHOICE, NUMBER, DATE = "text", "choice", "number", "date"
BLANK = "__blank__"  # tick-list value meaning "the cell is empty"
PAGE_SIZES = (10, 20, 25, 50, 100, 200)
CSV_CHUNK = 2000
# A plain number, or one with thousand separators in Indian (1,00,000) or western (100,000) style.
NUMBER_PATTERN = re.compile(r"[+-]?(\d+|\d{1,3}(,\d{2})*,\d{3})?(\.\d+)?")
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")

# Advanced filter (the AND / OR builder). Each rule is one URL value "field:op:value"
# (between: "field:between:low:high"; blank tests have no value), e.g.
# ?af=qty:gt:10&af=kind:eq:metal&af_join=or. af_join is "and" (the default) or "or".
ADVANCED = "__advanced__"  # key of the builder's condition among the column conditions
NO_VALUE_OPS = ("blank", "nblank")
_BLANK_OPS = [("blank", "is blank"), ("nblank", "is not blank")]
BUILDER_OPS = {
    TEXT: [
        ("contains", "contains"), ("ncontains", "does not contain"), ("eq", "is"),
        ("ne", "is not"), ("starts", "starts with"), ("ends", "ends with"), *_BLANK_OPS,
    ],
    CHOICE: [("eq", "is"), ("ne", "is not"), *_BLANK_OPS],
    NUMBER: [
        ("eq", "="), ("ne", "≠"), ("gt", ">"), ("ge", "≥"), ("lt", "<"), ("le", "≤"),
        ("between", "between"), *_BLANK_OPS,
    ],
    DATE: [
        ("eq", "on"), ("ne", "not on"), ("gt", "after"), ("ge", "on or after"),
        ("lt", "before"), ("le", "on or before"), ("between", "between"), *_BLANK_OPS,
    ],
}  # fmt: skip
RANGE_LOOKUPS = {"eq": "exact", "gt": "gt", "ge": "gte", "lt": "lt", "le": "lte"}
RANGE_TESTS = {
    "eq": lambda value, low, high: value == low,
    "ne": lambda value, low, high: value != low,
    "gt": lambda value, low, high: value > low,
    "ge": lambda value, low, high: value >= low,
    "lt": lambda value, low, high: value < low,
    "le": lambda value, low, high: value <= low,
    "between": lambda value, low, high: low <= value <= high,
}
TEXT_TESTS = {
    "contains": lambda text, needle: needle in text,
    "ncontains": lambda text, needle: needle not in text,
    "eq": lambda text, needle: text == needle,
    "ne": lambda text, needle: text != needle,
    "starts": lambda text, needle: text.startswith(needle),
    "ends": lambda text, needle: text.endswith(needle),
}
TEXT_LOOKUPS = {
    "contains": "icontains", "ncontains": "icontains", "eq": "iexact", "ne": "iexact",
    "starts": "istartswith", "ends": "iendswith",
}  # fmt: skip
BUILDER_CHOICE_LIMIT = 500  # most values offered in the builder's list for one column

# Highlights (highlights=True): the user's own colours, one URL value per rule, e.g.
# ?hl=red:fill:row:kind:eq:metal  (colour:style:target:field:op:value, the condition as in "af";
# target "row" or "cell" = the cell of the tested column) or ?hl=green:bar:qty (bars in a number
# column). The developer's formats come first, so their colours win.
HIGHLIGHT_COLOURS = {"red": "error", "amber": "warning", "green": "success", "blue": "info"}
HIGHLIGHT_STYLES = {"fill": "Fill", "text": "Text", "bold": "Bold text"}
HIGHLIGHT_LIMIT = 5  # most highlight rules (bars not counted)


@dataclass
class Column:
    name: str  # model field or annotation
    label: str
    type: str = TEXT  # TEXT, CHOICE, NUMBER or DATE
    choices: dict | None = None  # value -> label shown in the tick list and the CSV
    sortable: bool = True
    filterable: bool = True
    csv: bool = True
    # Optional: how to write the cell in the CSV, given the row (e.g. a dict as readable text).
    csv_value: Callable | None = None

    @property
    def align_right(self) -> bool:
        return self.type == NUMBER

    @property
    def is_range(self) -> bool:
        return self.type in (NUMBER, DATE)

    @property
    def param_names(self) -> tuple[str, ...]:
        if self.is_range:
            return (f"{self.name}_min", f"{self.name}_max")
        return (self.name,)

    def label_for(self, value) -> str:
        if value in (None, ""):
            return "(Blank)"
        if self.choices and value in self.choices:
            return str(self.choices[value])
        return str(value)


def formula_safe(text: str) -> str:
    """Stop Excel from running a cell that starts like a formula (e.g. a name typed as =1+1)."""
    if text.startswith(FORMULA_STARTS) and not NUMBER_PATTERN.fullmatch(text):
        return "'" + text
    return text


def _csv_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")  # plain number, e.g. 12500.50, so Excel can add it up
    if isinstance(value, datetime):
        return timezone.localtime(value).strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return "Yes" if value else "No"
    text = str(value)
    return formula_safe(text)


class _Echo:
    """File-like object for csv.writer that hands each line straight back (for streaming)."""

    def write(self, value):
        return value


class DataTable:
    def __init__(
        self,
        params,
        queryset,
        columns,
        *,
        table_id: str,
        default_sort=("pk",),
        search_fields=(),
        search_placeholder="Search",
        shortcuts=(),
        base_url="",
        noun="rows",
        keep=(),
        default_per_page=None,
        push_url=True,
        csv_params=(),
        page_sizes=PAGE_SIZES,
        striped=False,
        bordered=False,
        sticky_header=True,
        density_switch=True,
        column_toggle=False,
        border_toggle=True,
        freeze_first_column=False,
        resizable_columns=True,
        filter_builder=True,
        formats=(),
        format_legend=False,
        highlights=True,
        scope="",
    ):
        # params        - request.GET, or the request itself: then the table remembers its
        #                 settings (search, filters, sort, page size, highlights) in the user's
        #                 session, per page and table, and a visit without any of them in the
        #                 URL (e.g. a link from another tab) gets them back.
        # scope         - with the request: a name for what the table shows when one page and
        #                 table show different data (e.g. the file picked), so each has its own.
        # formats       - conditional formatting rules (colour a row or cell when it matches);
        #                 see django_datatable/formatting.py. Row templates use the
        #                 {% dt_row %} / {% dt_cell %} tags from {% load datatable %}.
        # format_legend - show the rules that have a note above the table (off by default)
        # highlights    - a paint brush icon above the table: users colour the rows or cells
        #                 that match their own rules, and add bars to number columns (kept in
        #                 the URL as "hl"). On by default; colours show only where the row
        #                 template uses the dt_row / dt_cell tags (pass False to hide the icon).
        # filter_builder - one icon above the table opens an "Advanced filter": rules on any
        #                  filterable column, joined by AND (all) or OR (any). On by default;
        #                  it works together with the funnel on each column.
        # Look and feel (all optional; sticky_header, density_switch, border_toggle and
        # resizable_columns are on):
        #   striped / bordered  - alternate row shading, lines around every cell (both off)
        #   freeze_first_column - the first column (header and cells) stays put while the
        #                         table scrolls sideways; a tick box column stays with it
        #   sticky_header       - column names stay in view while a long table scrolls
        #   density_switch      - Compact / Normal / Roomy buttons (remembered in the browser)
        #   border_toggle       - a button that turns cell lines on or off (remembered in the browser)
        #   column_toggle       - a "Columns" menu to hide columns (remembered per table)
        #   resizable_columns   - drag a column name's right edge to change its width
        #                         (remembered per table in the browser; double-click undoes). On.
        #   page_sizes          - the "per page" choices, e.g. (10, 25, 50)
        self.striped = striped
        self.freeze_first_column = freeze_first_column
        self.bordered = bordered
        self.sticky_header = sticky_header
        self.density_switch = density_switch
        self.column_toggle = column_toggle
        self.resizable_columns = resizable_columns
        self.border_toggle = border_toggle
        self.page_sizes = tuple(page_sizes)
        if default_per_page is None:
            default_per_page = 20  # used when the list below has it
        if default_per_page not in self.page_sizes:
            default_per_page = self.page_sizes[0]
        request = None
        if isinstance(params, HttpRequest):
            request, params = params, params.GET
        self.params = params
        # Extra URL pairs on the CSV link only, e.g. ("part", "overdue") when one page has
        # several downloads and the view must tell them apart.
        self.csv_params = tuple(csv_params)
        self.default_per_page = default_per_page
        # False for a table inside another page (e.g. a dashboard expander): its clicks
        # must not change the browser address, or a refresh would show only the table.
        self.push_url = "true" if push_url else "false"
        # Outside settings carried in every link, e.g. the dashboard's Branch / month filters.
        self.keep = tuple(keep)
        self.base_queryset = queryset
        self.columns = list(columns)
        self.by_name = {column.name: column for column in self.columns}
        self.table_id = table_id
        self.default_sort = tuple(default_sort)
        self.search_fields = tuple(search_fields)
        self.search_placeholder = search_placeholder
        self.base_url = base_url
        self.noun = noun
        self.errors: list[str] = []
        self.filter_builder = filter_builder and any(column.filterable for column in self.columns)
        self._remembered = request is not None
        if request is not None:
            self.params = params = self._remember(request, params, scope)
        self.builder_join = "or" if params.get("af_join") == "or" else "and"
        self.builder_rules: list[dict] = []  # rules read from the URL: column, op, values
        self.search = params.get("q", "").strip() if self.search_fields else ""
        self.conditions = self._read_filters()  # column name -> Q
        self.sort = self._read_sort()
        self.per_page = self._read_per_page()
        self._shortcuts = shortcuts
        self.format_legend = format_legend
        self.formatting = Formatting(self, formats)  # checks the rules now: a typo fails here
        self.highlights = highlights and any(column.filterable for column in self.columns)
        self.highlight_rules: list[dict] = []  # read from the URL: column, op, values, look
        self.highlight_bars: dict = {}  # number column name -> colour name
        if self.highlights:
            self._read_highlights()

    # ---------- reading the URL ----------

    def _read_filters(self) -> dict:
        conditions = {}
        for column in self.columns:
            if not column.filterable:
                continue
            try:
                condition = self._condition_for(column)
            except ValueError as error:
                logger.info(
                    "Table %s: bad filter value for %s: %s", self.table_id, column.name, error
                )
                self.errors.append(str(error))
                continue
            if condition is not None:
                conditions[column.name] = condition
        advanced = self._read_builder() if self.filter_builder else None
        if advanced is not None:
            conditions[ADVANCED] = advanced
        return conditions

    def _read_builder(self):
        """The advanced filter's rules from the URL, joined into one condition (None if none)."""
        parts = []
        for raw in self.params.getlist("af"):
            try:
                rule = self._read_condition(raw)
                if rule is None:
                    continue  # a half-filled rule is ignored, like an empty filter box
                parts.append(self._rule_condition(*rule))
            except ValueError as error:
                logger.info("Table %s: advanced filter rule skipped: %r", self.table_id, raw)
                message = "A rule in the advanced filter was not understood, so it was skipped."
                self.errors.append(str(error) or message)
                continue
            self.builder_rules.append(dict(zip(("column", "op", "values"), rule)))
        if not parts:
            return None
        return self._join_rules(parts, self.builder_join)

    def _read_condition(self, text: str):
        """(column, op, values) from "field:op:value" ("field:between:low:high"; blank tests
        have no value). None when half filled; ValueError (no message) when not understood."""
        name, _, rest = text.partition(":")
        op, _, value = rest.partition(":")
        column = self.by_name.get(name)
        if not column or not column.filterable or op not in dict(BUILDER_OPS[column.type]):
            raise ValueError
        if op in NO_VALUE_OPS:
            return column, op, []
        if op == "between":
            values = [part.strip() for part in value.split(":", 1)]
            return (column, op, values) if len(values) == 2 and all(values) else None
        return (column, op, [value.strip()]) if value.strip() else None

    def _read_highlights(self):
        """The user's highlight rules and bars from the URL, added after the developer's formats."""
        for index, raw in enumerate(self.params.getlist("hl")):
            if not raw:
                continue  # "hl=" alone means "no highlights" (see remember_highlights)
            colour, _, rest = raw.partition(":")
            style, _, rest = rest.partition(":")
            try:
                if colour not in HIGHLIGHT_COLOURS:
                    raise ValueError
                if style == "bar":
                    column = self.by_name.get(rest)
                    if not column or column.type != NUMBER or not column.filterable:
                        raise ValueError
                    self.highlight_bars.setdefault(column.name, colour)
                    continue
                target, _, condition = rest.partition(":")
                if style not in HIGHLIGHT_STYLES or target not in ("row", "cell"):
                    raise ValueError
                rule = self._read_condition(condition)
                if rule is None or len(self.highlight_rules) >= HIGHLIGHT_LIMIT:
                    continue
                test = self._row_test(*rule)  # parses numbers / dates: a bad one fails here
            except ValueError:
                logger.info("Table %s: highlight skipped: %r", self.table_id, raw)
                self.errors.append("A highlight was not understood, so it was skipped.")
                continue
            column, op, values = rule
            self.highlight_rules.append(
                {
                    "column": column, "op": op, "values": values, "colour": colour,
                    "style": style, "target": target, "condition": condition,
                    "index": index, "test": test,
                }
            )  # fmt: skip
        user_rules = []
        for rule in self.highlight_rules:
            theme = HIGHLIGHT_COLOURS[rule["colour"]]
            user_rules.append(
                {
                    "apply_to": "row" if rule["target"] == "row" else rule["column"].name,
                    "fill" if rule["style"] == "fill" else "text": theme,
                    "bold": rule["style"] == "bold",
                    "note": self._rule_text(rule["column"], rule["op"], rule["values"]),
                    "test": rule["test"],
                }
            )
        for name, colour in self.highlight_bars.items():
            user_rules.append({"apply_to": name, "bar": HIGHLIGHT_COLOURS[colour]})
        self.formatting.add_user_rules(user_rules)

    def _state_names(self) -> list[str]:
        """The URL names that hold the table's own settings (not `keep`, not the page)."""
        return ["q", "sort", "per_page", "af", "af_join", "hl"] + [
            name for column in self.columns for name in column.param_names
        ]

    def _remember(self, request, params, scope):
        """Params with the settings kept in the session: a request that has any of the table's
        settings (its own clicks always do, see _marked) saves them; one with none of them
        (e.g. a link from another tab) gets the saved ones."""
        session = getattr(request, "session", None)
        if session is None:
            return params
        key = f"datatable:{self.base_url or request.path}:{self.table_id}"
        if scope:
            key += f":{scope}"
        names = self._state_names()
        if any(name in params for name in names):
            saved = [[name, value] for name in names for value in params.getlist(name) if value]
            if session.get(key) != saved:
                session[key] = saved
            return params
        saved = session.get(key)
        if not saved:
            return params
        params = params.copy()  # so the table's links and forms carry them too
        for name in dict.fromkeys(name for name, _ in saved):
            params.setlist(name, [value for other, value in saved if other == name])
        return params

    def remember_highlights(self, request, scope=""):
        """Keep the user's highlights in their session, per page and table: a page loaded with
        "hl" saves its rules (an empty "hl=" saves "none"); a page loaded without "hl" (e.g.
        from another tab's link) uses the saved ones. table_response calls this. Pass `scope`
        when one page and table show different data, e.g. the name of the file shown, so each
        keeps its own rules."""
        session = getattr(request, "session", None)
        if self._remembered or not self.highlights or session is None:
            return  # a table made from the request already remembers everything
        key = f"datatable-hl:{self.base_url or request.path}:{self.table_id}"
        if scope:
            key += f":{scope}"
        if "hl" in self.params:
            rules = [raw for raw in self.params.getlist("hl") if raw]
            if session.get(key) != rules:
                session[key] = rules
        elif session.get(key):
            params = self.params.copy()
            params.setlist("hl", session[key])
            self.params = params  # so the table's links and forms carry them too
            self._read_highlights()

    def _row_test(self, column, op, values):
        """One rule as a test function `row -> bool`, with the same meaning as the filter."""
        field = self._field(column.name)
        # A foreign key column is filtered by its id (user_id), not by the related object.
        name = field.attname if getattr(field, "many_to_one", False) else column.name
        if op in NO_VALUE_OPS:
            want_blank = op == "blank"
            return lambda row: (self._value(row, name) in (None, "")) == want_blank
        if column.type == TEXT:
            test, needle = TEXT_TESTS[op], values[0].lower()
            return lambda row: test(str(self._value(row, name) or "").lower(), needle)
        if column.type == CHOICE:
            want_equal = op == "eq"
            return lambda row: (_option_key(self._value(row, name)) == values[0]) == want_equal
        parsed = [self._parse(column, value) for value in values]
        low, high = sorted(parsed) if op == "between" else (parsed[0], None)
        test = RANGE_TESTS[op]

        def check(row):
            value = self._value(row, name)
            if isinstance(value, datetime) and column.type == DATE:
                aware = timezone.is_aware(value)
                value = (timezone.localtime(value) if aware else value).date()
            if value is None:
                return op == "ne"  # an empty cell is "not equal", as in the database filter
            try:
                return test(value, low, high)
            except TypeError:
                return False

        return check

    def _rule_condition(self, column, op, values):
        """One advanced filter rule as a Q."""
        name = column.name
        field = self._field(name)
        if op in NO_VALUE_OPS:
            blank = Q(**{f"{name}__isnull": True})
            if column.type == TEXT or isinstance(field, (models.CharField, models.TextField)):
                blank |= Q(**{name: ""})
            return blank if op == "blank" else ~blank
        if column.type == TEXT:
            condition = Q(**{f"{name}__{TEXT_LOOKUPS[op]}": values[0]})
            return ~condition if op in ("ncontains", "ne") else condition
        if column.type == CHOICE:
            condition = Q(**{name: values[0]})
            return ~condition if op == "ne" else condition
        lookup_field = name + ("__date" if isinstance(field, models.DateTimeField) else "")
        parsed = [self._parse(column, value) for value in values]
        if op == "between":
            low, high = sorted(parsed)
            return Q(**{f"{lookup_field}__gte": low, f"{lookup_field}__lte": high})
        if op == "ne":
            return ~Q(**{lookup_field: parsed[0]})
        return Q(**{f"{lookup_field}__{RANGE_LOOKUPS[op]}": parsed[0]})

    @staticmethod
    def _join_rules(parts, join):
        return reduce(operator.or_ if join == "or" else operator.and_, parts)

    def _condition_for(self, column):
        name = column.name
        if column.type == TEXT:
            text = self.params.get(name, "").strip()
            return Q(**{f"{name}__icontains": text}) if text else None
        if column.type == CHOICE:
            values = self._picked(column)
            if not values:
                return None
            condition = Q(**{f"{name}__in": [value for value in values if value != BLANK]})
            if BLANK in values:
                condition |= Q(**{name: ""}) | Q(**{f"{name}__isnull": True})
            return condition
        condition = Q()
        is_datetime = isinstance(self._field(name), models.DateTimeField)
        field = name + ("__date" if is_datetime else "")
        for suffix, lookup in (("_min", "gte"), ("_max", "lte")):
            raw = self.params.get(name + suffix, "").strip()
            if raw:
                condition &= Q(**{f"{field}__{lookup}": self._parse(column, raw)})
        return condition or None

    def _picked(self, column) -> list[str]:
        return [value for value in self.params.getlist(column.name) if value != ""]

    def _parse(self, column, raw: str):
        if column.type == NUMBER:
            # The pattern also refuses NaN / Infinity and a decimal comma like 1,5 (not 15).
            if not NUMBER_PATTERN.fullmatch(raw) or not any(char.isdigit() for char in raw):
                raise ValueError(
                    f"“{raw}” is not a number, so the {column.label} filter was skipped."
                )
            return Decimal(raw.replace(",", ""))
        try:
            return date.fromisoformat(raw)
        except ValueError:
            raise ValueError(
                f"“{raw}” is not a date (use YYYY-MM-DD), so the {column.label} filter was skipped."
            )

    def _field(self, name: str):
        """The model field or annotation output field behind a column (None if unknown)."""
        annotation = self.base_queryset.query.annotations.get(name)
        if annotation is not None:
            return annotation.output_field
        try:
            return self.base_queryset.model._meta.get_field(name)
        except FieldDoesNotExist:
            return None

    def has_field(self, name: str) -> bool:
        """True if a row has this field (model field, annotation, property or column)."""
        if name in self.by_name or name in self.base_queryset.query.annotations:
            return True
        return "__" not in name and hasattr(self.base_queryset.model, name)

    def largest_value(self, name: str):
        """The biggest value of a field among the rows that pass the filters (for data bars)."""
        return self.filtered.aggregate(largest=Max(name))["largest"]

    def _read_sort(self) -> str:
        raw = self.params.get("sort", "")
        column = self.by_name.get(raw.lstrip("-"))
        return raw if column and column.sortable else ""

    def _read_per_page(self) -> int:
        raw = self.params.get("per_page", "")
        return int(raw) if raw.isdecimal() and int(raw) in self.page_sizes else self.default_per_page

    # ---------- the rows ----------

    def _search_condition(self):
        condition = Q()
        for field in self.search_fields:
            condition |= Q(**{f"{field}__icontains": self.search})
        return condition

    def _filtered_except(self, skip=None):
        queryset = self.base_queryset
        if self.search:
            queryset = queryset.filter(self._search_condition())
        for name, condition in self.conditions.items():
            if name != skip:
                queryset = queryset.filter(condition)
        return queryset

    @cached_property
    def filtered(self):
        """Rows that pass the search box and every column filter (not sorted)."""
        return self._filtered_except()

    @cached_property
    def ordered(self):
        if not self.sort:
            return self.filtered.order_by(*self.default_sort, "pk")
        name = self.sort.lstrip("-")
        descending = self.sort.startswith("-")
        is_text = isinstance(self._field(name), (models.CharField, models.TextField))
        expression = Lower(name) if is_text else models.F(name)  # A→Z ignoring case
        expression = expression.desc(nulls_last=True) if descending else expression.asc()
        return self.filtered.order_by(expression, "pk")

    @cached_property
    def page(self):
        return Paginator(self.ordered, self.per_page).get_page(self.params.get("page"))

    @cached_property
    def has_any_rows(self) -> bool:
        return self.page.paginator.count > 0 or self.base_queryset.exists()

    # ---------- links ----------

    def _state(self, drop=(), add=()) -> list[tuple[str, str]]:
        """Current table settings as URL pairs, without `drop` names, plus `add` pairs."""
        names = [*self.keep, *self._state_names()]
        pairs = [
            (name, value)
            for name in names
            if name not in drop
            for value in self.params.getlist(name)
            if value != ""
        ]
        return pairs + list(add)

    def url(self, drop=(), add=()) -> str:
        """Only the "?…" part. Apps may put another page's address in front of it."""
        return "?" + urlencode(self._marked(self._state(drop, add)))

    def link(self, drop=(), add=()) -> str:
        """A link the table draws (sort, pages, clear, chips, CSV): base_url + "?…", like the
        table's forms, so a table drawn by another view (e.g. a block inside a dashboard)
        sends its clicks there, not to the page around it. base_url="" gives "?…" as before."""
        return self.base_url + self.url(drop, add)

    def hidden_fields(self, drop=()) -> list[tuple[str, str]]:
        """Settings a small form must resend so it changes only its own part."""
        return self._marked(self._state(drop=set(drop) | {"page"}))

    def _marked(self, pairs) -> list[tuple[str, str]]:
        """Pairs plus an empty "sort" when none of the table's settings is left, so a click that
        clears everything still reads as the table's own click ("all cleared"), not as a
        link from elsewhere that brings back the remembered settings."""
        names = set(self._state_names())
        return pairs if any(name in names for name, _ in pairs) else [*pairs, ("sort", "")]

    @property
    def filter_query(self) -> str:
        """Only the search and filters (no sort, page size or page), e.g. for "select all"."""
        return urlencode(self._state(drop={"sort", "per_page"}))

    @property
    def csv_url(self) -> str:
        return self.link(add=[*self.csv_params, ("export", "csv")])

    @property
    def search_hidden(self):
        return self.hidden_fields(drop={"q"})

    @property
    def per_page_hidden(self):
        return self.hidden_fields(drop={"per_page"})

    # ---------- what the templates show ----------

    @cached_property
    def header(self) -> list[dict]:
        cells = []
        for column in self.columns:
            state = None
            if self.sort.lstrip("-") == column.name:
                state = "descending" if self.sort.startswith("-") else "ascending"
            next_sort = {None: column.name, "ascending": "-" + column.name}.get(state)
            cells.append(
                {
                    "column": column,
                    "sort_state": state or "none",
                    "sort_url": self.link(
                        drop={"sort", "page"}, add=[("sort", next_sort)] if next_sort else ()
                    ),
                    "sort_tip": {
                        None: f"Sort by {column.label}, A→Z / low→high",
                        "ascending": f"Sort by {column.label}, Z→A / high→low",
                        "descending": "Back to the normal order",
                    }[state],
                    "is_filtered": column.name in self.conditions,
                    "hidden": self.hidden_fields(drop=column.param_names),
                    "clear_url": self.link(drop={*column.param_names, "page"}),
                    "value": self.params.get(column.name, ""),
                    "min": self.params.get(f"{column.name}_min", ""),
                    "max": self.params.get(f"{column.name}_max", ""),
                    "options": self._options(column) if column.type == CHOICE else [],
                }
            )
        return cells

    def _value_counts(self, column) -> dict:
        """{value key: rows with that value}, given every filter except this column's."""
        counts = (
            self._filtered_except(skip=column.name)
            .order_by()
            .values(column.name)
            # distinct: a row joined to many lines / queries must still count once
            .annotate(row_count=Count("pk", distinct=True))
        )
        merged: dict = {}
        for row in counts:
            key = _option_key(row[column.name])
            merged[key] = merged.get(key, 0) + row["row_count"]
        return merged

    def _options(self, column) -> list[dict]:
        """Tick-list values with how many rows each would show, given the other filters."""
        picked = set(self._picked(column))
        merged = self._value_counts(column)
        for key in picked - merged.keys():
            merged[key] = 0  # keep a ticked value visible even when nothing matches it now
        options = [
            {
                "value": key,
                "label": column.label_for(None if key == BLANK else key),
                "count": count,
                "checked": key in picked,
            }
            for key, count in merged.items()
        ]
        return sorted(
            options, key=lambda option: (option["value"] == BLANK, option["label"].lower())
        )

    @cached_property
    def chips(self) -> list[dict]:
        chips = []
        if self.search:
            chips.append({"text": f"Search: “{self.search}”", "url": self.link(drop={"q", "page"})})
        for column in self.columns:
            if column.name not in self.conditions:
                continue
            chips.append(
                {
                    "text": f"{column.label}: {self._chip_text(column)}",
                    "url": self.link(drop={*column.param_names, "page"}),
                }
            )
        if ADVANCED in self.conditions:
            chips.append({"text": f"Advanced: {self.builder_text}", "url": self.builder_clear_url})
        return chips

    # ---------- the advanced filter (AND / OR builder) ----------

    @property
    def builder_text(self) -> str:
        """The rules in words, e.g. "Qty > 10 or Kind is metal"."""
        words = [self._rule_text(r["column"], r["op"], r["values"]) for r in self.builder_rules]
        return f" {self.builder_join} ".join(words)

    @staticmethod
    def _rule_text(column, op, values) -> str:
        """One rule in words, e.g. "Qty > 10" or "Code contains “ab”"."""
        shown = [column.label_for(value) for value in values]
        text = f"{column.label} {dict(BUILDER_OPS[column.type])[op]}"
        if op == "between":
            return text + f" {shown[0]} and {shown[1]}"
        if shown:
            return text + (f" {shown[0]}" if column.type != TEXT else f" “{shown[0]}”")
        return text

    @property
    def builder_clear_url(self) -> str:
        return self.link(drop={"af", "af_join", "page"})

    @property
    def builder_hidden(self):
        return self.hidden_fields(drop={"af", "af_join"})

    @property
    def builder_dom_id(self) -> str:
        return f"{self.table_id}-builder"

    @cached_property
    def builder_config(self) -> dict:
        """What the builder pop-up needs (sent to the page as JSON): the columns it can test,
        the tests for each kind of column, and the rules now in use."""
        fields = [
            {
                "name": column.name,
                "label": column.label,
                "type": column.type,
                "options": self._builder_options(column) if column.type == CHOICE else [],
            }
            for column in self.columns
            if column.filterable
        ]
        rules = [
            {
                "field": rule["column"].name,
                "op": rule["op"],
                "value": rule["values"][0] if rule["values"] else "",
                "value2": rule["values"][1] if len(rule["values"]) > 1 else "",
            }
            for rule in self.builder_rules
        ]
        return {"fields": fields, "ops": BUILDER_OPS, "join": self.builder_join, "rules": rules}

    # ---------- highlights (the user's own colours) ----------

    @property
    def highlight_count(self) -> int:
        return len(self.highlight_rules) + len(self.highlight_bars)

    @property
    def highlight_styles(self):
        return HIGHLIGHT_STYLES.items()

    @property
    def highlight_clear_url(self) -> str:
        return self.link(drop={"hl"}, add=[("hl", "")])  # "hl=": none, also in the session

    @property
    def highlight_hidden(self):
        return self.hidden_fields(drop={"hl"})

    @property
    def highlight_dom_id(self) -> str:
        return f"{self.table_id}-highlights"

    @cached_property
    def highlight_config(self) -> dict:
        """What the highlight pop-up needs (sent to the page as JSON); the columns and tests are
        the advanced filter's."""
        rules = [
            {
                "field": rule["column"].name,
                "op": rule["op"],
                "value": rule["values"][0] if rule["values"] else "",
                "value2": rule["values"][1] if len(rule["values"]) > 1 else "",
                "colour": rule["colour"],
                "style": rule["style"],
                "target": rule["target"],
            }
            for rule in self.highlight_rules
        ]
        numbers = [c for c in self.columns if c.type == NUMBER and c.filterable]
        return {
            "fields": self._highlight_fields(),
            "ops": BUILDER_OPS,
            "rules": rules,
            "max": HIGHLIGHT_LIMIT,
            "colours": [[name, theme, name.title()] for name, theme in HIGHLIGHT_COLOURS.items()],
            "numbers": [[column.name, column.label] for column in numbers],
            "bars": {column.name: self.highlight_bars.get(column.name, "") for column in numbers},
        }

    def _highlight_fields(self) -> list[dict]:
        """The advanced filter's column list, but a choice column's values come from its header
        tick list (already worked out for this page), so the panel costs no extra queries. Those
        are the values in the rows the filters let through: the only rows a highlight colours."""
        ticks = {cell["column"].name: cell["options"] for cell in self.header}
        return [
            {
                "name": column.name,
                "label": column.label,
                "type": column.type,
                "options": [
                    [option["value"], option["label"]]
                    for option in ticks[column.name]
                    if option["value"] != BLANK
                ]
                if column.type == CHOICE and not column.choices
                else self._builder_options(column) if column.type == CHOICE else [],
            }
            for column in self.columns
            if column.filterable
        ]

    def _without_highlight(self, drop) -> str:
        """This page with one "hl" value taken out (by its place in the URL, or a bar's column)."""
        kept = []
        for index, raw in enumerate(self.params.getlist("hl")):
            _, _, rest = raw.partition(":")
            style, _, rest = rest.partition(":")
            if raw and index != drop and not (style == "bar" and rest == drop):
                kept.append(("hl", raw))
        return self.link(drop={"hl"}, add=kept or [("hl", "")])

    @cached_property
    def highlight_legend(self) -> list[dict]:
        """The user's highlights for the legend: what each colour means, and links to remove it
        or to show only its rows (it becomes an advanced filter rule)."""
        if not self.highlights:
            return []
        items = []
        used = set(self.params.getlist("af"))
        # With the advanced filter on "any" (OR), one more rule would show more rows, not fewer.
        can_filter = self.filter_builder and not (used and self.builder_join == "or")
        for rule in self.highlight_rules:
            theme = HIGHLIGHT_COLOURS[rule["colour"]]
            style = rule["style"]
            text = self._rule_text(rule["column"], rule["op"], rule["values"])
            show_filter = can_filter and rule["condition"] not in used
            items.append(
                {
                    "text": text + (" (row)" if rule["target"] == "row" else " (cell)"),
                    "kind": "fill" if style == "fill" else "text",
                    "classes": f"dt-fill-{theme}" if style == "fill"
                    else f"dt-text-{theme}" + (" dt-bold" if style == "bold" else ""),
                    "remove_url": self._without_highlight(rule["index"]),
                    "filter_url": self.link(add=[("af", rule["condition"])]) if show_filter else "",
                }
            )  # fmt: skip
        for name, colour in self.highlight_bars.items():
            items.append(
                {
                    "text": f"{self.by_name[name].label} bars",
                    "kind": "fill",
                    "classes": f"dt-bar-{HIGHLIGHT_COLOURS[colour]}",
                    "remove_url": self._without_highlight(name),
                    "filter_url": "",
                }
            )
        return items

    def _builder_options(self, column) -> list[list[str]]:
        """[value, label] pairs for a choice column's list: its choices, else the values in use."""
        if column.choices:
            options = [[str(key), str(label)] for key, label in column.choices.items()]
        else:
            keys = {_option_key(value) for value in self._distinct_values(column.name)} - {BLANK}
            options = [[key, column.label_for(key)] for key in keys]
        return sorted(options, key=lambda option: option[1].lower())

    def _distinct_values(self, name: str):
        query = self.base_queryset.order_by().values_list(name, flat=True).distinct()
        return query[:BUILDER_CHOICE_LIMIT]

    def _chip_text(self, column) -> str:
        if column.type == TEXT:
            return f"contains “{self.params.get(column.name, '').strip()}”"
        if column.type == CHOICE:
            values = self._picked(column)
            return ", ".join(
                column.label_for(None if value == BLANK else value) for value in values
            )
        low = self.params.get(f"{column.name}_min", "").strip()
        high = self.params.get(f"{column.name}_max", "").strip()
        if low and high:
            return f"{low} – {high}"
        return f"≥ {low}" if low else f"≤ {high}"

    @property
    def active_count(self) -> int:
        return len(self.chips)

    @property
    def clear_all_url(self) -> str:
        # Highlights stay: they colour rows, they don't hide any.
        keep = {"sort", "per_page", "hl", *self.keep}
        return self.link(drop={name for name, _ in self._state()} - keep)

    @cached_property
    def shortcuts(self) -> list[dict]:
        """One-click buttons that set one choice filter, e.g. Items: All / New / Inactive."""
        links = []
        for label, column_name, value, tip in self._shortcuts:
            picked = self.params.getlist(column_name)
            add = [(column_name, value)] if value else []
            links.append(
                {
                    "label": label,
                    "tip": tip,
                    "url": self.link(drop={column_name, "page"}, add=add),
                    "active": picked == ([value] if value else []),
                }
            )
        return links

    @cached_property
    def pager(self) -> list[dict]:
        """Page links like 1 … 4 5 6 … 25 (a gap is {"gap": True})."""
        current, last = self.page.number, self.page.paginator.num_pages
        wanted = sorted({1, last, *range(max(1, current - 2), min(last, current + 2) + 1)})
        links, previous = [], 0
        for number in wanted:
            if number - previous > 1:
                links.append({"gap": True})
            links.append(
                {"number": number, "url": self.page_url(number), "current": number == current}
            )
            previous = number
        return links

    def page_url(self, number: int) -> str:
        return self.link(drop={"page"}, add=[("page", str(number))])

    @property
    def previous_url(self) -> str:
        return self.page_url(self.page.previous_page_number()) if self.page.has_previous() else ""

    @property
    def next_url(self) -> str:
        return self.page_url(self.page.next_page_number()) if self.page.has_next() else ""

    @property
    def csv_tip(self) -> str:
        count = self.page.paginator.count
        if self.active_count:
            return (
                f"Downloads all {count:,} {self.noun} that match your filters, not just this page"
            )
        return f"Downloads all {count:,} {self.noun}, not just this page"

    # ---------- CSV ----------

    @property
    def wants_csv(self) -> bool:
        return self.params.get("export") == "csv"

    def csv_response(self, filename: str | None = None) -> StreamingHttpResponse:
        """Every matching row (all pages), streamed so a big file doesn't freeze the server."""
        columns = [column for column in self.columns if column.csv]
        writer = csv.writer(_Echo())

        def lines():
            yield "﻿"  # lets Excel read accents and ₹ correctly
            yield writer.writerow([column.label for column in columns])
            for row in self._all_rows():
                yield writer.writerow([self._csv_cell(column, row) for column in columns])

        name = filename or f"{self.table_id}_{timezone.localdate().isoformat()}.csv"
        response = StreamingHttpResponse(lines(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{name}"'
        return response

    def _all_rows(self):
        """Every matching row in order, read from the database in chunks."""
        return self.ordered.iterator(chunk_size=CSV_CHUNK)

    @staticmethod
    def _value(row, name: str):
        return getattr(row, name)

    def _csv_cell(self, column, row) -> str:
        if column.csv_value:
            return _csv_text(column.csv_value(row))
        value = self._value(row, column.name)
        key = str(value) if isinstance(value, bool) else value  # Yes/No columns use "True" keys
        if column.choices and key in column.choices:
            return _csv_text(str(column.choices[key]))
        return _csv_text(value)


def _option_key(value) -> str:
    """Tick-list key of a cell value: BLANK for an empty cell, else the value as text."""
    return BLANK if value in (None, "") else str(value)


class RowsTable(DataTable):
    """The same table (search, column filters, sort, pages, CSV, same templates) over rows
    worked out in Python, e.g. dashboard numbers that SQL can't produce. `rows` is a list of
    dicts, already in their normal order; columns name dict keys. Fine for a few thousand rows.
    """

    def _condition_for(self, column):
        """A test function `row -> bool` for this column's filter, or None when it's off."""
        name = column.name
        if column.type == TEXT:
            text = self.params.get(name, "").strip().lower()
            if not text:
                return None
            return lambda row: text in str(row.get(name) or "").lower()
        if column.type == CHOICE:
            picked = set(self._picked(column))
            if not picked:
                return None
            return lambda row: _option_key(row.get(name)) in picked
        bounds = []
        for suffix in ("_min", "_max"):
            raw = self.params.get(name + suffix, "").strip()
            bounds.append(self._parse(column, raw) if raw else None)
        low, high = bounds
        if low is None and high is None:
            return None
        return lambda row: (
            row.get(name) is not None
            and ((low is None or row[name] >= low) and (high is None or row[name] <= high))
        )

    def _field(self, name: str):
        return None

    def has_field(self, name: str) -> bool:
        return True  # rows are dicts: any key may be there

    def largest_value(self, name: str):
        numbers = [
            row.get(name) for row in self.filtered
            if isinstance(row.get(name), (int, float, Decimal)) and not isinstance(row.get(name), bool)
        ]  # fmt: skip
        return max(numbers, default=None)

    def _filtered_except(self, skip=None):
        tests = [test for name, test in self.conditions.items() if name != skip]
        if self.search:
            needle = self.search.lower()
            tests.append(
                lambda row: any(
                    needle in str(row.get(field) or "").lower() for field in self.search_fields
                )
            )
        return [row for row in self.base_queryset if all(test(row) for test in tests)]

    @cached_property
    def ordered(self):
        if not self.sort:
            return self.filtered
        name = self.sort.lstrip("-")

        def sort_key(row):
            value = row.get(name)
            return value.lower() if isinstance(value, str) else value

        filled = [row for row in self.filtered if row.get(name) is not None]
        empty = [row for row in self.filtered if row.get(name) is None]
        # Empty cells always last, like the database table (nulls last).
        return sorted(filled, key=sort_key, reverse=self.sort.startswith("-")) + empty

    @cached_property
    def has_any_rows(self) -> bool:
        return bool(self.base_queryset)

    def _value_counts(self, column) -> dict:
        merged: dict = {}
        for row in self._filtered_except(skip=column.name):
            key = _option_key(row.get(column.name))
            merged[key] = merged.get(key, 0) + 1
        return merged

    def _all_rows(self):
        return self.ordered

    @staticmethod
    def _value(row, name: str):
        return row.get(name)

    def _rule_condition(self, column, op, values):
        """One advanced filter rule as a test function `row -> bool` (same rules as the Q)."""
        return self._row_test(column, op, values)

    @staticmethod
    def _join_rules(parts, join):
        pick = any if join == "or" else all
        return lambda row: pick(test(row) for test in parts)

    def _distinct_values(self, name: str):
        return list({_option_key(row.get(name)) for row in self.base_queryset})[:BUILDER_CHOICE_LIMIT]


def rows_csv_response(filename: str, headings: list[str], rows) -> StreamingHttpResponse:
    """CSV of plain rows (lists of values), with the same number / date / formula rules as
    the table CSV. Used where the rows are worked out in Python, e.g. dashboard summaries."""
    writer = csv.writer(_Echo())

    def lines():
        yield "﻿"  # lets Excel read accents and ₹ correctly
        yield writer.writerow(headings)
        for row in rows:
            yield writer.writerow([_csv_text(value) for value in row])

    response = StreamingHttpResponse(lines(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


YES_NO = {"True": "Yes", "False": "No"}
ACTIVE_INACTIVE = {"True": "Active", "False": "Inactive"}


def table_response(request, table, page_template: str, table_template: str, context: dict):
    """The usual answer for a list page: the CSV, only the table (an htmx click inside it),
    or the whole page. `context` must already hold the table."""
    if table.wants_csv:
        logger.info(
            "%s downloaded CSV of %s",
            getattr(getattr(request, "user", None), "username", "anonymous"),
            table.table_id,
        )
        return table.csv_response()
    is_table_click = (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-History-Restore-Request") != "true"
        and request.headers.get("HX-Target") == table.table_id
    )
    table.remember_highlights(request)
    response = render(request, table_template if is_table_click else page_template, context)
    patch_vary_headers(response, ["HX-Request", "HX-Target"])
    return response
