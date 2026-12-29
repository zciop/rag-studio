"""P17 연결 테스트·HTTP 평가·JSONL 입력. 동일 MetricValue/Run/CaseResult 계약으로 리포트에 연결."""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import time
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..adapters.local_program import LocalProgram
from ..domain.schemas import AnswerStatus, ErrorBody, Locator, MetricStatus, MetricValue, Run, RunKind, RunStatus
from ..domain.step09 import ConnectionInput, ExternalEvaluationInput, ImportInput, ResponseMapping, TestConnectionInput
from ..errors import DomainError, NotFoundError
from ..runtime import answer_metrics, external
from ..runtime import metrics as M
from ..storage.models_data import (
    CaseResultRow,
    Document,
    DocumentRevision,
    EvalCaseRow,
    EvaluationRow,
    ExternalConnection,
    RunRow,
)
from . import consent, datasets, evaluations, final_test, jobs, settings_service, sources
from .projects import get_project

POLICY = {
    *consent.CODES,
    "EXTERNAL_BLOCKED",
    "EXTERNAL_CONFIRM",
    "EXTERNAL_URL",
    "SSRF_BLOCKED",
    "SSRF_REDIRECT",
    "EXTERNAL_DNS",
    "EXTERNAL_KEY",
    "EXTERNAL_AUTH",
    "EXTERNAL_ID_UNMAPPED",
    "PROGRAM_BLOCKED",
    "PROGRAM_START",
}
METRICS = [*M.RETRIEVAL_METRICS, "abstention_accuracy", "citation_validity", *answer_metrics.ANSWER_TEXT_METRICS]


def _error(code: str, message: str) -> DomainError:
    return DomainError(code, message, status_code=422)


def _security(s: Session, pid: str, cfg: ConnectionInput, transfer: bool, free: bool) -> tuple[list[str], str | None]:
    security = settings_service.get_section(s, "security")
    if cfg.kind == "program":
        if s.info.get("remote"):
            raise _error("REMOTE_LOCAL_REQUIRED", "내 PC 프로그램은 로컬에서만 실행해요")
        if security["local_programs"] != "ask":
            raise _error("PROGRAM_BLOCKED", "보안 설정에서 내 PC 프로그램 실행이 꺼져 있어요")
        if transfer is not True or free is not True:
            raise _error("EXTERNAL_CONFIRM", "이 프로그램을 실행한다는 점과 비용이 들지 않음을 확인하세요")
        return [], None
    if security["external_transfer"] != "ask":
        raise _error("EXTERNAL_BLOCKED", "보안 설정에서 외부 전송이 차단돼 있어요")
    consent.require_external(s, pid)
    if transfer is not True or free is not True:
        raise _error("EXTERNAL_CONFIRM", "질문 외부 전송과 무료 엔드포인트임을 확인하세요")
    hosts = security["url_allowlist"]
    external.endpoint(cfg.url, hosts)
    key = os.environ.get(cfg.api_key_env) if cfg.api_key_env else None
    if cfg.api_key_env and not key:
        raise _error("EXTERNAL_KEY", "연결 키 환경 변수가 설정되지 않았어요")
    return hosts, key


def get(s: Session, pid: str, cid: str) -> ExternalConnection:
    c = s.get(ExternalConnection, cid)
    if c is None or c.project_id != pid:
        raise NotFoundError("외부 연결")
    return c


def create(s: Session, pid: str, cfg: ConnectionInput) -> ExternalConnection:
    get_project(s, pid)
    if cfg.kind == "http":
        external.endpoint(cfg.url, settings_service.get_section(s, "security")["url_allowlist"])
    validate_mapping(s, pid, cfg.mapping)
    row = ExternalConnection(id=jobs.new_id("conn"), project_id=pid, config=cfg.model_dump(mode="json"))
    s.add(row)
    s.flush()
    return row


def out(c: ExternalConnection) -> dict[str, Any]:
    return {"id": c.id, "config": c.config, "capability": c.capability, "tested_at": c.tested_at}


def _at(raw: Any, path: str | None) -> Any:
    if path is None:
        return None
    node: Any = raw
    for part in path.split("."):
        if not part or not isinstance(node, dict) or part not in node:
            raise _error("EXTERNAL_MAPPING", f"응답 매핑 경로를 찾을 수 없어요: {path}")
        node = node[part]
    return node


def validate_locator(s: Session, pid: str, loc: Locator) -> None:
    rev = s.get(DocumentRevision, loc.revision_id)
    if (
        rev is None
        or rev.project_id != pid
        or rev.document_id != loc.document_id
        or rev.char_count is None
        or loc.char_end > rev.char_count
    ):
        raise _error("EXTERNAL_MAPPING", "현재 프로젝트 원문 리비전·범위와 일치하지 않는 후보예요")


def validate_mapping(s: Session, pid: str, mapping: ResponseMapping) -> None:
    for loc in mapping.candidate_id_map.values():
        validate_locator(s, pid, loc)


class DocumentFinder:
    """외부 RAG가 돌려준 문서 이름과 인용문을 프로젝트 원문의 정확한 위치로 바꾼다. 비슷한 것으로 추측하지 않는다."""

    def __init__(self, s: Session, files: Any, pid: str, texts: dict[str, str] | None = None) -> None:
        self.s, self.files, self.pid = s, files, pid
        self._texts = {} if texts is None else texts

    def locate(self, name: Any, quote: Any, need_quote: bool, pinned: dict[str, str] | None = None) -> Locator:
        """pinned: 문서별로 평가셋이 잠긴 리비전. 그 뒤에 문서가 바뀌었어도 같은 문장이면 같은 곳으로 본다."""
        rows = list(
            self.s.scalars(
                select(Document).where(
                    Document.project_id == self.pid, Document.name == str(name), Document.deleted_at.is_(None)
                )
            )
        )
        ids = [(pinned or {}).get(rows[0].id), rows[0].current_revision_id] if len(rows) == 1 else []
        revs = [r for r in (self.s.get(DocumentRevision, i) for i in dict.fromkeys(ids) if i) if r and r.char_count]
        if not isinstance(name, str) or not revs:
            raise _error("EXTERNAL_QUOTE_UNMAPPED", "돌려준 문서 이름과 같은 자료가 프로젝트에 하나 있어야 해요")
        if not need_quote:
            size = revs[0].char_count or 0
            return Locator(document_id=rows[0].id, revision_id=revs[0].id, page=None, char_start=0, char_end=size)
        if not isinstance(quote, str) or not quote.strip():
            raise _error("EXTERNAL_QUOTE_UNMAPPED", "후보에 인용문이 없어요")
        # 띄어쓰기와 줄바꿈 차이만 허용한다. 두 곳 이상에서 나오면 어느 곳인지 정하지 않는다.
        pattern = r"\s+".join(re.escape(w) for w in quote.split())
        for rev in revs:
            text = self._texts.get(rev.id)
            if text is None:
                text = self._texts[rev.id] = sources.read_text(self.files, self.pid, rev.id)
            found = [m.span() for m in itertools.islice(re.finditer(pattern, text), 2)]
            if len(found) > 1:
                raise _error("EXTERNAL_QUOTE_UNMAPPED", f"인용문이 ‘{name}’ 원문의 두 곳 이상에 있어요")
            if found:
                start, end = found[0]
                return Locator(document_id=rows[0].id, revision_id=rev.id, page=None, char_start=start, char_end=end)
        raise _error("EXTERNAL_QUOTE_UNMAPPED", f"인용문을 ‘{name}’ 원문에서 찾을 수 없어요")


def by_document(mapping: ResponseMapping) -> bool:
    """문서 이름만 돌려주는 연결. 검색 지표는 문서 단위로 센다."""
    return mapping.candidate_document_path is not None and mapping.candidate_quote_path is None


def _pinned(case: EvalCaseRow) -> dict[str, str]:
    return {g["document_id"]: g["revision_id"] for g in case.gold_locators}


def mapped(
    s: Session,
    pid: str,
    raw: dict[str, Any],
    mapping: ResponseMapping,
    finder: DocumentFinder | None = None,
    pinned: dict[str, str] | None = None,
) -> dict[str, Any]:
    answer = _at(raw, mapping.answer_path)
    status = _at(raw, mapping.status_path)
    if answer is not None and not isinstance(answer, str):
        raise _error("EXTERNAL_MAPPING", "답변은 문자열이어야 해요")
    if status not in (None, "answered", "abstained", "error"):
        raise _error("EXTERNAL_MAPPING", "답변 상태는 answered·abstained·error 중 하나예요")
    if status == "answered" and not answer:
        raise _error("EXTERNAL_MAPPING", "answered 상태에는 답변이 필요해요")
    items = _at(raw, mapping.candidates_path)
    locs: list[dict[str, Any]] | None = None
    if mapping.candidates_path is not None:
        if not isinstance(items, list) or len(items) > 200:
            raise _error("EXTERNAL_MAPPING", "후보 위치 목록은 최대 200개 배열이어야 해요")
        locs = []
        for raw_loc in items:
            if mapping.candidate_document_path:
                if finder is None:
                    raise _error("EXTERNAL_MAPPING", "문서 이름 매핑에는 원문 저장소가 필요해요")
                quote = _at(raw_loc, mapping.candidate_quote_path)
                need = mapping.candidate_quote_path is not None
                loc = finder.locate(_at(raw_loc, mapping.candidate_document_path), quote, need, pinned)
            elif mapping.candidate_id_map:
                external_id = _at(raw_loc, mapping.candidate_id_path) if mapping.candidate_id_path else raw_loc
                if (
                    not isinstance(external_id, (str, int))
                    or isinstance(external_id, bool)
                    or str(external_id) not in mapping.candidate_id_map
                ):
                    raise _error("EXTERNAL_ID_UNMAPPED", "외부 후보 ID의 검수된 원문 위치 매핑이 필요해요")
                loc = mapping.candidate_id_map[str(external_id)]
            else:
                try:
                    loc = Locator.model_validate(raw_loc)
                except ValidationError as exc:
                    raise _error("EXTERNAL_MAPPING", "후보는 표준 원문 locator 형식이어야 해요") from exc
            validate_locator(s, pid, loc)
            row = loc.model_dump(mode="json")
            if not (by_document(mapping) and row in locs):  # 같은 문서를 여러 번 돌려줘도 문서 순위에서는 하나다
                locs.append(row)
    return {"answer": answer, "answer_status": status, "candidates": locs}


def capability(mapping: ResponseMapping) -> dict[str, bool]:
    # 문서 이름만 돌려주면 검색 지표는 문서 단위다. 원문 위치를 아는 것과 구분한다.
    whole = by_document(mapping)
    return {
        "answer": mapping.answer_path is not None,
        "candidate_locators": mapping.candidates_path is not None and not whole,
        "candidate_documents": whole,
        "answer_status": mapping.status_path is not None,
        "generation_evidence": False,
        "stage_trace": False,
    }


class Caller:
    """질문 하나를 외부 RAG에 건네는 방법. 정답·정답 위치·평가셋 정보는 받지도 보내지도 않는다."""

    def __init__(self, cfg: ConnectionInput) -> None:
        self.cfg = cfg
        self.program = LocalProgram(cfg.command, cfg.env_names, cfg.timeout_s) if cfg.kind == "program" else None

    def __enter__(self) -> Caller:
        if self.program is not None:
            self.program.__enter__()
        return self

    def __exit__(self, *args: object) -> None:
        if self.program is not None:
            self.program.__exit__(*args)

    def ask(self, question: str, hosts: list[str], key: str | None) -> dict[str, Any]:
        if self.program is not None:
            return self.program.ask(question)
        cfg = self.cfg
        return external.request_json(cfg.url, hosts, cfg.question_field, question, key, cfg.timeout_s)


def test(s: Session, files: Any, pid: str, cid: str, body: TestConnectionInput) -> dict[str, Any]:
    row = get(s, pid, cid)
    cfg = ConnectionInput.model_validate(row.config)
    hosts, key = _security(s, pid, cfg, body.confirm_external, body.confirm_no_cost)
    t0 = time.monotonic()
    with Caller(cfg) as caller:
        raw = caller.ask(body.question, hosts, key)
    result = mapped(s, pid, raw, cfg.mapping, DocumentFinder(s, files, pid))
    row.capability, row.tested_at = capability(cfg.mapping), jobs.now()
    return {"capability": row.capability, "mapped": result, "latency_ms": (time.monotonic() - t0) * 1000}


def _new_eval(
    s: Session, pid: str, did: str, split: str, k: int, target: str, config: dict[str, Any], mapping: ResponseMapping
) -> EvaluationRow:
    final_test.lock(s)
    ds = datasets.get_dataset(s, pid, did)
    if not ds.frozen:
        raise _error("DATASET_NOT_FROZEN", "잠긴 평가셋으로 외부 RAG를 평가하세요")
    cases = [c for c in datasets.cases_of(s, did) if c.review_status == "reviewed" and c.split == split]
    if not cases or len(cases) > 500:
        raise _error("NO_CASES", "검수 완료된 train/dev 문항 1~500개가 필요해요")
    hashes = final_test.hashes(cases)
    if final_test.used_question_hashes(s, pid, hashes):
        raise _error("FINAL_TEST_USED", "최종 평가에 사용한 질문은 다시 실행할 수 없어요")
    digest = hashlib.sha256(json.dumps(config, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    conditions = {
        "dataset_id": did,
        "dataset_version": ds.version,
        "split": split,
        "target": target,
        "config_hash": digest,
        "snapshot_id": "",
        "index_id": "",
        "mode": "answer",
        "k": k,
        "metrics": METRICS,
        "metric_def_version": M.METRIC_DEF_VERSION,
        "limits": {"max_cost": None},
        "external": True,
        **({"candidate_level": "document"} if by_document(mapping) else {}),
    }
    ev = EvaluationRow(
        id=jobs.new_id("eval"),
        project_id=pid,
        dataset_id=did,
        split=split,
        target=target,
        config_hash=digest,
        snapshot_id="",
        index_id="",
        mode="answer",
        k=k,
        metrics=METRICS,
        metric_def_version=M.METRIC_DEF_VERSION,
        limits={"max_cost": None},
        preflight={
            "conditions": conditions,
            "question_hashes": sorted(hashes),
            "external_config": config,
            "case_input_sha256": evaluations.case_digest(cases),
            "case_input_hashes": {case.id: evaluations.case_input_hash(case) for case in cases},
        },
        case_ids=[c.id for c in cases],
    )
    s.add(ev)
    s.flush()
    return ev


def _record(
    s: Session,
    ev: EvaluationRow,
    case: EvalCaseRow,
    result: dict[str, Any] | None,
    error: str | None,
    latency: float | None,
) -> None:
    data = result or {}
    raw = data.get("candidates")
    locs = None if raw is None else [Locator.model_validate(x) for x in raw]
    status = data.get("answer_status")
    error = error or ("EXTERNAL_ERROR" if status == "error" else None)
    gold = [Locator.model_validate(x) for x in case.gold_locators]
    if ev.preflight["conditions"].get("candidate_level") == "document":
        # 정답 근거도 문서로 센다. 한 문서에 근거가 둘이면 그 문서를 찾은 것으로 둘 다 찾은 것이다.
        gold = list({(g.document_id, g.revision_id): g for g in gold}.values())
    values = M.case_values(M.CaseInput(case.id, case.answerable, gold, locs, bool(error), error), ev.k)
    if error:
        abst = MetricValue.failed(error)
    elif status is None:
        abst = MetricValue(status=MetricStatus.UNSUPPORTED, reason="외부 응답에 명시적 답변 상태 없음")
    else:
        correct = (status == "answered") if case.answerable else (status == "abstained")
        abst = MetricValue(status=MetricStatus.SCORED, value=float(correct))
    values["abstention_accuracy"] = abst
    values["citation_validity"] = MetricValue(status=MetricStatus.UNSUPPORTED, reason="생성 입력 근거 없음")
    if any(metric in ev.metrics for metric in answer_metrics.ANSWER_TEXT_METRICS):
        values.update(
            answer_metrics.text_values(data.get("answer"), case.reference_answer, case.answerable, status, error)
        )
    hypotheses: list[dict[str, Any]] = []
    if error:
        hypotheses.append(
            {
                "cause": "system_error",
                "label": "외부 실행 오류",
                "strength": "weak",
                "evidence": "외부 단계 trace가 없어 내부 원인은 확정할 수 없어요",
            }
        )
    else:
        recall = values["recall"]
        if recall.value is not None and recall.value < 1:
            hypotheses.append(
                {
                    "cause": "retrieval_miss",
                    "label": "검색 범위·순위 확인 필요",
                    "strength": "weak",
                    "evidence": "상위 K 후보에 일부 정답 근거가 없어요. 파싱·검색·필터·순위를 별도 확인하세요.",
                }
            )
        exact = values.get("answer_exact_match")
        if exact is not None and exact.value == 0:
            hypotheses.append(
                {
                    "cause": "generation_error",
                    "label": "답변 표현·정답 검토 필요",
                    "strength": "weak",
                    "evidence": "검수 정답과 표현이 달라요. 실제 오류인지 확인 후 생성·근거 구성을 검토하세요.",
                }
            )
    rid = jobs.new_id("run")
    run = Run(
        run_id=rid,
        project_id=ev.project_id,
        kind=RunKind.EXTERNAL,
        target=ev.target,
        config_hash=ev.config_hash,
        status=RunStatus.FAILED if error else RunStatus.SUCCEEDED,
        question=case.question,
        answer=data.get("answer"),
        answer_status=AnswerStatus.ERROR if error else AnswerStatus(status) if status else None,
        latency_ms=latency,
        error=ErrorBody(code=error, message="외부 실행 실패", request_id=rid) if error else None,
    )
    s.add(
        RunRow(
            id=rid,
            project_id=ev.project_id,
            kind="external",
            group_id=ev.id,
            target=ev.target,
            config_hash=ev.config_hash,
            status=run.status.value,
            answer_status=run.answer_status.value if run.answer_status else None,
            question=case.question,
            payload={
                "run": run.model_dump(mode="json"),
                "external": True,
                "candidate_locators_provided": locs is not None,
            },
        )
    )
    s.add(
        CaseResultRow(
            id=jobs.new_id("cr"),
            project_id=ev.project_id,
            evaluation_id=ev.id,
            case_id=case.id,
            seq=case.seq,
            run_id=rid,
            failed=bool(error),
            failure_reason=error,
            answer_status=run.answer_status.value if run.answer_status else None,
            values={m: v.model_dump(mode="json") for m, v in values.items()},
            candidates=[
                {"chunk_id": f"external:{i}", "rank": i, "locator": loc.model_dump(mode="json")}
                for i, loc in enumerate(locs or [], 1)
            ],
            cause="system_error" if error else None,
            diagnosis={
                "verdicts": [],
                "hypotheses": hypotheses,
                "evaluated_input": evaluations.case_input_snapshot(case),
            },
            latency_ms=latency,
        )
    )


def _repeat_conditions(s: Session, pid: str, ev: EvaluationRow, repeat_of: str | None, revision_label: str) -> None:
    if repeat_of:
        prior = evaluations.get_evaluation(s, pid, repeat_of)
        if (
            prior.split != "dev"
            or not prior.ended_at
            or not prior.preflight.get("conditions", {}).get("external")
            or prior.dataset_id != ev.dataset_id
            or prior.case_ids != ev.case_ids
            or (
                prior.preflight.get("case_input_sha256") is not None
                and prior.preflight["case_input_sha256"] != ev.preflight.get("case_input_sha256")
            )
            or prior.k != ev.k
            or prior.split != ev.split
            or prior.metric_def_version != ev.metric_def_version
            or prior.metrics != ev.metrics
            or prior.preflight["conditions"].get("candidate_level") != ev.preflight["conditions"].get("candidate_level")
        ):
            raise _error("CONDITION_MISMATCH", "기존 외부 DEV 평가의 문항·K·지표 조건과 같아야 해요")
    ev.preflight = {
        **ev.preflight,
        "conditions": {
            **ev.preflight["conditions"],
            "repeat_of": repeat_of,
            "revision_label": revision_label.strip(),
        },
    }


def import_jsonl(s: Session, files: Any, pid: str, body: ImportInput) -> EvaluationRow:
    if len(body.text.encode()) > 1000000:
        raise _error("IMPORT_SIZE", "JSONL은 1MB까지 가져올 수 있어요")
    validate_mapping(s, pid, body.mapping)
    ev = _new_eval(
        s,
        pid,
        body.dataset_id,
        body.split,
        body.k,
        "external:jsonl",
        body.mapping.model_dump(mode="json"),
        body.mapping,
    )
    _repeat_conditions(s, pid, ev, body.repeat_of, body.revision_label)
    finder = DocumentFinder(s, files, pid)
    seen: set[str] = set()
    problem: DomainError | None = None
    linked = 0
    aliases: dict[str, set[str]] = {}
    for case in datasets.cases_of(s, body.dataset_id):
        if case.id in ev.case_ids:
            for key in (case.id, case.external_id):
                if key:
                    aliases.setdefault(key, set()).add(case.id)
    for line in body.text.splitlines():
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except ValueError as exc:
            raise _error("IMPORT_INVALID", "올바른 JSONL 행이 필요해요") from exc
        if not isinstance(raw, dict):
            raise _error("IMPORT_INVALID", "각 행에 문항 ID와 response 또는 error가 필요해요")
        keys = [raw[k] for k in ("case_id", "external_id", "query_id", "id") if k in raw]
        if not keys or any(not isinstance(key, (str, int)) or isinstance(key, bool) for key in keys):
            raise _error("IMPORT_INVALID", "원본 ID 또는 내부 문항 ID를 확인하세요")
        resolved = [aliases.get(str(key), set()) for key in keys]
        if any(len(ids) != 1 for ids in resolved) or len(set.union(*resolved)) != 1:
            raise _error("IMPORT_INVALID", "선택한 평가셋의 문항 ID가 없거나 서로 충돌해요")
        cid = next(iter(resolved[0]))
        if cid in seen:
            raise _error("IMPORT_INVALID", "선택한 split 문항 ID만 한 번씩 가져올 수 있어요")
        if len(line.encode()) > external.MAX_BYTES:
            raise _error("IMPORT_SIZE", "한 행이 64KB를 넘었어요")
        seen.add(cid)
        case = s.get(EvalCaseRow, cid)
        assert case is not None
        if raw.get("error"):
            _record(s, ev, case, None, "EXTERNAL_ERROR", None)
        elif isinstance(raw.get("response"), dict):
            try:
                result = mapped(s, pid, raw["response"], body.mapping, finder, _pinned(case))
                _record(s, ev, case, result, None, None)
                linked += 1
            except DomainError as exc:
                if exc.code != "EXTERNAL_QUOTE_UNMAPPED":
                    raise
                problem = exc  # 이 문항만 0점이다
                _record(s, ev, case, None, exc.code, None)
        else:
            raise _error("IMPORT_INVALID", "response 객체 또는 error가 필요해요")
    if not seen:
        raise _error("IMPORT_INVALID", "가져올 결과가 없어요")
    if problem is not None and not linked:
        raise problem  # 하나도 이어지지 않았다면 매핑 설정이 틀린 것이다
    s.flush()
    ev.ended_at = jobs.now()
    ev.results = evaluations.summary(s, ev)["metrics"]
    return ev


def submit(s: Session, pid: str, cid: str, body: ExternalEvaluationInput) -> EvaluationRow:
    row = get(s, pid, cid)
    cfg = ConnectionInput.model_validate(row.config)
    if row.capability is None:
        raise _error("EXTERNAL_TEST_REQUIRED", "연결 테스트와 매핑 확인을 먼저 마치세요")
    _security(s, pid, cfg, body.confirm_external, body.confirm_no_cost)
    ev = _new_eval(s, pid, body.dataset_id, body.split, body.k, cid, row.config, cfg.mapping)
    _repeat_conditions(s, pid, ev, body.repeat_of, body.revision_label)
    limit = 500 if cfg.kind == "program" else 100  # 남의 서버에 한 번에 몰아 보내지 않는다. 내 PC는 여유를 둔다
    if len(ev.case_ids) > limit:
        raise _error("EXTERNAL_LIMIT", f"외부 실행은 한 번에 {limit}문항까지 지원해요")
    ev.job_id = jobs.submit(s, pid, "external.evaluate", {"evaluation_id": ev.id}).id
    return ev


@jobs.handler("external.evaluate")
def run(ctx: jobs.JobContext) -> None:
    with ctx.db.session() as s:
        ev = evaluations.get_evaluation(s, ctx.project_id, ctx.params["evaluation_id"])
        if ev.job_id != ctx.job_id:
            raise _error("EXTERNAL_RETRY", "외부 평가는 새 실행으로 시작하세요")
        cfg = ConnectionInput.model_validate(ev.preflight["external_config"])
        ids = list(ev.case_ids)
    done = 0
    texts: dict[str, str] = {}
    try:
        with Caller(cfg) as caller:
            for cid in ctx.items(ids):
                with ctx.db.session() as s:
                    case = s.get(EvalCaseRow, cid)
                    evaluations.verify_case_input(
                        evaluations.get_evaluation(s, ctx.project_id, ctx.params["evaluation_id"]), case
                    )
                    assert case is not None
                    hosts, key = _security(s, ctx.project_id, cfg, True, True)
                    question = case.question
                t0 = time.monotonic()
                err = None
                result = None
                raw = None
                try:
                    raw = caller.ask(question, hosts, key)
                except DomainError as exc:
                    if exc.code in POLICY:
                        raise
                    err = exc.code
                latency = (time.monotonic() - t0) * 1000
                with ctx.db.session() as s:
                    case = s.get(EvalCaseRow, cid)
                    ev = evaluations.get_evaluation(s, ctx.project_id, ctx.params["evaluation_id"])
                    evaluations.verify_case_input(ev, case)
                    assert case is not None
                    if raw is not None:
                        try:
                            finder = DocumentFinder(s, ctx.files, ctx.project_id, texts)
                            result = mapped(s, ctx.project_id, raw, cfg.mapping, finder, _pinned(case))
                        except DomainError as exc:
                            if exc.code in POLICY:
                                raise
                            err = exc.code
                    _record(s, ev, case, result, err, latency)
                done += 1
                if err or (result or {}).get("answer_status") == "error":
                    ctx.item_failed()
    except DomainError as exc:
        raise jobs.PolicyStopped(exc, completed=done > 0) from exc
    finally:
        with ctx.db.session() as s:
            ev = evaluations.get_evaluation(s, ctx.project_id, ctx.params["evaluation_id"])
            ev.ended_at = jobs.now()
            ev.results = evaluations.summary(s, ev)["metrics"]
