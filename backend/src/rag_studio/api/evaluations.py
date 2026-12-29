"""/api/v1/projects/{pid}/evaluations (P12·P13·P14)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from ..application import (
    context_budget,
    eval_result,
    evaluator_reliability,
    failure_case,
    failure_fix,
    generalization,
    impact,
    improvement_cycle,
    language_breakdown,
    learning,
    rubric_scoring,
)
from ..application import evaluations as svc
from ..application.projects import get_project
from ..errors import DomainError
from ..storage.files import FileStore
from .deps import JsonBody, db_session, file_store

router = APIRouter(prefix="/api/v1", tags=["evaluations"])
DB = Annotated[Session, Depends(db_session, scope="function")]
FS = Annotated[FileStore | None, Depends(file_store)]


def need_files(fs: FileStore | None) -> FileStore:
    if fs is None:
        raise DomainError("STORAGE_NOT_CONFIGURED", "파일 저장소가 연결되지 않았어요", status_code=503)
    return fs


@router.get("/evaluation-metrics")
def metric_catalog() -> dict[str, Any]:
    return {"data": svc.METRIC_CATALOG}


@router.post("/projects/{pid}/evaluations:preflight")
def preflight(pid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    get_project(s, pid)
    pf = svc.preflight(s, pid, body)
    return {"data": {k: v for k, v in pf.items() if k not in ("case_ids", "conversation", "case_input_hashes")}}


@router.post("/projects/{pid}/evaluations", status_code=202)
def create(pid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    get_project(s, pid)
    ev, job_id = svc.create(s, pid, body)
    return {"data": {"evaluation_id": ev.id, "job_id": job_id}}


@router.get("/projects/{pid}/evaluations")
def list_evaluations(pid: str, s: DB) -> dict[str, Any]:
    get_project(s, pid)
    return {"data": svc.list_evaluations(s, pid)}


@router.get("/projects/{pid}/evaluations/{eid}")
def get_evaluation(pid: str, eid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.summary(s, svc.get_evaluation(s, pid, eid))}


@router.get("/projects/{pid}/evaluations:compare")
def compare_evaluations(pid: str, s: DB, a: str, b: str, format: str = "json") -> Any:
    """A/B 비교 카드(Shareable Eval Card). format=md는 GitHub PR 코멘트용 Markdown."""
    get_project(s, pid)
    result = eval_result.compare(s, pid, a, b)
    if format == "md":
        return PlainTextResponse(result["markdown"], media_type="text/markdown; charset=utf-8")
    if format != "json":
        raise DomainError("VALIDATION_ERROR", "format은 json 또는 md만 지원해요", status_code=422)
    return {"data": result}


@router.get("/projects/{pid}/evaluations/{eid}/easy-result")
def easy_result(pid: str, eid: str, s: DB) -> dict[str, Any]:
    """19 쉬운 결과: 맞힌 수, 틀린 답, 바로 앞 평가와의 차이와 불확실성."""
    get_project(s, pid)
    return {"data": eval_result.easy_result(s, pid, eid)}


@router.get("/projects/{pid}/evaluations/{eid}/breakdown")
def breakdown(pid: str, eid: str, s: DB, fs: FS, by: str = "type") -> dict[str, Any]:
    """by=type: 질문 유형별. by=language: 질문 언어 → 정답 근거 언어 방향별(감지한 언어, 번역·외부 호출 없음)."""
    if by == "language":
        return {"data": language_breakdown.breakdown(s, need_files(fs), svc.get_evaluation(s, pid, eid))}
    if by != "type":
        raise DomainError("VALIDATION_ERROR", "by=type 또는 by=language만 지원해요", status_code=422)
    return {"data": svc.breakdown(s, svc.get_evaluation(s, pid, eid))}


@router.get("/projects/{pid}/evaluations/{eid}/cases")
def cases(pid: str, eid: str, s: DB, cause: str | None = None, failed_only: bool = False) -> dict[str, Any]:
    ev = svc.get_evaluation(s, pid, eid)
    rows = svc.results_of(s, ev.id)
    if failed_only:
        rows = [r for r in rows if (r.confirmed_cause or r.cause)]
    if cause:
        rows = [r for r in rows if (r.confirmed_cause or r.cause) == cause]
    return {"data": [svc.case_result_out(r) for r in rows]}


@router.get("/projects/{pid}/evaluations/{eid}/cases/{crid}")
def case_detail(pid: str, eid: str, crid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.case_detail(s, pid, eid, crid)}


@router.get("/projects/{pid}/evaluations/{eid}/cases/{crid}/analysis")
def case_analysis(pid: str, eid: str, crid: str, s: DB, fs: FS) -> dict[str, Any]:
    """17 실패 분석: 관찰 사실, 원인 가설, 실험으로 확인한 결과를 나눠 돌려준다."""
    get_project(s, pid)
    return {"data": failure_case.analysis(s, fs, pid, eid, crid)}


@router.post("/projects/{pid}/evaluations/{eid}/cases/{crid}:reproduce")
def case_reproduce(pid: str, eid: str, crid: str, s: DB, fs: FS) -> dict[str, Any]:
    """같은 버전과 스냅샷으로 한 번 더 실행한다. 유료 모델이 필요하면 실행하지 않는다."""
    get_project(s, pid)
    return {"data": failure_case.reproduce(s, need_files(fs), pid, eid, crid)}


@router.post("/projects/{pid}/evaluations/{eid}/cases/{crid}:experiment", status_code=202)
def case_experiment(pid: str, eid: str, crid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    """가설 하나를 확인하는 실험. TEST 분할에서는 막는다."""
    get_project(s, pid)
    return {"data": failure_case.experiment(s, pid, eid, crid, body)}


@router.get("/projects/{pid}/evaluations/{eid}/failure-breakdown")
def failure_breakdown(pid: str, eid: str, s: DB, fs: FS) -> dict[str, Any]:
    """문항별 맞음·틀림·보류와 첫 번째 원인 가설."""
    get_project(s, pid)
    return {"data": failure_case.breakdown(s, fs, pid, eid)}


@router.post("/projects/{pid}/evaluations/{eid}/cases/{crid}/diagnosis")
def diagnosis(pid: str, eid: str, crid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    return {"data": svc.case_result_out(svc.set_diagnosis(s, pid, eid, crid, body))}


@router.get("/projects/{pid}/evaluations:generalization")
def generalization_report(pid: str, s: DB, dev: str, test: str) -> dict[str, Any]:
    """같은 구성의 dev 평가와 잠근 test 평가의 지표 차이(과적합 의심 경고). 적용 관문은 바꾸지 않는다."""
    return {"data": generalization.report(s, pid, dev, test)}


@router.get("/projects/{pid}/evaluations/{eid}/evaluator-reliability")
def evaluator_reliability_report(pid: str, eid: str, s: DB, source: str = "human") -> dict[str, Any]:
    """자동 채점과 사람 판정의 일치도(일치율·Cohen kappa·잘못 받아들임·잘못 거절). 짝이 없으면 미측정."""
    if source not in ("human", "crowd"):
        raise DomainError("VALIDATION_ERROR", "source는 human 또는 crowd예요", status_code=422)
    return {"data": evaluator_reliability.evaluate(s, pid, eid, source)}


@router.get("/projects/{pid}/evaluations/{eid}/context-budget")
def context_budget_report(pid: str, eid: str, s: DB, keep: float | None = None) -> dict[str, Any]:
    """줄인 문맥(겹침 제거·글자 예산)에서도 정답 근거가 남는지. 답변 품질은 재지 않는다(NOT_MEASURED)."""
    return {"data": context_budget.report(s, pid, eid, keep)}


@router.get("/projects/{pid}/evaluations/{eid}/impact")
def impact_report(pid: str, eid: str, s: DB, manual_minutes: float | None = None) -> dict[str, Any]:
    """실측 실행 시간과 사용자가 적은 수작업 시간 비교. 아낀 시간은 추정으로만 표시한다."""
    return {"data": impact.report(s, pid, eid, manual_minutes)}


@router.put("/projects/{pid}/evaluations/{eid}/cases/{crid}/human-score")
def human_score(pid: str, eid: str, crid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    return {"data": svc.case_result_out(svc.set_human_score(s, pid, eid, crid, body))}


@router.get("/projects/{pid}/evaluations/{eid}/failure-diagnosis")
def failure_diagnosis(pid: str, eid: str, s: DB) -> dict[str, Any]:
    """실패 4태그 진단·원클릭 수정 프리셋 diff·자동 적용 가능성(외부 호출 없음)."""
    get_project(s, pid)
    return {"data": failure_fix.diagnosis(s, pid, eid)}


@router.post("/projects/{pid}/evaluations/{eid}/failure-fix", status_code=202)
def failure_fix_rerun(pid: str, eid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    """승인한 diff를 새 파이프라인 버전에 적용해 같은 질문셋으로 재실행 Job을 제출한다."""
    get_project(s, pid)
    return {"data": failure_fix.rerun(s, pid, eid, body)}


@router.post("/projects/{pid}/evaluations/{eid}/table-recovery")
def table_recovery(pid: str, eid: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
    """표 깨짐 문항의 엑셀을 로컬에서 다시 읽는다. confirmed가 true일 때만 새 자료 버전을 만든다."""
    get_project(s, pid)
    if fs is None:
        raise DomainError("STORAGE_NOT_CONFIGURED", "파일 저장소가 연결되지 않았어요", status_code=503)
    return {"data": failure_fix.table_recovery(s, fs, pid, eid, confirmed=body.get("confirmed") is True)}


@router.get("/projects/{pid}/evaluations/{eid}/failure-receipt")
def failure_receipt(pid: str, eid: str, s: DB, after: str) -> dict[str, Any]:
    """Before/After 영수증: 같은 질문셋 재실행 결과 비교."""
    get_project(s, pid)
    return {"data": failure_fix.receipt(s, pid, eid, after)}


@router.get("/projects/{pid}/evaluations/{eid}/report.md", response_class=PlainTextResponse)
def report_md(pid: str, eid: str, s: DB) -> PlainTextResponse:
    md = svc.report_md(s, svc.get_evaluation(s, pid, eid))
    return PlainTextResponse(md, media_type="text/markdown; charset=utf-8")


@router.get("/projects/{pid}/evaluations/{eid}/cases.csv", response_class=PlainTextResponse)
def cases_csv(pid: str, eid: str, s: DB) -> PlainTextResponse:
    return PlainTextResponse(svc.cases_csv(s, svc.get_evaluation(s, pid, eid)), media_type="text/csv; charset=utf-8")


@router.post("/projects/{pid}/evaluations/{eid}/rubric-score")
def rubric_score(pid: str, eid: str, s: DB, body: rubric_scoring.RubricInput) -> dict[str, Any]:
    return {"data": rubric_scoring.score(s, pid, eid, body)}


@router.post("/projects/{pid}/evaluations/{eid}/composite-score")
def composite_score(pid: str, eid: str, s: DB, body: rubric_scoring.CompositeInput) -> dict[str, Any]:
    return {"data": rubric_scoring.composite(s, pid, eid, body)}


@router.get("/projects/{pid}/evaluations/{eid}/improvement")
def improvement_preview(pid: str, eid: str, s: DB, strategy: str = "parameter", max_cost: float = 0) -> dict[str, Any]:
    return {"data": learning.improvement_preview(s, pid, eid, strategy, max_cost)}


@router.post("/projects/{pid}/evaluations/{eid}/improvement", status_code=202)
def improvement_submit(pid: str, eid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    if body.get("confirmed") is not True:
        raise DomainError("CONFIRM_REQUIRED", "비교할 설정을 먼저 확인하세요", status_code=422)
    try:
        max_cost = float(body.get("max_cost", 0))
    except (ValueError, TypeError) as exc:
        raise DomainError("VALIDATION_ERROR", "총 예상 비용을 숫자로 입력하세요", status_code=422) from exc
    return {
        "data": learning.improvement_submit(
            s,
            pid,
            eid,
            str(body.get("plan_hash", "")),
            str(body.get("strategy", "parameter")),
            max_cost,
            body.get("confirm_paid") is True,
        )
    }


@router.post("/projects/{pid}/evaluations/{eid}/improvement-cycle", status_code=202)
def cycle_start(pid: str, eid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    if body.get("confirmed") is not True:
        raise DomainError("CONFIRM_REQUIRED", "반복 실행 한도를 승인하세요", status_code=422)
    try:
        p95 = float(body.get("max_p95_ms", 1000))
    except (ValueError, TypeError) as exc:
        raise DomainError("CYCLE_LIMIT_INVALID", "지연 상한은 숫자예요", status_code=422) from exc
    return {
        "data": improvement_cycle.start(s, pid, eid, body.get("max_rounds", 2), body.get("max_evaluations", 12), p95)
    }


@router.get("/projects/{pid}/evaluations/{eid}/improvement-cycle")
def cycle_latest(pid: str, eid: str, s: DB) -> dict[str, Any]:
    return {"data": improvement_cycle.latest(s, pid, eid)}


@router.post("/projects/{pid}/improvement-cycles/{root_id}:cancel")
def cycle_cancel(pid: str, root_id: str, s: DB) -> dict[str, Any]:
    return {"data": improvement_cycle.cancel(s, pid, root_id)}


@router.post("/projects/{pid}/improvement-cycles/{root_id}:resume")
def cycle_resume(pid: str, root_id: str, s: DB) -> dict[str, Any]:
    return {"data": improvement_cycle.resume(s, pid, root_id)}


@router.post("/projects/{pid}/improvement-cycles/{root_id}:adopt")
def cycle_adopt(pid: str, root_id: str, s: DB, body: JsonBody) -> dict[str, Any]:
    left, right = body.get("baseline_evaluation_id"), body.get("candidate_evaluation_id")
    if not isinstance(left, str) or not isinstance(right, str):
        raise DomainError("VALIDATION_ERROR", "기준·후보 평가를 선택하세요", status_code=422)
    return {"data": improvement_cycle.adopt(s, pid, root_id, left, right, body.get("confirmed") is True)}


@router.post("/projects/{pid}/improvement-cycles/{root_id}:rollback")
def cycle_rollback(pid: str, root_id: str, s: DB, body: JsonBody) -> dict[str, Any]:
    return {"data": improvement_cycle.rollback(s, pid, root_id, body.get("confirmed") is True)}
