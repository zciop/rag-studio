"""P4-01 자료 자동 분석: 입력 수가 맞고, 특성과 어긋남을 모델 없이 찾는다."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.runtime import material_profile as mp
from rag_studio.settings import Settings


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def new_project(client: TestClient) -> str:
    return client.post("/api/v1/projects", json={"name": "분석"}).json()["data"]["id"]


def upload(client: TestClient, app, pid: str, *files: tuple[str, bytes]) -> list[str]:
    r = client.post(f"/api/v1/projects/{pid}/sources", files=[("files", f) for f in files])
    assert r.is_success, r.text
    jobs.run_pending(app.state.db, app.state.files)
    return [x["status"] for x in r.json()["data"]["results"]]


def analysis(client: TestClient, pid: str) -> dict:
    r = client.get(f"/api/v1/projects/{pid}/source-analysis")
    assert r.is_success, r.text
    data = r.json()["data"]
    n = data["inputs"]
    assert n["total"] == n["included"] + n["pending"] + n["excluded"] == sum(n["by_state"].values())
    return data


RULE_A = "# 환불 규정\n시행일 2025-03-01\n구매 후 환불 기간은 7일입니다. 문의는 고객센터에서 받습니다.\n".encode()
RULE_B = "# 환불 안내\n시행일 2026-01-01\n구매 후 환불 기간은 14일입니다. 매장에서 접수할 수 있습니다.\n".encode()


def test_every_uploaded_file_is_counted_once(client: TestClient, app):
    pid = new_project(client)
    assert analysis(client, pid)["next"] == "upload"
    got = upload(client, app, pid, ("a.md", RULE_A), ("copy.md", RULE_A), ("bad.exe", b"MZ\x00\x01"), ("b.md", RULE_B))
    assert got == ["accepted", "duplicate", "rejected", "accepted"]
    data = analysis(client, pid)
    assert data["inputs"]["total"] == 4
    assert data["inputs"]["by_state"] == {"duplicate": 1, "read": 2, "rejected": 1}
    assert {x["name"]: x["retry"] for x in data["excluded"]} == {"copy.md": False, "bad.exe": True}
    assert data["next"] == "goal"


def test_retry_replaces_the_rejected_row_and_keeps_read_files(client: TestClient, app):
    pid = new_project(client)
    upload(client, app, pid, ("a.md", RULE_A), ("b.pdf", b"not a pdf"))
    before = analysis(client, pid)
    assert before["inputs"]["included"] == 1 and before["inputs"]["excluded"] == 1
    upload(client, app, pid, ("b.pdf", b"still not a pdf"))
    assert analysis(client, pid)["inputs"]["total"] == 2
    # 같은 이름의 새 내용은 앞 파일을 바꾼 것으로 센다
    upload(client, app, pid, ("a.md", RULE_B))
    data = analysis(client, pid)
    assert data["inputs"]["by_state"]["replaced"] == 1 and data["inputs"]["included"] == 1


def test_no_readable_file_leads_to_recovery(client: TestClient, app):
    pid = new_project(client)
    upload(client, app, pid, ("bad.pdf", b"nope"))
    data = analysis(client, pid)
    assert data["next"] == "recover" and data["inputs"]["included"] == 0


def test_conflict_and_language_and_date(client: TestClient, app):
    pid = new_project(client)
    english = b"# Shipping guide\nEffective 2024-05-02\nStandard delivery takes 5 days after the order is confirmed.\n"
    upload(client, app, pid, ("a.md", RULE_A), ("b.md", RULE_B), ("c.md", english))
    data = analysis(client, pid)
    assert data["summary"]["languages"] == {"ko": 2, "en": 1}
    (found,) = data["conflicts"]
    assert sorted(found["names"]) == ["a.md", "b.md"]
    assert {found["examples"][0][x]["value"] for x in "ab"} == {"7일", "14일"}
    assert {d["name"]: d["dated"] for d in data["documents"]} == {
        "a.md": "2025-03-01",
        "b.md": "2026-01-01",
        "c.md": "2024-05-02",
    }
    assert data["external_calls"] == 0


def test_other_project_is_not_visible(client: TestClient, app):
    pid = new_project(client)
    upload(client, app, pid, ("a.md", RULE_A))
    other = new_project(client)
    assert analysis(client, other)["inputs"]["total"] == 0
    assert client.get("/api/v1/projects/prj_none/source-analysis").status_code == 404


def test_numbered_sites_are_not_conflicts():
    def doc(n: int, value: str) -> dict:
        text = f"# 제{n}물류센터 점검\n냉각기 점검 주기는 {value}입니다."
        return mp.profile(f"{n}.md", text, [])

    assert mp.conflicts({"x": doc(412, "30일"), "y": doc(415, "45일")}) == []


def test_newer_version_is_named_only_inside_a_similar_group(client: TestClient, app):
    pid = new_project(client)
    body = "".join(f"제{i}조 이용자는 시설 {i}번 구역을 신청한 뒤 사용할 수 있습니다.\n" for i in range(1, 60))
    old = f"# 이용 규정\n시행일 2024-01-01\n{body}".encode()
    new = f"# 이용 규정\n시행일 2026-01-01\n{body}".encode()
    upload(client, app, pid, ("old.md", old), ("new.md", new), ("z.md", RULE_A))
    data = analysis(client, pid)
    assert {d["name"]: d["newer"] for d in data["documents"]} == {"old.md": "new.md", "new.md": None, "z.md": None}
    assert data["summary"]["similar_groups"] == 1 and data["summary"]["independent_groups"] == 2


def test_domains_are_counted_and_unclear_files_stay_unknown(client: TestClient, app):
    pid = new_project(client)
    money = "3분기 매출은 120억원, 영업이익은 14억원이다. 부채는 줄었고 배당은 주주총회에서 정한다.\n".encode()
    upload(client, app, pid, ("분기 보고.md", money), ("캠핑.md", "캠핑 정원은 12명입니다.\n".encode()))
    data = analysis(client, pid)
    assert data["summary"]["domains"] == {"finance": 1, "unknown": 1}
    docs = {d["name"]: d for d in data["documents"]}
    assert docs["분기 보고.md"]["domain"] == "finance" and len(docs["분기 보고.md"]["domain_evidence"]) == 3
    assert docs["캠핑.md"]["domain"] == "unknown" and docs["캠핑.md"]["domain_evidence"] == []
