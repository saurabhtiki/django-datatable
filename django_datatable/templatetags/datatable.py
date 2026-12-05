"""Template tags for row templates: conditional formatting on a row or a cell.

    {% load datatable %}
    <tr {% dt_row row %}>
      <td {% dt_cell row "code" %}>{{ row.code }}</td>
      <td {% dt_cell row "qty" "text-right" %}>{{ row.qty }}</td>
    </tr>

Each tag writes only the class / style / title attributes, so a cell that needs its own classes
passes them as the last argument (a second class="" on the same tag would be ignored by the
browser). Needs `table` in the template context, as list_table.html gives row templates.
"""

from django import template
from django.utils.html import format_html
from django.utils.safestring import mark_safe

register = template.Library()


def _attributes(style, extra_classes: str):
    classes = [extra_classes] if extra_classes else []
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
def dt_row(context, row, extra_classes=""):
    """class / title for a <tr>, from the table's row rules."""
    return _attributes(_formats(context, row).get("row"), extra_classes)


@register.simple_tag(takes_context=True)
def dt_cell(context, row, column, extra_classes=""):
    """class / style / title for a <td>, from the rules for this column."""
    return _attributes(_formats(context, row).get(column), extra_classes)
