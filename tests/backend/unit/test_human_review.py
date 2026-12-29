"""P5-05: 블라인드 양식이 구성·순서·정답을 흘리지 않고, 실제 참여자와 지어낸 응답을 섞지 않는지 확인한다."""

from __future__ import annotations

import csv
import io
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from rag_studio.adapters.redact import redact
from rag_studio.application import blind_review
from rag_studio.errors import DomainError
from rag_studio.storage.models_data import CaseResultRow, EvalCaseRow, EvaluationRow, ResearchRunRow, RunRow

from .test_research import app, client, code, data, no_outside_network, setup, study  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import studio_human_review as tool  # noqa: E402  # pyright: ignore[reportMissingImports]

FIXTURE = json.loads(tool.FIXTURE.read_text(encoding="utf-8"))
SALT = "s" * 64


def table(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text.lstrip("\ufeff")), dialect="excel-tab"))


def refused(call: Any) -> str:
    with pytest.raises(DomainError) as e:
        call()
    return e.value.code


# ---------------------------------------------------------------- 공개 fixture


def test_fixture_is_public_and_has_no_personal_data():
    text = tool.FIXTURE.read_text(encoding="utf-8")
    assert redact(text)[1] == {} and not re.search(r"[A-Z]:[\\/]|/Users/|prj_|eval_", text)
    assert "지어낸" in FIXTURE["source"] and FIXTURE["license"] and "실제 실행" in FIXTURE["answers_are"]
    assert len(FIXTURE["cases"]) == 20 and len(tool.items_of(FIXTURE)) > 20
    assert all(set(c["answers"]) == set(FIXTURE["systems"]) for c in FIXTURE["cases"])


# ---------------------------------------------------------------- 블라인드


def test_form_reveals_no_system_order_or_answer_key():
    items = tool.items_of(FIXTURE)
    forms = {c: blind_review.tasks(items, SALT, c) for c in blind_review.rater_codes("study", 4)}
    key = blind_review.key(items, SALT)
    orders = [[r["INPUT:task_id"] for r in rows] for rows in forms.values()]
    assert all(sorted(o) == sorted(key) for o in orders) and len({tuple(o) for o in orders}) == 4
    source = list(dict.fromkeys(blind_review._token(SALT, x) for x in items))
    assert all(o != source for o in orders)  # 원래 문항 순서가 아니다
    for rater, rows in forms.items():
        for text in (
            blind_review.tsv(rows, rater),
            *(blind_review.page(rows, rater, "study", lang) for lang in ("ko", "en")),
        ):
            for hint in ("baseline", "candidate", "bm25", "extractive", "GOLDEN", "HINT", "answerable", SALT):
                assert hint not in text
            assert not re.search(r"\bq\d\d\b", text)
    assert set(table(blind_review.tsv(forms["P-01"], "P-01"))[0]) == set(blind_review.FORM_COLUMNS)


def test_order_does_not_follow_the_system():
    """어느 구성의 답이 먼저 나오는지가 한쪽으로 쏠리지 않는다."""
    items = [blind_review.Item(s, str(i), f"질문 {i}", f"답 {s} {i}", "") for i in range(200) for s in ("a", "b")]
    key = blind_review.key(items, SALT)
    first = {}
    for r in blind_review.tasks(items, SALT, "P-01"):
        system, case = key[r["INPUT:task_id"]][0]
        first.setdefault(case, system)
    assert 70 <= list(first.values()).count("a") <= 130


def test_identical_answers_are_asked_once_and_count_for_both():
    same = [blind_review.Item(s, "c1", "질문", "같은 답", "근거") for s in ("a", "b")]
    key = blind_review.key(same, SALT)
    assert list(key.values()) == [[["a", "c1"], ["b", "c1"]]]
    got = blind_review.score(key, {"P-01": dict.fromkeys(key, 1.0)}, 1, ("a", "b"))
    assert [(x["rated"], x["mean"]) for x in got["systems"]] == [(1, 1.0), (1, 1.0)] and got["responses"] == 1


def test_form_escapes_text_and_cannot_connect():
    rows = blind_review.tasks([blind_review.Item("a", "1", "<script>x</script>", "</fieldset>", "")], SALT, "P-01")
    page = blind_review.page(rows, "P-01", "study", "ko")
    assert "<script>x" not in page and "&lt;/fieldset&gt;" in page and "default-src 'none'" in page
    assert not re.search(r"https?://|fetch\(|XMLHttpRequest|sendBeacon", page)


# ---------------------------------------------------------------- 계산


def test_agreement_matches_values_worked_out_by_hand():
    got = blind_review._agreement([[1, 1], [0, 0], [1, 0], [1]])
    assert got["tasks"] == 3 and got["exact"] == pytest.approx(2 / 3)
    # 값 1,1,0,0,1,0: 관측 불일치 2/6, 우연 불일치 18/30 → 1 - 0.3333/0.6
    assert got["alpha"] == pytest.approx(1 - (2 / 6) / (18 / 30))
    assert blind_review._agreement([[1, 1], [1, 1]]) == {"tasks": 2, "exact": 1.0, "alpha": None}
    assert blind_review._agreement([[1], [0]]) == {"tasks": 0, "exact": None, "alpha": None}


def test_missing_answers_are_counted_not_scored_zero():
    key = {t: [["a", t]] for t in "xyz"}
    got = blind_review.score(key, {"P-01": {"x": 1.0, "y": 0.5}, "P-02": {"x": 1.0}}, 3, ("a",))
    assert (got["raters"], got["absent_raters"], got["responses"], got["missing"]) == (2, 1, 3, 3)
    assert (got["single_rated"], got["unrated"]) == (1, 1)
    assert got["systems"][0] == {"system": "a", "answers": 3, "rated": 2, "mean": 0.75}


def test_no_responses_means_zero_people_and_no_score(capsys):
    assert tool.main(["score"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["real_participants"] == 0 and got["status"] == "NOT_MEASURED"
    assert all(x["mean"] is None for x in got["study"]["systems"]) and got["study"]["agreement"]["alpha"] is None


def test_script_keeps_the_key_apart_and_never_counts_a_rehearsal_as_people(tmp_path, capsys):
    out = tmp_path / "review"
    assert tool.main(["forms", "--kind", "rehearsal", "--raters", "2", "--out", str(out)]) == 0
    key_text = (out / "key/answer-key.json").read_text(encoding="utf-8")
    key = json.loads(key_text)
    assert not list((out / "forms").rglob("*key*")) and "baseline" in key_text
    files = []
    for n, rater in enumerate(key["raters"]):
        path = out / "forms" / rater / f"{rater}.tsv"
        rows = table(path.read_text(encoding="utf-8"))
        said = {r["INPUT:task_id"]: ("맞음", "틀림")[(i + n) % 2] for i, r in enumerate(rows[1:])}
        path.write_text(blind_review.tsv(rows, rater, said), encoding="utf-8")
        files.append(str(path))
    capsys.readouterr()
    assert tool.main(["score", "--key", str(out / "key/answer-key.json"), *files]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["real_participants"] == 0 and got["status"] == "NOT_MEASURED" and got["study"]["responses"] == 0
    assert got["rehearsal"]["raters"] == 2 and got["rehearsal"]["missing"] == 2
    with pytest.raises(SystemExit):
        tool.main(["forms", "--kind", "study", "--out", str(out)])  # 나눠 준 양식의 열쇠를 덮어쓰지 않는다


def test_bad_or_mixed_files_change_nothing():
    items = tool.items_of(FIXTURE)
    keys = {"study": blind_review.key(items, "1" * 64), "rehearsal": blind_review.key(items, "2" * 64)}
    codes = {k: blind_review.rater_codes(k, 2) for k in keys}
    head = "INPUT:task_id\tOUTPUT:verdict\tASSIGNMENT:worker_id\n"
    real, test = next(iter(keys["study"])), next(iter(keys["rehearsal"]))

    def read(body: str) -> str:
        return refused(lambda: blind_review.read(head + body, keys, codes))

    assert refused(lambda: blind_review.read("a\tb\n1\t2\n", keys, codes)) == "REVIEW_FORMAT"
    assert read("zz\tcorrect\tP-01\n") == "REVIEW_UNKNOWN_TASK"
    assert read(f"{real}\tcorrect\tTEST-01\n") == "REVIEW_RATER_UNKNOWN"
    assert read(f"{test}\tcorrect\tP-01\n") == "REVIEW_RATER_UNKNOWN"
    assert read(f"{real}\tcorrect\tP-01\n{test}\tcorrect\tTEST-01\n") == "REVIEW_KIND_MIXED"
    assert read(f"{real}\t좋음\tP-01\n") == "REVIEW_FORMAT"
    assert read(f"{real}\t\tP-01\n") == "REVIEW_EMPTY"
    assert read(f"{real}\tcorrect\tP-01\n{real}\twrong\tP-01\n") == "REVIEW_CONFLICT"


# ---------------------------------------------------------------- 앱: 연구 화면에서


@pytest.fixture
def reviewed(client, app):  # noqa: F811
    x = setup(client, app, answer={"id": "ans", "type": "answer.extractive", "params": {}})
    run = study(client, app, x, mode="answer", limits={"max_rounds": 1, "max_evaluations": 6})
    with app.state.db.session() as s:
        row = s.get(ResearchRunRow, run["id"])
        if not row.state.get("recommended_version_id"):  # 추천이 없으면 가장 앞의 후보를 견준다
            other = next(c for c in run["rounds"][0]["candidates"] if c["outcome"] != "baseline")
            row.state = {**row.state, "current_version_id": other["version_id"]}
    return {**x, "run": run, "url": f"{x['base']}/research/{run['id']}/human-review"}


def test_forms_from_a_study_are_blind_and_imports_stay_apart(client, app, reviewed):  # noqa: F811
    url = reviewed["url"]
    first = data(client.get(url))
    assert first["available"] and first["study"]["raters"] == 0 and first["study"]["systems"][0]["mean"] is None
    for kind, n in (("study", 2), ("rehearsal", 1)):
        made = data(client.post(f"{url}:create", json={"kind": kind, "raters": n}))
    assert made["study"]["forms"] == ["P-01", "P-02"] and made["rehearsal"]["forms"] == ["TEST-01"]
    got = client.get(f"{url}/forms/P-01?fmt=tsv")
    assert got.headers["content-disposition"].startswith("attachment")
    page = client.get(f"{url}/forms/P-01?lang=en")
    assert page.headers["content-disposition"].startswith("attachment") and "Answer review" in page.text
    with app.state.db.session() as s:
        secret = [
            x for m in (CaseResultRow, EvalCaseRow, EvaluationRow, RunRow) for x in s.scalars(m.__table__.select())
        ]
        run = s.get(ResearchRunRow, reviewed["run"]["id"])
        salts = [x["salt"] for x in run.state["human_review"].values()]
    labels = [c["label"] for r in reviewed["run"]["rounds"] for c in r["candidates"]]
    for text in (got.text, page.text):
        for hint in ("baseline", "candidate", *secret, *salts, *labels, reviewed["pid"], reviewed["run"]["id"]):
            assert hint not in text

    rows = table(got.text)
    key = data(client.get(f"{url}/key?kind=study"))
    assert set(key["key"]) == {r["INPUT:task_id"] for r in rows} and key["do_not_share_with_raters"]

    def file(rater: str, said: str, drop: int = 0) -> str:
        mine = table(client.get(f"{url}/forms/{rater}?fmt=tsv").text)
        return blind_review.tsv(mine, rater, {r["INPUT:task_id"]: said for r in mine[drop:]})

    fake = data(client.post(f"{url}:import", json={"text": file("TEST-01", "맞음")}))
    assert fake["imported"]["kind"] == "rehearsal" and fake["rehearsal"]["raters"] == 1
    assert fake["study"]["raters"] == 0 and fake["study"]["systems"][0]["mean"] is None
    assert code(client.post(f"{url}:import", json={"text": file("P-01", "맞음")})) == "REVIEW_PEOPLE_CONFIRM"
    people = {"confirm_people": True}
    data(client.post(f"{url}:import", json={"text": file("P-01", "맞음", drop=1), **people}))
    out = data(client.post(f"{url}:import", json={"text": file("P-01", "맞음", drop=1), **people}))
    assert (out["study"]["raters"], out["study"]["missing"], out["study"]["absent_raters"]) == (1, 1, 1)
    assert out["study"]["agreement"]["exact"] is None and out["study"]["systems"][0]["mean"] == 1.0
    assert out["rehearsal"]["raters"] == 1
    assert code(client.post(f"{url}:create", json={"kind": "study", "raters": 3})) == "REVIEW_STARTED"
    assert client.get(f"{url}/forms/P-09").status_code == 404


def test_review_survives_backup_and_changed_answers_are_noticed(client, app, reviewed):  # noqa: F811
    url = reviewed["url"]
    data(client.post(f"{url}:create", json={"kind": "study", "raters": 1}))
    raw = client.post(f"{reviewed['base']}:export-project").content
    new = data(client.post("/api/v1/projects:import", files={"file": ("p.rsproj", raw)}))["project_id"]
    rid = data(client.get(f"/api/v1/projects/{new}/research"))[0]["id"]
    copied = client.get(f"/api/v1/projects/{new}/research/{rid}/human-review/forms/P-01?fmt=tsv")
    assert copied.text == client.get(f"{url}/forms/P-01?fmt=tsv").text
    with app.state.db.session() as s:
        ev = s.get(ResearchRunRow, reviewed["run"]["id"]).state["human_review"]["study"]["evaluations"]["baseline"]
        for row in s.query(CaseResultRow).filter_by(evaluation_id=ev):
            row.answer_status = "abstained"
    assert code(client.get(f"{url}/forms/P-01")) == "REVIEW_CHANGED"


def test_search_only_study_cannot_be_reviewed(client, app):  # noqa: F811
    x = setup(client, app)
    url = f"{x['base']}/research/{study(client, app, x)['id']}/human-review"
    got = data(client.get(url))
    assert not got["available"] and got["reason"] == "RETRIEVAL_ONLY" and got["study"]["raters"] == 0
    assert code(client.post(f"{url}:create", json={"kind": "study"})) == "REVIEW_NOT_READY"
