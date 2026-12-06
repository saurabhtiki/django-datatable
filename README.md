# django-datatable

A server-side table for Django: a filter on every column, search box, sort, pages and CSV download.
Everything the user picks lives in the page URL, so refresh, Back and shared links show the same rows.

Needs: Django 5.2+, **htmx 2**, **Alpine.js 3**, **Tailwind + DaisyUI 5** in the host project.

## Install (in an app)

```bash
uv add ../django-datatable                 # local folder (edits show up at once)
# or, from git:  uv add "django-datatable @ git+<repo-url>@v0.1.0"
```

1. Add to `INSTALLED_APPS`: `"django.contrib.humanize"` (the templates use it) and `"django_datatable"`
2. In your base template (JS **before** Alpine, both `defer`):
   ```html
   <link href="{% static 'django_datatable/datatable.css' %}" rel="stylesheet">
   <script defer src="{% static 'django_datatable/datatable.js' %}"></script>
   <script defer src="...alpine.min.js"></script>
   ```
3. **Tailwind must see the package's templates**, or the DaisyUI classes in them are dropped.
   Add to your Tailwind input file (path to wherever the package lives):
   ```css
   @source "../../django-datatable/django_datatable/templates";
   ```
   then rebuild your CSS. (If the package is installed from git into `.venv`, point at the
   `site-packages/django_datatable/templates` folder instead.)

## Use

View:
```python
from django_datatable import CHOICE, Column, DataTable, table_response

table = DataTable(
    request,  # or request.GET: then nothing is remembered in the session
    Item.objects.all(),
    [Column("code", "Item code"), Column("uom", "UoM", type=CHOICE)],
    table_id="item-table",
    base_url=request.path,
    search_fields=("code",),
)
return table_response(
    request, table, "items/list.html", "items/partials/item_table.html", {"table": table}
)
```

Given the request, the table keeps its settings (search, filters, sort, page size, highlights)
in the user's session, per page and table: leave the page and come back by a link without them
(e.g. another tab) and they are all still there. The table's own clicks always carry them, and
"Clear all" is remembered as cleared. Pass `scope="..."` (e.g. the name of the file shown) when
one page and table show different data, so each keeps its own. Settings last until the session ends.

`items/partials/item_table.html` (redrawn by htmx on every click):
```django
{% include "django_datatable/list_table.html" with row_template="items/partials/item_row.html" empty_text="No items yet." %}
```

`items/partials/item_row.html` draws one row (gets `row`):
```django
<tr><td>{{ row.code }}</td><td>{{ row.uom }}</td></tr>
```

`row_template` is optional. Leave it out and the built-in row writes each column's value (choice
label, Yes / No, dates and numbers in the site's format), with conditional formatting and
highlights working. Write your own for links, buttons, a tick box column or an Actions column;
`{% dt_value row column %}` (from `{% load datatable %}`) writes one cell's value the same way.

Page `items/list.html` just does `{% include "items/partials/item_table.html" %}`.

`base_url` is where every click of the table goes (sort, pages, filters, CSV). Usually it is
`request.path`. For a table drawn by another view (e.g. a block loaded into a dashboard), give
that view's address and `push_url=False`.

**Tick box column** (e.g. pick rows to act on), all optional:
```django
{% include "django_datatable/list_table.html" with row_template="items/partials/item_row.html" empty_text="No items yet."
   lead_heading="items/partials/pick_all.html" above_table="items/partials/picked_note.html"
   alpine_state="{ all: false }" %}
```
- `lead_heading`: drawn in a narrow first header cell (e.g. a "select all" box).
  Each row then starts with `<td class="dt-lead">…</td>`.
- `above_table`: drawn between the toolbar and the table (notices, hidden inputs).
- `alpine_state`: Alpine `x-data` on the table wrapper; it resets every time the table is redrawn.

Other pieces: `RowsTable` (same table over a Python list of dicts), `rows_csv_response`,
`Column(type=TEXT|CHOICE|NUMBER|DATE)`, `shortcuts=`, `keep=`, `push_url=False` (table inside
another page). Read the docstrings in `django_datatable/datatable.py`.

**Advanced filter.** An icon in the toolbar opens rules on any filterable column, joined by
AND (match all) or OR (match any), e.g. "Kind is metal **or** Qty > 10". Tests: text — contains,
does not contain, is, is not, starts with, ends with; choice — is, is not; number / date — =, ≠,
>, ≥, <, ≤, between; any column — is blank, is not blank. Text tests ignore case. The rules sit
in the URL (`?af=kind:eq:metal&af=qty:gt:10&af_join=or`) and work together with the funnels.
A choice column's list comes from its `choices`, else from the values in the table (up to 500).

**Conditional formatting.** Colour rows or cells by their values. Rules are plain dicts:
```python
DataTable(..., formats=[
    {"apply_to": "row", "when": [["status", "=", "OD"]], "fill": "error", "note": "Overdue"},
    {"apply_to": "stock", "when": [["stock", "<", {"field": "reorder_level"}]], "icon": "red", "note": "Below reorder level"},
    {"apply_to": "due_date", "when": [["due_date", "between", [{"today": 0}, {"today": 7}]]], "text": "warning", "bold": True},
    {"apply_to": "achieved", "bar": "success", "bar_max": 100},
], format_legend=True)
```
- `apply_to`: `"row"` or a column name. `when`: all conditions must match; `when_any`: any one.
  No conditions: always. A condition is `[field, op, value]` on any field of the row, shown or not.
- `op`: `= != < <= > >= between in contains blank "not blank"`. Value: fixed,
  `{"field": name}` or `{"today": n}` (today + n days). Choice columns compare the stored value.
- Styles: `fill` / `text` (error, warning, success, info, primary, secondary, accent, neutral),
  `bold`, `icon` dot (red, amber, green, blue, grey), `bar` (a theme colour; full length at
  `bar_max`, else at the largest value among the filtered rows), `note` (tooltip and legend).
- The first matching rule wins per row / cell. A cell's colour beats its row's; a bar can show
  with a colour. Rules are checked when the table is made: a typo raises a clear `ValueError`.

In the row template (cells that need their own classes pass them last, not as a second `class=`):
```django
{% load datatable %}
<tr {% dt_row row %}>
  <td {% dt_cell row "code" %}>{{ row.code }}</td>
  <td {% dt_cell row "qty" "text-right" %}>{{ row.qty }}</td>
</tr>
```
More detail in `django_datatable/formatting.py`.

**Highlights (users colour the table).** `highlights=True` adds a paint brush icon next to the
advanced filter. Users pick rules with the same pickers (column, test, value), a colour (red,
amber, green, blue), a style (fill, text, bold text) and whether to colour the whole row or the
tested column's cell; up to 5 rules, first match wins. A Bars section turns on bars in any
number column, in the same 4 colours. Every row stays; only colours change. The choices sit in
the URL (`?hl=red:fill:row:kind:eq:metal&hl=green:bar:qty`), so links share them, and the legend
lists them with ✕ (remove) and a funnel (show only those rows, as an advanced filter rule).
A table made from the request remembers them with its other settings (see Use). A table made
from `request.GET` and answered with `table_response` still remembers its highlights; other
views can call `table.remember_highlights(request)` before rendering.
Your own `formats` come first, so their colours win. Clear all keeps the highlights; the CSV
ignores them. On by default; colours show in the built-in row and in your own row templates
that use `dt_row` / `dt_cell`, so pass `highlights=False` on tables whose rows don't use them.

## Options (all optional)

```python
DataTable(..., density_switch=False,  # on by default: S / M / L row height buttons, remembered in the browser
                column_toggle=True,   # "Columns" menu to hide columns, remembered per table
                resizable_columns=False,  # on by default: drag a column name's right edge to change its width (double-click undoes), remembered per table
                sticky_header=True,   # on by default; pass False to turn off (box height: --dt-max-height, default: screen height minus 16rem)
                border_toggle=False,  # on by default: a "Lines" button for cell lines, remembered in the browser
                bordered=True,        # lines around every cell
                striped=True,         # alternate row shading (off by default)
                freeze_first_column=True,  # first column (header and cells) stays put when scrolling sideways
                page_sizes=(10, 25, 50),  # the "per page" choices
                filter_builder=False,  # on by default: "Advanced filter" icon (rules joined by AND / OR)
                highlights=False)  # on by default: paint brush icon, users colour rows / cells (needs dt_row / dt_cell)
```
Colours follow your DaisyUI theme. Rows fade while a click is loading (always on).

## Updating this package

1. Change the code here, add/adjust a test in `tests/`, run `uv run pytest`.
2. Add a line to `CHANGELOG.md`, bump `version` in `pyproject.toml` and `__init__.py`.
3. `git commit`, then `git tag vX.Y.Z`.
4. In each app, pick up the change (see below), run that app's tests, deploy.

**Apps linked by folder** (`uv add ../django-datatable`): nothing to do, the app already uses the
edited files. Run `uv run python manage.py collectstatic` before deploying.

**Apps installed from git**: `uv lock --upgrade-package django-datatable && uv sync`.

Rule: never edit a copy inside an app. Change it here, once.
Don't rename `Column`/`DataTable` arguments or the template variables (`table`, `row_template`,
`empty_text`, `actions_heading`, `lead_heading`, `above_table`, `alpine_state`) without a major version bump, since every app depends on them.

## Tests

```bash
uv run pytest
```
