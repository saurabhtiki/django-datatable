# Changelog

Newest first. Bump `version` in `pyproject.toml` and `django_datatable/__init__.py` for each release, then `git tag vX.Y.Z`.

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
