// P13 평가 결과 리포트: 해석 문장(규칙 기반) → 요약 지표(분모 포함) → 유형별 성능 → 언어 방향별 성능 → 실패 원인 분류 → 비교 가능 여부 → 보고서
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, errorMessage, type CaseResultInfo, type EvaluationSummary, type JobInfo, type MetricResultInfo } from "../api/client";
import { Badge, Button, Card, EmptyState, Notice, Segmented, SelectField, Spinner, TextField } from "../components/ui";
import { LoadProblems } from "../components/LoadProblems";
import { QTYPE_LABEL } from "./DatasetsPage";
import { METRIC_LABEL } from "./EvaluationsPage";
import { formatMetric, HelpButton } from "../features/learning/Learning";
import { RegressionPanel } from "./OperationsSettings";
import { SharePanel } from "./SharePanel";
import { EvaluationReceiptCard, HumanReviewBadge, TrapBadge } from "../features/evidence/EvidenceReceipt";
import { ScoreStatus } from "../features/auto/AutoEvaluationCard";
import { EasyResultCard } from "../features/eval-compare/EasyResultCard";
import { LanguageBreakdown } from "../features/eval-compare/LanguageBreakdown";
import { FailureBreakdown } from "../features/evidence/FailureAnalysis";
import { CAUSE_LABEL } from "./FailureCasePage";
import { tx, useLang, sx, errorText } from "../i18n/tx";
import { FailureDiagnosePanel } from "../features/failure/FailureDiagnosePanel";

const TERMINAL = new Set(["succeeded", "failed", "partial", "cancelled", "interrupted"]);

/** 지표 값 표기: 미측정 —, 미지원 N/A, 실패는 0점으로 이미 값에 포함(절대 규칙 2). */
export function metricValue(m: MetricResultInfo | undefined): string {
  return formatMetric(m);
}

export function denominators(m: MetricResultInfo): string {
  const parts = [tx("평가 {0} / {1}", m.eligible, m.n)];
  if (m.failed) parts.push(tx("실패 {0}건 0점", m.failed));
  if (m.excluded) parts.push(tx("제외 {0}", m.excluded));
  if (m.unsupported) parts.push(`N/A ${m.unsupported}`);
  return parts.join(" · ");
}

type CaseFilter = "failed" | "all" | "answer_review" | "quality";

export function hasQualityGap(x: CaseResultInfo): boolean {
  return ["recall", "ndcg", "hit", "abstention_accuracy", "citation_validity"].some((m) => {
    const v = x.values[m];
    return v?.status === "scored" && v.value !== null && v.value < 1;
  });
}

export function EvalReportPage() {
  useLang();
  const { pid = "", eid = "" } = useParams();
  const [filter, setFilter] = useState<CaseFilter>("quality");
  const [cause, setCause] = useState<string | null>(null);

  const summary = useQuery({ queryKey: ["evaluation", pid, eid], queryFn: () => api.get<EvaluationSummary>(`/projects/${pid}/evaluations/${eid}`) });
  const jobId = summary.data?.job_id;
  const job = useQuery({
    queryKey: ["job", jobId],
    enabled: !!jobId,
    queryFn: () => api.get<JobInfo>(`/jobs/${jobId}`),
    refetchInterval: (q) => (q.state.data && TERMINAL.has(q.state.data.status) ? false : 1000),
  });
  const running = !!job.data && !TERMINAL.has(job.data.status);
  const live = useQuery({
    queryKey: ["evaluation", pid, eid, "live", job.data?.progress_done, job.data?.status],
    enabled: !!job.data,
    queryFn: () => api.get<EvaluationSummary>(`/projects/${pid}/evaluations/${eid}`),
  });
  const s = live.data ?? summary.data;
  const cases = useQuery({
    queryKey: ["eval-cases", pid, eid, s?.executed],
    enabled: !!s,
    queryFn: () => api.get<CaseResultInfo[]>(`/projects/${pid}/evaluations/${eid}/cases`),
  });

  if (summary.isLoading) return <div className="page"><Spinner /></div>;
  if (summary.isError || !s) return <div className="page"><Notice tone="err">{errorMessage(summary.error)}</Notice></div>;
  const c = s.conditions;
  const k = c?.k ?? 5;
  const failures = Object.entries(s.failures);
  const failedCases = (cases.data ?? []).filter((x) => x.confirmed_cause ?? x.cause);
  const needsAnswerReview = (x: CaseResultInfo) => x.values.answer_exact_match?.status === "scored" && x.values.answer_exact_match.value === 0;
  const qualityCases = (cases.data ?? []).filter(hasQualityGap);
  const answerReviewCases = (cases.data ?? []).filter(needsAnswerReview);
  const shown = (cases.data ?? []).filter((x) => (filter === "all" ? true : filter === "answer_review" ? needsAnswerReview(x) : filter === "quality" ? hasQualityGap(x) : !!(x.confirmed_cause ?? x.cause)) && (!cause || (x.confirmed_cause ?? x.cause) === cause));
  const firstFail = failedCases[0];
  const scoredRecall = s.metrics.recall;
  const smallDev = c?.split === "dev" && (scoredRecall?.eligible ?? s.total) < 30;
  const missingDevTypes = ["comparison", "condition", "multi_hop", "cross_document", "exception", "temporal"].filter(t => !s.by_type.some(x => x.type === t));
  const traceCoverageCases = (cases.data ?? []).filter(x => !x.failed && x.diagnosis.verdicts.length > 0 && x.values.recall?.status === "scored");
  const traceAllCovered = traceCoverageCases.filter(x => x.diagnosis.verdicts.every(v=>v.final_rank !== null && v.final_rank <= k)).length;
  const countingMismatch = traceCoverageCases.filter(x=>x.values.recall.value !== null && x.values.recall.value < 1 && x.diagnosis.verdicts.every(v=>v.final_rank !== null && v.final_rank <= k));
  const ceiling = scoredRecall?.value === 1 && s.metrics.ndcg?.value === 1;
  const tiles = ["ndcg", "recall", "answer_exact_match", "answer_char_f1", "abstention_accuracy", "faithfulness_judge"].filter((m) => s.metrics[m]);
  const base = `/projects/${pid}/evaluations/${eid}`;

  return (
    <div className="page page--wide">
      <p className="muted">
        <Link to={`/projects/${pid}/evaluations`}>{tx("평가")}</Link> / {eid}
      </p>
      <header className="page__head">
        <div>
          <p className="muted mono">
            {eid} · {s.external ? tx("외부 대상") : tx("버전")} {c?.target} {c?.revision_label ? ` · ${c.revision_label}` : ""}{" "}{tx("· 평가셋 v{0} {1} · {2}문항 · 스냅샷", c?.dataset_version, c?.split ?? tx("전체"), s.total)}{" "}{c?.snapshot_id || "—"}{" "}{tx("· 지표 정의 v{0}", c?.metric_def_version)}
          </p>
          <h1 className="page__title">{tx("평가 결과")}</h1>
        </div>
      </header>
      <LoadProblems queries={[live, cases]} />

      {s.external && <Notice tone="neutral">{tx("외부 RAG를 평가한 결과예요. 제공되지 않은 값은 N/A이고, 내부 단계의 실패 원인은 알 수 없어요. 문자열 일치와 문자 F1은 표현만 비교한 값이라 사실이나 의미가 맞는지는 따로 확인해야 해요.")}{s.conditions?.candidate_level === "document" && tx(" 문서 이름만 받은 평가여서 검색 지표는 문서 단위로 계산해요. 원문의 어느 위치를 맞혔는지는 알 수 없어요.")}</Notice>}
      {!!s.metrics.answer_exact_match && !s.external && <Notice tone="neutral">{tx("정답 문자열 지표는 표현만 비교한 값이에요. 의미와 사실이 맞는지는 따로 확인해 주세요.")}</Notice>}
      {s.final && <Notice tone="neutral">{tx("최종 평가예요. 이 시점의 test 사용 기록이 고정되고, 다시 실행할 수 없어요.")}</Notice>}

      {running && (
        <Notice tone="progress">
          {tx("평가 중이에요 — {0}/{1}문항. 끝나면 결과가 채워져요.", s.executed, s.total)}
        </Notice>
      )}
      {s.execution && !s.external && <Card title={tx("평가 진행 상황")}><p>{tx("{0}/{1}문항 완료 · 남은 {2}문항", s.executed, s.total, s.execution.remaining)}</p>{running && <p className="muted">{tx("예상 남은 시간")}{" "}{s.execution.eta_s === null ? tx("측정 중") : tx("약 {0}초", Math.ceil(s.execution.eta_s))}{" "}{tx("· 실제 {0}문항 기준 추정", s.execution.observed_cases)}</p>}{s.execution.cache_enabled && <><p>{tx("캐시 재사용 {0}회 · 새로 계산 {1}회 · 캐시 제거 {2}회", s.execution.cache.hits, s.execution.cache.misses, s.execution.cache.evictions)}</p><p className="muted">{tx("캐시를 쓴 평가의 응답 시간은 캐시를 쓰지 않은 평가와 따로 비교해 주세요.")}{" "}{s.execution.persistent_cache?tx("실행 간 검색 캐시 사용 · "):""}{tx("LLM 응답은 캐싱하지 않아요.")}</p></>}</Card>}
      {!running && s.partial && (
        <Notice tone="warn">
          {tx("{0}문항 중 {1}문항만 실행됐어요", s.total, s.executed)}{job.data?.status ? tx(" (작업 상태: {0})", job.data.status) : ""}.
          {job.data?.error?.message && ` ${errorText(job.data.error)}`}
          {s.final || s.external || job.data?.error?.retryable === false ? tx(" 이 조건으로는 재실행할 수 없어요.") : tx(" 실행 이력에서 다시 실행하면 남은 문항부터 이어서 해요.")}
        </Notice>
      )}

      {!running && <EasyResultCard key={eid} pid={pid} eid={eid} stamp={s.executed} />}
      <ScoreStatus pid={pid} summary={s} running={running} />

      {s.cost && (s.cost.tracked_calls > 0 || s.cost.max_cost !== null) && (
        <Card title={tx("이번 평가 비용")} actions={<Badge tone="warn">{tx("추정")}</Badge>}>
          <p>{tx("정산 {0}원 · 미정산 예약 {1}원", s.cost.settled_est.toLocaleString("ko-KR"), s.cost.reserved_est.toLocaleString("ko-KR"))}
            {s.cost.max_cost !== null && tx(" · 설정 한도 {0}원", s.cost.max_cost.toLocaleString("ko-KR"))}</p>
          {!s.cost.tracked && <p className="muted">{tx("이전 평가의 전체 비용 기록은 확인할 수 없어서, 원장에 남은 금액만 보여 줘요.")}</p>}
          <p className="muted">{tx("제공자 토큰 사용량과 등록 단가로 계산한 추정값이에요. 실제 청구액과 다를 수 있어요.")}</p>
        </Card>
      )}

      {!running && smallDev && <Notice tone="warn">{tx("DEV 검색 평가 문항이 적어요({0}문항). 유형별 표와 빠진 유형을 확인해 보세요. test를 다시 나누거나 탐색에 쓰지 마세요.", scoredRecall?.eligible ?? s.total)}</Notice>}
      {!running && c?.split === "dev" && missingDevTypes.length > 0 && <Notice tone="neutral">{tx("DEV에 없는 유형: {0}. 프로젝트 목적에 필요한 유형만 새 DEV 문항으로 채워 보세요.", missingDevTypes.map(t=>QTYPE_LABEL[t]??t).join(", "))}</Notice>}
      {!running && c?.split === "dev" && ceiling && <Notice tone="warn">{tx("지금 DEV는 Recall·nDCG가 모두 만점이에요. 더 어려운 DEV 문항을 확보하기 전에는 개선 효과를 판단하기 어려워요.")}</Notice>}
      <div className="report">
        <div className="report__main">
          <Card emphasis>
            {s.interpretation.sentences.map((t, i) => (
              <p key={i} className={i === 0 ? "report__lead" : "report__line"}>
                {sx(t)}
              </p>
            ))}
            {s.interpretation.next_actions.length > 0 && <><h3>{tx("개선 실험 후보")}</h3><ul>{s.interpretation.next_actions.map((a) => <li key={a}>{sx(a)}</li>)}</ul><p className="muted">{tx("원인 후보는 실제 근거와 실행 추적을 대조하고, 한 번에 한 가지만 바꿔 같은 DEV로 확인해 보세요.")}</p></>}
            <div className="row">
              {firstFail && (
                <Link className="btn btn--primary btn--sm" to={`${base}/cases/${firstFail.id}`}>
                  {tx("실패 {0}건 보기", failedCases.length)}
                </Link>
              )}
              {s.external ? <Link className="btn btn--secondary btn--sm" to={`/projects/${pid}/connections`}>{tx("외부 연결 확인")}</Link> : <Link className="btn btn--secondary btn--sm" to={`/projects/${pid}/experiments`}>{tx("실험으로 비교하기")}</Link>}
            </div>
          </Card>

          <div className="metric-tiles" aria-label={tx("요약 지표")}>
            {tiles.map((m) => {
              const r = s.metrics[m];
              return (
                <div key={m} className="metric-tile">
                  <span className="metric-tile__label">
                    {METRIC_LABEL[m] ?? m}
                    {r.k ? `@${r.k}` : ""}
                    {r.is_estimate && <Badge tone="warn">{tx("추정")}</Badge>}
                    <HelpButton term={`metric.${m}`} label={METRIC_LABEL[m] ?? m} evaluationId={eid} />
                  </span>
                  <strong className="metric-tile__value">{metricValue(r)}</strong>
                  <span className="metric-tile__den">{denominators(r)}</span>
                </div>
              );
            })}
            <div className="metric-tile">
              <span className="metric-tile__label">{tx("실행 성공")}</span>
              <strong className="metric-tile__value">
                {s.executed - (s.failures.system_error?.count ?? 0)} / {s.total}
              </strong>
              <span className="metric-tile__den">{tx("시스템 오류 {0} · p50", s.failures.system_error?.count ?? 0)}{" "}{s.latency_ms.p50 === null ? "—" : `${Math.round(s.latency_ms.p50)}ms`}</span>
            </div>
          </div>

          {s.resources && !s.external && <div role="group" className="muted" aria-label={tx("자원 사용")}>
            p95 {s.latency_ms.p95 === null ? "—" : `${Math.round(s.latency_ms.p95)}ms`}{" "}{tx("· 최대 메모리")}{" "}{s.resources.peak_rss_mib === null ? "—" : `${Math.round(s.resources.peak_rss_mib)}MiB`}{" "}{tx("· 토큰")}{" "}{s.resources.tokens_in === null ? tx("기록 없음") : tx("{0} / {1}문항 ", s.resources.token_cases, s.total)}{s.resources.tokens_in !== null && tx("입력 {0} · 출력 {1}", s.resources.tokens_in.toLocaleString("ko-KR"), (s.resources.tokens_out ?? 0).toLocaleString("ko-KR"))}
          </div>}
          {s.human && <div role="group" className="muted" aria-label={tx("사람 평가")}>{tx("사람 평가")}{" "}{s.human.rated ? tx("{0} · {1} / {2}문항", s.human.mean?.toFixed(2), s.human.rated, s.human.total) : tx("없음 (0 / {0}문항)", s.human.total)}{" "}{tx("· 자동 지표와 LLM 판정에는 섞지 않아요.")}</div>}
          <div className="quality-summary" aria-label={tx("실행과 품질 구분")}>
            <Badge tone={(s.failures.system_error?.count ?? 0) ? "err" : "ok"}>{tx("시스템 오류 {0}건", s.failures.system_error?.count ?? 0)}</Badge>
            <Badge tone={qualityCases.length ? "warn" : "neutral"}>{tx("검색·근거 품질 검토 {0}건", qualityCases.length)}</Badge>
            {qualityCases.length > 0 && <Button size="sm" onClick={() => { setFilter("quality"); setCause(null); document.getElementById("report-cases")?.scrollIntoView(); }}>{tx("품질 검토 문항 보기")}</Button>}
          </div>
          {!running && !s.external && <FailureDiagnosePanel pid={pid} eid={eid} cases={cases.data ?? []} />}
          {traceCoverageCases.length > 0 && <Card title={tx("실제 근거 범위 커버리지 (참고용)")}><p>{tx("모든 근거가 상위 {0}개 청크에 포함된 문항 {1} / {2}개", k, traceAllCovered, traceCoverageCases.length)}</p><p className="field__hint">{tx("기존 Recall v1.0은 청크마다 새 근거 1개를 인정해요. 여기서는 각 근거가 실제 검색 후보 범위와 겹치는지 따로 확인해요. 공식 점수와 비교 조건은 바꾸지 않아요.")}</p>{countingMismatch.length > 0 && <Notice tone="warn">{tx("기존 Recall은 미달이지만 모든 근거가 검색된 문항이 {0}개예요. 청크와 지표 정의의 차이부터 확인해 보세요.", countingMismatch.length)}{" "}{countingMismatch.map(x=><Link key={x.id} to={`${base}/cases/${x.id}`}>Q-{String(x.seq).padStart(3,"0")} </Link>)}</Notice>}</Card>}
          <Card title={tx("질문 유형별 Recall@{0}", k)}>
            {s.by_type.length === 0 ? (
              <EmptyState title={tx("아직 결과가 없어요")} />
            ) : (
              <div className="table-scroll" tabIndex={0}><table className="table">
                <thead>
                  <tr>
                    <th>{tx("유형")}</th>
                    <th className="num">{tx("문항")}</th>
                    <th className="num">Recall@{k}</th>
                    <th className="num">{tx("값")}</th>
                    <th className="num">{tx("평가 / 실패")}</th>
                  </tr>
                </thead>
                <tbody>
                  {s.by_type.map((t) => {
                    const r = t.metrics.recall;
                    return (
                      <tr key={t.type}>
                        <td>{QTYPE_LABEL[t.type] ?? sx(t.type)}</td>
                        <td className="num">{t.n}</td>
                        <td className="num">{r?.value !== null && r ? <meter className="bar" min={0} max={1} low={0.5} high={0.8} optimum={1} value={r.value} aria-label={`${sx(t.type)} Recall`} /> : "—"}</td>
                        <td className="num">{metricValue(r)}</td>
                        <td className="num muted">
                          {r ? `${r.eligible} / ${r.failed}` : "—"}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table></div>
            )}
            <p className="field__hint">{tx("실행에 실패한 문항은 0점으로 계산해요. 정답 근거가 없거나 답이 없는 문항은 검색 지표에서 빼고 따로 표시해요.")}</p>
          </Card>

          <LanguageBreakdown pid={pid} eid={eid} k={k} enabled={!running && s.executed > 0} stamp={s.executed} />

          {!!s.by_turn?.length && <Card title={tx("대화 턴별 Recall@{0}", k)}><div className="table-scroll" tabIndex={0}><table className="table"><thead><tr><th>{tx("턴")}</th><th className="num">{tx("문항")}</th><th className="num">Recall</th><th className="num">{tx("평가 / 실패")}</th></tr></thead><tbody>{s.by_turn.map((t) => <tr key={t.turn}><td>{t.turn}</td><td className="num">{t.n}</td><td className="num">{metricValue(t.metrics.recall)}</td><td className="num">{t.metrics.recall ? `${t.metrics.recall.eligible} / ${t.metrics.recall.failed}` : "—"}</td></tr>)}</tbody></table></div><p className="field__hint">{tx("같은 split·그룹 안의 이전 사용자 질문만 사용하고, 이전 답변은 이어받지 않아요.")}</p></Card>}

          <Card title={tx("모든 지표")}>
            <div className="table-scroll" tabIndex={0}><table className="table">
              <thead>
                <tr>
                  <th>{tx("지표")}</th>
                  <th className="num">{tx("값")}</th>
                  <th className="num">{tx("평가")}</th>
                  <th className="num">{tx("정상")}</th>
                  <th className="num">{tx("실패(0점)")}</th>
                  <th className="num">N/A</th>
                  <th className="num">{tx("제외")}</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(s.metrics).map(([m, r]) => (
                  <tr key={m}>
                    <td>
                      {METRIC_LABEL[m] ?? m}
                      {r.k ? `@${r.k}` : ""} {r.is_estimate && <Badge tone="warn">{tx("추정")}</Badge>}
                      <HelpButton term={`metric.${m}`} label={tx("{0} 상세", METRIC_LABEL[m] ?? m)} evaluationId={eid} />
                    </td>
                    <td className="num">{metricValue(r)}</td>
                    <td className="num">{r.eligible}</td>
                    <td className="num">{r.scored}</td>
                    <td className="num">{r.failed}</td>
                    <td className="num">{r.unsupported}</td>
                    <td className="num">{r.excluded}</td>
                  </tr>
                ))}
              </tbody>
            </table></div>
          </Card>

          <div id="report-cases" />
          <Card
            title={tx("문항")}
            actions={
              <Segmented<CaseFilter>
                label={tx("문항 필터")}
                value={filter}
                onChange={(v) => {
                  setFilter(v);
                  setCause(null);
                }}
                options={[
                  { value: "quality", label: tx("품질 검토 {0}", qualityCases.length) },
                  { value: "failed", label: tx("원인 분류 {0}", failedCases.length) },
                  { value: "all", label: tx("전체 {0}", cases.data?.length ?? 0) },
                  ...(s.metrics.answer_exact_match ? [{ value: "answer_review" as const, label: tx("답변 검토 {0}", answerReviewCases.length) }] : []),
                ]}
              />
            }
          >
            {cause && (
              <p className="muted">
                {tx("원인 필터: {0}", s.failures[cause]?.label !== undefined ? sx(s.failures[cause].label) : cause)}{" "}
                <button type="button" className="link" onClick={() => setCause(null)}>
                  {tx("해제")}
                </button>
              </p>
            )}
            {shown.length === 0 ? (
              <EmptyState title={tx("해당 문항이 없어요")} />
            ) : (
              <div className="table-scroll" tabIndex={0}><table className="table">
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>{tx("원인")}</th>
                    <th className="num">Recall@{k}</th>
                    {s.metrics.answer_exact_match && <th className="num">{tx("정답 문자열")}</th>}
                    <th>{tx("답")}</th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((x) => (
                    <tr key={x.id}>
                      <td>
                        <Link to={`${base}/cases/${x.id}`} className="mono">
                          Q-{String(x.seq).padStart(3, "0")}
                        </Link>
                      </td>
                      <td>
                        <span className="evidence-badges">
                          {x.confirmed_cause ? <Badge tone="err">{tx("{0} · 확정", sx(s.failures[x.confirmed_cause]?.label) ?? x.confirmed_cause)}</Badge> : x.cause_label ? <Badge tone="warn">{sx(x.cause_label)}</Badge> : needsAnswerReview(x) ? <Badge tone="warn">{tx("표현 검토")}</Badge> : hasQualityGap(x) ? <Badge tone="warn">{tx("품질 검토")}</Badge> : s.external ? <Badge tone="neutral">{tx("원인 미확정")}</Badge> : <Badge tone="ok">{tx("통과")}</Badge>}
                          {x.diagnosis.evaluated_input?.answerable === false && <TrapBadge />}
                          {((x.diagnosis.evidence_dna?.cells?.needs_human_review ?? 0) > 0 || x.diagnosis.evidence_dna?.human_review?.required) && (
                            <HumanReviewBadge dna={x.diagnosis.evidence_dna} />
                          )}
                        </span>
                      </td>
                      <td className="num">{x.values.recall ? (x.values.recall.status === "excluded" ? tx("제외") : x.values.recall.value?.toFixed(2) ?? "—") : "—"}</td>
                      {s.metrics.answer_exact_match && <td className="num">{x.values.answer_exact_match?.status === "scored" ? (x.values.answer_exact_match.value === 1 ? tx("일치") : tx("불일치")) : x.values.answer_exact_match?.status === "failed" ? tx("실행 실패") : "—"}</td>}
                      <td className="muted">{x.answer_status ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
            )}
          </Card>
        </div>

        <aside className="report__side">
          {s.evidence_receipt && s.evidence_receipt.cases > 0 && (
            <Card title={tx("Evidence DNA 영수증")}>
              <EvaluationReceiptCard receipt={s.evidence_receipt} />
            </Card>
          )}
          <Card title={tx("실패 원인 분류")}>
            {failures.length === 0 ? (
              <p className="muted">{tx("자동으로 분류된 원인이 없어요. 근거가 일부 빠졌거나 순위가 낮은 경우는 문항 탭에서 따로 확인해 보세요.")}</p>
            ) : (
              <ul className="cause-list">
                {failures.map(([key, v]) => (
                  <li key={key}>
                    <button type="button" className="link" onClick={() => { setFilter("failed"); setCause(key); }}>
                      {sx(v.label)}
                    </button>
                    <span>
                      {v.count}
                      {v.confirmed > 0 && <span className="muted">{" "}{tx("(확정 {0})", v.confirmed)}</span>}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            <p className="field__hint">{tx("자동 분류는 실행 추적에서 계산한 가설이에요. 문항 화면에서 원인을 확정할 수 있어요.")}</p>
          </Card>
          <Card title={tx("이전 평가와 비교")}>
            {s.comparable_with.length ? (
              <>
                <p>
                  {tx("평가셋·split·k·지표 정의가 같아서 바로 비교할 수 있어요:")}{" "}
                  {s.comparable_with.map((id) => (
                    <Link key={id} to={`/projects/${pid}/evaluations/${id}`} className="mono">
                      {id}{" "}
                    </Link>
                  ))}
                </p>
                <Link className="btn btn--secondary btn--sm" to={`/projects/${pid}/compare?a=${eid}&b=${s.comparable_with[0]}`}>
                  {tx("A/B 비교 카드 만들기")}
                </Link>
              </>
            ) : (
              <p className="muted">{tx("조건이 같은 이전 평가가 없어요.")}</p>
            )}
          </Card>
          <Card title={tx("보고서")}>
            <div className="row">
              <a className="btn btn--secondary btn--sm" href={`/api/v1${base}/cases.csv`} download={`${eid}-cases.csv`}>
                {tx("문항별 CSV")}
              </a>
              <ReportDownload href={`/api/v1${base}/report.md`} name={`${eid}-report.md`} />
            </div>
          </Card>
        </aside>
      </div>
      {!running && s.ended_at && <details className="report-controls" open><summary>{tx("개선 실험 · 추가 채점 · 회귀 비교")}</summary>
      {!running && s.ended_at && !s.external && c?.split === "dev" && <RepeatAndImprove key={eid} pid={pid} eid={eid} target={c.target} mode={c.mode} />}
      {!running && s.ended_at && s.external && c?.split === "dev" && <Card title={tx("외부 RAG 개선 및 재평가")}><p>{tx("실패한 문항의 실제 응답과 근거를 확인하고 외부 코드에서 고쳐 보세요. 내부 추적이 없는 원인은 가설로만 볼 수 있어요. 기존 문항·K·지표를 그대로 두고 수정본을 연결할 수 있어요.")}</p><Link className="btn btn--secondary" to={`/projects/${pid}/connections?repeat=${eid}`}>{tx("수정한 외부 RAG 동일 DEV 평가")}</Link></Card>}
      {!!s.generation_evidence?.measured && <Card title={tx("검색과 답변 사이의 근거 손실")}><p className="muted">{tx("원문 범위를 기준으로 {0}문항을 측정했어요. 의미가 같다는 뜻은 아니에요.", s.generation_evidence.measured)}</p><dl className="stat-list"><div><dt>{tx("검색 단계에서 근거가 부족함")}</dt><dd>{tx("{0}개", s.generation_evidence.retrieval_incomplete)}</dd></div><div><dt>{tx("검색은 됐지만 답변 입력에서 빠짐")}</dt><dd>{tx("{0}개", s.generation_evidence.generation_input_incomplete)}</dd></div><div><dt>{tx("근거가 모두 전달됨")}</dt><dd>{tx("{0}개", s.generation_evidence.complete)}</dd></div></dl></Card>}
      {!running && s.ended_at && !s.external && <FailureBreakdown pid={pid} eid={eid} labels={CAUSE_LABEL} />}
      {!running && !!s.diagnostic_priorities?.length && <Card title={tx("실패 원인별 개선 우선순위")}><p className="muted">{tx("데이터·실행·필터 문제부터 확인하고, 실제 실패 건수가 많은 순서로 정렬했어요. 자동 판정은 가설이며, 원인 확정과 비용 승인은 따로 해요.")}</p>{s.diagnostic_priorities.map((p) => <div key={p.cause} className="stack"><strong>{tx("{0} · {1}건 (확정 {2}건)", sx(p.label), p.count, p.confirmed)}</strong><p>{sx(p.action)}{p.stages.length ? tx(" · 관련 단계 {0}", p.stages.join(", ")) : ""}</p><div className="row wrap">{p.case_result_ids.map((id, i) => <Link key={id} to={`${base}/cases/${id}`}>{tx("근거 문항 {0}", i + 1)}</Link>)}</div></div>)}</Card>}
      {!running && s.ended_at && <CompositePanel key={eid} pid={pid} eid={eid} metrics={s.metrics} />}
      {!running && s.ended_at && <RubricPanel pid={pid} eid={eid} />}
      {!running && s.ended_at && <SharePanel key={`share-${eid}`} pid={pid} eid={eid} crowd={s.crowd} />}
      {!running && s.ended_at && <RegressionPanel pid={pid} eid={eid} comparable={s.comparable_with} />}
      </details>}
    </div>
  );
}


type RubricPart = {eligible:number;scored:number;value:number|null};
type RubricResult = {weighted_proxy:number|null;answer:RubricPart;evidence:RubricPart;case_count:number;notes:string[]};
type CompositeResult = {
  weighted_proxy: number | null;
  is_estimate: boolean;
  components: { metric: string; weight: number; value: number | null; eligible: number; failed: number; excluded: number; unsupported: number }[];
  notes: string[];
};

/** 보고서의 목록 줄은 앞에 "- "가 붙은 서버 문장이다. 줄째로 맞는 번역이 없으면 문장만 번역한다. */
export function reportText(markdown: string): string {
  return markdown.split("\n").map((line) => {
    const whole = sx(line);
    return line.startsWith("- ") && /[\uAC00-\uD7A3]/.test(whole) ? `- ${sx(line.slice(2))}` : whole;
  }).join("\n");
}

/** 보고서 내려받기. 서버는 한국어로 쓰므로 영어 화면에서는 줄마다 번역한 파일을 만들어 준다. */
export function ReportDownload({ href, name }: { href: string; name: string }) {
  const english = useLang() === "en";
  const save = useMutation({
    mutationFn: async () => {
      const res = await fetch(href);
      if (!res.ok) throw new Error(String(res.status));
      const url = URL.createObjectURL(new Blob([reportText(await res.text())], { type: "text/markdown" }));
      const link = Object.assign(document.createElement("a"), { href: url, download: name });
      link.click();
      URL.revokeObjectURL(url);
    },
  });
  if (!english) return <a className="btn btn--secondary btn--sm" href={href} download={name}>{tx("Markdown 보고서")}</a>;
  return <Button size="sm" disabled={save.isPending} onClick={() => save.mutate()}>{save.isError ? tx("다시 시도") : tx("Markdown 보고서")}</Button>;
}

function CompositePanel({pid,eid,metrics}:{pid:string;eid:string;metrics:Record<string,MetricResultInfo>}) {
  useLang();
  const options=Object.keys(metrics).map(id=>({value:id,label:METRIC_LABEL[id]??id}));
  const [open,setOpen]=useState(false);
  const [weights,setWeights]=useState<Record<string,number>>({});
  const selected=Object.fromEntries(Object.entries(weights).filter(([,w])=>w>0));
  const total=Object.values(selected).reduce((a,b)=>a+b,0);
  const valid=Object.values(weights).every(w=>Number.isFinite(w)&&w>=0&&w<=100)&&Math.abs(total-100)<1e-6;
  const run=useMutation({mutationFn:()=>api.post<CompositeResult>(`/projects/${pid}/evaluations/${eid}/composite-score`,{weights:selected})});
  return <Card title={tx("프로젝트별 종합 평가 기준")} actions={<Button size="sm" aria-label={open?tx("종합 평가 기준 접기"):tx("종합 평가 기준 열기")} onClick={()=>setOpen(!open)}>{open?tx("접기"):tx("열기")}</Button>}>
    {open&&<><p className="muted">{tx("실제 측정된 지표를 원하는 비중으로 조합해요. 0% 지표는 제외하며 합계는 100%여야 해요. 미지원 지표나 미완료 평가를 임의로 보정하지 않아요.")}</p>
      <div className="grid-cols-2">{options.map(o=><TextField key={o.value} id={`composite-${o.value}`} label={`${o.label} (%)`} type="number" min={0} max={100} step={1} value={weights[o.value]??0} onChange={e=>{setWeights({...weights,[o.value]:Number(e.target.value)});run.reset();}}/>)}</div>
      <div className="row wrap"><span>{tx("합계 {0}%", total.toFixed(1))}</span><Button disabled={!valid||run.isPending} onClick={()=>run.mutate()}>{tx("종합 점수 계산")}</Button></div>
      {run.isError&&<Notice tone="warn">{errorMessage(run.error)}</Notice>}
      {run.data&&<><p>{tx("자체 점수:")}{" "}{run.data.weighted_proxy===null?"N/A":run.data.weighted_proxy.toFixed(2)} / 100{run.data.is_estimate?tx(" · 추정 지표 포함"):""}{" "}{tx("· 공식 점수 아님")}</p>{run.data.components.map(c=><p key={c.metric} className="field__hint">{METRIC_LABEL[c.metric]??c.metric} {c.value===null?"N/A":c.value.toFixed(3)}{" "}{tx("· 비중 {0}% · 평가 {1}건 · 실패 {2}건 · 제외 {3}건 · N/A {4}건", c.weight, c.eligible, c.failed, c.excluded, c.unsupported)}</p>)}{run.data.notes.map(n=><p key={n} className="field__hint">{sx(n)}</p>)}</>}
    </>}
  </Card>;
}

function RubricPanel({pid,eid}:{pid:string;eid:string}) {
  useLang();
  const [open,setOpen]=useState(false);
  const [answer,setAnswer]=useState(70);
  const [evidence,setEvidence]=useState(30);
  const run=useMutation({mutationFn:()=>api.post<RubricResult>(`/projects/${pid}/evaluations/${eid}/rubric-score`,{answer_weight:answer,evidence_weight:evidence})});
  return <Card title={tx("사용자 채점 기준 대조")} actions={<Button size="sm" onClick={()=>setOpen(!open)}>{open?tx("접기"):tx("열기")}</Button>}>
    {open && <><p className="muted">{tx("공식 문항 원본에 제공된 key_facts와 gold_pages만 사용해요. 예시 가중치는 공식 규칙이 아니에요. 핵심 사실 문자열 포함률과 검색 후보 페이지 일치율을 계산하며 주최 측 점수는 계산하지 않아요.")}</p>
      <div className="row"><TextField id="rubric-answer" label={tx("핵심 사실 비중 (%)")} type="number" min={0} max={100} value={answer} onChange={(e)=>{setAnswer(Number(e.target.value));run.reset();}}/><TextField id="rubric-evidence" label={tx("검색 페이지 비중 (%)")} type="number" min={0} max={100} value={evidence} onChange={(e)=>{setEvidence(Number(e.target.value));run.reset();}}/><Button disabled={run.isPending || answer<0 || evidence<0 || answer+evidence!==100} onClick={()=>run.mutate()}>{tx("대조 점수 계산")}</Button></div>
      {run.isError && <Notice tone="warn">{errorMessage(run.error)}</Notice>}
      {run.data && <><p>{tx("자체 가중 점수:")}{" "}{run.data.weighted_proxy===null?"N/A":run.data.weighted_proxy.toFixed(2)}{" "}{tx("/ 100 · 공식 점수 미측정")}</p><p>{tx("핵심 사실")}{" "}{run.data.answer.value===null?"N/A":(run.data.answer.value*100).toFixed(1)+"%"}{" "}{tx("({0}/{1}) · 페이지", run.data.answer.scored, run.data.answer.eligible)}{" "}{run.data.evidence.value===null?"N/A":(run.data.evidence.value*100).toFixed(1)+"%"} ({run.data.evidence.scored}/{run.data.evidence.eligible})</p>{run.data.notes.map((n)=><p key={n} className="field__hint">{sx(n)}</p>)}</>}
    </>}
  </Card>;
}


function RepeatAndImprove({pid,eid,target,mode}:{pid:string;eid:string;target:string;mode:string}) {
  useLang();
  const navigate=useNavigate();
  const [version,setVersion]=useState(target);
  const [confirmed,setConfirmed]=useState(false);
  const [strategy,setStrategy]=useState("parameter");
  const [maxCost,setMaxCost]=useState(0);
  const [confirmPaid,setConfirmPaid]=useState(false);
  const versions=useQuery({queryKey:["versions",pid],queryFn:()=>api.get<{id:string;seq:number;note?:string}[]>(`/projects/${pid}/pipelines/default/versions`)});
  const request={repeat_of:eid,version_id:version,confirm_cost:confirmed};
  const pf=useMutation({mutationFn:()=>api.post<import("../api/client").PreflightInfo>(`/projects/${pid}/evaluations:preflight`,request)});
  const run=useMutation({mutationFn:()=>api.post<{evaluation_id:string}>(`/projects/${pid}/evaluations`,request),onSuccess:r=>navigate(`/projects/${pid}/evaluations/${r.evaluation_id}`)});
  const preview=useMutation({mutationFn:()=>api.get<{plan_hash:string;node:string;parameter:string;diagnostic_advice?:{reason:string;evidence:Record<string,string[]>};candidates:{label:string}[];approval:{paid:boolean;total_estimate:number;per_candidate:number|null;max_total:number|null;providers:Record<string,{base_url:string}>}}>(`/projects/${pid}/evaluations/${eid}/improvement?strategy=${strategy}&max_cost=${maxCost}`)});
  const compare=useMutation({mutationFn:()=>api.post<{experiment_id:string}>(`/projects/${pid}/evaluations/${eid}/improvement`,{confirmed:true,plan_hash:preview.data?.plan_hash,strategy,max_cost:maxCost,confirm_paid:confirmPaid}),onSuccess:r=>navigate(`/projects/${pid}/experiments/${r.experiment_id}`)});
  return <Card title={tx("같은 DEV로 다시 평가 및 개선 실험")}>
    <p className="field__hint">{tx("잠긴 DEV 평가셋의 문항·자료·K·지표·모드·제한·판정 조건을 유지하고 RAG 버전만 선택해요. 조건이 다르면 차단해요.")}</p>
    <SelectField id="repeat-version" label={tx("비교할 RAG 버전")} value={version} options={(versions.data??[]).map(v=>({value:v.id,label:`v${v.seq} ${sx(v.note)??""}`}))} onChange={e=>{setVersion(e.target.value);pf.reset();setConfirmed(false);}} />
    <label className="checkbox"><input type="checkbox" checked={confirmed} onChange={e=>{setConfirmed(e.target.checked);pf.reset();}}/>{tx("외부 전송과 비용이 필요한 경우 실행 전 확인")}</label>
    <Button disabled={pf.isPending||run.isPending} onClick={()=>pf.mutate()}>{tx("동일 조건 확인")}</Button>
    {pf.data&&<><p>{tx("예상 비용 {0}원 · {1}문항", pf.data.est_cost??tx("미측정"), pf.data.eligible_counts.total)}</p>{pf.data.blockers.map(b=><Notice key={b.code} tone="warn">{sx(b.message)}</Notice>)}<Button disabled={!!pf.data.blockers.length||run.isPending} onClick={()=>run.mutate()}>{tx("재평가 실행")}</Button></>}
    {(mode==="retrieve"||mode==="answer")&&<><SelectField id="improvement-strategy" label={tx("비교 전략")} value={strategy} options={[{value:"auto",label:tx("원인에 맞는 개선 자동 추천")},{value:"parameter",label:tx("실패 기반 숫자 설정")},{value:"architecture",label:tx("검색 구조 변경")},{value:"embedding",label:tx("설치된 임베딩 비교")},{value:"chunking",label:tx("동일 원문 청킹 크기 비교")},...(mode==="answer"?[{value:"prompt",label:tx("검색 고정 프롬프트 비교")}]:[])]} onChange={e=>{setStrategy(e.target.value);preview.reset();setConfirmPaid(false);}}/><p className="field__hint">{tx("같은 원문·DEV·K를 유지하고 선택한 지표의 문항별 하락이 있으면 적용을 차단해요. 청킹 실험은 별도 실험용 스냅샷을 만들고 기본 자료를 유지해요. 임베딩은 설치된 E5와 테스트용 hash에 한정해요.")}</p>{mode==="answer"&&<TextField id="improve-max-cost" label={tx("유료 비교 전체 예상 비용 한도 (원)")} type="number" min={0} value={maxCost} onChange={e=>{setMaxCost(Number(e.target.value));preview.reset();setConfirmPaid(false);}}/>}<Button disabled={preview.isPending||compare.isPending||!Number.isFinite(maxCost)||maxCost<0} onClick={()=>{setConfirmPaid(false);preview.mutate();}}>{tx("실패 기반 개선 후보 생성")}</Button>{preview.data&&<>{preview.data.diagnostic_advice&&<Notice>{tx("{0} · 관련 문항 {1}개", preview.data.diagnostic_advice.reason, Object.values(preview.data.diagnostic_advice.evidence).flat().filter((id,i,a)=>a.indexOf(id)===i).length)}</Notice>}<p>{tx("{0}.{1} 비교", preview.data.node, preview.data.parameter)}</p>{preview.data.candidates.map(c=><p key={c.label}>{sx(c.label)}</p>)}{preview.data.approval.paid&&<><p>{tx("총 예상 {0}원 · 승인 상한 {1}원 · 후보별 {2}원. 실제 청구액은 추정과 다를 수 있어요.", preview.data.approval.total_estimate, preview.data.approval.max_total, preview.data.approval.per_candidate?.toFixed(2))}</p><p>{tx("전송 대상: {0}", Object.values(preview.data.approval.providers).map(p=>p.base_url).join(", "))}</p><label className="checkbox"><input type="checkbox" checked={confirmPaid} onChange={e=>setConfirmPaid(e.target.checked)}/>{tx("문항·검색 근거의 외부 전송과 전체 예상 비용을 승인해요.")}</label></>}<Button disabled={compare.isPending||(preview.data.approval.paid&&!confirmPaid)} onClick={()=>compare.mutate()}>{tx("같은 DEV 비교 실험 시작")}</Button></>}</>}
    {mode==="retrieve"&&<CyclePanel pid={pid} eid={eid}/>}
    {[pf.error,run.error,preview.error,compare.error].filter(Boolean).map((e,i)=><Notice key={i} tone="warn">{errorMessage(e)}</Notice>)}
  </Card>;
}

type CycleInfo = {id:string;source_version:string;adoption?:{status:string;previous_version_id:string;active_version_id:string;baseline_evaluation_id:string;candidate_evaluation_id:string};status:string;reason?:string;phase:string;used_evaluations:number;max_evaluations:number;max_rounds:number;current:string;recommended_version_id:string|null;rounds:{experiment_id:string;strategy:string}[]};

function CyclePanel({pid,eid}:{pid:string;eid:string}) {
  useLang();
  const path=`/projects/${pid}/evaluations/${eid}/improvement-cycle`;
  const [rounds,setRounds]=useState(2);
  const [limit,setLimit]=useState(12);
  const [p95,setP95]=useState(1000);
  const [confirmed,setConfirmed]=useState(false);
  const state=useQuery({queryKey:["improvement-cycle",pid,eid],queryFn:()=>api.get<CycleInfo|null>(path),refetchInterval:q=>q.state.data?.status==="running"?1000:false});
  const start=useMutation({mutationFn:()=>api.post<CycleInfo>(path,{confirmed,max_rounds:rounds,max_evaluations:limit,max_p95_ms:p95}),onSuccess:()=>{setConfirmed(false);void state.refetch();}});
  const control=useMutation({mutationFn:({id,action}:{id:string;action:string})=>api.post<CycleInfo>(`/projects/${pid}/improvement-cycles/${id}:${action}`,{}),onSuccess:()=>{void state.refetch();}});
  const current=state.data;
  const [baseline,setBaseline]=useState("");
  const [candidate,setCandidate]=useState("");
  const [adoptConfirmed,setAdoptConfirmed]=useState(false);
  const [rollbackConfirmed,setRollbackConfirmed]=useState(false);
  const review=useQuery({queryKey:["cycle-review-evaluations",pid],enabled:current?.status==="completed"&&!!current.recommended_version_id,
    queryFn:()=>api.get<{id:string;dataset_id:string;split:string;target:string;mode:string;executed:number;total:number;ended_at:string|null}[]>(`/projects/${pid}/evaluations`)});
  const apply=useMutation({mutationFn:(action:"adopt"|"rollback")=>api.post<CycleInfo>(`/projects/${pid}/improvement-cycles/${current!.id}:${action}`,
    action==="adopt"?{confirmed:adoptConfirmed,baseline_evaluation_id:baseline,candidate_evaluation_id:candidate}:{confirmed:rollbackConfirmed}),
    onSuccess:()=>{setAdoptConfirmed(false);setRollbackConfirmed(false);void state.refetch();}});
  const available=(review.data??[]).filter(ev=>ev.mode==="retrieve"&&ev.split==="dev"&&!!ev.ended_at&&ev.total>0&&ev.executed===ev.total);
  const reviewOptions=(version:string)=>[{value:"",label:tx("선택")},...available.filter(ev=>ev.target===version).map(ev=>({value:ev.id,label:tx("{0} · {1} · {2}문항", ev.dataset_id, ev.id, ev.total)}))];
  const busy=current?.status==="running";
  return <Card title={tx("제한 반복 개선 (로컬 검색 실험)")}>
    <p className="field__hint">{tx("전체 검색 지표와 잠긴 DEV가 필요해요. 원래 구성과 이전 라운드를 모두 보호하고, test는 사용하지 않으며 자동 활성화하지 않아요.")}</p>
    <div className="grid-3">
      <TextField id="cycle-rounds" label={tx("최대 라운드 (1~3)")} type="number" min={1} max={3} value={rounds} disabled={busy} onChange={e=>{setRounds(Number(e.target.value));setConfirmed(false);}}/>
      <TextField id="cycle-limit" label={tx("총 후보 평가 횟수 (2~24)")} type="number" min={2} max={24} value={limit} disabled={busy} onChange={e=>{setLimit(Number(e.target.value));setConfirmed(false);}}/>
      <TextField id="cycle-p95" label={tx("후보 p95 지연 상한(ms)")} type="number" min={1} value={p95} disabled={busy} onChange={e=>{setP95(Number(e.target.value));setConfirmed(false);}}/>
    </div>
    <label className="checkbox"><input type="checkbox" disabled={busy} checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>{tx("로컬 반복 연산과 제한 조건을 승인해요.")}</label>
    <Button disabled={busy||start.isPending||!confirmed||!Number.isInteger(rounds)||rounds<1||rounds>3||!Number.isInteger(limit)||limit<2||limit>24||!Number.isFinite(p95)||p95<=0} onClick={()=>start.mutate()}>{tx("반복 개선 시작")}</Button>
    {current&&<div className="stack"><p>{tx("상태: {0} · 라운드 {1}/{2} · 접수 평가 {3}/{4}", current.status, current.rounds.length, current.max_rounds, current.used_evaluations, current.max_evaluations)}</p>{current.reason&&<Notice>{sx(current.reason)}</Notice>}
      {current.rounds.map((r,i)=><Link key={r.experiment_id} to={`/projects/${pid}/experiments/${r.experiment_id}`}>{tx("라운드 {0} · {1} 비교 결과", i+1, r.strategy)}</Link>)}
      {current.recommended_version_id&&<Link to={`/projects/${pid}/evaluations/${current.current}`}>{tx("추천 후보 평가 확인 (독립 검증 필요)")}</Link>}
      {current.status==="completed"&&current.recommended_version_id&&!current.adoption&&<>
        <p className="field__hint">{tx("최적화에 쓰지 않은 별도의 잠긴 DEV 평가셋에서 기준과 추천 후보를 각각 같은 조건으로 평가하세요. 최종 test는 쓰지 않아요.")}</p>
        <Link to={`/projects/${pid}/evaluations`}>{tx("별도 검증 평가 만들기")}</Link>
        <SelectField id="cycle-review-baseline" label={tx("별도 DEV 기준 평가")} value={baseline} options={reviewOptions(current.source_version)} disabled={apply.isPending} onChange={e=>{setBaseline(e.target.value);setAdoptConfirmed(false);}}/>
        <SelectField id="cycle-review-candidate" label={tx("별도 DEV 후보 평가")} value={candidate} options={reviewOptions(current.recommended_version_id)} disabled={apply.isPending} onChange={e=>{setCandidate(e.target.value);setAdoptConfirmed(false);}}/>
        <label className="checkbox"><input type="checkbox" checked={adoptConfirmed} disabled={apply.isPending} onChange={e=>setAdoptConfirmed(e.target.checked)}/>{tx("두 평가 결과를 확인했고 활성 구성을 변경해도 돼요.")}</label>
        <Button variant="primary" disabled={!baseline||!candidate||!adoptConfirmed||apply.isPending} onClick={()=>apply.mutate("adopt")}>{tx("독립 DEV 검증 후 후보 적용")}</Button>
      </>}
      {current.adoption&&<Notice>{tx("적용 상태:")}{" "}{current.adoption.status==="active"?tx("추천 후보 활성화"):tx("이전 버전 복원 완료")}{" "}{tx("· 기준 {0} · 후보 {1}", current.adoption.previous_version_id, current.adoption.active_version_id)}</Notice>}
      {current.adoption?.status==="active"&&<>
        <label className="checkbox"><input type="checkbox" checked={rollbackConfirmed} disabled={apply.isPending} onChange={e=>setRollbackConfirmed(e.target.checked)}/>{tx("이전 활성 버전으로 복원하는 데 동의해요.")}</label>
        <Button disabled={!rollbackConfirmed||apply.isPending} onClick={()=>apply.mutate("rollback")}>{tx("이전 버전 복원")}</Button>
      </>}
      {(busy||current.status==="blocked"||current.status==="interrupted")&&<Button disabled={control.isPending} onClick={()=>control.mutate({id:current.id,action:"cancel"})}>{tx("반복 중단")}</Button>}
      {current.status==="interrupted"&&<Button disabled={control.isPending} onClick={()=>control.mutate({id:current.id,action:"resume"})}>{tx("중단된 제어 단계 재개")}</Button>}
    </div>}
    {[state.error,start.error,control.error,review.error,apply.error].filter(Boolean).map((e,i)=><Notice key={i} tone="warn">{errorMessage(e)}</Notice>)}
  </Card>;
}
