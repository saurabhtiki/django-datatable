"""Template tags for row templates: conditional formatting on a row or a cell.

    {% load datatable %}
    <tr {% dt_row row %}>
      <td {% dt_cell row "code" %}>{{ row.code }}</td>
      <td {% dt_cell row "qty" "text-right" %}>{{ row.qty }}</td>
    </tr>

Each tag writes only the class / style / title attributes, so a cell that needs its own classes
passes them as the last arguments (a second class="" on the same tag would be ignored by the
browser). Several are joined and empty ones dropped, so a filter can switch one on:
    <td {% dt_cell row "qty" "text-right" row.late|yesno:"font-bold," %}> Needs `table` in the template context, as list_table.html gives row templates.

{% dt_value row column %} writes a cell's value as text (choice label, Yes / No, local date);
the built-in row template (row.html, used when no row_template is given) uses it.
"""

from datetime import datetime

from django import template
from django.utils import formats, timezone
from django.utils.html import format_html
from django.utils.safestring import mark_safe

register = template.Library()


def _attributes(style, extra_classes):
    classes = [str(item) for item in extra_classes if item]
    if not style:
        return format_html('class="{}"', " ".join(classes)) if classes else mark_safe("")
    classes += style["classes"]
    parts = [format_html('class="{}"', " ".join(classes))]
    if style["bar"] is not None:
        parts.append(format_html('style="--dt-bar: {}%"', style["bar"]))
    if style["note"]:
        parts.append(format_html('title="{}"', style["note"]))
    return mark_safe(" ".join(parts))


def _formats(context, row):
    table = context.get("table")
    if table is None or not getattr(table, "formatting", None) or not table.formatting.rules:
        return {}
    return table.formatting.for_row(row)


@register.simple_tag(takes_context=True)
def dt_row(context, row, *extra_classes):
    """class / title for a <tr>, from the table's row rules."""
    return _attributes(_formats(context, row).get("row"), extra_classes)


@register.simple_tag(takes_context=True)
def dt_cell(context, row, column, *extra_classes):
    """class / style / title for a <td>, from the rules for this column."""
    return _attributes(_formats(context, row).get(column), extra_classes)


@register.simple_tag(takes_context=True)
def dt_value(context, row, column):
    """A cell's value as text: its choice label, Yes / No, or the value in the site's format."""
    value = context["table"]._value(row, column.name)
    key = str(value) if isinstance(value, bool) else value  # Yes/No columns use "True" keys
    try:
        if column.choices and key in column.choices:
            return str(column.choices[key])
    except TypeError:  # a list or dict in a RowsTable cell can't be a choice key
        pass
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, datetime) and timezone.is_aware(value):
        value = timezone.localtime(value)
    return formats.localize(value)
