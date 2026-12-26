"""Deterministic Number-Copy Lock(M29) — 슬롯 치환과 비검증 숫자 경고."""

from __future__ import annotations

from typing import Any

from rag_studio.runtime import number_copy_lock as ncl


def _named(value: str, row: str, unit: str, cols: str = "금액") -> dict[str, Any]:
    """행·열·연도·단위 이름을 모두 아는 칸."""
    return {"value": value, "axes": {"rows": row, "cols": cols, "year": 2024, "unit": unit}}


def test_registry_from_grid_builds_cell_ids_and_hashes() -> None:
    rows = [["항목", "2023", "2022"], ["매출액", "1,576", "1,400"]]
    reg = ncl.registry_from_grid(rows, page=3, table=1)
    assert list(reg) == [
        "p3.t1.r1.c1",
        "p3.t1.r1.c2",
        "p3.t1.r1.c3",
        "p3.t1.r2.c1",
        "p3.t1.r2.c2",
        "p3.t1.r2.c3",
    ]
    cell = reg["p3.t1.r2.c2"]
    assert (cell.value, cell.page, cell.table, cell.row, cell.col) == ("1,576", 3, 1, 2, 2)
    assert cell.cell_sha256 and len(cell.cell_sha256) == 64
    assert ncl.make_cell_id(page=None, table=2, row=4, col=1) == "t2.r4.c1"


def test_registry_from_pages_combines_tables() -> None:
    reg = ncl.registry_from_pages(
        [{"page": 1, "tables": [[["Item", "Value"], ["Sales", "1,576"]]]}, {"page": 2, "tables": [[["A", "10"]]]}]
    )
    assert reg["p1.t1.r2.c2"].value == "1,576"
    assert reg["p2.t1.r1.c1"].value == "A"


def test_bind_replaces_slots_with_verified_values() -> None:
    rows = [["항목", "2023", "2022"], ["매출액", "1,576", "1,400"]]
    template = "2023년 매출은 {{cell:p3.t1.r2.c2}}달러, 작년은 {{ cell:p3.t1.r2.c3 }}달러입니다."
    # 표에 단위가 없으면 '달러'가 맞는지 알 수 없다. 단위를 알려 주면 통과한다
    blank = ncl.bind(template, ncl.registry_from_grid(rows, page=3, table=1), allow_literals=["2023"])
    assert blank["status"] == "REVIEW" and {w["kind"] for w in blank["warnings"]} == {"unit_blank"}
    reg = ncl.registry_from_grid(rows, page=3, table=1, unit="달러")
    out = ncl.bind(template, reg, allow_literals=["2023"])
    assert out["status"] == "BOUND" and out["warnings"] == []
    assert out["text"] == "2023년 매출은 1,576달러, 작년은 1,400달러입니다."
    assert [b["cell_id"] for b in out["bindings"]] == ["p3.t1.r2.c2", "p3.t1.r2.c3"]
    assert [b["value"] for b in out["bindings"]] == ["1,576", "1,400"]
    assert out["bindings"][0]["span"] == [
        template.index("{{cell:p3.t1.r2.c2}}"),
        template.index("{{cell:p3.t1.r2.c2}}") + 20,
    ]


def test_bind_catches_llm_typo_number_outside_slot() -> None:
    reg = {"p3.t1.r2.c2": "1,576"}
    out = ncl.bind("매출은 {{cell:p3.t1.r2.c2}}달러이고, 직전 표에는 1,756달러로 적혀 있습니다.", reg)
    assert out["status"] == "UNBOUND_NUMBER"
    assert out["text"].startswith("매출은 1,576달러이고")
    warnings = [w for w in out["warnings"] if w["kind"] == "unverified_number"]
    assert [(w["code"], w["token"]) for w in warnings] == [("UNBOUND_NUMBER", "1,756")]
    assert "1,756" in warnings[0]["detail"]


def test_bind_accepts_number_equal_to_verified_cell_even_if_reformatted() -> None:
    text = "매출 1576달러 ({{cell:p3.t1.r2.c2}})"
    out = ncl.bind(text, {"p3.t1.r2.c2": "1,576"})  # 값만 알고 이름을 모르는 칸
    assert out["status"] == "REVIEW" and not [w for w in out["warnings"] if w["code"] == "UNBOUND_NUMBER"]
    out = ncl.bind(text, {"p3.t1.r2.c2": _named("1,576", "매출", "달러")})
    assert out["status"] == "BOUND" and out["warnings"] == []


def test_bind_reports_missing_cell_id() -> None:
    reg = {"p3.t1.r2.c2": "1,576"}
    out = ncl.bind("값은 {{cell:p3.t1.r9.c9}}입니다.", reg)
    assert out["status"] == "UNBOUND_NUMBER"
    assert out["text"] == "값은 {{cell:p3.t1.r9.c9}}입니다."  # 채우지 못한 슬롯은 그대로 둔다
    assert out["unresolved_slots"] == [{"cell_id": "p3.t1.r9.c9", "slot": "{{cell:p3.t1.r9.c9}}", "position": 3}]
    warning = out["warnings"][0]
    assert warning["code"] == "UNBOUND_NUMBER" and warning["kind"] == "missing_cell"
    assert warning["cell_id"] == "p3.t1.r9.c9"


def test_bind_reports_empty_cell_value() -> None:
    reg = ncl.registry_from_grid([["A", ""]], page=1, skip_empty=False)
    out = ncl.bind("값 {{cell:p1.t1.r1.c2}}", reg)
    assert out["status"] == "UNBOUND_NUMBER"
    assert out["warnings"][0]["kind"] == "empty_value"
    assert out["unresolved_slots"][0]["cell_id"] == "p1.t1.r1.c2"


def test_allow_literals_permits_explicit_numbers() -> None:
    reg = {"p3.t1.r2.c2": "1,576"}
    template = "2024년 2분기 매출은 {{cell:p3.t1.r2.c2}}달러입니다."
    assert ncl.bind(template, reg)["status"] == "UNBOUND_NUMBER"
    allowed = ncl.bind(template, reg, allow_literals=["2024", "2"])  # 허용한 숫자여도 칸의 이름을 모르면 통과가 아니다
    assert allowed["status"] == "REVIEW" and not [w for w in allowed["warnings"] if w["code"] == "UNBOUND_NUMBER"]
    named = {"p3.t1.r2.c2": _named("1,576", "매출", "달러", cols="2024년 2분기")}
    allowed = ncl.bind(template, named, allow_literals=["2024", "2"])
    assert allowed["status"] == "BOUND" and allowed["warnings"] == []


def test_percent_and_currency_tokens_are_checked() -> None:
    reg = {"p1.t1.r2.c2": "25%"}
    assert ncl.bind("증가율 {{cell:p1.t1.r2.c2}}", reg)["status"] == "REVIEW"
    ok = ncl.bind("증가율 {{cell:p1.t1.r2.c2}}", {"p1.t1.r2.c2": _named("25%", "증가율", "%")})
    assert ok["status"] == "BOUND"
    bad = ncl.bind("증가율 {{cell:p1.t1.r2.c2}} (다른 표 52%)", reg)
    assert bad["status"] == "UNBOUND_NUMBER" and bad["warnings"][0]["token"] == "52%"


def test_scan_unverified_numbers_flags_identifiers_only_as_numbers() -> None:
    reg = {"p1.t1.r2.c2": "1,576"}
    # "B2" 같은 셀 주소·"v1.2" 같은 식별자의 숫자는 숫자 토큰으로 보지 않는다
    assert ncl.scan_unverified_numbers("셀 B2 값은 1,576 (v1.2)", reg) == []


def test_canonical_number_normalizes_formatting() -> None:
    assert ncl.canonical_number("1,576") == ncl.canonical_number("1576.0") == "1576"
    assert ncl.canonical_number("25%") == "%25"
    assert ncl.canonical_number("△32") == "-32"
