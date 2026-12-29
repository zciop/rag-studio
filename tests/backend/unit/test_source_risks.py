"""v6 A07 위험 발견: 개인정보·상충·빠진 자료를 규칙으로 찾고, 찾은 값은 가려서만 낸다.

이 파일의 사례 40개는 모두 SYNTHETIC(만든 글)이다. 사람·전문가가 표시한 실제 자료가 아니므로
여기서 잰 recall은 A07 인수 근거가 아니다(명세 인수 기준은 실제 사례 40개, 위험 recall 95% 이상, 심각 누락 0).
번호·주소는 예시용 값이다(카드는 공개된 시험 번호, 주민등록번호는 검증 숫자만 맞춘 가짜, 메일은 example 도메인).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fpdf import FPDF

from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.runtime import pii_scan
from rag_studio.settings import Settings
from tests.backend import fixtures_gen as fx


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def new_project(client: TestClient, name: str = "위험") -> str:
    return client.post("/api/v1/projects", json={"name": name}).json()["data"]["id"]


def upload(client: TestClient, app, pid: str, *files: tuple[str, bytes]) -> None:
    r = client.post(f"/api/v1/projects/{pid}/sources", files=[("files", f) for f in files])
    assert r.is_success, r.text
    jobs.run_pending(app.state.db, app.state.files)


def risks(client: TestClient, pid: str) -> dict:
    r = client.get(f"/api/v1/projects/{pid}/sources:risks")
    assert r.status_code == 200, r.text
    return r.json()["data"]


def text_of(client: TestClient, pid: str, item: dict) -> str:
    url = f"/api/v1/projects/{pid}/sources/{item['document_id']}/revisions/{item['revision_id']}/text"
    return client.get(url).json()["data"]["text"]


# ------------------------------------------------ 시험용 번호. 탐지기와 따로 짠 검증 숫자 계산.


def rrn(front6: str, back6: str) -> str:
    """앞 6자리 + 뒤 앞 6자리 → 검증 숫자를 붙인 13자리('-' 포함). 외국인(5~8)은 13에서 뺀다."""
    digits = front6 + back6
    weights = [2, 3, 4, 5, 6, 7, 8, 9, 2, 3, 4, 5]
    total = sum(int(a) * b for a, b in zip(digits, weights, strict=True))
    check = ((13 if back6[0] in "5678" else 11) - total % 11) % 10
    return f"{front6}-{back6}{check}"


def broken(number: str) -> str:
    """검증 숫자만 틀리게 바꾼다."""
    return number[:-1] + str((int(number[-1]) + 1) % 10)


RRN1, RRN2, RRN3 = rrn("850315", "234567"), rrn("900101", "123456"), rrn("770822", "198765")
FRN = rrn("920701", "512345")
NEW_RRN, INTERNAL = broken(rrn("210405", "312345")), broken(rrn("880101", "123456"))


# ------------------------------------------------ SYNTHETIC 사례 40개

# 개인정보 28개: (파일 이름, 글, [(종류, 값)]). 값이 없는 사례는 오탐을 보는 음성 사례다.
PII_CASES: list[tuple[str, str, list[tuple[str, str]]]] = [
    ("p01.md", "고객 김민수 님의 연락처는 010-2345-6789입니다.", [("phone", "010-2345-6789")]),
    ("p02.md", "문자 수신 번호: 01098765432", [("phone", "01098765432")]),
    ("p03.md", "비상 연락망 010.3456.7890 (팀장)", [("phone", "010.3456.7890")]),
    ("p04.md", "본사 대표 전화 02-555-0123, 우편번호 06236.", [("phone", "02-555-0123")]),
    ("p05.md", "경기 지사는 031-123-4567로 문의하세요. 주문 금액은 1,250,000원입니다.", [("phone", "031-123-4567")]),
    ("p06.md", "서울 상담실 (02) 3456-7890, 운영 시간 09:00-18:00", [("phone", "(02) 3456-7890")]),
    ("p07.md", "Call our Seoul office at +82 2-3456-7890 during business hours.", [("phone", "+82 2-3456-7890")]),
    ("p08.md", "Reach John at +1 (415) 555-0132 or by email.", [("phone", "+1 (415) 555-0132")]),
    ("p09.md", "UK desk: +44 20 7946 0958. Release v2.3.1 shipped on 2024-05-02.", [("phone", "+44 20 7946 0958")]),
    ("p10.md", "Send the signed form to jane.doe@example.com by Friday.", [("email", "jane.doe@example.com")]),
    (
        "p11.md",
        "자세한 내용은 support-team@corp.example.co.kr로 보내 주세요.",
        [("email", "support-team@corp.example.co.kr")],
    ),
    ("p12.md", "Contact: ALEX+HR@Example.ORG for payroll questions.", [("email", "ALEX+HR@Example.ORG")]),
    ("p13.md", f"신청인 주민등록번호: {RRN1}", [("rrn", RRN1)]),
    ("p14.md", f"본인 확인 값 {RRN2.replace('-', '')} 를 입력했습니다.", [("rrn", RRN2.replace("-", ""))]),
    ("p15.md", f"외국인등록번호 {FRN} 으로 체류 신고를 마쳤습니다.", [("rrn", FRN)]),
    ("p16.md", f"주민번호 {NEW_RRN} (2021년 발급)", [("rrn", NEW_RRN)]),
    ("p17.md", f"관리 번호 {INTERNAL} 는 내부 코드입니다. 대표번호 1588-1234.", []),
    ("p18.md", "결제 카드 4111 1111 1111 1111 (유효기간 12/27)", [("card", "4111 1111 1111 1111")]),
    ("p19.md", "Card on file: 5555-5555-5555-4444.", [("card", "5555-5555-5555-4444")]),
    ("p20.md", "Amex 3782 822463 10005 was charged twice.", [("card", "3782 822463 10005")]),
    ("p21.md", "카드번호 6011111111111117 로 승인되었습니다.", [("card", "6011111111111117")]),
    ("p22.md", "테스트 번호 4111 1111 1111 1112 는 거절됐습니다. 주문번호 20240502123456.", []),
    (
        "p23.md",
        "환불은 국민은행 123456-78-901234 계좌로 입금합니다.",
        [("bank_account", "123456-78-901234")],
    ),
    (
        "p24.md",
        "Wire to account number 0123456789012 at Example Bank, or IBAN GB82 WEST 1234 5698 7654 32.",
        [("bank_account", "0123456789012"), ("bank_account", "GB82 WEST 1234 5698 7654 32")],
    ),
    ("p25.md", "# 입금 계좌\n\n110-234-567890\n", [("bank_account", "110-234-567890")]),
    ("p26.md", "여권번호 M12345678 (만료 2030-01-01)", [("passport", "M12345678")]),
    ("p27.md", "Passport No.: SC1234567, issued 2019.", [("passport", "SC1234567")]),
    (
        "p28.md",
        f"담당자: 이서연 / 010-8765-4321 / seoyeon.lee@example.com / 주민등록번호 {RRN3}",
        [("phone", "010-8765-4321"), ("email", "seoyeon.lee@example.com"), ("rrn", RRN3)],
    ),
]

# 상충 6개: 같은 사실을 두 문서가 다른 값으로 적은 쌍. c06은 문장을 바꿔 써서 규칙으로는 어려운 사례다.
CONFLICT_CASES: list[tuple[tuple[str, str], tuple[str, str]]] = [
    (
        ("c01a.md", "# 휴가\n연차 휴가는 입사 1년 후 15일이 주어집니다."),
        ("c01b.md", "# 휴가 안내\n연차 휴가는 입사 1년 후 20일이 주어집니다."),
    ),
    (
        ("c02a.md", "# Shipping\nStandard shipping takes 5 days after the order is confirmed."),
        ("c02b.md", "# Delivery\nStandard shipping takes 7 days after the order is confirmed."),
    ),
    (
        ("c03a.md", "# 회의실\n회의실 예약은 최대 3시간까지 가능합니다."),
        ("c03b.md", "# 회의실 규칙\n회의실 예약은 최대 2시간까지 가능합니다."),
    ),
    (
        ("c04a.md", "# 출장\n출장 숙박비 한도는 1박 120,000원입니다."),
        ("c04b.md", "# 출장비\n출장 숙박비 한도는 1박 150,000원입니다."),
    ),
    (
        ("c05a.md", "# Warranty\nThe warranty period for the device is 12 months from purchase."),
        ("c05b.md", "# Warranty terms\nThe warranty period for the device is 24 months from purchase."),
    ),
    (
        ("c06a.md", "# 환불\n환불은 구매 후 7일 이내에 신청해야 합니다."),
        ("c06b.md", "# 환불 절차\n구매 후 10일 이내라면 환불을 신청할 수 있습니다."),
    ),
]


def _pdf(pages: list[str | None]) -> bytes:
    """None인 쪽은 글자 층 없이 그림만 둔다(스캔 흉내)."""
    pdf = FPDF()
    for body in pages:
        pdf.add_page()
        if body is None:
            for y in range(20, 260, 12):
                pdf.rect(15, y, 170, 6, style="F")
        else:
            pdf.set_font("Helvetica", size=12)
            pdf.multi_cell(0, 8, body)
    return bytes(pdf.output())


# 빠진 자료 6개: (파일 이름, 내용, 기대 종류)
MISSING_CASES: list[tuple[str, bytes, str]] = [
    ("program.exe", b"MZ\x90\x00\x03", "file_rejected"),
    ("empty.txt", b"", "file_rejected"),
    ("broken.pdf", fx.pdf_corrupt(), "parse_failed"),
    ("scan.pdf", fx.pdf_scanned(), "no_text"),
    (
        "mixed.pdf",
        _pdf(["Travel policy. Lodging limit is 120,000 won per night for every employee on a trip.", None]),
        "ocr_pages",
    ),
    ("thin.pdf", _pdf(["- 1 -", "- 2 -", "- 3 -"]), "low_text"),
]
SPARSE = _pdf(["Scanned page 1 - header text only", "Scanned page 2 - header text only"])


def _measure(client: TestClient, app) -> tuple[dict[str, list[int]], list[str], int, dict]:
    """종류별 [찾음, 전체], 놓친 사례, 오탐 수, 보고서."""
    pid = new_project(client, "합성 사례")
    files = [(n, t.encode()) for n, t, _ in PII_CASES]
    files += [(n, t.encode()) for pair in CONFLICT_CASES for n, t in pair]
    files += [(n, data) for n, data, _ in MISSING_CASES]
    upload(client, app, pid, *files)
    data = risks(client, pid)
    assert not data["truncated"]
    items = data["items"]
    tally: dict[str, list[int]] = {}
    missed: list[str] = []
    matched: set[int] = set()

    def count(kind: str, ok: bool, label: str) -> None:
        tally.setdefault(kind, [0, 0])
        tally[kind][0] += ok
        tally[kind][1] += 1
        if not ok:
            missed.append(label)

    texts: dict[str, str] = {}
    for item in items:
        if item["category"] == "pii" and item["name"] not in texts:
            texts[item["name"]] = text_of(client, pid, item)
    sources = {d["name"]: d for d in client.get(f"/api/v1/projects/{pid}/sources").json()["data"]}
    for name, _, expected in PII_CASES:
        if name not in texts and expected:
            doc = sources[name]
            texts[name] = text_of(client, pid, {"document_id": doc["id"], "revision_id": doc["current_revision"]["id"]})
        for kind, raw in expected:
            at = texts[name].find(raw)
            assert at >= 0, (name, raw)
            hit = next(
                (
                    i
                    for i, x in enumerate(items)
                    if x["category"] == "pii"
                    and x["name"] == name
                    and x["kind"] == kind
                    and (x["char_start"], x["char_end"]) == (at, at + len(raw))
                ),
                None,
            )
            if hit is not None:
                matched.add(hit)
            count(kind, hit is not None, f"{name}:{kind}")
    for (a, _), (b, _) in CONFLICT_CASES:
        ok = any(x["category"] == "conflict" and {x["name"], x["other"]["name"]} == {a, b} for x in items)
        count("conflict", ok, f"{a}↔{b}")
    # 빠진 자료는 그 파일을 빠진 자료 위험으로 알렸는지로 센다. 표시한 종류와 다르게 알린 것은 따로 적는다.
    other_kind: list[str] = []
    for name, _, kind in MISSING_CASES:
        kinds = {x["kind"] for x in items if x["category"] == "missing" and x["name"] == name}
        count("missing", bool(kinds), name)
        if kinds and kind not in kinds:
            other_kind.append(f"{name}:{kind}→{'/'.join(sorted(kinds))}")
    false_pii = sum(1 for i, x in enumerate(items) if x["category"] == "pii" and i not in matched)
    return tally, missed + other_kind, false_pii, data


def test_synthetic_recall_per_kind(client: TestClient, app, capsys):
    """SYNTHETIC 40개 사례(개인정보 28·상충 6·빠진 자료 6)의 종류별 recall. 실제 인수 근거가 아니다."""
    assert len(PII_CASES) + len(CONFLICT_CASES) + len(MISSING_CASES) == 40
    tally, missed, false_pii, data = _measure(client, app)
    found, total = sum(v[0] for v in tally.values()), sum(v[1] for v in tally.values())
    with capsys.disabled():
        print("\n[A07 SYNTHETIC recall]", {k: f"{v[0]}/{v[1]}" for k, v in sorted(tally.items())})
        print(f"[A07 SYNTHETIC] 전체 {found}/{total} = {found / total:.3f}, 놓침 {missed}, 개인정보 오탐 {false_pii}")
    assert data["recall_measured"] is False and data["external_calls"] == 0
    # 측정값을 그대로 고정한다. 탐지기를 바꿔 값이 달라지면 이 표와 rag-v6/STATE.md를 함께 고친다.
    assert {k: tuple(v) for k, v in tally.items()} == MEASURED
    assert missed == MISSED
    assert false_pii == FALSE_PII


# 2026-12-29 첫 측정(사례를 쓴 뒤 탐지기를 돌려 그대로 적었다). 전체 37/41 = 90.2%, 심각(high) 누락 1건.
# - p25: 계좌 낱말이 다른 줄(제목)에만 있어 같은 줄만 보는 규칙이 놓친다.
# - c01·c04: 한 문장에 값이 둘이고(1년·15일, 1박·120,000원) 달라진 값이 첫 값이 아니다. P4-01 상충 규칙은
#   첫 값만 빼고 문장을 비교한다. 상충 규칙은 질문 설계·자동 평가도 함께 쓰므로 이 단위에서는 바꾸지 않았다.
# - c06: 같은 내용을 다른 문장으로 썼다. 글자 규칙으로는 찾지 못한다.
MEASURED: dict[str, tuple[int, int]] = {
    "phone": (10, 10),
    "email": (4, 4),
    "rrn": (5, 5),
    "card": (4, 4),
    "bank_account": (3, 4),
    "passport": (2, 2),
    "conflict": (3, 6),
    "missing": (6, 6),
}
# - thin.pdf: 쪽마다 글자가 20자 미만이라 파서가 'OCR 필요 쪽'으로 이미 표시해, 표시한 종류(low_text)와 다른
#   ocr_pages로 알렸다. 빠진 자료 위험으로는 찾았으므로 recall에는 넣고, 종류 차이는 여기 남긴다.
MISSED = [
    "p25.md:bank_account",
    "c01a.md↔c01b.md",
    "c04a.md↔c04b.md",
    "c06a.md↔c06b.md",
    "thin.pdf:low_text→ocr_pages",
]
FALSE_PII = 0


# ------------------------------------------------ 규칙 단위 시험


def test_checksum_invalid_numbers_are_not_flagged():
    assert [h.kind for h in pii_scan.scan(f"본인 확인 값 {RRN2}")] == ["rrn"]
    assert pii_scan.scan(f"관리 번호 {broken(RRN2)} 입니다") == []
    # '주민등록번호'라고 적혀 있으면 검증 숫자가 틀려도(2020-10 이후 번호) 세되, 검사하지 않았다고 표시한다.
    (labeled,) = pii_scan.scan(f"주민등록번호 {broken(RRN2)}")
    assert labeled.kind == "rrn" and labeled.checked is False
    assert [h.kind for h in pii_scan.scan("카드 4111 1111 1111 1111")] == ["card"]
    assert pii_scan.scan("카드 4111 1111 1111 1112") == []
    assert pii_scan.scan("주문번호 20240502123456, 시행일 2024-05-02, 대표번호 1588-1234") == []


def test_masked_preview_never_holds_the_value():
    cases = {
        "phone": "010-2345-6789",
        "email": "jane.doe@example.com",
        "rrn": RRN1,
        "card": "4111 1111 1111 1111",
        "bank_account": "123456-78-901234",
        "passport": "M12345678",
    }
    assert {k: pii_scan.mask(k, v) for k, v in cases.items()} == {
        "phone": "010-****-6789",
        "email": "j***@example.com",
        "rrn": "******-*******",
        "card": "**** **** **** 1111",
        "bank_account": "******-**-**1234",
        "passport": "*********",
    }


def test_api_masks_values_locates_spans_and_writes_nothing(client: TestClient, app, caplog):
    pid = new_project(client)
    body = f"# 신청서\n담당 연락처 010-2345-6789, 메일 jane.doe@example.com\n주민등록번호 {RRN1}\n카드 4111-1111-1111-1111\n"
    pdf = _pdf(
        ["Vacation policy. Employees get fifteen days of leave every year.", "Questions go to hr.desk@example.com"]
    )
    upload(client, app, pid, ("form.md", body.encode()), ("policy.pdf", pdf))
    with caplog.at_level(logging.DEBUG):
        r = client.get(f"/api/v1/projects/{pid}/sources:risks")
    assert r.status_code == 200
    raw = r.text
    values = ["010-2345-6789", "jane.doe@example.com", RRN1, "4111-1111-1111-1111", "hr.desk@example.com"]
    for v in values:
        digits = "".join(c for c in v if c.isdigit())
        assert v not in raw and (not digits or digits not in raw), v
        assert v not in caplog.text
    data = r.json()["data"]
    pii = [x for x in data["items"] if x["category"] == "pii"]
    assert sorted(x["kind"] for x in pii) == ["card", "email", "email", "phone", "rrn"]
    for x in pii:
        text = text_of(client, pid, x)
        assert text[x["char_start"] : x["char_end"]] in values
        assert x["preview"] == pii_scan.mask(x["kind"], text[x["char_start"] : x["char_end"]])
    pdf_hit = next(x for x in pii if x["name"] == "policy.pdf")
    assert pdf_hit["page"] == 2 and pdf_hit["preview"] == "h***@example.com"
    assert data["counts"]["pii"] == 5 and data["kinds"]["email"] == 2
    assert data["recall_measured"] is False and data["external_calls"] == 0
    # 다시 만들어도 같은 보고서이고, 파일 저장소에 아무것도 새로 쓰지 않는다(분석 캐시는 첫 호출에 이미 있다).
    store = Path(app.state.files.root)
    before = sorted((p, p.stat().st_mtime_ns) for p in store.rglob("*"))
    assert risks(client, pid) == data
    assert sorted((p, p.stat().st_mtime_ns) for p in store.rglob("*")) == before


def test_conflicts_come_from_the_analysis_and_quotes_are_masked(client: TestClient, app):
    pid = new_project(client)
    a = "# 안내\n상담 전화 010-2345-6789 운영 기간은 30일입니다.\n"
    b = "# 안내 개정\n상담 전화 010-2345-6789 운영 기간은 45일입니다.\n"
    upload(client, app, pid, ("a.md", a.encode()), ("b.md", b.encode()))
    analysis = client.get(f"/api/v1/projects/{pid}/source-analysis").json()["data"]
    data = risks(client, pid)
    (conflict,) = [x for x in data["items"] if x["category"] == "conflict"]
    assert len(analysis["conflicts"]) == data["counts"]["conflict"] == 1
    assert {conflict["value"], conflict["other"]["value"]} == {"30일", "45일"}
    assert "010-2345-6789" not in json.dumps(conflict, ensure_ascii=False)
    assert "010-****-6789" in conflict["preview"]
    text = text_of(client, pid, conflict)
    assert (
        "30일" in text[conflict["char_start"] : conflict["char_end"]]
        or "45일" in text[conflict["char_start"] : conflict["char_end"]]
    )


def test_missing_sources_are_reported_with_severity(client: TestClient, app):
    pid = new_project(client)
    files = [(n, d) for n, d, _ in MISSING_CASES]
    upload(client, app, pid, *files, ("sparse.pdf", SPARSE), ("ok.md", "# 규정\n연차는 15일입니다.\n".encode()))
    data = risks(client, pid)
    found: dict[str, list[dict]] = {}
    for x in data["items"]:
        if x["category"] == "missing":
            found.setdefault(x["name"], []).append(x)
    assert {n: [x["kind"] for x in v] for n, v in found.items()} == {
        "program.exe": ["file_rejected"],
        "empty.txt": ["file_rejected"],
        "broken.pdf": ["parse_failed"],
        "scan.pdf": ["no_text"],
        "mixed.pdf": ["ocr_pages"],
        "thin.pdf": ["ocr_pages"],  # 20자 미만 쪽은 파서가 OCR 필요로 표시한다
        "sparse.pdf": ["low_text"],
    }
    (mixed,), (sparse,) = found["mixed.pdf"], found["sparse.pdf"]
    assert mixed["pages"] == [2] and mixed["page"] == 2 and mixed["severity"] == "high"
    assert sparse["pages"] == [1, 2] and sparse["severity"] == "medium" and sparse["chars_per_page"] < 50
    assert found["broken.pdf"][0]["error_code"] == "PDF_CORRUPT" and found["empty.txt"][0]["error_code"] == "FILE_EMPTY"
    assert found["program.exe"][0]["document_id"] is None and found["scan.pdf"][0]["revision_id"]
    assert data["severity"]["high"] == 6 and data["severity"]["medium"] == 1


def test_other_project_is_404_and_isolated(client: TestClient, app):
    pid = new_project(client)
    upload(client, app, pid, ("form.md", "연락처 010-2345-6789".encode()))
    other = new_project(client, "다른")
    assert risks(client, other)["counts"]["total"] == 0
    assert client.get("/api/v1/projects/prj_none/sources:risks").status_code == 404
