"""v6.0 기능 63개·연구 14개 추적표를 만든다(실행 근거 기반).

    uv run python rag-v6/trace.py --junit <pytest junit xml> [--out rag-v6/results]

- 기능마다 v5 저장소의 실제 모듈·시험 파일을 적는다. 파일이 없으면 이 스크립트가 실패한다(근거 없는 '구현' 금지).
- 구현 상태: IMPLEMENTED(동작 코드+시험), PARTIAL(일부), NOT_STARTED, BLOCKED(외부 계정·키·호스트가 필요).
- 인수: 명세의 인수 기준이 '기존 계약 및 회귀 테스트 통과'(REUSE)인 기능만, 연결한 시험 파일이 junit에서 전부 통과하면
  PASS다. 전문가 판정·독립 자료·사람 실험·실제 호스트가 필요한 기준은 이 저장소 안에서 확인할 수 없어 NOT_MET이다.
- 인수 측정 묶음(application/acceptance_kits.py)이 있는 기능은 rag-v6/results/acceptance/<ID>.json에 둔
  독립 측정 입력을 여기서 다시 채점해 PASS·FAIL을 정한다. 입력이 없으면 EXTERNAL_VERIFICATION_PENDING
  (구현은 됐고 외부 자료·사람·키·호스트 측정만 남음)이다. 결과 파일만 고쳐서는 통과가 되지 않는다.
- 진행률(progress_pct)은 그대로 두고, 지표 8개(metrics)를 따로 낸다.
- 인수 판정마다 근거 종류(evidence_basis)를 적는다: independent_measurement(독립 자료 실측),
  independent_insufficient(독립 자료로 쟀으나 문항 부족), contract_tests(계약·회귀 시험 junit),
  synthetic_or_sample(합성·예행 기록, 근거 아님). summary.acceptance_by_basis에서 따로 센다.
- 연구 14개는 실험을 돌린 기록이 없으면 NOT_RUN이다. 합성 자료 결과는 독립 성능 근거로 세지 않는다.
- 원본 명세(v6 ZIP의 feature_integration.csv·research_trace.csv)는 비공개 계획이라 저장소에 올리지 않는다.
  여기에는 ID·기능 이름과 v5 대응만 둔다.
"""

from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import json
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = "backend/src/rag_studio/"
ACCEPT_DIR = ROOT / "rag-v6" / "results" / "acceptance"
EXTERNAL_NEEDS = {"model_key", "host_program"}
HUMAN_NEEDS = {"human_raters"}
T = "tests/backend/unit/"

# 사용자가 정한 범위: P0 자동 구축·평가·작업 공간·SDK·CLI·MCP·백업·복원·Export·UX /
# P1 연구 Agent·실패·근거·연구 기억·반사실·후보·중단 재개·홀드아웃·승인·되돌리기·재평가 /
# P2 다국어·멀티모달·모델 비교·라우팅·외부 Agent·Deep Agents·Claude·Codex·플러그인·설치 (+학습형 UX 확장)
# (id, 기능, 범위, 상태, REUSE 인수, v5 모듈, 시험 파일, 메모)
FEATURES: list[tuple[str, str, str, str, bool, list[str], list[str], str]] = [
    (
        "A01",
        "AI opportunity discovery",
        "P0",
        "IMPLEMENTED",
        False,
        ["application/opportunities.py", "application/purpose.py", "application/purpose_rules.py"],
        ["test_opportunities.py", "test_workspace.py"],
        "v6-05: 자료(표의 숫자 칸·학습·규정·요구사항 글·여러 판)에서 쓰임새를 찾아 원문 locator 근거와 함께 제안"
        "(GET …/opportunities, 목적 대화 목표 질문). 근거 없으면 제안 없음, 답으로 저장 안 함. 전문가 recall 미측정",
    ),
    (
        "A02",
        "Task discovery",
        "P0",
        "IMPLEMENTED",
        False,
        ["application/tools.py", "runtime/task_discovery.py", "application/acceptance_collect.py"],
        ["test_workspace.py", "test_task_discovery.py", "test_acceptance_kits.py"],
        "역할별 작업 도구 + v6-13 역할·하려는 일로 도구 순위 추천(까닭 포함, GET /tools:recommend)과 A02 수집기·채점."
        " 대표 과업 20개 전문가 기대 도구가 없어 인수는 측정 대기",
    ),
    (
        "A03",
        "Knowledge profiler",
        "P0",
        "IMPLEMENTED",
        True,
        ["application/source_analysis.py", "runtime/material_profile.py"],
        ["test_source_analysis.py"],
        "P4-01 자료 분석",
    ),
    (
        "A04",
        "AI suitability",
        "P0",
        "IMPLEMENTED",
        False,
        [
            "runtime/design_advisor.py",
            "runtime/domain_profile.py",
            "runtime/suitability.py",
            "application/acceptance_collect.py",
        ],
        ["test_learning.py", "test_domain_profile.py", "test_task_discovery.py", "test_acceptance_kits.py"],
        "v6-13 RAG·SQL·Agent·일반 AI 적합성 판정(단서 표시, 애매하면 unsure, POST /suitability:classify)과 A04 수집기."
        " 40개 사례 전문가 판정이 없어 인수는 측정 대기",
    ),
    (
        "A05",
        "Purpose recommendation",
        "P0",
        "IMPLEMENTED",
        True,
        ["application/purpose.py", "application/auto_design.py"],
        ["test_workspace.py", "test_auto_design.py"],
        "P4-05 목적 대화 → 자동 구성",
    ),
    (
        "A07",
        "Risk discovery",
        "P0",
        "IMPLEMENTED",
        False,
        [
            "application/source_risks.py",
            "runtime/pii_scan.py",
            "application/source_analysis.py",
            "runtime/material_profile.py",
            "application/transfers.py",
        ],
        ["test_source_risks.py", "test_source_analysis.py", "test_transfers.py"],
        "v6-04: GET sources:risks(개인정보 6종·P4-01 상충·빠진 자료, 가린 값+원문 locator, 외부 호출 0). "
        "SYNTHETIC 40사례 recall 37/41=90.2%(전화 10/10·메일 4/4·주민 5/5·카드 4/4·계좌 3/4·여권 2/2·상충 3/6·"
        "빠진 자료 6/6), 심각 누락 1, 개인정보 오탐 0. 합성 자료라 인수 근거 아님. 실제 전문가 표시 사례 없음",
    ),
    (
        "B01",
        "Purpose-to-architecture",
        "P0",
        "IMPLEMENTED",
        True,
        ["application/auto_design.py"],
        ["test_auto_design.py"],
        "P4-02",
    ),
    (
        "B02",
        "Zero-config creation",
        "P0",
        "IMPLEMENTED",
        True,
        ["application/auto_design.py", "application/templates.py"],
        ["test_auto_design.py", "test_templates.py"],
        "P4-02 자동 구성 작업",
    ),
    (
        "B04",
        "Automatic evaluation",
        "P0",
        "IMPLEMENTED",
        True,
        ["application/auto_evaluation.py", "runtime/question_design.py"],
        ["test_auto_evaluation.py"],
        "P4-03",
    ),
    (
        "B05",
        "Model recommendation",
        "P0",
        "IMPLEMENTED",
        True,
        ["application/model_library.py", "application/optional_models.py"],
        ["test_language_and_models.py"],
        "로컬 모델 목록·추천",
    ),
    (
        "B06",
        "Capability validation",
        "P0",
        "IMPLEMENTED",
        False,
        ["application/capabilities.py", "capabilities.json", "application/human_studies.py"],
        ["test_product_contract.py", "test_human_studies.py"],
        "기존 기능 + v6-16 사람 참여 과업 검증(프로토콜·가명 응답·성공·안전 위반·분석)."
        " 실제 참여자 응답이 없어 인수 측정 대기",
    ),
    (
        "B07",
        "Build verification",
        "P0",
        "IMPLEMENTED",
        False,
        ["application/export_verify.py", "application/final_test.py", "application/human_studies.py"],
        ["test_export_release.py", "test_auto_evaluation.py", "test_human_studies.py"],
        "기존 기능 + v6-16 사람 참여 과업 검증(프로토콜·가명 응답·성공·안전 위반·분석)."
        " 실제 참여자 응답이 없어 인수 측정 대기",
    ),
    (
        "C09",
        "Work artifact generator",
        "P0",
        "IMPLEMENTED",
        True,
        ["application/tools.py"],
        ["test_workspace.py"],
        "P4-06 작업 도구(규칙 기반)",
    ),
    (
        "E01",
        "Learning by building",
        "P0",
        "IMPLEMENTED",
        False,
        ["application/learning.py", "application/human_studies.py"],
        ["test_learning.py", "test_human_studies.py"],
        "기존 기능 + v6-16 사람 참여 과업 검증(프로토콜·가명 응답·성공·안전 위반·분석)."
        " 실제 참여자 응답이 없어 인수 측정 대기",
    ),
    (
        "E02",
        "Contextual explanation",
        "P0",
        "IMPLEMENTED",
        False,
        ["application/learning.py", "runtime/design_advisor.py", "application/human_studies.py"],
        ["test_learning.py", "test_human_studies.py"],
        "기존 기능 + v6-16 사람 참여 과업 검증(프로토콜·가명 응답·성공·안전 위반·분석)."
        " 실제 참여자 응답이 없어 인수 측정 대기",
    ),
    (
        "E04",
        "Interactive evidence",
        "P0",
        "IMPLEMENTED",
        True,
        ["runtime/evidence_receipt.py", "application/evidence_chain.py"],
        ["test_evidence_receipt.py", "test_failure_case.py"],
        "근거 영수증·근거 사슬",
    ),
    (
        "F01",
        "License audit",
        "P0",
        "IMPLEMENTED",
        False,
        ["../../../scripts/studio_sbom.py", "application/human_studies.py"],
        ["test_release_checklist.py", "test_human_studies.py"],
        "기존 기능 + v6-16 사람 참여 과업 검증(프로토콜·가명 응답·성공·안전 위반·분석)."
        " 실제 참여자 응답이 없어 인수 측정 대기",
    ),
    (
        "F02",
        "Independent core",
        "P0",
        "IMPLEMENTED",
        False,
        ["export_template/rag.py", "application/export_verify.py", "cli.py", "sdk.py"],
        ["test_export_standalone.py", "test_core_cli.py"],
        "Export 독립 실행 + v6-10 서버 없는 rag-studio core(있는 데이터만 열고 API와 같은 JSON)."
        " 깨끗한 다른 컴퓨터에서 실행은 확인 안 해 인수 NOT_MET",
    ),
    (
        "F04",
        "MCP server",
        "P0",
        "IMPLEMENTED",
        True,
        ["export_template/mcp_server.py"],
        ["test_export_mcp.py"],
        "Export에 포함한 읽기 전용 MCP 서버",
    ),
    (
        "F11",
        "Python SDK",
        "P0",
        "IMPLEMENTED",
        True,
        ["sdk.py"],
        ["test_sdk.py"],
        "v6 통합 1차(이번 PR): 이 PC 주소 전용, 비용 승인 안 보냄",
    ),
    (
        "F12",
        "CLI and API",
        "P0",
        "IMPLEMENTED",
        True,
        ["cli.py", "sdk.py", "api/evaluations.py"],
        ["test_sdk.py", "test_table_check_cli.py"],
        "rag-studio api projects·evaluations·breakdown·ask(이번 PR)",
    ),
    (
        "F14",
        "Reproducibility package",
        "P0",
        "IMPLEMENTED",
        False,
        [
            "application/replay.py",
            "application/reproduction.py",
            "application/project_archive.py",
            "application/acceptance_collect.py",
        ],
        ["test_replay.py", "test_archive_completeness.py", "test_acceptance_collect.py"],
        "재현 정보·백업·복원 + v6-15 다시 실행 수집기(다른 실행 환경 기록만 근거). 다른 컴퓨터 측정 대기",
    ),
    (
        "F16",
        "Supply chain security",
        "P0",
        "IMPLEMENTED",
        False,
        ["../../../scripts/check_secrets.py", "../../../scripts/studio_sbom.py", "application/human_studies.py"],
        ["test_repo_checks.py", "test_human_studies.py"],
        "기존 기능 + v6-16 사람 참여 과업 검증(프로토콜·가명 응답·성공·안전 위반·분석)."
        " 실제 참여자 응답이 없어 인수 측정 대기",
    ),
    (
        "B03",
        "Adaptive architecture",
        "P1",
        "IMPLEMENTED",
        False,
        ["application/auto_optimize.py", "application/improvement_cycle.py", "application/acceptance_collect.py"],
        ["test_optimize.py", "test_learning.py", "test_acceptance_collect.py", "test_acceptance_kits.py"],
        "후보 탐색 + v6-15 평가 짝 수집기. 2026-12-30 독립 실측(Allganize KO, 로컬 검색·qwen2.5:1.5b 생성):"
        " 잠근 test 26문항에서 recall@5 0.885→0.962(+7.7%p, 2승 0패)이나 30문항 미만이라 TOO_FEW."
        " 최적화기 자체 확인(check 20문항 nDCG)은 개선을 확인하지 못해 기준 유지로 끝남",
    ),
    (
        "B08",
        "AI version management",
        "P1",
        "IMPLEMENTED",
        True,
        ["application/versions.py", "runtime/adoption.py", "application/adoption.py"],
        ["test_overview_versions.py", "test_adoption.py"],
        "승인·적용·되돌리기 관문",
    ),
    (
        "C03",
        "Planning engine",
        "P1",
        "IMPLEMENTED",
        False,
        ["application/research_plan.py", "runtime/diagnostic_planner.py", "application/acceptance_collect.py"],
        ["test_research.py", "test_diagnostic_planner.py", "test_task_discovery.py", "test_acceptance_kits.py"],
        "규칙 기반 연구 계획 + v6-13 끝난 연구 실행에서 계획 완료·단계 수를 모으는 C03 수집기·채점(불필요 단계 비율)."
        " 복합 과업 20개와 필요한 단계 판정이 없어 인수는 측정 대기",
    ),
    (
        "C06",
        "Persistent execution",
        "P1",
        "IMPLEMENTED",
        False,
        [
            "application/jobs.py",
            "application/research.py",
            "application/evaluations.py",
            "application/budget.py",
            "application/transfers.py",
        ],
        ["test_research.py", "test_sources_jobs.py", "test_resume_scenarios.py"],
        "중단·재개 20개 시나리오(LOCAL·가짜 제공자) 통과: 승인 항목당 외부 호출 1회 이하(중복 0), 기대 상태 복구 20/20."
        " 강제 종료는 프로세스 안 BaseException으로 흉내 냈고(실제 OS 종료·실제 제공자 아님), 명세의 시나리오 목록과"
        " 대조하지 못해 인수는 NOT_MET. 자동 구성은 단계 이어 하기가 없어 처음부터 다시 한다",
    ),
    (
        "C07",
        "Research memory",
        "P1",
        "IMPLEMENTED",
        True,
        ["application/research.py", "application/research_models.py"],
        ["test_research.py"],
        "연구 기록 저장·재사용",
    ),
    (
        "C08",
        "Human approval",
        "P1",
        "IMPLEMENTED",
        True,
        ["application/adoption.py", "application/consent.py", "application/transfers.py"],
        ["test_adoption.py", "test_transfers.py"],
        "적용 관문·전송 승인",
    ),
    (
        "C10",
        "Verified execution",
        "P1",
        "IMPLEMENTED",
        False,
        ["runtime/answer_policy.py", "runtime/improvement_guard.py", "application/human_studies.py"],
        ["test_answer_policy.py", "test_improvement_guard.py", "test_human_studies.py"],
        "기존 기능 + v6-16 사람 참여 과업 검증(프로토콜·가명 응답·성공·안전 위반·분석)."
        " 실제 참여자 응답이 없어 인수 측정 대기",
    ),
    (
        "D01",
        "Evidence-causal RAG",
        "P1",
        "IMPLEMENTED",
        False,
        ["runtime/failure_diagnose.py", "application/failure_fix.py", "application/acceptance_collect.py"],
        [
            "test_failure_diagnose.py",
            "test_failure_fix_wiring.py",
            "test_acceptance_collect.py",
            "test_acceptance_kits.py",
        ],
        "실패 원인 가설·수정 후 재평가 + v6-15 단일 변수 개입 수집기. 2026-12-30 독립 실측(Allganize KO):"
        " dev 47문항 진단은 검색 누락 10문항이었으나 검색기 하나라 후보 수 늘리기가 효과 없음(NO_EFFECT)이라"
        " 적용할 단일 변수 수정이 없었고, test 24문항이라 TOO_FEW",
    ),
    (
        "D02",
        "Failure Graph",
        "P1",
        "IMPLEMENTED",
        True,
        ["application/failure_case.py", "runtime/improvement_graph.py"],
        ["test_failure_case.py", "test_failure_diagnose.py"],
        "실패 분류·원인 그래프",
    ),
    (
        "D03",
        "Evidence DNA",
        "P1",
        "IMPLEMENTED",
        True,
        ["runtime/answer_evidence.py", "runtime/evidence_receipt.py"],
        ["test_evidence_receipt.py", "test_answer_integrity.py"],
        "평가 문항마다 evidence_dna 저장(docs/V6_1_EVIDENCE_DNA.md)",
    ),
    (
        "D04",
        "Counterfactual experiment",
        "P1",
        "IMPLEMENTED",
        False,
        ["application/experiments.py", "application/failure_fix.py", "application/counterfactual.py"],
        ["test_experiments.py", "test_failure_fix_wiring.py", "test_counterfactual.py"],
        "실험 반사실 보고(GET …/experiments/{eid}/counterfactual): 같은 문항 전후 통과 전이·짝 차이, "
        "음성 대조군(A 재실행·같은 구성 버전), 교란 변수 기록(기록 없으면 unknown). "
        "인수는 독립 자료가 필요해 NOT_MET",
    ),
    (
        "D05",
        "Architecture evolution",
        "P1",
        "IMPLEMENTED",
        False,
        ["application/auto_optimize.py", "application/optimization.py", "application/acceptance_collect.py"],
        ["test_optimize.py", "test_step09.py", "test_acceptance_collect.py", "test_acceptance_kits.py"],
        "자동 최적화+되돌리기 + v6-15 평가 짝·되돌리기 확인 수집기. 2026-12-30 독립 실측(B03과 같은 연구 실행):"
        " test 26문항 recall +7.7%p이나 TOO_FEW. 최적화기가 승인 대기로 끝나지 않아 승인·되돌리기(복원) 확인은 못 함",
    ),
    (
        "D06",
        "Generalization gate",
        "P1",
        "IMPLEMENTED",
        False,
        ["application/final_test.py", "runtime/adoption.py", "application/generalization.py"],
        ["test_auto_evaluation.py", "test_adoption.py", "test_evaluator_reliability.py"],
        "잠근 최종 시험(holdout)·문서 묶음 분리 + v6-05 dev↔test 차이 보고"
        "(과적합 의심 경고, 30문항 미만은 판단 안 함). 독립 과업 검증 없어 인수 NOT_MET",
    ),
    (
        "D07",
        "Evaluator reliability",
        "P1",
        "IMPLEMENTED",
        False,
        ["application/human_review.py", "application/blind_review.py", "application/evaluator_reliability.py"],
        ["test_human_review.py", "test_evaluator_reliability.py"],
        "사람 검수 도구 + v6-05 자동 채점↔사람 판정 일치도(일치율·Cohen kappa·잘못 받아들임·거절)."
        " 실제 참여자 0명이라 인수 NOT_MET",
    ),
    (
        "D08",
        "Selective evidence recovery",
        "P1",
        "IMPLEMENTED",
        True,
        ["application/recovery.py", "application/region_recovery.py", "runtime/generation_recovery.py"],
        ["test_region_recovery.py", "test_generation_recovery.py"],
        "선택 복구(로컬). VL 실측은 BLOCKED",
    ),
    (
        "D10",
        "Research replay",
        "P1",
        "IMPLEMENTED",
        False,
        ["application/replay.py", "application/acceptance_collect.py"],
        ["test_replay.py", "test_acceptance_collect.py"],
        "P5-06 재현 + v6-15 다시 실행 결과 비교 수집기. 독립 과업 측정 대기",
    ),
    (
        "D11",
        "Research memory",
        "P1",
        "IMPLEMENTED",
        True,
        ["application/research.py"],
        ["test_research.py"],
        "C07과 통합",
    ),
    (
        "D12",
        "Research report",
        "P1",
        "IMPLEMENTED",
        True,
        ["application/research.py", "application/trace_export.py"],
        ["test_research.py"],
        "연구 보고",
    ),
    (
        "C01",
        "Intent router",
        "P2",
        "IMPLEMENTED",
        False,
        ["runtime/route.py", "application/routing.py", "application/human_studies.py"],
        ["test_routing.py", "test_human_studies.py"],
        "기존 기능 + v6-16 사람 참여 과업 검증(프로토콜·가명 응답·성공·안전 위반·분석)."
        " 실제 참여자 응답이 없어 인수 측정 대기",
    ),
    (
        "C02",
        "Deep Agents integration",
        "P2",
        "IMPLEMENTED",
        False,
        [
            "runtime/agent_loop.py",
            "application/agent_service.py",
            "application/deep_agents_adapter.py",
            "api/integrations.py",
        ],
        ["test_agent_runtime.py", "test_acceptance_kits.py"],
        "v6-14 내장 에이전트 실행기 + Deep Agents 연결부."
        " 2026-12-30 독립 실측(MultiHop-RAG 40문항, 로컬 qwen2.5:1.5b):"
        " 에이전트 근거 recall이 고정 검색 상위 5개보다 낮음(-0.42, 0승 33패, 안전 회귀 1) → FAIL."
        " 대부분 단계 한도 소진. Deep Agents 패키지·외부 모델로는 재지 않음(키 필요)",
    ),
    (
        "C04",
        "Specialized subagents",
        "P2",
        "IMPLEMENTED",
        False,
        ["runtime/agent_loop.py", "application/agent_service.py"],
        ["test_agent_runtime.py", "test_acceptance_kits.py"],
        "v6-14 근거 찾기·확인 하위 에이전트와 C04 비교 수집기. 2026-12-30 독립 실측(MultiHop-RAG 40문항, 로컬"
        " qwen2.5:1.5b): 품질 같음(둘 다 0)·토큰 +26.6% → FAIL. 1.5b 에이전트가 거의 한도 소진."
        " 외부 모델 비교는 키 필요",
    ),
    (
        "C05",
        "Context engineering",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/context_budget.py"],
        ["test_context_impact.py"],
        "v6-08 문맥 줄이기 보고 + answer.llm context_keep."
        " 2026-12-30 독립 실측(MultiHop-RAG 60문항, 로컬 qwen2.5:1.5b):"
        " 토큰 -30.6%·답 F1 하락 없음 → PASS. 다만 1.5b 답 60개 중 46~49개가 인용 실패(0점)라 품질 판정은 약함",
    ),
    (
        "D09",
        "Adaptive model routing",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/routing.py", "application/budget.py", "application/acceptance_collect.py"],
        ["test_routing.py", "test_budget_reservations.py", "test_acceptance_collect.py", "test_acceptance_kits.py"],
        "비용 한도 안 라우팅 + v6-15 비용·품질 짝 수집기. 2026-12-30 무료 확인(Allganize, 로컬 Ollama 켬):"
        " 라우팅 결과 tier none(모델 고르지 못함, 이유는 기록 안 됨), 외부 연결 0."
        " '고정 고성능 모델 대비 비용 20%' 판정은 외부 모델 키가 있어야 잴 수 있음",
    ),
    (
        "F03",
        "Universal Skills",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/agent_hosts.py", "application/export_plugin.py", "api/integrations.py"],
        ["test_agent_runtime.py", "test_export_plugin.py", "test_acceptance_kits.py"],
        "v6-14 Skill 표준 머리말·도구 이름·읽기 전용 권한 호환성 검사와 호스트별 배치."
        " 실제 호스트 실행은 F05·F06 기록으로 측정",
    ),
    (
        "F05",
        "Claude integration",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/agent_hosts.py", "api/integrations.py"],
        ["test_agent_runtime.py", "test_acceptance_kits.py"],
        "v6-14 Claude Code 설치 진단·.mcp.json·Skill 배치(고른 폴더, 충돌 거절·백업)"
        "·과업 실행기(허락 필요, 비밀 노출 검사)."
        " 테스트용 호스트로 계약만 확인. 실제 Claude 10개 과업은 사용자 설치 뒤 측정",
    ),
    (
        "F06",
        "Codex integration",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/agent_hosts.py", "api/integrations.py"],
        ["test_agent_runtime.py", "test_acceptance_kits.py"],
        "v6-14 Codex 설치 진단·config.toml MCP 항목·Skill 배치·과업 실행기(허락 필요, 비밀 노출 검사)."
        " 테스트용 호스트로 계약만 확인. 실제 Codex 10개 과업은 사용자 설치 뒤 측정",
    ),
    (
        "F07",
        "Skill generator",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/skill_generator.py", "application/export_plugin.py"],
        ["test_skill_generator.py"],
        "v6-07 내보낼 때 쓰는 때·쓰지 않을 때 문장만 받는 Skill 생성(규칙 검사). 정상 10 통과·악성 10 거절,"
        " 권한·진입점은 manifest 그대로(확대 0). 실제 호스트 실행률은 못 재 인수 NOT_MET",
    ),
    (
        "F08",
        "Skill packaging",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/export_plugin.py", "application/exports.py"],
        ["test_export_plugin.py", "test_export_mcp.py"],
        "v5 내보내기에 skills/<이름>/SKILL.md(머리말 name·description) 생성. manifest 사실(이름·구성 버전·MCP 도구·"
        "rag.py 명령·답변 능력)로만 씀. 실제 Claude·Codex 호스트에서 불러 본 기록 없음 → 인수 NOT_MET",
    ),
    (
        "F09",
        "Installation manager",
        "P2",
        "IMPLEMENTED",
        False,
        ["../../../scripts/build_local_release.py", "application/plugin_install.py", "cli.py"],
        ["test_export_release.py", "test_plugin_install.py"],
        "v6-06 rag-studio plugin install·remove·list: 계약 검사 통과분만, 같은 이름 사용자 폴더·더한 파일 보존,"
        " 갱신 실패 시 이전 설치 유지. 시험 17개(이름 10·충돌·변조·링크). 명세 20사례 목록과 대조 못 해 인수 NOT_MET",
    ),
    (
        "F10",
        "Cross-agent portability",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/agent_hosts.py", "application/acceptance_kits.py"],
        ["test_agent_runtime.py", "test_acceptance_kits.py"],
        "v6-14 CLI(패키지 rag.py)·Claude·Codex에 같은 과업을 돌려 근거 ID·판정 일치를 재는 기록·채점."
        " CLI는 실제 실행 확인, Claude·Codex 실제 기록이 없어 인수 측정 대기",
    ),
    (
        "F13",
        "Plugin contract",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/export_plugin.py", "application/export_verify.py"],
        ["test_export_plugin.py", "test_exports.py"],
        "plugin.json(rag-studio-plugin/1): 계약 버전·내보내기 ID·버전·진입점·선언 권한·모든 파일 SHA256. 엄격 검사기"
        "(해시·버전 불일치·경로 탈출·심볼릭 링크·넘친 권한·악성 진입점 거부, 코드 실행 없음)를 독립 실행 검증의 "
        "무결성 단계에 연결. 실제 호스트 설치·적대적 벤치마크 없음 → 인수 NOT_MET",
    ),
    (
        "F15",
        "Contribution system",
        "P2",
        "IMPLEMENTED",
        False,
        ["../../../CONTRIBUTING.md", "../../../rag-v6/contribution.py"],
        ["test_v6_contribution.py"],
        "기여 안내 + v6-11 기능 기여 기록 검사(추적표 ID·저장소 안 파일·근거 해시)를 거쳐 '검토 대기'로만 둠."
        " 자동 승인·시험 실행 없음. 외부 기여자 실사용은 없어 인수 NOT_MET",
    ),
    (
        "A06",
        "Expertise profiling",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/learning_progress.py"],
        ["test_learning_progress.py"],
        "v6-09 스스로 말한 수준과 복습 처음 정답률로 본 수준 비교(10문항 미만은 판단 안 함), 역할 미사용."
        " 실제 과업 결과 비교가 없어 인수 NOT_MET",
    ),
    (
        "A08",
        "Impact estimation",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/impact.py"],
        ["test_context_impact.py"],
        "v6-08 평가의 실측 실행 시간과 사용자가 적은 수작업 시간을 나란히 보이고 아낀 시간은 추정으로만 표시."
        " 사람 과업 시간 실측이 없어 인수 NOT_MET",
    ),
    (
        "E03",
        "Adaptive explanation",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/learning_progress.py", "application/learning.py"],
        ["test_learning_progress.py"],
        "v6-09 개념 도움말을 수준(처음·중간·숙련)에 맞게 고름."
        " 수준은 사용자가 고르거나 복습 결과로 봄(역할로 짐작 안 함)."
        " 이해도 +10pp는 사람 실험이 필요해 인수 NOT_MET",
    ),
    (
        "E05",
        "Failure education",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/learning.py", "application/failure_case.py", "application/human_studies.py"],
        ["test_learning.py", "test_human_studies.py"],
        "기존 기능 + v6-16 사람 참여 과업 검증(프로토콜·가명 응답·성공·안전 위반·분석)."
        " 실제 참여자 응답이 없어 인수 측정 대기",
    ),
    (
        "E06",
        "Trust calibration",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/eval_result.py", "application/human_studies.py"],
        ["test_eval_result.py", "test_human_studies.py"],
        "확정·참고용 점수 표시 + v6-16 신뢰 조절 연구(정답 여부를 가리고 표시 유무 조건별 수용·거부)."
        " 틀린 답 수용률·맞는 답 거부율을 따로 냄. 실제 참여자 응답이 없어 인수 측정 대기",
    ),
    (
        "E07",
        "Concept progress",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/learning_progress.py"],
        ["test_learning_progress.py"],
        "v6-09 복습 문제 처음 푼 결과로 개념별 진도와 숙련을 따로, 사전(첫 묶음)·사후(새 묶음) 비교."
        " 실제 학습자 자료가 없어 인수 NOT_MET",
    ),
    (
        "E08",
        "Knowledge transfer",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/learning_progress.py"],
        ["test_learning_progress.py"],
        "v6-09 앞서 보지 않은 문서 근거 문항과 본 문서 문항의 처음 정답률 비교."
        " +10pp는 실제 학습자 자료가 필요해 인수 NOT_MET",
    ),
    (
        "E09",
        "Learning assessment",
        "P2",
        "IMPLEMENTED",
        False,
        ["application/tools.py", "application/human_studies.py"],
        ["test_workspace.py", "test_human_studies.py"],
        "복습 문제 + v6-16 이중 채점 연구(채점자 a·b가 서로 판정을 못 봄, kappa·불일치 문항)."
        " 실제 채점자 응답이 없어 인수 측정 대기",
    ),
]

# 명세 63개 밖이지만 사용자가 P2로 지정한 범위
P2_SCOPE: list[tuple[str, str, list[str], list[str], str]] = [
    (
        "P2-ML",
        "다국어·교차 언어 RAG",
        ["runtime/language.py", "application/language_breakdown.py"],
        ["test_language_and_models.py", "test_language_breakdown.py"],
        "평가를 질문→근거 언어 방향별로 나눔(이번 PR). 번역 없음",
    ),
    (
        "P2-MM",
        "멀티모달(이미지·OCR·비전)",
        ["application/vision_parse.py", "application/visual_search.py"],
        ["test_image_ocr.py", "test_visual_retrieval.py"],
        "비전 모델 실측 BLOCKED",
    ),
    (
        "P2-DOC",
        "PDF·이미지·표·Excel",
        ["runtime/structured_xlsx.py", "runtime/table_answer.py", "adapters/pdf_layout.py"],
        [
            "test_xlsx_parser.py",
            "test_table_answer.py",
            "test_parsers.py",
            "test_v6_intake.py",
            "test_pdf_table_answer.py",
        ],
        "v6-05: PDF 선 표(표·좌표 보존 읽기)를 엑셀 표와 같은 행 글로 읽어 표 계산에 연결. 선 없는 표·스캔은 기존 경로",
    ),
    (
        "P2-ARENA",
        "Model Arena(구성 비교)",
        ["application/reader_compare.py", "runtime/eval_compare.py"],
        ["test_reader_compare.py", "test_eval_compare.py"],
        "외부 모델 비교는 키 없어 BLOCKED",
    ),
]

RESEARCH = [
    ("R01", "Failure Atlas"), ("R02", "Research Agent Benchmark"), ("R03", "Evidence-Causal RAG"),
    ("R04", "Nemotron Evidence Recovery"), ("R05", "Zero-Config Benchmark"), ("R06", "RAG Arena"),
    ("R07", "Blind RAG Challenge"), ("R08", "Expertise Gap"), ("R09", "AI Literacy Study"),
    ("R10", "Deep Agent Efficiency"), ("R11", "Cross-Agent Portability"), ("R12", "Skill Generation Benchmark"),
    ("R13", "Open Source Accessibility"), ("R14", "Agent Context Efficiency"),
]  # fmt: skip
RESEARCH_BLOCKED = {
    "R04": "Nemotron VL·유료 호출 승인 필요",
    "R10": "외부 모델 키 필요(내장 실행기·로컬 Ollama는 준비됨)",
    "R11": "Claude·Codex 실제 실행 필요(연결부·실행기는 준비됨)",
}

NOT_RUN_REASON = "실험 기록 없음(합성 자료는 근거로 세지 않음)"

# 외부 모델 키가 필요한 측정 묶음을 로컬 모델로 잰 입력(sha256). 이 입력으로 나온 판정은 '실제 외부 연동 검증'으로
# 세지 않는다(external_verified). 판정(acceptance) 자체는 그대로다. 같은 기능을 외부 모델로 다시 재 입력 파일이 바뀌면
# 해시가 달라져 이 목록에서 빠진다. 2026-12-30 무료 독립 평가: 로컬 Ollama qwen2.5:1.5b, 외부 연결 0.
LOCAL_MODEL_INPUTS = {
    "C02": "58bd285556c5f7f347b25a13488917e5957405e62d453850b6cd59655d0692f5",
    "C04": "04eb8e7a3e819bb125a04d112cc30ce68239ff1a9d1aab5193be505a879da8de",
    "C05": "3e3208cf5a584aa9be47700874060ad170dea83be8b5c92e6f8ce18ae322b690",
}
WEIGHT = {"IMPLEMENTED": 1.0, "PARTIAL": 0.5, "NOT_STARTED": 0.0, "BLOCKED": 0.0}


def junit_files(path: Path | None) -> dict[str, Counter[str]]:
    """시험 파일별 passed·failed·skipped 수."""
    out: dict[str, Counter[str]] = {}
    if path is None:
        return out
    for case in ET.parse(path).getroot().iter("testcase"):
        name = (case.get("classname") or "").split(".")
        file = next((p + ".py" for p in name if p.startswith("test_")), None)
        if file is None:
            continue
        kind = (
            "failed"
            if case.find("failure") is not None or case.find("error") is not None
            else "skipped"
            if case.find("skipped") is not None
            else "passed"
        )
        out.setdefault(file, Counter())[kind] += 1
    return out


def check(paths: list[str], base: str) -> None:
    missing = [p for p in paths if not (ROOT / base / p).resolve().exists()]
    if missing:
        raise SystemExit(f"근거 파일이 없어요: {missing}")


def _kits() -> dict:
    from rag_studio.application import acceptance_kits

    return acceptance_kits.KITS


def kit_result(fid: str, accept_dir: Path) -> dict | None:
    """저장된 측정 입력을 다시 채점한다. 없거나 읽을 수 없으면 None."""
    from rag_studio.application import acceptance_kits

    path = accept_dir / f"{fid}.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("kit") != fid:
            return None
        return acceptance_kits.score(payload)
    except (OSError, ValueError):
        return None


def local_model_input(fid: str, accept_dir: Path) -> bool:
    """저장된 측정 입력이 로컬 모델로 잰 것으로 동결한 입력과 같으면 True."""
    path = accept_dir / f"{fid}.json"
    if fid not in LOCAL_MODEL_INPUTS or not path.is_file():
        return False
    return hashlib.sha256(path.read_bytes()).hexdigest() == LOCAL_MODEL_INPUTS[fid]


def _imports(path: Path, package: Path) -> set[Path]:
    """한 모듈이 가져오는 rag_studio 안 모듈 파일."""
    out: set[Path] = set()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return out
    here = path.parent
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            base = here
            for _ in range(max(0, node.level - 1)):
                base = base.parent
            if node.level == 0:
                if not (node.module or "").startswith("rag_studio"):
                    continue
                base = package.parent
            parts = (node.module or "").split(".") if node.module else []
            target = base.joinpath(*parts) if parts else base
            names = [a.name for a in node.names]
            for cand in [target.with_suffix(".py"), *(target / f"{n}.py" for n in names)]:
                if cand.is_file():
                    out.add(cand.resolve())
    return out


def reachable() -> set[Path]:
    """API·CLI·앱 진입점에서 import로 닿는 모듈(내부 기능 연결 판정)."""
    package = ROOT / APP.rstrip("/")
    roots = [package / "app.py", package / "cli.py", *(package / "api").glob("*.py")]
    seen: set[Path] = set()
    todo = [r.resolve() for r in roots if r.is_file()]
    while todo:
        cur = todo.pop()
        if cur in seen:
            continue
        seen.add(cur)
        todo.extend(_imports(cur, package) - seen)
    return seen


def _connected(modules: list[str], seen: set[Path]) -> bool:
    for m in modules:
        path = (ROOT / APP / m).resolve()
        outside = not path.is_relative_to((ROOT / APP).resolve())
        if outside or path.suffix != ".py" or "export_template" in path.parts:
            return True  # 저장소 스크립트·내보내기 패키지 파일은 그 자체가 진입점이다
        if path in seen:
            return True
    return False


def build(junit: dict[str, Counter[str]], accept_dir: Path = ACCEPT_DIR) -> dict:
    assert len(FEATURES) == 63 and len({f[0] for f in FEATURES}) == 63
    kits = _kits()
    seen = reachable()
    rows = []
    for fid, name, scope, status, reuse, modules, tests, note in FEATURES:
        check(modules, APP)
        check(tests, T)
        if status in ("IMPLEMENTED", "PARTIAL") and not modules:
            raise SystemExit(f"{fid}: 모듈 없이 {status}로 둘 수 없어요")
        ran = [junit.get(t, Counter()) for t in tests]
        tests_ok = bool(tests) and all(c["passed"] > 0 and c["failed"] == 0 for c in ran)
        kit = kits.get(fid)
        measured = kit_result(fid, accept_dir) if kit is not None else None
        if status == "BLOCKED":
            acceptance = "BLOCKED"
        elif kit is not None and status == "IMPLEMENTED":
            acceptance = measured["verdict"] if measured and measured["evidence"] else "EXTERNAL_VERIFICATION_PENDING"
        elif not (reuse and status == "IMPLEMENTED"):
            acceptance = "NOT_MET"  # 독립 자료·사람·실제 호스트가 필요한 기준
        elif not junit:
            acceptance = "NOT_RUN"
        else:
            acceptance = "PASS" if tests_ok else "FAIL"
        if measured and measured["evidence"] and acceptance in ("PASS", "FAIL"):
            basis = "independent_measurement"  # 개발에 쓰지 않은 자료로 잠근 test 문항에서 잰 실제 실행
        elif measured and measured["source"] == "independent":
            basis = "independent_insufficient"  # 독립 자료로 쟀지만 문항이 모자라(TOO_FEW) 판정하지 않음
        elif measured:
            basis = "synthetic_or_sample"  # 기록은 있지만 합성·예행 자료라 근거가 아님
        elif reuse and acceptance in ("PASS", "FAIL"):
            basis = "contract_tests"  # 기준이 '기존 계약·회귀 시험 통과'인 기능: junit 결과
        else:
            basis = ""
        rows.append(
            dict(
                id=fid,
                feature=name,
                scope=scope,
                status=status,
                acceptance=acceptance,
                v5_modules=";".join(modules),
                tests=";".join(tests),
                tests_passed=sum(c["passed"] for c in ran),
                tests_failed=sum(c["failed"] for c in ran),
                connected=_connected(modules, seen) if modules else False,
                needs=";".join(kit.needs) if kit else "",
                external=bool(kit and set(kit.needs) & EXTERNAL_NEEDS),
                external_exercised=bool(
                    kit and set(kit.needs) & EXTERNAL_NEEDS and measured and not local_model_input(fid, accept_dir)
                ),
                human=bool(kit and set(kit.needs) & HUMAN_NEEDS),
                measured=measured["verdict"] if measured else "",
                measured_source=measured["source"] if measured else "",
                evidence_basis=basis,
                note=note,
            )
        )
    for _sid, _name, modules, tests, _ in P2_SCOPE:
        check(modules, APP)
        check(tests, T)
    research = [
        dict(
            id=rid,
            research=name,
            status="BLOCKED" if rid in RESEARCH_BLOCKED else "NOT_RUN",
            reason=RESEARCH_BLOCKED.get(rid, NOT_RUN_REASON),
        )
        for rid, name in RESEARCH
    ]

    def pct(scope: str | None) -> float:
        rs = [r for r in rows if scope is None or r["scope"] == scope]
        return round(100 * sum(WEIGHT[r["status"]] for r in rs) / len(rs), 1)

    summary = {
        "features": len(rows),
        "status": dict(Counter(r["status"] for r in rows)),
        "acceptance": dict(Counter(r["acceptance"] for r in rows)),
        "implemented": sum(r["status"] == "IMPLEMENTED" for r in rows),
        "acceptance_pass": sum(r["acceptance"] == "PASS" for r in rows),
        "research_pass": 0,
        "research": dict(Counter(r["status"] for r in research)),
        "progress_pct": {"P0": pct("P0"), "P1": pct("P1"), "P2": pct("P2"), "all": pct(None)},
        "scope_counts": dict(Counter(r["scope"] for r in rows)),
        "weights": WEIGHT,
        "metrics": metrics(rows, research, junit),
        "acceptance_by_basis": {
            b: dict(Counter(r["acceptance"] for r in rows if r["evidence_basis"] == b))
            for b in ("independent_measurement", "independent_insufficient", "contract_tests", "synthetic_or_sample")
        },
    }
    return {
        "summary": summary,
        "features": rows,
        "research": research,
        "p2_scope": [dict(id=s[0], scope=s[1], note=s[4]) for s in P2_SCOPE],
    }


def _rate(num: int, den: int) -> dict:
    return {"value": round(100 * num / den, 1) if den else None, "num": num, "den": den}


def metrics(rows: list[dict], research: list[dict], junit: dict[str, Counter[str]]) -> dict:
    """진행률과 따로 보는 지표 8개(%). 분모가 0이거나 junit이 없으면 value는 None(미측정).

    - automated_tests_passed: junit 전체(시험 파일마다 한 번씩)의 통과/(통과+실패).
      건너뜀은 분모에 넣지 않고 따로 적는다.
      예전에는 기능마다 연결한 시험 수를 더해 여러 기능이 쓰는 시험 파일을 여러 번 셌다(2026-12-30 바로잡음).
    - external_verified: 외부 모델 키·실제 호스트가 필요한 기능 중, 외부 모델·실제 호스트로 잰 입력으로 PASS인 것.
      로컬 모델로 잰 입력(LOCAL_MODEL_INPUTS)의 PASS는 인수 판정은 그대로지만 여기에는 세지 않는다.
    """
    has_junit = bool(junit)
    impl = [r for r in rows if r["status"] == "IMPLEMENTED"]
    ext = [r for r in rows if r["external"]]
    human = [r for r in rows if r["human"]]
    ran = [r for r in rows if r["tests"]]
    total = sum(junit.values(), Counter())
    linked = {t for r in rows for t in r["tests"].split(";") if t}
    linked_total = sum((junit.get(t, Counter()) for t in linked), Counter())
    local_ok = sum(bool(r["tests"]) and r["tests_passed"] > 0 and r["tests_failed"] == 0 for r in rows)
    out = {
        "code_implemented": _rate(len(impl), len(rows)),
        "internally_connected": _rate(sum(r["connected"] for r in rows), len(rows)),
        "local_run_verified": _rate(local_ok, len(rows)) if has_junit else _rate(0, 0),
        "external_ready": _rate(sum(r["status"] == "IMPLEMENTED" for r in ext), len(ext)),
        "automated_tests_passed": (
            _rate(total["passed"], total["passed"] + total["failed"]) | {"skipped": total["skipped"]}
            if has_junit
            else _rate(0, 0)
        ),
        "external_verified": _rate(sum(r["acceptance"] == "PASS" and r["external_exercised"] for r in ext), len(ext)),
        "independent_research_accepted": _rate(sum(r["status"] == "PASS" for r in research), len(research)),
        "human_evaluated": _rate(sum(r["measured"] in ("PASS", "FAIL") for r in human), len(human)),
    }
    out["_note"] = {
        "ran_features": len(ran),
        "linked_test_files": len(linked),
        "linked_tests": {k: linked_total[k] for k in ("passed", "failed", "skipped")},
        "external_pass_local_model": sorted(
            r["id"] for r in ext if r["acceptance"] == "PASS" and not r["external_exercised"]
        ),
    }
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--junit", type=Path)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    result = build(junit_files(a.junit))
    if a.out:
        a.out.mkdir(parents=True, exist_ok=True)
        for key in ("features", "research"):
            with (a.out / f"{key}-trace.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(result[key][0]))
                w.writeheader()
                w.writerows(result[key])
        (a.out / "trace-summary.json").write_text(
            json.dumps(result["summary"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
