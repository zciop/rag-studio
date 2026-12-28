// v6.1 Evidence DNA 영수증 — 5단계 실측 ms 타임라인·QUOTE VERIFIED 배지·사람 검토 보류 배지.
// 모든 값은 백엔드 응답(stage_timings·quote_verification·evidence_dna)의 실제 필드에서만 온다.
import type { EvaluationEvidenceReceipt, EvidenceDna, GateInfo, QuoteState, StageTiming } from "../../api/client";
import { Badge } from "../../components/ui";
import { localeTag, sx, tx, useLang } from "../../i18n/tx";

const STAGE_LABEL: Record<string, () => string> = {
  retrieve: () => tx("검색"),
  rerank: () => tx("재순위"),
  gate: () => tx("독해 게이트"),
  verify: () => tx("인용 검증"),
  format: () => tx("정리"),
};

const STATUS: Record<string, { tone: "ok" | "warn" | "err" | "neutral"; label: () => string }> = {
  verified: { tone: "ok", label: () => tx("영수증 검증됨") },
  review_required: { tone: "warn", label: () => tx("사람 검토 보류") },
  unverified: { tone: "warn", label: () => tx("원문 대조 전") },
  abstained: { tone: "warn", label: () => tx("보류") },
  error: { tone: "err", label: () => tx("생성 오류") },
  retrieve_only: { tone: "neutral", label: () => tx("검색만 실행") },
};

const REVIEW_REASON: Record<string, () => string> = {
  low_confidence_cells: () => tx("저신뢰·미검증 셀"),
  quote_unverified: () => tx("인용 원문 대조 불일치"),
  quote_not_checked: () => tx("인용 대조 안 됨"),
  quote_numbers_missing: () => tx("근거에 없는 숫자"),
  answer_truncated: () => tx("출력 한도에서 잘린 답"),
  machine_read_source: () => tx("원본 이미지와 대조 안 함"),
};

export function fmtMs(ms: number | null): string {
  if (ms === null) return "—";
  return `${ms.toFixed(ms >= 100 ? 0 : 1)} ms`;
}

/** 5단계 타임라인 바. 측정하지 않은 단계는 0이 아니라 — 로 둔다(가짜 숫자 금지). */
export function StageTimeline({ timings }: { timings: StageTiming[] }) {
  useLang();
  const total = timings.reduce((sum, t) => sum + (t.measured && t.duration_ms !== null ? t.duration_ms : 0), 0);
  return (
    <ol className="stage-timeline" aria-label={tx("단계별 시간")}>
      {timings.map((t) => {
        const measured = t.measured && t.duration_ms !== null;
        const pct = measured && total > 0 && t.duration_ms !== null ? Math.max(2, (t.duration_ms / total) * 100) : 0;
        return (
          <li key={t.key} className="stage-timeline__step" data-measured={t.measured}>
            <span className="stage-timeline__label">{STAGE_LABEL[t.key]?.() ?? t.key}</span>
            <span className="stage-timeline__track" aria-hidden="true">
              {measured && <span className="stage-timeline__fill" style={{ width: `${pct}%` }} />}
            </span>
            <span className="stage-timeline__ms mono">{fmtMs(t.duration_ms)}</span>
          </li>
        );
      })}
    </ol>
  );
}

/** 인용 근거가 원문 청크 글에 그대로 있는지 대조한 결과 배지. 글자가 같다는 뜻이지 답이 맞다는 뜻은 아니다. */
export function QuoteBadge({ verified, state, machineRead }: {
  verified: boolean | null | undefined;
  state?: QuoteState | null;
  machineRead?: boolean;
}) {
  useLang();
  if (verified === true && machineRead) return <Badge tone="warn">{tx("읽은 글과 일치 · 원본 미대조")}</Badge>;
  if (verified === false && state === "paraphrased") return <Badge tone="neutral">{tx("바꿔 쓴 문장 · 뜻 미확인")}</Badge>;
  if (verified === false && state === "numbers_missing") return <Badge tone="warn">{tx("근거에 없는 숫자")}</Badge>;
  if (verified === true && state === "calculated") return <Badge tone="ok">{tx("표의 칸에서 계산")}</Badge>;
  if (verified === true) return <Badge tone="ok">QUOTE VERIFIED</Badge>;
  if (verified === false) return <Badge tone="warn">{tx("원문 대조 불일치")}</Badge>;
  return <Badge tone="neutral">{tx("대조 전")}</Badge>;
}

export function TrapBadge() {
  useLang();
  return <Badge tone="warn">{tx("함정 질문 · 답 없음")}</Badge>;
}

/** 저신뢰·미검증 셀이나 인용 불일치로 사람 검토가 필요한 경우의 보류 배지. */
export function HumanReviewBadge({ dna }: { dna: EvidenceDna | null | undefined }) {
  useLang();
  if (!dna) return null;
  const cells = dna.cells?.needs_human_review ?? 0;
  const pending = Math.max(cells, dna.human_review?.required ? 1 : 0);
  if (pending <= 0) return null;
  return <Badge tone="warn">{tx("사람 검토 보류 {0}", pending)}</Badge>;
}

function GateRow({ gate }: { gate: GateInfo }) {
  useLang();
  if (!gate.enabled) return null;
  return (
    <div className="dna-receipt__row">
      <strong>{tx("독해 게이트(Reader Gate)")}</strong>
      <Badge tone={gate.open ? "ok" : "warn"}>{gate.open ? tx("열림") : tx("닫힘")}</Badge>
      {gate.score !== null && gate.threshold !== null && (
        <span className="mono">
          {tx("점수 {0} · 문턱 {1}", gate.score, gate.threshold)}
        </span>
      )}
      {gate.reason && <span>{sx(gate.reason)}</span>}
    </div>
  );
}

/** Evidence DNA 영수증: 근거 상태·게이트 판정·보류 사유·실측 토큰/비용. */
export function EvidenceDnaReceipt({ dna }: { dna: EvidenceDna | null | undefined }) {
  useLang();
  if (!dna) return null;
  const st = STATUS[dna.status] ?? { tone: "neutral" as const, label: () => dna.status };
  const cells = dna.cells;
  const locale = localeTag();
  const tokens = dna.tokens.measured
    ? `${(dna.tokens.input ?? 0).toLocaleString(locale)} / ${(dna.tokens.output ?? 0).toLocaleString(locale)}`
    : tx("측정 안 됨");
  const cost = dna.cost.measured
    ? tx("{0}원", (dna.cost.amount ?? 0).toLocaleString(locale))
    : tx("측정 안 됨");
  return (
    <div className="dna-receipt" aria-label={tx("근거 영수증")}>
      <div className="dna-receipt__row">
        <span>{tx("근거 상태")}</span>
        <Badge tone={st.tone}>{st.label()}</Badge>
        <QuoteBadge verified={dna.quote_verified} state={dna.quote?.quote_state} machineRead={dna.quote?.machine_read} />
        {dna.human_review?.reasons?.map((r) => (
          <Badge key={r} tone="warn">
            {REVIEW_REASON[r]?.() ?? r}
          </Badge>
        ))}
      </div>
      <GateRow gate={dna.gate} />
      {dna.abstain_reason && (
        <div className="dna-receipt__row">
          <strong>{tx("보류 사유")}</strong>
          <span>{sx(dna.abstain_reason)}</span>
        </div>
      )}
      <div className="dna-receipt__row">
        <strong>{tx("사람 검토 보류")}</strong>
        <Badge tone={cells.needs_human_review > 0 ? "warn" : "ok"}>
          {tx("셀 {0}개", cells.needs_human_review)}
        </Badge>
        <span>{tx("검증 셀 {0} / 전체 {1}", cells.verified, cells.total)}</span>
        {(cells.stored_formula_used ?? 0) > 0 && (
          <span>{tx("Excel이 저장한 수식 결과 {0}개 사용 · 다시 계산해 확인하지 못했어요", cells.stored_formula_used)}</span>
        )}
        {(cells.human_approved_used ?? 0) > 0 && (
          <span>{tx("사람이 원본과 비교해 승인한 칸 {0}개 사용", cells.human_approved_used)}</span>
        )}
        {(cells.filled_formula_used ?? 0) > 0 && (
          <span>{tx("파일에 결과가 없어 직접 계산한 수식 값 {0}개 사용", cells.filled_formula_used ?? 0)}</span>
        )}
      </div>
      <div className="dna-receipt__row">
        <strong>{tx("토큰")}</strong>
        <span className="mono">{tokens}</span>
        <strong>{tx("비용")}</strong>
        <span className="mono">{cost}</span>
        {dna.stage_total_ms !== null && (
          <>
            <strong>{tx("단계 합계")}</strong>
            <span className="mono">{fmtMs(dna.stage_total_ms)}</span>
          </>
        )}
      </div>
    </div>
  );
}

/** 평가 리포트 전체의 Evidence DNA 영수증 집계(문항별 evidence_dna 합계). */
export function EvaluationReceiptCard({ receipt }: { receipt: EvaluationEvidenceReceipt }) {
  useLang();
  const locale = localeTag();
  const gate = receipt.gate;
  return (
    <div className="dna-receipt" aria-label={tx("근거 영수증")}>
      <div className="dna-receipt__row">
        <strong>QUOTE VERIFIED</strong>
        <Badge tone={receipt.quote.unverified > 0 ? "warn" : "ok"}>
          {tx("{0} / {1}문항", receipt.quote.verified, receipt.cases)}
        </Badge>
        <span>{tx("대조 전 {0} · 불일치 {1}", receipt.quote.not_checked, receipt.quote.unverified)}</span>
      </div>
      <div className="dna-receipt__row">
        <strong>{tx("함정 질문")}</strong>
        <Badge tone={receipt.traps.total > 0 && receipt.traps.abstained < receipt.traps.total ? "warn" : "neutral"}>
          {tx("{0} / {1} 보류", receipt.traps.abstained, receipt.traps.total)}
        </Badge>
      </div>
      <div className="dna-receipt__row">
        <strong>{tx("독해 게이트(Reader Gate)")}</strong>
        {gate.enabled > 0 ? (
          <Badge tone="neutral">{tx("켬 {0} · 열림 {1} · 닫힘 {2}", gate.enabled, gate.open, gate.closed)}</Badge>
        ) : (
          <span>{tx("꺼짐")}</span>
        )}
      </div>
      <div className="dna-receipt__row">
        <strong>{tx("사람 검토 보류")}</strong>
        <Badge tone={receipt.human_review.required > 0 ? "warn" : "ok"}>
          {tx("{0}문항", receipt.human_review.required)}
        </Badge>
        <span>
          {tx("저신뢰·미검증 셀 {0}개 · 답변에 쓴 미검증 셀 {1}개", receipt.human_review.low_confidence_cells, receipt.unverified_cells_used_in_answer)}
        </span>
      </div>
      <div className="dna-receipt__row">
        <strong>{tx("토큰")}</strong>
        <span className="mono">
          {receipt.tokens.input.toLocaleString(locale)} / {receipt.tokens.output.toLocaleString(locale)}
        </span>
        <strong>{tx("비용")}</strong>
        <span className="mono">{tx("{0}원", receipt.cost.amount.toLocaleString(locale))}</span>
      </div>
    </div>
  );
}
