// 구성 적용 판정(P4-04): 왜 막혔는지, 무엇을 잃는지 보여 주고, 잃는 것은 하나씩 받아들여야 적용한다. 판정은 서버가 한다.
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, ApiError, errorMessage, type AdoptionEvent, type AdoptionVerdict } from "../../api/client";
import { Badge, Button, Card, Checkbox, Notice, Spinner, type Tone } from "../../components/ui";
import { formatTime } from "../../components/status";
import { tx, useLang } from "../../i18n/tx";

const REASON: Record<string, (n: number) => string> = {
  NEW_FAILURE: (n) => tx("새로 실패한 문항 {0}개", n),
  LESS_ACCURATE: (n) => tx("정답이 순수하게 {0}개 줄었어요", n),
  MORE_WRONG: (n) => tx("틀린 답이 {0}개 늘었어요", n),
  MORE_MIXED: (n) => tx("다른 값이 섞인 답이 {0}개 늘었어요", n),
  MORE_UNSUPPORTED: (n) => tx("근거 없이 답한 문항이 {0}개 늘었어요", n),
  PRIMARY_LOWER: () => tx("주 지표가 뚜렷하게 낮아졌어요"),
  LOST_CORRECT: (n) => tx("전에 맞힌 문항 {0}개를 놓쳐요", n),
  LOST_EVIDENCE: (n) => tx("근거를 찾던 문항 {0}개에서 근거를 놓쳐요", n),
  MORE_ABSTAINED: (n) => tx("답할 수 있는데 보류한 문항이 {0}개 늘었어요", n),
  SLOWER: () => tx("답이 느려졌어요"),
  COSTLIER: () => tx("비용이 늘었어요"),
  NO_GAIN: () => tx("점수가 나아지지 않았어요"),
  SMALL_SAMPLE: (n) => tx("비교한 문항이 {0}개로 적어 개선이라고 말할 수 없어요", n),
  NOT_CERTAIN: () => tx("차이가 우연일 수 있어요"),
  DIFFERENT_CASES: () => tx("두 평가의 문항이 달라요"),
  DIFFERENT_SCORED_CASES: () => tx("채점된 문항이 서로 달라요"),
  DIFFERENT_CONDITIONS: () => tx("두 평가의 조건이 달라요"),
};
const DECISION: Record<string, { tone: Tone; label: () => string }> = {
  adopt: { tone: "ok", label: () => tx("나아짐 확인") },
  review: { tone: "warn", label: () => tx("확인 필요") },
  blocked: { tone: "err", label: () => tx("적용 차단") },
  not_comparable: { tone: "neutral", label: () => tx("비교 불가") },
  stale: { tone: "warn", label: () => tx("오래된 평가") },
  unmeasured: { tone: "neutral", label: () => tx("미측정") },
};
const ACTION: Record<string, { tone: Tone; label: () => string }> = {
  baseline: { tone: "neutral", label: () => tx("기록 시작") },
  approve: { tone: "ok", label: () => tx("승인") },
  apply: { tone: "ok", label: () => tx("적용") },
  reject: { tone: "err", label: () => tx("거절") },
  blocked: { tone: "err", label: () => tx("차단") },
  rollback: { tone: "warn", label: () => tx("되돌리기") },
};
const SOURCE: Record<string, () => string> = {
  experiment: () => tx("실험"), builder: () => tx("빌더"), restore: () => tx("버전 되돌리기"), optimizer: () => tx("자동 최적화"),
  research: () => tx("자동 연구"), cycle: () => tx("개선 주기"), auto_design: () => tx("자동 구성"),
};

export const adoptionReason = (r: { code: string; count: number }) => REASON[r.code]?.(r.count) ?? r.code;

export function DecisionBadge({ decision }: { decision: string }) {
  const d = DECISION[decision];
  return <Badge tone={d?.tone}>{d?.label() ?? decision}</Badge>;
}

export function Verdict({ verdict }: { verdict: AdoptionVerdict }) {
  useLang();
  const seen = new Map(verdict.reasons.map((r) => [r.code, r]));
  return (
    <div className="stack">
      <p><DecisionBadge decision={verdict.decision} /> {verdict.rejected && <Badge tone="err">{tx("거절한 후보")}</Badge>}</p>
      {seen.size > 0 && <ul>{[...seen.values()].map((r) => <li key={r.code}>{adoptionReason(r)}</li>)}</ul>}
      {verdict.stale.length > 0 && <p>{tx("평가한 뒤에 자료나 문항이 바뀌었어요. 다시 평가해야 근거로 쓸 수 있어요.")}</p>}
      {verdict.decision === "unmeasured" && <p>{tx("지금 구성과 같은 조건에서 잰 기록이 없어 더 나은지 몰라요.")}</p>}
    </div>
  );
}

/** 잃는 것마다 따로 받아들인다. 모두 받아들여야 적용할 수 있다. */
export function AcceptLosses({ codes, reasons, value, onChange }: { codes: string[]; reasons: AdoptionVerdict["reasons"]; value: string[]; onChange: (v: string[]) => void }) {
  useLang();
  return (
    <fieldset className="stack">
      <legend>{tx("적용하면 잃는 것")}</legend>
      {codes.map((c) => (
        <Checkbox key={c} id={`accept-${c}`} label={tx("{0} — 받아들여요", adoptionReason(reasons.find((r) => r.code === c) ?? { code: c, count: 0 }))}
          checked={value.includes(c)} onChange={(e) => onChange(e.target.checked ? [...value, c] : value.filter((x) => x !== c))} />
      ))}
    </fieldset>
  );
}

/** 적용 요청이 거절됐을 때. 받아들이면 되는 것은 여기서 받아들이고 다시 보낸다. 막힌 후보에는 다시 보내는 버튼이 없다. */
export function AdoptionProblem({ error, onAccept, pending }: { error: unknown; onAccept?: (codes: string[]) => void; pending?: boolean }) {
  useLang();
  const [accepted, setAccepted] = useState<string[]>([]);
  if (!error) return null;
  const body = error instanceof ApiError ? error.body : null;
  const details = body?.details as (Partial<AdoptionVerdict> & { unaccepted?: string[] }) | null | undefined;
  const left = body?.code === "ADOPTION_REVIEW_REQUIRED" ? details?.must_accept ?? details?.unaccepted ?? [] : [];
  return (
    <Notice tone={left.length ? "warn" : "err"}>
      <div className="stack">
        <p>{errorMessage(error)}</p>
        {details?.decision && !left.length && <Verdict verdict={{ rejected: false, was_active: false, improved: false, must_accept: [], stale: [], ...details, decision: details.decision, reasons: details.reasons ?? [] }} />}
        {left.length > 0 && onAccept && <>
          <AcceptLosses codes={left} reasons={details?.reasons ?? []} value={accepted} onChange={setAccepted} />
          <div className="row"><Button disabled={pending || left.some((c) => !accepted.includes(c))} onClick={() => onAccept(accepted)}>{tx("받아들이고 적용")}</Button></div>
        </>}
      </div>
    </Notice>
  );
}

/** 승인·거절·적용·차단·되돌리기 기록. 고치거나 지울 수 없다. */
export function AdoptionLog({ pid }: { pid: string }) {
  useLang();
  const q = useQuery({ queryKey: ["adoption-events", pid], queryFn: () => api.get<AdoptionEvent[]>(`/projects/${pid}/adoption-events`), refetchOnMount: "always" });
  return (
    <Card title={tx("적용 기록")}>
      {q.isLoading && <Spinner />}
      {q.isError && <Notice tone="err">{errorMessage(q.error)}</Notice>}
      {q.data?.length === 0 && <p className="muted">{tx("아직 적용하거나 거절한 구성이 없어요.")}</p>}
      {!!q.data?.length && (
        <div className="table-scroll" tabIndex={0}><table className="table">
          <thead><tr><th>{tx("시각")}</th><th>{tx("한 일")}</th><th>{tx("버전")}</th><th>{tx("화면")}</th><th>{tx("이유")}</th></tr></thead>
          <tbody>{q.data.map((e) => (
            <tr key={e.id}>
              <td>{formatTime(e.created_at)}</td>
              <td><Badge tone={ACTION[e.action]?.tone}>{ACTION[e.action]?.label() ?? e.action}</Badge></td>
              <td>{e.previous_seq ? `v${e.previous_seq} → ` : ""}{e.version_seq ? `v${e.version_seq}` : "—"}</td>
              <td>{SOURCE[e.source]?.() ?? e.source}</td>
              <td>{[...(e.detail.verdict?.reasons ?? []).map((r) => (typeof r === "string" ? REASON[r]?.(0) ?? r : adoptionReason(r))), e.detail.note].filter(Boolean).join(" · ") || "—"}</td>
            </tr>
          ))}</tbody>
        </table></div>
      )}
    </Card>
  );
}
