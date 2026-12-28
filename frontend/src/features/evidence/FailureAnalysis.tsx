// 17 실패 분석: 관찰한 사실, 원인 가설, 실험으로 확인한 결과를 따로 보여 준다. 원인 확정은 사람이 한다.
import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type CaseAnalysis, type FailureBreakdownData, type CaseHypothesis, type CaseMeasures, type CaseObservation, type CaseOutcome, type CaseVerification } from "../../api/client";
import { Badge, Button, Card, Notice, Spinner, type Tone } from "../../components/ui";
import { Modal } from "../../components/Modal";
import { localeTag, sx, tx, useLang } from "../../i18n/tx";
import { fmtMs } from "./EvidenceReceipt";

const STAGE: Record<string, () => string> = { run: () => tx("실행"), retrieval: () => tx("검색"), context: () => tx("컨텍스트"), structure: () => tx("구조화"), answer: () => tx("답변") };
const OUTCOME: Record<CaseOutcome, { tone: Tone; label: () => string }> = {
  mixed: { tone: "warn", label: () => tx("값 섞임") },
  right: { tone: "ok", label: () => tx("맞음") },
  wrong: { tone: "err", label: () => tx("틀림") },
  held: { tone: "warn", label: () => tx("보류") },
  error: { tone: "err", label: () => tx("오류") },
  unknown: { tone: "neutral", label: () => tx("판정 안 됨") },
};
const OPS: Record<string, () => string> = {
  lookup: () => tx("값 찾기"), difference: () => tx("차이"), percent_change: () => tx("증감률"), average: () => tx("평균"), sum: () => tx("합계"),
  ratio: () => tx("비율"), percent_of: () => tx("비중"), share: () => tx("비중"), count: () => tx("개수"), which: () => tx("기간 찾기"),
  extreme: () => tx("최댓값·최솟값"), range: () => tx("범위"), top: () => tx("항목 찾기"), years: () => tx("기간 목록"),
};
const op = (x: unknown) => OPS[String(x)]?.() ?? String(x ?? "—");
const list = (x: unknown) => (Array.isArray(x) ? x.join(", ") : String(x ?? "—"));
const ANSWERED: Record<string, () => string> = { answered: () => tx("답함"), abstained: () => tx("보류"), error: () => tx("오류") };

const OBSERVED: Record<string, (ok: boolean | null, a: unknown[]) => string> = {
  other_values_said: () => tx("정답 값과 함께 다른 값도 답했어요"),
  run_ok: (ok, a) => ok ? tx("실행이 오류 없이 끝났어요") : tx("실행이 오류로 끝났어요: {0}", a[0]),
  gold_in_snapshot: (ok) => ok ? tx("정답 근거가 평가에 쓴 자료에 있어요") : tx("정답 근거가 평가에 쓴 자료에 없어요"),
  gold_retrieved: (_, a) => tx("정답 근거 {1}개 중 {0}개를 검색했어요", a[0], a[1]),
  gold_supplied: (_, a) => tx("정답 근거 {1}개 중 {0}개가 답변 단계에 전달됐어요", a[0], a[1]),
  gold_cells_confirmed: (_, a) => tx("정답 근거의 표 칸: 확인 {0}개, 보류 {1}개", a[0], a[1]),
  gold_regions_read: (ok, a) => ok ? tx("정답 근거 쪽에 읽지 않은 그림이 없어요") : tx("정답 근거 쪽에 읽지 않은 그림 영역이 {0}개 있어요", a[0]),
  reference_in_source: (ok) => ok ? tx("정답의 숫자가 정답 근거의 글에 있어요") : tx("정답의 숫자가 정답 근거의 글에 없어요"),
  reference_in_cells: (ok) => ok ? tx("정답의 숫자가 표 칸으로 읽혔어요") : tx("정답의 숫자가 글에는 있지만 표 칸으로는 읽히지 않았어요"),
  table_used: (_, a) => tx("표에서 계산했어요: {0}, 칸 {1}개", op(a[0]), a[1]),
  cells_in_gold: (_, a) => tx("계산에 쓴 칸 {1}개 중 {0}개가 정답 근거에 있어요", a[0], a[1]),
  period_matches: (_, a) => tx("물은 연도 {0} · 쓴 칸의 연도 {1}", list(a[0]), list(a[1])),
  number_held: (_, a) => tx("숫자 확인에서 {0} 칸의 답을 보류했어요", a[1] ?? "—"),
  held_value_is_reference: (ok) => ok ? tx("보류한 칸의 값이 정답과 같아요") : tx("보류한 칸의 값이 정답과 달라요"),
  not_computed: (_, a) => tx("‘{0}’ 계산에 쓸 값을 표에서 찾지 못했어요", op(a[0])),
  numbers_excluded: (_, a) => tx("숫자 {0}개를 물은 값이 아니라고 표시했어요", a[0]),
  answer_status: (_, a) => tx("답변 상태: {0}", ANSWERED[String(a[0])]?.() ?? a[0]),
  cited_gold: (ok) => ok ? tx("인용이 정답 근거와 겹쳐요") : tx("인용이 정답 근거와 겹치지 않아요"),
  answered_unanswerable: () => tx("자료에 답이 없는 질문인데 답했어요"),
  answer_matches: (ok) => ok ? tx("답이 기대한 답과 같아요") : tx("답이 기대한 답과 달라요"),
  scale_differs: () => tx("답과 정답이 자릿수만 달라요"),
  human_score: (_, a) => tx("사람 평가 점수: {0}", a[0]),
};
export const observed = (o: CaseObservation) => OBSERVED[o.code]?.(o.ok, o.args) ?? o.code;

const STRENGTH = { strong: () => tx("근거 강함"), medium: () => tx("근거 보통"), weak: () => tx("근거 약함") } as const;
const STATE: Record<CaseHypothesis["state"], { tone: Tone; label: () => string }> = {
  confirmed: { tone: "ok", label: () => tx("사람이 확정") },
  supported: { tone: "ok", label: () => tx("실험으로 뒷받침됨") },
  running: { tone: "neutral", label: () => tx("실험 중") },
  refuted: { tone: "neutral", label: () => tx("실험으로 해결 안 됨") },
  inconclusive: { tone: "warn", label: () => tx("실험으로 판단 못 함") },
  untested: { tone: "neutral", label: () => tx("가설 · 확인 전") },
};
const EXPERIMENT: Record<string, () => string> = {
  more_candidates: () => tx("검색 후보 늘리기"),
  table_calc: () => tx("표에서 계산하기 켜기"),
  more_evidence: () => tx("답변에 넘기는 근거 늘리기"),
  fewer_sentences: () => tx("답변 문장을 하나로 줄이기"),
};
const BLOCKED: Record<string, () => string> = {
  TEST_SPLIT: () => tx("최종 test 문항으로는 개선 실험을 할 수 없어요"),
  LOCAL_ONLY: () => tx("개선 실험은 로컬 실행에서만 지원해요"),
  EXTERNAL: () => tx("외부 RAG 평가는 여기서 실험할 수 없어요"),
  NOT_FINISHED: () => tx("평가가 끝난 뒤 실험할 수 있어요"),
  NO_CHANGE: () => tx("이 구성에는 바꿀 값이 없어요"),
  INVALID: () => tx("바꾼 구성이 검증을 통과하지 못했어요"),
};
const show = (v: unknown) => (v === true ? tx("켬") : v === false ? tx("끔") : v === null || v === undefined ? "—" : String(v));
const pct = (v: number | null) => (v === null ? "—" : `${(v * 100).toFixed(1)}%`);

type Ask = { cause: string; label: string; id: string; changes: { node: string; path: string; from: unknown; to: unknown }[] };

function BeforeAfter({ before, after }: { before: CaseMeasures; after: CaseMeasures }) {
  const won = (v: number | null) => (v === null ? "—" : tx("{0}원", v.toLocaleString(localeTag())));
  const rows: [string, string, string][] = [
    [tx("정확도"), pct(before.accuracy), pct(after.accuracy)],
    [tx("오답률"), pct(before.wrong_rate), pct(after.wrong_rate)],
    [tx("보류율"), pct(before.held_rate), pct(after.held_rate)],
    [tx("맞음 / 틀림 / 보류 / 오류"), [before.right, before.wrong, before.held, before.error].join(" / "), [after.right, after.wrong, after.held, after.error].join(" / ")],
    [tx("판정 안 된 문항"), String(before.unknown), String(after.unknown)],
    [tx("응답 시간 p50 · p95"), `${fmtMs(before.latency_ms.p50)} · ${fmtMs(before.latency_ms.p95)}`, `${fmtMs(after.latency_ms.p50)} · ${fmtMs(after.latency_ms.p95)}`],
    [tx("최대 메모리"), before.peak_rss_mib === null ? "—" : `${Math.round(before.peak_rss_mib)} MiB`, after.peak_rss_mib === null ? "—" : `${Math.round(after.peak_rss_mib)} MiB`],
    [tx("비용"), won(before.cost), won(after.cost)],
  ];
  return (
    <div className="table-scroll" tabIndex={0}><table className="table">
      <thead><tr><th>{tx("항목")}</th><th className="num">{tx("변경 전")}</th><th className="num">{tx("변경 후")}</th></tr></thead>
      <tbody>{rows.map(([name, a, b]) => <tr key={name}><td>{name}</td><td className="num">{a}</td><td className="num">{b}</td></tr>)}</tbody>
    </table></div>
  );
}

const VERDICT: Record<CaseVerification["verdict"], () => string> = {
  supported: () => tx("이 문항이 맞게 바뀌었어요. 가설을 뒷받침해요."),
  refuted: () => tx("이 문항은 맞게 바뀌지 않았어요."),
  inconclusive: () => tx("실행이 끝나지 못했거나 판정할 수 없어요."),
  running: () => tx("같은 문항으로 다시 평가하고 있어요."),
};

export function FailureAnalysis({ pid, eid, crid }: { pid: string; eid: string; crid: string }) {
  useLang();
  const qc = useQueryClient();
  const path = `/projects/${pid}/evaluations/${eid}/cases/${crid}`;
  const key = ["case-analysis", pid, eid, crid];
  const q = useQuery({
    queryKey: key,
    queryFn: () => api.get<CaseAnalysis>(`${path}/analysis`),
    refetchInterval: (x) => (x.state.data?.verifications.some((v) => v.status === "running") ? 2000 : false),
  });
  const [ask, setAsk] = useState<Ask | null>(null);
  const done = () => void qc.invalidateQueries({ queryKey: key });
  const again = useMutation({ mutationFn: () => api.post(`${path}:reproduce`), onSuccess: done });
  const run = useMutation({
    mutationFn: (a: Ask) => api.post(`${path}:experiment`, { cause: a.cause, experiment: a.id, confirmed: true }),
    onSuccess: () => { setAsk(null); done(); },
  });
  if (q.isLoading) return <Card title={tx("관찰한 사실")}><Spinner /></Card>;
  if (q.isError || !q.data) return <Notice tone="err">{errorMessage(q.error)}</Notice>;
  const d = q.data;
  const seen = Object.fromEntries(d.observations.map((o) => [o.code, o]));
  return (
    <>
      <Card title={tx("관찰한 사실")} actions={<Badge tone={OUTCOME[d.outcome].tone}>{OUTCOME[d.outcome].label()}</Badge>}>
        <p className="field__hint">{tx("실행 기록과 원문에서 그대로 확인한 것만 적어요. 원인은 아래 가설에 따로 적어요.")}</p>
        <ul className="hyp-list" aria-label={tx("관찰한 사실")}>
          {d.observations.map((o) => (
            <li key={o.code} className="row wrap">
              <Badge tone={o.ok === null ? "neutral" : o.ok ? "ok" : "warn"}>{STAGE[o.stage]?.() ?? o.stage}</Badge>
              <span>{observed(o)}</span>
            </li>
          ))}
        </ul>
        <div className="row wrap">
          <Button disabled={again.isPending} onClick={() => again.mutate()}>{again.isPending ? tx("다시 실행하는 중") : tx("실패 재현")}</Button>
          <span className="muted">{tx("같은 구성과 자료로 한 번 더 실행해요. 유료 모델은 부르지 않아요.")}</span>
        </div>
        {again.isError && <Notice tone="err">{errorMessage(again.error)}</Notice>}
        {d.reproductions.length > 0 && (
          <ul className="quote-list" aria-label={tx("재현 기록")} style={{ listStyle: "none", padding: 0 }}>
            {d.reproductions.map((r) => (
              <li key={r.run_id} className="quote-card">
                <div className="quote-card__head">
                  <Badge tone={r.same_answer === null ? "neutral" : r.same_answer ? "ok" : "warn"}>{r.same_answer === null ? tx("비교할 원래 답 없음") : r.same_answer ? tx("같은 답이 나옴") : tx("다른 답이 나옴")}</Badge>
                  {r.same_evidence !== null && <span>{r.same_evidence ? tx("검색 결과 같음") : tx("검색 결과 다름")}</span>}
                  <Link to={`/projects/${pid}/playground?run=${r.run_id}`}>{tx("실행 보기")}</Link>
                </div>
                {r.rules_changed && <p className="quote-card__text">{tx("그 뒤 답변 규칙이 바뀌어 결과가 다를 수 있어요.")}</p>}
                <p className="quote-card__span mono">{new Date(r.at).toLocaleString(localeTag())} · {fmtMs(r.latency_ms)}</p>
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Card title={tx("원인 가설")}>
        <p className="field__hint">{tx("관찰에서 나온 추측이에요. 실험하거나 사람이 확정하기 전에는 원인으로 세지 않아요.")}</p>
        {d.hypotheses.length === 0 ? <p className="muted">{d.outcome === "right" ? tx("맞은 문항이라 가설이 없어요.") : tx("가설을 세울 만한 관찰이 없어요.")}</p> : (
          <ul className="hyp-list">
            {d.hypotheses.map((h, i) => (
              <li key={h.cause} className={`hyp ${i === 0 ? "hyp--top" : ""}`}>
                <div className="row wrap hyp__head"><strong>{sx(h.label)}</strong><span className="row wrap"><span className="muted">{STRENGTH[h.strength]()}</span><Badge tone={STATE[h.state].tone}>{STATE[h.state].label()}</Badge></span></div>
                <ul className="hyp__body">{h.supports.map((code) => seen[code] && <li key={code}>{observed(seen[code])}</li>)}</ul>
                {h.experiments.map((e) => (
                  <div key={e.id} className="row wrap">
                    <Button size="sm" disabled={!!e.blocked || run.isPending} onClick={() => { run.reset(); setAsk({ cause: h.cause, label: sx(h.label), id: e.id, changes: e.changes }); }}>{tx("실험: {0}", EXPERIMENT[e.id]?.() ?? e.id)}</Button>
                    {e.blocked && <span className="muted">{BLOCKED[e.blocked]?.() ?? e.blocked}</span>}
                  </div>
                ))}
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Card title={tx("검증 결과")}>
        {d.verifications.length === 0 ? <p className="muted">{tx("아직 실험한 결과가 없어요.")}</p> : d.verifications.map((v) => (
          <div key={v.evaluation_id} className="stack">
            <p><strong>{EXPERIMENT[v.experiment ?? ""]?.() ?? v.experiment}</strong> · {VERDICT[v.verdict]()}</p>
            <p className="muted mono">{v.changes.map((c) => `${c.path}: ${show(c.from)} → ${show(c.to)}`).join(" · ")}</p>
            {v.before && v.after && <>
              <BeforeAfter before={v.before} after={v.after} />
              <p>{tx("맞게 바뀐 문항 {0}개 · 틀리게 바뀐 문항 {1}개", v.improved, v.regressed)}</p>
              {(v.regressed ?? 0) > 0 && <Notice tone="warn">{tx("맞던 문항이 틀려졌어요. 이 설정을 쓰기 전에 바뀐 문항을 확인하세요.")}</Notice>}
            </>}
            <Link to={`/projects/${pid}/evaluations/${v.evaluation_id}`}>{tx("다시 평가한 결과 보기")}</Link>
          </div>
        ))}
      </Card>

      <Modal
        open={!!ask}
        onOpenChange={(o) => !o && !run.isPending && setAsk(null)}
        title={tx("원인 확인 실험")}
        description={ask ? tx("‘{0}’ 가설을 확인해요. 설정 하나를 바꾼 새 버전으로 같은 문항을 모두 다시 평가해요.", ask.label) : undefined}
        footer={<><Button variant="ghost" disabled={run.isPending} onClick={() => setAsk(null)}>{tx("취소")}</Button><Button variant="primary" disabled={run.isPending} onClick={() => ask && run.mutate(ask)}>{tx("실험 실행")}</Button></>}
      >
        <ul>{ask?.changes.map((c) => <li key={`${c.node}:${c.path}`} className="mono">{c.path}: {show(c.from)} → {show(c.to)}</li>)}</ul>
        <p className="muted">{tx("지금 쓰는 버전은 바뀌지 않아요.")}</p>
        {run.isError && <Notice tone="err">{errorMessage(run.error)}</Notice>}
      </Modal>
    </>
  );
}

/** 평가 전체의 문항별 결과와 첫 번째 가설. 열 때만 계산한다. */
export function FailureBreakdown({ pid, eid, labels }: { pid: string; eid: string; labels: Record<string, string> }) {
  useLang();
  const [open, setOpen] = useState(false);
  const q = useQuery({ queryKey: ["failure-breakdown", pid, eid], enabled: open, queryFn: () => api.get<FailureBreakdownData>(`/projects/${pid}/evaluations/${eid}/failure-breakdown`) });
  const d = q.data;
  return (
    <Card title={tx("문항별 결과와 원인 가설")}>
      <details onToggle={(e) => setOpen(e.currentTarget.open)}>
        <summary>{tx("틀린 답과 보류한 답을 원인별로 보기")}</summary>
        {open && q.isLoading && <Spinner />}
        {q.isError && <Notice tone="err">{errorMessage(q.error)}</Notice>}
        {d && <div className="stack">
          <p>{(["right", "mixed", "wrong", "held", "error", "unknown"] as const).map((k) => `${OUTCOME[k].label()} ${d.outcomes[k] ?? 0}`).join(" · ")}</p>
          <p className="field__hint">{tx("기대한 답과 글자·숫자를 비교한 결과예요. 원인은 가설이고, 사람이 확정한 수는 따로 세요.")}</p>
          {Object.entries(d.causes).map(([cause, n]) => (
            <div key={cause}>
              <strong>{tx("{0} · {1}건 (확정 {2}건)", labels[cause] ?? tx("원인 미정"), n.count, n.confirmed)}</strong>
              <div className="row wrap">
                {d.items.filter((i) => (i.cause ?? "undetermined") === cause && !["right", "unknown"].includes(i.outcome)).map((i) => (
                  <Link key={i.id} title={i.question} to={`/projects/${pid}/evaluations/${eid}/cases/${i.id}`}>Q-{String(i.seq).padStart(3, "0")} {OUTCOME[i.outcome].label()}</Link>
                ))}
              </div>
            </div>
          ))}
        </div>}
      </details>
    </Card>
  );
}
