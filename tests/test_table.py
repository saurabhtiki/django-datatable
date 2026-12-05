import csv
import io

import pytest
from django.http import QueryDict
from django.template.loader import render_to_string
from django.test import RequestFactory

from django_datatable import CHOICE, NUMBER, Column, DataTable, RowsTable, table_response
from tests.models import Thing

COLUMNS = [
    Column("code", "Code"),
    Column("kind", "Kind", type=CHOICE),
    Column("qty", "Qty", type=NUMBER),
]


@pytest.fixture
def things(db):
    Thing.objects.create(code="Bolt", kind="metal", qty="10")
    Thing.objects.create(code="nut", kind="metal", qty="2.50")
    Thing.objects.create(code="Rope", kind="", qty="7")
    Thing.objects.create(code="=1+1", kind="odd", qty="1")


def make(query="", **extra):
    return DataTable(QueryDict(query), Thing.objects.all(), COLUMNS, table_id="t", **extra)


def codes(table):
    return [row.code for row in table.page]


def test_text_filter_is_contains_and_ignores_case(things):
    assert codes(make("code=OL")) == ["Bolt"]


def test_choice_and_blank_filter(things):
    assert sorted(codes(make("kind=metal"))) == ["Bolt", "nut"]
    assert codes(make("kind=__blank__")) == ["Rope"]


def test_number_range_and_bad_number_is_skipped(things):
    assert sorted(codes(make("qty_min=5"))) == ["Bolt", "Rope"]
    table = make("qty_min=abc")
    assert table.errors and len(table.page) == 4


def test_sort_ignores_case(things):
    assert codes(make("sort=code"))[:3] == ["=1+1", "Bolt", "nut"]


def test_page_size_and_page_past_the_end(things):
    table = make("per_page=25&page=99")
    assert table.page.number == 1


def test_csv_has_plain_numbers_and_formula_guard(things):
    body = b"".join(make().csv_response().streaming_content).decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(body)))
    assert rows[0] == ["Code", "Kind", "Qty"]
    assert ["'=1+1", "odd", "1.00"] in rows
    assert ["nut", "metal", "2.50"] in rows


def test_rows_table_works_on_plain_dicts():
    rows = [{"code": "a", "qty": 3}, {"code": "b", "qty": 9}]
    table = RowsTable(
        QueryDict("qty_min=5"), rows, [Column("code", "Code"), Column("qty", "Qty", type=NUMBER)],
        table_id="r",
    )  # fmt: skip
    assert [row["code"] for row in table.page] == ["b"]


def test_templates_render(things):
    request = RequestFactory().get("/")
    html = render_to_string("tests/table.html", {"table": make()}, request=request)
    assert 'id="t"' in html and "Bolt" in html


def test_empty_table_shows_empty_text(db):
    request = RequestFactory().get("/")
    html = render_to_string("tests/table.html", {"table": make()}, request=request)
    assert "No things yet." in html


def test_table_response_sends_only_the_table_for_an_htmx_click(things):
    request = RequestFactory().get("/", HTTP_HX_REQUEST="true", HTTP_HX_TARGET="t")
    request.user = type("U", (), {"username": "x"})()
    table = make()
    response = table_response(
        request, table, "tests/page.html", "tests/table.html", {"table": table}
    )
    assert b"<html" not in response.content


def test_table_response_csv_works_for_anonymous_user(things):
    request = RequestFactory().get("/", {"export": "csv"})
    table = DataTable(request.GET, Thing.objects.all(), COLUMNS, table_id="t")
    response = table_response(request, table, "x", "y", {})
    assert response["Content-Type"].startswith("text/csv")


def test_frozen_header_cell_sits_above_body_cells():
    from pathlib import Path

    import django_datatable

    css = Path(django_datatable.__file__).parent / "static/django_datatable/datatable.css"
    text = css.read_text(encoding="utf-8")
    assert ".data-table.dt-freeze thead th:first-child," in text and "{ z-index: 3; }" in text


def test_first_column_is_not_frozen_unless_asked(things):
    """Only freezing the header cell (not the body cells) misaligned the table when it
    scrolled sideways. Now nothing is frozen by default, and the option freezes both."""
    html = render_table(make())
    assert "dt-freeze" not in html and "dt-sticky" not in html
    assert "dt-freeze" in render_table(make(freeze_first_column=True))


def render_table(table):
    request = RequestFactory().get("/")
    return render_to_string("tests/table.html", {"table": table}, request=request)


def test_new_options_are_off_by_default(things):
    html = render_table(make())
    assert "dtColumns" not in html  # the Columns menu is off unless turned on
    assert "dtDensity" in html and "dtBorder" in html  # S/M/L and Lines are on by default
    hidden = render_table(make(density_switch=False, border_toggle=False))
    assert "dtDensity" not in hidden and "dtBorder" not in hidden
    assert "dt-bordered" not in html
    assert "dt-scroll-sticky" in html  # sticky header is on unless turned off
    assert "dt-scroll-sticky" not in render_table(make(sticky_header=False))
    assert "table-zebra" not in html  # no banded rows unless asked
    assert "table-zebra" in render_table(make(striped=True))


def test_look_options_add_their_classes(things):
    html = render_table(make(bordered=True))
    assert "dt-bordered" in html and "dt-scroll-sticky" in html


def test_density_and_column_menu_show_when_turned_on(things):
    html = render_table(make(density_switch=True, column_toggle=True, border_toggle=True))
    assert "dtDensity" in html and "dtBorder" in html and "dtColumns('t')" in html
    assert 'data-dt-col="qty"' in html  # lets the menu find each column


def test_loading_hint_hook_is_on_the_table_wrapper(things):
    assert 'hx-indicator="this"' in render_table(make())


def test_links_start_with_base_url(things):
    """Sort, page, clear and CSV links go where the forms go: a table drawn by another view
    (e.g. inside a dashboard) must not send its clicks to the page around it."""
    table = make("kind=metal&sort=code", base_url="/blocks/7/")
    html = render_table(table)
    assert 'hx-get="/blocks/7/?' in html and 'hx-get="?' not in html
    assert table.csv_url.startswith("/blocks/7/?") and table.clear_all_url.startswith("/blocks/7/?")
    assert make("kind=metal").clear_all_url.startswith("?")  # no base_url: as before
    # url() is still only "?…": apps put another page's address in front of it
    assert table.url(drop={"page"}) == "?sort=code&kind=metal"


def test_custom_page_sizes(things):
    table = make("per_page=10", page_sizes=(5, 10))
    assert table.page_sizes == (5, 10) and table.per_page == 10
    assert make("per_page=50", page_sizes=(5, 10)).per_page == 5  # not allowed: first size
    assert make().per_page == 20 and make().page_sizes == (10, 20, 25, 50, 100, 200)


def test_lead_column_adds_a_first_header_cell(things):
    request = RequestFactory().get("/")
    html = render_to_string("tests/lead_table.html", {"table": make()}, request=request)
    assert '<th class="dt-lead"><input type="checkbox" name="pick_all"' in html
    assert "dt-has-lead" in html  # a frozen first column then also keeps the tick boxes in view
    assert 'id="above-note"' in html and 'x-data="{ all: false }"' in html


def test_no_lead_column_by_default(things):
    html = render_table(make())
    assert "dt-lead" not in html and "dt-has-lead" not in html and "x-data=\"{ all" not in html


# ---------- advanced filter (AND / OR builder) ----------


def test_builder_rules_join_with_and_by_default(things):
    assert codes(make("af=kind:eq:metal&af=qty:gt:5")) == ["Bolt"]


def test_builder_rules_join_with_or(things):
    table = make("af=kind:eq:odd&af=qty:ge:7&af_join=or")
    assert sorted(codes(table)) == ["=1+1", "Bolt", "Rope"]
    assert table.chips[-1]["text"] == "Advanced: Kind is odd or Qty ≥ 7"


def test_builder_text_number_and_blank_tests(things):
    assert codes(make("af=code:starts:B")) == ["Bolt"]  # any case
    assert sorted(codes(make("af=code:ncontains:o"))) == ["=1+1", "nut"]
    assert codes(make("af=kind:blank")) == ["Rope"]
    assert sorted(codes(make("af=qty:between:7:2"))) == ["Rope", "nut"]  # order of the two doesn't matter
    assert len(codes(make("af=kind:ne:metal"))) == 2  # the blank cell counts as "not metal"


def test_builder_works_with_column_filters_and_keeps_them(things):
    table = make("kind=metal&af=qty:lt:5")
    assert codes(table) == ["nut"]
    funnel_hidden = dict(table.header[0]["hidden"])
    assert funnel_hidden["af"] == "qty:lt:5"  # a funnel keeps the builder's rules
    assert ("kind", "metal") in table.builder_hidden and all(n != "af" for n, _ in table.builder_hidden)
    assert "af=" not in table.builder_clear_url and "kind=metal" in table.builder_clear_url
    assert "af=" not in table.clear_all_url


def test_builder_bad_rules_are_skipped_with_a_note(things):
    table = make("af=nope:eq:1&af=qty:gt:abc&af=qty:gt:")  # unknown column, not a number, empty
    assert len(table.errors) == 2 and len(table.page) == 4 and not table.builder_rules


def test_builder_shows_one_icon_and_can_be_turned_off(things):
    table = make("af=kind:eq:metal")
    html = render_table(table)
    assert html.count("dtBuilder(") == 1 and 'id="t-builder"' in html
    assert 'class="dt-builder-count">1<' in html
    config = table.builder_config
    assert [field["name"] for field in config["fields"]] == ["code", "kind", "qty"]
    assert ["metal", "metal"] in config["fields"][1]["options"]
    assert config["rules"] == [{"field": "kind", "op": "eq", "value": "metal", "value2": ""}]
    off = make("af=kind:eq:metal", filter_builder=False)
    assert "dtBuilder(" not in render_table(off) and len(off.page) == 4  # rules ignored when off


def test_builder_on_rows_table():
    rows = [{"code": "a", "qty": 3, "kind": "x"}, {"code": "b", "qty": 9, "kind": ""}, {"code": "c", "qty": None, "kind": "y"}]
    columns = [Column("code", "Code"), Column("qty", "Qty", type=NUMBER), Column("kind", "Kind", type=CHOICE)]

    def pick(query):
        return [row["code"] for row in RowsTable(QueryDict(query), rows, columns, table_id="r").page]

    assert pick("af=qty:gt:5&af=kind:blank&af_join=or") == ["b"]
    assert pick("af=qty:lt:5&af=kind:eq:y&af_join=or") == ["a", "c"]
    assert pick("af=qty:ne:3") == ["b", "c"]
    assert pick("af=code:eq:A") == ["a"]


# ---------- conditional formatting ----------


def render_formats(table):
    request = RequestFactory().get("/")
    return render_to_string("tests/format_table.html", {"table": table}, request=request)


def row_html(html, code):
    """The <tr>…</tr> that holds this code."""
    start = html.rindex("<tr", 0, html.index(f">{code}<"))
    return html[start : html.index("</tr>", start)]


def test_row_and_cell_rules_combine_and_first_match_wins(things):
    table = make(
        formats=[
            {"apply_to": "row", "when": [["kind", "=", "metal"]], "fill": "warning", "note": "Metal"},
            {"apply_to": "qty", "when": [["qty", ">=", 7]], "fill": "success", "bold": True},
            {"apply_to": "qty", "when": [["qty", ">", 0]], "fill": "error"},  # later: loses for 10
            {"apply_to": "code", "when_any": [["code", "contains", "OL"], ["kind", "blank"]], "icon": "red"},
        ]
    )
    html = render_formats(table)
    bolt = row_html(html, "Bolt")
    assert '<tr class="dt-fill-warning" title="Metal">' in bolt
    assert 'class="text-right dt-fill-success dt-bold"' in bolt and "dt-fill-error" not in bolt
    assert '<td class="dt-icon-red">Bolt' in bolt
    assert 'class="text-right dt-fill-error"' in row_html(html, "nut")
    rope = row_html(html, "Rope")
    assert "<tr >" in rope and '<td class="dt-icon-red">Rope' in rope  # blank kind matched OR


def test_values_from_other_fields_and_today():
    from datetime import timedelta

    from django.utils import timezone

    today = timezone.localdate()  # the day Django thinks it is (settings time zone)
    rows = [
        {"code": "a", "stock": 5, "reorder": 10, "due": today + timedelta(days=3)},
        {"code": "b", "stock": 50, "reorder": 10, "due": today - timedelta(days=1)},
    ]
    columns = [Column("code", "Code"), Column("stock", "Stock", type=NUMBER), Column("due", "Due", type="date")]
    table = RowsTable(
        QueryDict(""), rows, columns, table_id="r",
        formats=[
            {"apply_to": "stock", "when": [["stock", "<", {"field": "reorder"}]], "icon": "red"},
            {"apply_to": "due", "when": [["due", "between", [{"today": 0}, {"today": 7}]]], "text": "warning"},
            {"apply_to": "row", "when": [["code", "in", ["b", "z"]]], "text": "info"},
        ],
    )  # fmt: skip
    first, second = (table.formatting.for_row(row) for row in rows)
    assert first["stock"]["classes"] == ["dt-icon-red"] and first["due"]["classes"] == ["dt-text-warning"]
    assert "stock" not in second and "due" not in second and second["row"]["classes"] == ["dt-text-info"]


def test_data_bars_use_bar_max_or_the_largest_filtered_value(things):
    html = render_formats(make(formats=[{"apply_to": "qty", "bar": "success"}]))
    assert 'class="text-right dt-bar-success" style="--dt-bar: 100.0%"' in row_html(html, "Bolt")
    assert 'style="--dt-bar: 70.0%"' in row_html(html, "Rope")
    # filtered to qty < 8: Rope (7) is now the largest
    html = render_formats(make("qty_max=8", formats=[{"apply_to": "qty", "bar": "info"}]))
    assert 'style="--dt-bar: 100.0%"' in row_html(html, "Rope")
    table = make(formats=[{"apply_to": "qty", "bar": "info", "bar_max": 20}, {"apply_to": "qty", "fill": "error"}])
    style = table.formatting.for_row(Thing.objects.get(code="Bolt"))["qty"]
    assert style["bar"] == 50 and style["classes"] == ["dt-bar-info", "dt-fill-error"]  # bar and colour together


def test_bad_rules_fail_when_the_table_is_made(things):
    bad = [
        {"apply_to": "nope", "fill": "error"},
        {"apply_to": "row", "fill": "pink"},
        {"apply_to": "row", "when": [["qty", "=>", 1]], "fill": "error"},
        {"apply_to": "row", "when": [["missing", "=", 1]], "fill": "error"},
        {"apply_to": "row", "icon": "red"},
        {"apply_to": "qty", "when": [["qty", "between", 1]], "bar": "info"},
        {"apply_to": "row", "when": [["kind", "blank", 1]], "fill": "error"},
        {"apply_to": "row", "colour": "error"},
    ]
    for rule in bad:
        with pytest.raises(ValueError, match=r"formats\[0\]"):
            make(formats=[rule])


def test_legend_is_off_by_default_and_csv_ignores_formats(things):
    formats = [{"apply_to": "row", "when": [["kind", "=", "odd"]], "fill": "error", "note": "Odd one"}]
    assert "dt-legend" not in render_formats(make(formats=formats))
    html = render_formats(make(formats=formats, format_legend=True))
    assert 'dt-legend-swatch dt-fill-error' in html and "Odd one" in html
    body = b"".join(make(formats=formats).csv_response().streaming_content).decode("utf-8-sig")
    assert "dt-" not in body


def test_row_templates_without_rules_are_unchanged(things):
    html = render_formats(make())
    assert '<tr ><td >Bolt</td>' in html and 'class="text-right"' in html
