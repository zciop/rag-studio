// P14 실패 케이스 분석: 질문·기대 답·실제 답 → 정답 근거별 단계 순위·판정 → 단계별 추적 → 원인 가설(근거 강도) → 원인 확정·메모
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type CaseResultDetail, type SourceDoc } from "../api/client";
import { useToast } from "../components/Toast";
import { Badge, Button, Card, Notice, SelectField, Spinner, TextField, type Tone } from "../components/ui";
import { LoadProblems } from "../components/LoadProblems";
import { EvidenceDnaReceipt, HumanReviewBadge, QuoteBadge, StageTimeline, TrapBadge } from "../features/evidence/EvidenceReceipt";
import { EvidenceChain } from "../features/evidence/EvidenceChain";
import { FailureAnalysis } from "../features/evidence/FailureAnalysis";
import { sourceHref } from "../features/evidence/sourceLink";
import { tx, useLang, sx } from "../i18n/tx";

export const CAUSE_LABEL: Record<string, string> = {
  get retrieval_miss() { return tx("검색 누락"); },
  get rank_low() { return tx("순위 낮음"); },
  get filter_drop() { return tx("필터 탈락"); },
  get rerank_drop() { return tx("재순위 탈락"); },
  get abstain_wrong() { return tx("근거 부족 판단"); },
  get generation_error() { return tx("생성/인용 오류"); },
  get system_error() { return tx("시스템 오류"); },
  get no_data() { return tx("데이터 없음"); },
  get structure_loss() { return tx("문서 구조 손실"); },
  get row_column() { return tx("행·열 선택"); },
  get period_unit() { return tx("기간·단위"); },
  get calculation() { return tx("계산"); },
  get over_abstain() { return tx("과보류"); },
};
const VERDICT: Record<string, { tone: Tone; label: string }> = {
  ok: { tone: "ok", get label() { return tx("검색됨"); } },
  retrieval_miss: { tone: "err", get label() { return tx("검색 누락"); } },
  rank_low: { tone: "warn", get label() { return tx("순위 낮음"); } },
  filter_drop: { tone: "warn", get label() { return tx("필터 탈락"); } },
  rerank_drop: { tone: "warn", get label() { return tx("재순위 탈락"); } },
};
const ANSWER_STATUS: Record<string, string> = { get answered() { return tx("답함"); }, get abstained() { return tx("보류(자료에 없음)"); }, get error() { return tx("오류"); } };

export function FailureCasePage() {
  const { crid = "" } = useParams();
  return <FailureCase key={crid} />;
}

const HUMAN = [{ value: "", get label() { return tx("평가 안 함"); } }, { value: "1", get label() { return tx("맞음 (1)"); } }, { value: "0.5", get label() { return tx("일부 맞음 (0.5)"); } }, { value: "0", get label() { return tx("틀림 (0)"); } }];

/** 사람 점수는 자동 지표와 다른 곳에 저장하고 따로 보여 준다. */
function HumanScore({ path, saved, onSaved }: { path: string; saved: { score: number; note: string | null } | null | undefined; onSaved: () => void }) {
  useLang();
  const [score, setScore] = useState(saved ? String(saved.score) : "");
  const [note, setNote] = useState(saved?.note ?? "");
  const save = useMutation({ mutationFn: () => api.put(path, { score: score === "" ? null : Number(score), note }), onSuccess: onSaved });
  return (
    <Card title={tx("사람 평가")}>
      <SelectField id="human-score" label={tx("결과가 맞나요?")} hint={tx("직접 읽고 판단한 값이에요. 자동 지표를 바꾸지 않아요.")} value={score} onChange={(e) => { setScore(e.target.value); save.reset(); }} options={HUMAN} />
      <TextField id="human-note" label={tx("판단 이유 (선택)")} maxLength={500} value={note} onChange={(e) => { setNote(e.target.value); save.reset(); }} />
      {save.isError && <Notice tone="err">{errorMessage(save.error)}</Notice>}
      <div className="row"><Button disabled={save.isPending} onClick={() => save.mutate()}>{tx("사람 평가 저장")}</Button>{save.isSuccess && <span role="status" className="muted">{tx("저장했어요")}</span>}</div>
    </Card>
  );
}

function FailureCase() {
  useLang();
  const { pid = "", eid = "", crid = "" } = useParams();
  const nav = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const detail = useQuery({ queryKey: ["eval-case", pid, eid, crid], queryFn: () => api.get<CaseResultDetail>(`/projects/${pid}/evaluations/${eid}/cases/${crid}`) });
  const sources = useQuery({ queryKey: ["sources", pid], queryFn: () => api.get<SourceDoc[]>(`/projects/${pid}/sources`) });
  const [cause, setCause] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (body: Record<string, unknown>) => api.post(`/projects/${pid}/evaluations/${eid}/cases/${crid}/diagnosis`, body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["eval-case", pid, eid, crid] });
      qc.invalidateQueries({ queryKey: ["case-analysis", pid, eid, crid] });
      qc.invalidateQueries({ queryKey: ["evaluation", pid, eid] });
      qc.invalidateQueries({ queryKey: ["eval-cases", pid, eid] });
      toast({ tone: "ok", message: tx("원인과 메모를 저장했어요 — 리포트 집계에 ‘확정’으로 반영돼요") });
    },
    onError: (e) => toast({ tone: "err", message: errorMessage(e) }),
  });

  if (detail.isLoading) return <div className="page"><Spinner /></div>;
  if (detail.isError || !detail.data) return <div className="page"><Notice tone="err">{errorMessage(detail.error)}</Notice></div>;
  const d = detail.data;
  const docName = (id: string) => sources.data?.find((x) => x.id === id)?.name ?? id;
  const base = `/projects/${pid}/evaluations/${eid}`;
  const current = cause ?? d.confirmed_cause ?? d.cause ?? "";
  const stageNames = d.trace.filter((st) => !st.name.includes(":answer.")).map((st) => st.name);

  return (
    <div className="page page--wide">
      <p className="muted">
        <Link to={`/projects/${pid}/evaluations`}>{tx("평가")}</Link> / <Link to={base}>{eid}</Link>{" "}{tx("/ 실패 분석")}
      </p>
      <header className="page__head">
        <div>
          <p className="muted mono">
            {eid} · Q-{String(d.seq).padStart(3, "0")} · {sx(d.cause_label) ?? tx("검색 단계 문제 없음")}
            {d.confirmed_cause ? tx(" · 확정: {0}", CAUSE_LABEL[d.confirmed_cause]) : ""}
          </p>
          <h1 className="page__title">“{d.question}”</h1>
        </div>
        <div className="row">
          <Button disabled={!d.prev_failure} onClick={() => nav(`${base}/cases/${d.prev_failure}`)}>
            {tx("◀ 이전 실패")}
          </Button>
          <Button disabled={!d.next_failure} onClick={() => nav(`${base}/cases/${d.next_failure}`)}>
            {tx("다음 실패 ▶")}
          </Button>
        </div>
      </header>
      <LoadProblems queries={[sources]} />

      <div className="case-review">
        <div className="stack">
          <Card>
            <dl className="kv">
              <dt>{tx("기대한 답")}</dt>
              <dd>{d.answerable === false ? tx("자료에 없음 — 답변 보류가 정답") : d.reference_answer || "—"}</dd>
              <dt>{tx("실제 답")}</dt>
              <dd>
                {d.answer ?? (d.answer_status ? ANSWER_STATUS[d.answer_status] ?? d.answer_status : tx("검색만 평가(답 생성 없음)"))}
                {d.failed && <Badge tone="err">{tx("실행 실패: {0}", d.failure_reason)}</Badge>}
              </dd>
            </dl>
            <div className="evidence-badges">
              {d.run_id && <Link to={`/projects/${pid}/playground?run=${d.run_id}`}>{tx("이 답변 다시 열기")}</Link>}
              {d.answerable === false && <TrapBadge />}
              {((d.diagnosis.evidence_dna?.cells?.needs_human_review ?? 0) > 0 || d.diagnosis.evidence_dna?.human_review?.required) && (
                <HumanReviewBadge dna={d.diagnosis.evidence_dna} />
              )}
            </div>
          </Card>

          <FailureAnalysis pid={pid} eid={eid} crid={crid} />

          {d.run_id && <Card title={tx("원본부터 답까지")}><EvidenceChain pid={pid} runId={d.run_id} origin={{ eid, crid }} showCase={false} /></Card>}

          {d.values.recall?.status === "scored" && d.values.recall.value !== null && d.values.recall.value < 1 && d.diagnosis.verdicts.length > 0 && d.diagnosis.verdicts.every(v=>v.verdict === "ok") && <Notice tone="warn">{tx("모든 정답 근거 범위는 검색됐지만 기존 Recall v1.0이 낮아요. 청크당 한 근거만 집계하는 규칙의 영향을 검토하세요. 자동 원인을 확정하지 않아요.")}</Notice>}
          {d.diagnosis.generation_evidence && <Card title={tx("생성 모델에 전달된 근거")}><p>{tx("검색 상위 K에서 {0}/{1}개 · 실제 생성 입력에 {2}/{3}개", d.diagnosis.generation_evidence.retrieved, d.diagnosis.generation_evidence.gold, d.diagnosis.generation_evidence.supplied, d.diagnosis.generation_evidence.gold)}</p>{d.diagnosis.generation_evidence.status === "generation_input_incomplete" && <Notice tone="warn">{tx("검색에는 정답 근거가 있었지만 생성 입력에서 일부 빠졌어요. 답변 노드의 근거 수를 검토하세요.")}</Notice>}<p className="muted">{tx("원문 범위의 겹침을 확인한 진단이며, 답변의 사실성이나 인용의 의미 정확성을 확정하지 않아요.")}</p></Card>}
          {(!!d.diagnosis.stage_timings?.length || !!d.diagnosis.evidence_dna) && (
            <Card title={tx("Evidence DNA 영수증")}>
              {d.diagnosis.stage_timings && d.diagnosis.stage_timings.length > 0 && (
                <div className="dna-block">
                  <h3 className="dna-block__title">{tx("5단계 실측 시간")}</h3>
                  <StageTimeline timings={d.diagnosis.stage_timings} />
                </div>
              )}
              {d.diagnosis.evidence_dna && <EvidenceDnaReceipt dna={d.diagnosis.evidence_dna} />}
              {d.diagnosis.quote_verification?.citations?.map((q) => (
                <div key={q.citation_id} className="quote-card">
                  <div className="quote-card__head">
                    <QuoteBadge verified={q.quote_verified} state={d.diagnosis.quote_verification?.quote_state} machineRead={q.machine_read} />
                    {q.match_span && (
                      <span className="quote-card__span mono">{tx("원문 {0}–{1}자 일치", q.match_span.start, q.match_span.end)}</span>
                    )}
                  </div>
                  {q.quote && <p className="quote-card__text">{q.quote}</p>}
                </div>
              ))}
            </Card>
          )}
          <Card title={tx("정답 근거는 어디서 빠졌나")}>
            {d.gold_locators.length === 0 ? (
              <p className="muted">{tx("정답 근거가 없는 문항이에요.")}</p>
            ) : (
              <div className="table-scroll" tabIndex={0}><table className="table">
                <thead>
                  <tr>
                    <th>{tx("정답 근거")}</th>
                    <th>{tx("최종 순위")}</th>
                    <th>{tx("판정")}</th>
                  </tr>
                </thead>
                <tbody>
                  {d.gold_locators.map((g, i) => {
                    const v = d.diagnosis.verdicts.find((x) => x.gold_index === i);
                    const verdict = v ? VERDICT[v.verdict] ?? { tone: "neutral" as Tone, label: v.verdict } : { tone: "neutral" as Tone, label: d.failed ? tx("실행 실패") : "—" };
                    return (
                      <tr key={i}>
                        <td>
                          {docName(g.document_id)}
                          {g.page ? tx(" ({0}쪽)", g.page) : ""} <span className="muted">{tx("글자 {0}–{1}", g.char_start, g.char_end)}</span>{" "}
                          <Link to={sourceHref(pid, g, { run: d.run_id, eid, crid })}>{tx("원본 보기")}</Link>
                        </td>
                        <td>{v?.final_rank ?? "—"}</td>
                        <td>
                          <Badge tone={verdict.tone}>{verdict.label}</Badge>
                          {v?.lost_at && <span className="muted">{" "}{tx("· {0}에서", v.lost_at)}</span>}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table></div>
            )}
          </Card>

          <Card title={tx("단계별 추적")}>
            {stageNames.length === 0 ? (
              <p className="muted">{tx("추적이 없어요(실행 실패).")}</p>
            ) : (
              <div className="table-scroll" tabIndex={0}><table className="table">
                <thead>
                  <tr>
                    <th>{tx("단계")}</th>
                    <th>{tx("후보 수")}</th>
                    {d.gold_locators.map((_, i) => (
                      <th key={i}>{tx("근거 {0} 순위", i + 1)}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {d.trace
                    .filter((st) => !st.name.includes(":answer."))
                    .map((st) => (
                      <tr key={st.name}>
                        <td className="mono">{st.name}</td>
                        <td>{st.candidates.length}</td>
                        {d.gold_locators.map((_, i) => {
                          const r = d.diagnosis.verdicts.find((x) => x.gold_index === i)?.ranks[st.name];
                          return <td key={i}>{r ?? "—"}</td>;
                        })}
                      </tr>
                    ))}
                </tbody>
              </table></div>
            )}
            {d.run_id && <p className="field__hint">{tx("실행 기록 {0} — Playground 실행 추적(P08)과 같은 형식이에요.", d.run_id)}</p>}
          </Card>
        </div>

        <Card title={tx("원인 확정")}>
          <p className="field__hint">{tx("관찰과 실험 결과를 보고 직접 정하세요. 확정한 원인만 리포트 집계에 ‘확정’으로 들어가요.")}</p>
          {d.cause === "no_data" && (
            <Notice tone="warn">
              {tx("정답 근거가 평가 스냅샷에 없어요.")}{" "}<Link to={`/projects/${pid}/sources`}>{tx("자료 화면")}</Link>{tx("에서 확인하고 근거를 다시 지정하세요.")}
            </Notice>
          )}
          <SelectField
            id="confirm-cause"
            label={tx("이 케이스의 원인으로 확정")}
            value={current}
            onChange={(e) => setCause(e.target.value)}
            options={[{ value: "", label: tx("확정 안 함") }, ...Object.entries(CAUSE_LABEL).map(([value, label]) => ({ value, label }))]}
          />
          <div className="field">
            <label className="field__label" htmlFor="case-note">
              {tx("메모")}
            </label>
            <textarea id="case-note" className="input textarea" rows={3} value={note ?? d.note ?? ""} onChange={(e) => setNote(e.target.value)} />
          </div>
          <div className="row case-review__actions">
            <Link className="btn btn--secondary btn--md" to={`/projects/${pid}/experiments`}>
              {tx("개선 실험 만들기")}
            </Link>
            <Button variant="primary" disabled={save.isPending} onClick={() => save.mutate({ confirmed_cause: current || null, note: note ?? d.note ?? null })}>
              {tx("원인 확정·메모 저장")}
            </Button>
          </div>
        </Card>
        <HumanScore path={`${base}/cases/${crid}/human-score`} saved={d.diagnosis.human} onSaved={() => { for (const key of [["eval-case", pid, eid, crid], ["evaluation", pid, eid]]) void qc.invalidateQueries({ queryKey: key }); }} />
      </div>
    </div>
  );
}
