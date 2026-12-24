// P14 실패 케이스 분석: 질문·기대 답·실제 답 → 정답 근거별 단계 순위·판정 → 단계별 추적 → 원인 가설(근거 강도) → 원인 확정·메모
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type CaseResultDetail, type SourceDoc } from "../api/client";
import { useToast } from "../components/Toast";
import { Badge, Button, Card, Notice, SelectField, Spinner, TextField, type Tone } from "../components/ui";

export const CAUSE_LABEL: Record<string, string> = {
  retrieval_miss: "검색 누락",
  rank_low: "순위 낮음",
  filter_drop: "필터 탈락",
  rerank_drop: "재순위 탈락",
  abstain_wrong: "근거 부족 판단",
  generation_error: "생성/인용 오류",
  system_error: "시스템 오류",
  no_data: "데이터 없음",
};
const VERDICT: Record<string, { tone: Tone; label: string }> = {
  ok: { tone: "ok", label: "검색됨" },
  retrieval_miss: { tone: "err", label: "검색 누락" },
  rank_low: { tone: "warn", label: "순위 낮음" },
  filter_drop: { tone: "warn", label: "필터 탈락" },
  rerank_drop: { tone: "warn", label: "재순위 탈락" },
};
const STRENGTH = { strong: "근거 강함", medium: "근거 보통", weak: "근거 약함" } as const;
const ANSWER_STATUS: Record<string, string> = { answered: "답함", abstained: "보류(자료에 없음)", error: "오류" };

export function FailureCasePage() {
  const { crid = "" } = useParams();
  return <FailureCase key={crid} />;
}

const HUMAN = [{ value: "", label: "평가 안 함" }, { value: "1", label: "맞음 (1)" }, { value: "0.5", label: "일부 맞음 (0.5)" }, { value: "0", label: "틀림 (0)" }];

/** 사람 점수는 자동 지표와 다른 곳에 저장하고 따로 보여 준다. */
function HumanScore({ path, saved, onSaved }: { path: string; saved: { score: number; note: string | null } | null | undefined; onSaved: () => void }) {
  const [score, setScore] = useState(saved ? String(saved.score) : "");
  const [note, setNote] = useState(saved?.note ?? "");
  const save = useMutation({ mutationFn: () => api.put(path, { score: score === "" ? null : Number(score), note }), onSuccess: onSaved });
  return (
    <Card title="사람 평가">
      <SelectField id="human-score" label="결과가 맞나요?" hint="직접 읽고 판단한 값이에요. 자동 지표를 바꾸지 않아요." value={score} onChange={(e) => { setScore(e.target.value); save.reset(); }} options={HUMAN} />
      <TextField id="human-note" label="판단 이유 (선택)" maxLength={500} value={note} onChange={(e) => { setNote(e.target.value); save.reset(); }} />
      {save.isError && <Notice tone="err">{errorMessage(save.error)}</Notice>}
      <div className="row"><Button disabled={save.isPending} onClick={() => save.mutate()}>사람 평가 저장</Button>{save.isSuccess && <span role="status" className="muted">저장했어요</span>}</div>
    </Card>
  );
}

function FailureCase() {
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
      qc.invalidateQueries({ queryKey: ["evaluation", pid, eid] });
      qc.invalidateQueries({ queryKey: ["eval-cases", pid, eid] });
      toast({ tone: "ok", message: "원인과 메모를 저장했어요 — 리포트 집계에 ‘확정’으로 반영돼요" });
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
        <Link to={`/projects/${pid}/evaluations`}>평가</Link> / <Link to={base}>{eid}</Link> / 실패 분석
      </p>
      <header className="page__head">
        <div>
          <p className="muted mono">
            {eid} · Q-{String(d.seq).padStart(3, "0")} · {d.cause_label ?? "실패 없음"}
            {d.confirmed_cause ? ` · 확정: ${CAUSE_LABEL[d.confirmed_cause]}` : ""}
          </p>
          <h1 className="page__title">“{d.question}”</h1>
        </div>
        <div className="row">
          <Button disabled={!d.prev_failure} onClick={() => nav(`${base}/cases/${d.prev_failure}`)}>
            ◀ 이전 실패
          </Button>
          <Button disabled={!d.next_failure} onClick={() => nav(`${base}/cases/${d.next_failure}`)}>
            다음 실패 ▶
          </Button>
        </div>
      </header>

      <div className="case-review">
        <div className="stack">
          <Card>
            <dl className="kv">
              <dt>기대한 답</dt>
              <dd>{d.answerable === false ? "자료에 없음 — 답변 보류가 정답" : d.reference_answer || "—"}</dd>
              <dt>실제 답</dt>
              <dd>
                {d.answer ?? (d.answer_status ? ANSWER_STATUS[d.answer_status] ?? d.answer_status : "검색만 평가(답 생성 없음)")}
                {d.failed && <Badge tone="err">실행 실패: {d.failure_reason}</Badge>}
              </dd>
            </dl>
          </Card>

          {d.values.recall?.status === "scored" && d.values.recall.value !== null && d.values.recall.value < 1 && d.diagnosis.verdicts.length > 0 && d.diagnosis.verdicts.every(v=>v.verdict === "ok") && <Notice tone="warn">모든 정답 근거 범위는 검색됐지만 기존 Recall v1.0이 낮아요. 청크당 한 근거만 집계하는 규칙의 영향을 검토하세요. 자동 원인을 확정하지 않아요.</Notice>}
          {d.diagnosis.generation_evidence && <Card title="생성 모델에 전달된 근거"><p>검색 상위 K에서 {d.diagnosis.generation_evidence.retrieved}/{d.diagnosis.generation_evidence.gold}개 · 실제 생성 입력에 {d.diagnosis.generation_evidence.supplied}/{d.diagnosis.generation_evidence.gold}개</p>{d.diagnosis.generation_evidence.status === "generation_input_incomplete" && <Notice tone="warn">검색에는 정답 근거가 있었지만 생성 입력에서 일부 빠졌어요. 답변 노드의 근거 수를 검토하세요.</Notice>}<p className="muted">원문 범위의 겹침을 확인한 진단이며, 답변의 사실성이나 인용의 의미 정확성을 확정하지 않아요.</p></Card>}
          <Card title="정답 근거는 어디서 빠졌나">
            {d.gold_locators.length === 0 ? (
              <p className="muted">정답 근거가 없는 문항이에요.</p>
            ) : (
              <table className="table">
                <thead>
                  <tr>
                    <th>정답 근거</th>
                    <th>최종 순위</th>
                    <th>판정</th>
                  </tr>
                </thead>
                <tbody>
                  {d.gold_locators.map((g, i) => {
                    const v = d.diagnosis.verdicts.find((x) => x.gold_index === i);
                    const verdict = v ? VERDICT[v.verdict] ?? { tone: "neutral" as Tone, label: v.verdict } : { tone: "neutral" as Tone, label: d.failed ? "실행 실패" : "—" };
                    return (
                      <tr key={i}>
                        <td>
                          {docName(g.document_id)}
                          {g.page ? ` (${g.page}쪽)` : ""} <span className="muted">글자 {g.char_start}–{g.char_end}</span>
                        </td>
                        <td>{v?.final_rank ?? "—"}</td>
                        <td>
                          <Badge tone={verdict.tone}>{verdict.label}</Badge>
                          {v?.lost_at && <span className="muted"> · {v.lost_at}에서</span>}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </Card>

          <Card title="단계별 추적">
            {stageNames.length === 0 ? (
              <p className="muted">추적이 없어요(실행 실패).</p>
            ) : (
              <table className="table">
                <thead>
                  <tr>
                    <th>단계</th>
                    <th>후보 수</th>
                    {d.gold_locators.map((_, i) => (
                      <th key={i}>근거 {i + 1} 순위</th>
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
              </table>
            )}
            {d.run_id && <p className="field__hint">실행 기록 {d.run_id} — Playground 실행 추적(P08)과 같은 형식이에요.</p>}
          </Card>
        </div>

        <Card title="원인 가설">
          <p className="field__hint">추적 데이터로 자동으로 만든 가설이에요. 확인한 원인만 리포트 집계에 ‘확정’으로 들어가요.</p>
          {d.diagnosis.hypotheses.length === 0 ? (
            <p className="muted">실패로 분류되지 않은 문항이에요.</p>
          ) : (
            <ul className="hyp-list">
              {d.diagnosis.hypotheses.map((h, i) => (
                <li key={h.cause} className={`hyp ${i === 0 ? "hyp--top" : ""}`}>
                  <div className="row hyp__head">
                    <strong>{h.label}</strong>
                    <span className="muted">{STRENGTH[h.strength]}</span>
                  </div>
                  <p className="hyp__body">{h.evidence}</p>
                </li>
              ))}
            </ul>
          )}
          {d.cause === "no_data" && (
            <Notice tone="warn">
              정답 근거가 평가 스냅샷에 없어요. <Link to={`/projects/${pid}/sources`}>자료 화면</Link>에서 확인하고 근거를 다시 지정하세요.
            </Notice>
          )}
          <SelectField
            id="confirm-cause"
            label="이 케이스의 원인으로 확정"
            value={current}
            onChange={(e) => setCause(e.target.value)}
            options={[{ value: "", label: "확정 안 함" }, ...Object.entries(CAUSE_LABEL).map(([value, label]) => ({ value, label }))]}
          />
          <div className="field">
            <label className="field__label" htmlFor="case-note">
              메모
            </label>
            <textarea id="case-note" className="input textarea" rows={3} value={note ?? d.note ?? ""} onChange={(e) => setNote(e.target.value)} />
          </div>
          <div className="row case-review__actions">
            <Link className="btn btn--secondary btn--md" to={`/projects/${pid}/experiments`}>
              개선 실험 만들기
            </Link>
            <Button variant="primary" disabled={save.isPending} onClick={() => save.mutate({ confirmed_cause: current || null, note: note ?? d.note ?? null })}>
              원인 확정·메모 저장
            </Button>
          </div>
        </Card>
        <HumanScore path={`${base}/cases/${crid}/human-score`} saved={d.diagnosis.human} onSaved={() => { for (const key of [["eval-case", pid, eid, crid], ["evaluation", pid, eid]]) void qc.invalidateQueries({ queryKey: key }); }} />
      </div>
    </div>
  );
}
