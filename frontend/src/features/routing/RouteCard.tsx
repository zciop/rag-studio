// 자동 선택 이유: RAG가 필요한지, 어떤 구조와 모델이 맞는지와 그 까닭. 규칙으로 고른 출발점이며 평가 결과가 아니다.
import { Link } from "react-router-dom";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, errorMessage, type RoutePlan, type RouteReason } from "../../api/client";
import { Badge, Button, Card, Notice, Spinner, type Tone } from "../../components/ui";
import { tx, useLang } from "../../i18n/tx";

const NAME: Record<string, () => string> = {
  basic: () => tx("기본 검색 RAG"), hybrid: () => tx("혼합 검색 RAG"), sql: () => tx("표 직접 계산 (SQL)"), corrective: () => tx("다시 찾는 RAG"),
  graph: () => tx("문서 연결 RAG"), multimodal: () => tx("그림·차트 읽기"), agentic: () => tx("스스로 계획하는 에이전트"),
};
const WHAT: Record<string, () => string> = {
  basic: () => tx("핵심어가 든 문장을 빠르게 찾아요."),
  hybrid: () => tx("두 가지 방법으로 찾은 결과를 합쳐 놓치는 자료를 줄여요."),
  sql: () => tx("엑셀·CSV의 값을 모델이 짐작하지 않고 직접 계산해요."),
  corrective: () => tx("찾은 자료가 부족하면 한 번 더 찾아요."),
  graph: () => tx("문서가 서로 가리키는 곳을 따라가 찾아요."),
  multimodal: () => tx("그림, 차트, 스캔한 쪽의 내용을 읽어 자료에 더해요."),
  agentic: () => tx("여러 도구를 스스로 골라 쓰는 방식이에요."),
};
const STATUS: Record<string, { tone: Tone; label: () => string }> = {
  ready: { tone: "ok", label: () => tx("사용 가능") },
  setup: { tone: "warn", label: () => tx("준비 필요") },
  not_needed: { tone: "neutral", label: () => tx("필요 없음") },
  unsupported: { tone: "neutral", label: () => tx("아직 지원 안 함") },
};
const WHY: Record<string, (v: Record<string, unknown>) => string> = {
  GREETING: () => tx("인사말이라 자료를 찾지 않아도 돼요."),
  ARITHMETIC: () => tx("숫자만 있는 계산이라 직접 계산했어요. 자료나 모델을 쓰지 않았어요."),
  ASKS_ABOUT_SOURCES: () => tx("자료에서 답을 찾아야 하는 질문이에요."),
  ONLY_SPREADSHEETS: (v) => tx("자료 {0}개가 모두 엑셀·CSV예요.", v.count),
  NUMERIC_PURPOSE: () => tx("합계나 비율처럼 값을 계산하려는 목적이에요."),
  SMALL_CORPUS: (v) => tx("자료가 {0}자로 짧아 직접 읽는 편이 빨라요.", v.chars),
  SEARCH_NEEDED: (v) => tx("자료 {0}개, 조각 {1}개에서 찾아야 해요.", v.documents, v.chunks),
  LIGHTEST: () => tx("가장 가볍고 빨라요."),
  RESOURCE_LIMIT: () => tx("PC 자원이나 자료 양을 생각해 가벼운 구조가 맞아요."),
  PREFERS_SPEED: () => tx("응답 속도를 먼저 골랐어요."),
  KEYWORD_AND_MEANING: () => tx("핵심어와 뜻을 함께 비교해요."),
  TWO_KEYWORD_METHODS: () => tx("핵심어를 두 방법으로 비교해요. 뜻 검색 모델은 아직 설치되지 않았어요."),
  SPREADSHEETS_FOUND: (v) => tx("엑셀·CSV 자료가 {0}개 있어요.", v.count),
  NO_SPREADSHEETS: () => tx("엑셀·CSV 자료가 없어요."),
  RETRY_WHEN_WEAK: () => tx("첫 검색이 약할 때만 한 번 더 찾아요."),
  REFERENCES_FOUND: (v) => tx("다른 문서를 가리키는 조각이 {0}개 있어요.", v.count),
  NO_REFERENCES: () => tx("서로 가리키는 문서를 찾지 못했어요."),
  IMAGE_REGIONS_FOUND: (v) => tx("아직 읽지 않은 그림 영역이 {0}개 있어요.", v.count),
  NO_IMAGE_REGIONS: () => tx("읽어야 할 그림 영역이 없어요."),
  PDF_NOT_CHECKED: (v) => tx("PDF {0}개의 읽기 점검을 아직 하지 않았어요.", v.count),
  VISION_READER_MISSING: () => tx("그림을 읽을 로컬 모델이 없어요."),
  NOT_IMPLEMENTED: () => tx("이 앱에 아직 구현하지 않아 추천하지 않아요."),
  CALCULATED_NOT_GENERATED: () => tx("모델이 숫자를 만들지 않고 표의 값으로 계산해요."),
  COMPLEX_TASK: () => tx("여러 근거를 이어야 하는 과업이에요."),
  EXACT_TERMS_TASK: () => tx("모델명이나 오류 코드처럼 정확한 말을 찾아야 해요."),
  BALANCED_START: () => tx("대부분의 문서에 무난한 출발점이에요."),
  NEEDS_SYNTHESIS: () => tx("요약, 비교, 설명이 필요해요."),
  SEVERAL_PARTS: () => tx("한 번에 여러 가지를 물어요."),
  SIMPLE_LOOKUP: () => tx("원문에서 찾으면 되는 단순한 일이라 모델이 없어도 돼요."),
  NUMERIC_LOOKUP: () => tx("값은 표에서 찾거나 직접 계산하므로 모델이 없어도 돼요."),
  LOCAL_FIRST: (v) => tx("이 컴퓨터에 설치된 {0} 모델을 먼저 써요.", v.model),
  LOCAL_MODEL_MISSING: () => tx("설치된 로컬 모델이 없어 원문 문장으로 답해요."),
  LOCAL_UNKNOWN: () => tx("로컬 모델이 있는지 확인하지 못해 원문 문장으로 답해요."),
  HELD_LOCALLY: () => tx("로컬에서 답을 보류했어요."),
  HIGH_NOT_NEEDED: () => tx("지금은 더 큰 모델이 필요하지 않아요."),
  RECOVER_FIRST: (v) => tx("아직 읽지 않은 그림 영역 {0}개가 있어요. 먼저 읽기 점검을 하세요.", v.count),
  PERSONAL_DATA_FOUND: (v) => tx("개인정보로 보이는 글 {0}개가 있어 외부 모델을 막아 두었어요.", v.count),
};
const BLOCKED: Record<string, () => string> = {
  EXTERNAL_BLOCKED: () => tx("외부 전송이 꺼져 있어요"),
  BUDGET_ZERO: () => tx("비용 한도가 0원이에요"),
  BUDGET_EXCEEDED: () => tx("남은 비용 한도가 모자라요"),
  PRICE_UNKNOWN: () => tx("모델 단가를 몰라요"),
  PERSONAL_DATA: () => tx("자료에 개인정보로 보이는 글이 있어요"),
  RUN_MODE_BLOCKED: () => tx("지금 실행 모드에서는 부를 수 없어요"),
  PROJECT_LOCAL_ONLY: () => tx("이 프로젝트는 외부로 보내지 않기로 했어요"),
  PROJECT_FREE_ONLY: () => tx("이 프로젝트는 무료로만 쓰기로 했어요"),
};
export const architectureName = (id: string) => NAME[id]?.() ?? id;
export const routeReason = (r: RouteReason) => WHY[r.code]?.(r.values) ?? r.code;

export function RouteCard({ pid, plan, onUse, disabled }: { pid: string; plan: RoutePlan; onUse?: (spec: NonNullable<RoutePlan["architectures"][number]["spec"]>) => void; disabled?: boolean }) {
  useLang();
  const chosen = plan.architectures.find((a) => a.id === plan.recommended);
  const up = plan.model.upgrade;
  return (
    <Card title={tx("자동으로 고른 방법")}>
      {!plan.rag.needed ? <Notice>{tx("RAG를 만들지 않아도 돼요.")} {plan.rag.reasons.map(routeReason).join(" ")}{" "}
        <Link to={`/projects/${pid}/sources`}>{plan.rag.instead === "sheet" ? tx("자료에서 직접 계산하기") : tx("자료 바로 읽기")}</Link></Notice> : null}
      <p><strong>{NAME[plan.recommended]?.() ?? plan.recommended}</strong> <Badge tone="ok">{tx("추천")}</Badge> {chosen?.experimental && <Badge tone="warn">{tx("실험적")}</Badge>}</p>
      <p>{WHAT[plan.recommended]?.()} {plan.reasons.map(routeReason).join(" ")}</p>
      {plan.before.map((r) => <Notice key={r.code} tone="warn">{routeReason(r)} {r.code === "RECOVER_FIRST" && <Link to={`/projects/${pid}/sources`}>{tx("자료 확인")}</Link>}</Notice>)}
      <p>{tx("답변 모델: {0}", plan.model.tier === "local" ? tx("이 컴퓨터의 모델 {0}", plan.model.model) : tx("쓰지 않음"))} · {plan.model.reasons.map(routeReason).join(" ")}</p>
      {up.suggested && <Notice>{tx("더 큰 외부 모델 {0}로 다시 답할 수 있어요. 보내기 전에 비용과 전송 동의를 따로 물어요.", up.model)}</Notice>}
      <p className="muted">{tx("규칙으로 고른 출발점이에요. 실제 품질은 평가해야 알 수 있어요.")}</p>
      <details>
        <summary>{tx("다른 방법과 고르지 않은 이유")}</summary>
        <ul className="stack">
          {plan.architectures.map((a) => (
            <li key={a.id}>
              <div className="row wrap"><strong>{NAME[a.id]?.() ?? a.id}</strong><Badge tone={STATUS[a.status]?.tone}>{STATUS[a.status]?.label() ?? a.status}</Badge>{a.experimental && <Badge tone="warn">{tx("실험적")}</Badge>}
                {onUse && a.spec && <Button size="sm" disabled={disabled} onClick={() => onUse(a.spec!)}>{tx("{0} 적용", NAME[a.id]?.() ?? a.id)}</Button>}</div>
              <p>{WHAT[a.id]?.()} {a.reasons.map(routeReason).join(" ")}</p>
            </li>
          ))}
        </ul>
        <p>{tx("더 큰 외부 모델: {0}", up.status === "available" ? tx("동의하면 쓸 수 있어요") : up.blockers.map((b) => BLOCKED[b]?.() ?? tx("연결 설정이 필요해요")).join(" · "))}</p>
        <p className="mono muted">{tx("규칙 v{0}", plan.version)} · {plan.recommended} · {[...plan.reasons, ...plan.model.reasons].map((r) => r.code).join(", ")}</p>
      </details>
    </Card>
  );
}

/** 답을 받은 뒤 사용자가 열 때만 이유를 계산한다. 모델을 부르지 않는다. */
export function RouteWhy({ pid, question, runId, snapshotId }: { pid: string; question: string; runId: string; snapshotId?: string }) {
  useLang();
  const [open, setOpen] = useState(false);
  const plan = useQuery({ queryKey: ["routing-run", pid, runId], enabled: open, queryFn: () => api.post<RoutePlan>(`/projects/${pid}/routing`, { question, run_id: runId, snapshot_id: snapshotId }) });
  return (
    <div className="stack">
      <div><Button aria-expanded={open} onClick={() => setOpen(!open)}>{tx("이 질문에 맞는 방법 보기")}</Button></div>
      {open && (plan.isError ? <Notice tone="warn">{errorMessage(plan.error)}</Notice> : plan.data ? <RouteCard pid={pid} plan={plan.data} /> : <Spinner label={tx("알맞은 방법을 고르는 중")} />)}
    </div>
  );
}
