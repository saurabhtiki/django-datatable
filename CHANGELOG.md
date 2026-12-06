# Changelog

Newest first. Bump `version` in `pyproject.toml` and `django_datatable/__init__.py` for each release, then `git tag vX.Y.Z`.

## 0.11.0
- Columns can be resized: drag the right edge of a column name to make it wider (to read long
  text) or narrower (its text wraps). Widths are remembered per table in the browser;
  double-click the edge to undo. On by default; `resizable_columns=False` turns it off.
  Pages that load their own copy of `datatable.js` / `datatable.css` need `collectstatic`.

## 0.10.0
- Pass the request instead of `request.GET` (`DataTable(request, ...)`) and the table remembers
  all its settings in the session (search, column and advanced filters, sort, page size,
  highlights), per page and table, restored when the table is made, so a view that reads
  `table.page` or `table.filtered` gets the restored rows. `scope="..."` keeps separate settings
  when one page and table show different data. With `request.GET` nothing changes.
- The table's links and forms add an empty `sort=` when they would carry none of its settings
  (e.g. after "Clear all"), so "cleared" is remembered too.

## 0.9.1
- `table.remember_highlights(request, scope="...")`: an optional scope (e.g. the name of the file
  shown) so one page and table showing different data keeps separate highlights for each.

## 0.9.0
- **Upgrading:** highlights are on by default, so every table gets the paint brush icon. Tables
  with their own `row_template` colour nothing until it uses `{% dt_row row %}` /
  `{% dt_cell row "column" %}`: add the tags there, or pass `highlights=False`.
- New **highlights** (on by default; `highlights=False` hides them): a paint brush icon next to the advanced
  filter lets users colour the rows or cells that match their own rules, using the same pickers
  (column, test, value) plus a colour (red, amber, green, blue), a style (fill, text, bold text)
  and row or cell. Up to 5 rules; bars for any number column in the same 4 colours. Kept in the
  URL as `hl` (`?hl=red:fill:row:kind:eq:metal&hl=green:bar:qty`) and carried by sort, pages,
  filters and CSV links; Clear all keeps them. The legend lists them with ✕ to remove one and a
  funnel to show only its rows (adds it to the advanced filter). The developer's `formats` win.
  A bad `hl` value is skipped with a note. Colours show only where the row template uses the
  `dt_row` / `dt_cell` tags: pass `highlights=False` on tables whose rows don't.
- Highlights are remembered in the session (per page and table) by `table_response`, so leaving
  the page and coming back without `hl` in the link keeps them; an empty `hl=` means "none".
  Other views can call `table.remember_highlights(request)` before rendering.
- `row_template` is now optional: without it a built-in row (`django_datatable/row.html`) writes
  each column's value, with formatting and highlights working. The new `{% dt_value row column %}`
  tag writes one cell's value the same way (choice label, Yes / No, site date / number format).
- `dt_row` / `dt_cell` take several class arguments and drop empty ones, so a filter can switch
  a class on: `{% dt_cell row "qty" "text-right" row.late|yesno:"font-bold," %}`.
- The column / test / value pickers moved to `django_datatable/rule_fields.html`, shared by both pop-ups.

## 0.8.0
- New **conditional formatting**: `formats=[...]` colours a row or a cell when its values match
  a rule. Rules are plain dicts, checked when the table is made (a typo raises `ValueError`):
  conditions with AND (`when`) or OR (`when_any`); tests `= != < <= > >= between in contains
  blank "not blank"`; compare with a fixed value, another field (`{"field": …}`) or a day
  relative to today (`{"today": n}`). Styles: theme `fill` / `text` colour, `bold`, coloured
  `icon` dots, data `bar`s (full at `bar_max`, else at the largest filtered value) and a `note`
  tooltip. Row templates opt in with `{% load datatable %}`, `<tr {% dt_row row %}>` and
  `<td {% dt_cell row "qty" "text-right" %}>`; templates without them are unchanged.
- `format_legend=True` shows the rules that have a note above the table. The CSV ignores formatting.
- Frozen first-column cells now set `background-color` (not `background`), so a fill or bar shows on them too.

## 0.7.0
- New **advanced filter** (AND / OR builder), on by default: one icon in the toolbar above the
  table opens a pop-up where you add rules on any filterable column (e.g. "Qty > 10",
  "Kind is metal", "Code starts with B", "Due date between …", "is blank") and choose whether rows
  must match **all** rules (AND) or **any** rule (OR). It works together with the funnel on each
  column, which is unchanged. The rules live in the URL (`af=qty:gt:10&af_join=or`), show as one
  chip, and are kept by the funnels, sort, pages and CSV. Pass `filter_builder=False` to hide it.
  Works for `DataTable` and `RowsTable`. No template changes needed.

## 0.6.0
- Banded rows are now off by default. Pass `striped=True` to get them back.
- Fixed: when a wide table scrolled sideways, only the first column's header stayed put, so it
  no longer lined up with its cells. The first column is now not frozen by default.
  New `freeze_first_column=True` freezes the whole first column (header and cells, plus the tick
  box column before it) with a soft shadow on its edge. Row templates need no extra classes.
- The `dt-sticky` / `dt-after-lead` classes are no longer used; they do nothing if a row template
  still has them (safe to remove). A page that relied on them should pass `freeze_first_column=True`.

## 0.5.0
- Tick box column for `list_table.html`, all optional: `lead_heading` (template for a narrow
  first header cell, e.g. "select all"), `above_table` (template between the toolbar and the
  table) and `alpine_state` (Alpine `x-data` on the wrapper). Without them nothing changes.
- The "Nothing matches your filters" row spans one more column, so it also fills a table with a tick box column.

## 0.4.1
- The links the table draws (sort, pages, "clear filter", chips, "Clear all filters", CSV) now
  start with `base_url`, as the table's forms already did. A table drawn by another view, e.g.
  inside a dashboard block, no longer sends those clicks to the page around it.
  With `base_url=request.path` or `""` nothing changes.
- `table.url()` is unchanged (only the `?…` part). New `table.link()` = `base_url` + `url()`.

## 0.4.0
- The S / M / L (`density_switch`) and Lines (`border_toggle`) buttons are now on by default.
  Pass `False` to hide them.

## 0.3.1
- Sticky header: the table box now fits the screen (height minus 16rem), so it scrolls inside and the header stays in view even with only 20 rows.

## 0.3.0
- Sticky header is now on by default (`sticky_header=False` turns it off).
- New `border_toggle=True`: a "Lines" button to show or hide cell lines (remembered).
- Page sizes are now 10, 20, 25, 50, 100, 200, and the default is 20.

## 0.2.0
- New options, all off by default: `density_switch` (S/M/L row height), `column_toggle` (hide columns),
  `sticky_header`, `bordered`, `striped=False`, `page_sizes=(...)`.
- Rows fade while a click is loading.

## 0.1.0
- First release, taken from the Stock Audit project (`core/datatable.py`).
