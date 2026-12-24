// 평가 목록 + P12 평가 실행 설정(드로어): 대상·평가셋/split·평가 항목·한도 → 실행 전 점검(분모·색인·시간·비용·차단 사유) → 실행
import * as Dialog from "@radix-ui/react-dialog";
import { useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useMutation, useQuery } from "@tanstack/react-query";
import {
  api,
  errorMessage,
  type DatasetInfo,
  type EvaluationListItem,
  type MetricCatalogItem,
  type PipelineVersionInfo,
  type PreflightInfo,
  type SourceDoc,
} from "../api/client";
import { Badge, Button, Card, Checkbox, EmptyState, Notice, Segmented, SelectField, Spinner, TextField } from "../components/ui";

import { HelpButton } from "../features/learning/Learning";

export const METRIC_LABEL: Record<string, string> = {
  recall: "Recall",
  hit: "Hit",
  precision: "Precision",
  mrr: "MRR",
  map: "MAP",
  ndcg: "nDCG",
  abstention_accuracy: "보류 정확도",
  citation_validity: "인용 유효성",
  faithfulness_judge: "근거 충실성 · LLM 판정",
  answer_exact_match: "정답 문자열 일치",
  answer_char_f1: "정답 문자 F1",
  answer_lang_f1: "정답 F1 · 언어별",
  answer_overall_f1: "답변·보류 통합 F1",
  key_fact_recall: "핵심 사실 포함률",
};

function fmtTime(iso: string) {
  return new Date(iso).toLocaleString("ko-KR", { dateStyle: "short", timeStyle: "short" });
}

export function EvaluationsPage() {
  const { pid = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const open = params.get("new") === "1";
  const evals = useQuery({ queryKey: ["evaluations", pid], queryFn: () => api.get<EvaluationListItem[]>(`/projects/${pid}/evaluations`) });
  const datasets = useQuery({ queryKey: ["datasets", pid], queryFn: () => api.get<DatasetInfo[]>(`/projects/${pid}/datasets`) });
  const dsName = (id: string) => {
    const d = datasets.data?.find((x) => x.id === id);
    return d ? `${d.name} v${d.version}` : id;
  };
  return (
    <div className="page page--wide">
      <header className="page__head">
        <div>
          <h1 className="page__title">평가</h1>
          <p className="page__sub">검수한 평가셋으로 구성 버전을 평가해요. 실행 전에 분모·색인·시간·비용을 점검하고, 결과에는 항상 분모가 붙어요.</p>
        </div>
        <div className="row">
          <Link className="btn btn--secondary" to={`/projects/${pid}/compare`}>
            A/B 비교 카드
          </Link>
          <Button variant="primary" onClick={() => setParams({ new: "1" })}>
            새 평가
          </Button>
        </div>
      </header>
      <Card title="평가 기록">
        {evals.isLoading ? (
          <Spinner />
        ) : evals.isError ? (
          <Notice tone="err">{errorMessage(evals.error)}</Notice>
        ) : !evals.data?.length ? (
          <EmptyState title="아직 평가가 없어요" body="‘새 평가’로 조건을 고르고 실행 전 점검을 확인한 뒤 실행하세요." />
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>평가</th>
                <th>평가셋</th>
                <th>범위</th>
                <th>실행</th>
                <th>시작</th>
              </tr>
            </thead>
            <tbody>
              {evals.data.map((e) => (
                <tr key={e.id}>
                  <td>
                    <Link to={`/projects/${pid}/evaluations/${e.id}`} className="mono">
                      {e.id}
                    </Link>
                  </td>
                  <td>{dsName(e.dataset_id)}</td>
                  <td className="muted">
                    {e.split ?? "전체"} · {e.mode === "answer" ? "답변까지" : "검색만"} · k={e.k}
                  </td>
                  <td>
                    {e.executed} / {e.total}
                    {!e.ended_at && <Badge tone="progress">진행 중</Badge>}
                  </td>
                  <td className="muted">{fmtTime(e.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
      <EvalDrawer key={String(open)} open={open} onClose={() => setParams({})} pid={pid} datasets={datasets.data ?? []} initialDs={params.get("ds")} initialSplit={params.get("split")} />
    </div>
  );
}

const ALL_SPLITS = "__all__";

function EvalDrawer({ open, onClose, pid, datasets, initialDs, initialSplit }: { open: boolean; onClose: () => void; pid: string; datasets: DatasetInfo[]; initialDs: string | null; initialSplit: string | null }) {
  const nav = useNavigate();
  const versions = useQuery({ queryKey: ["versions", pid], enabled: open, queryFn: () => api.get<PipelineVersionInfo[]>(`/projects/${pid}/pipelines/default/versions`) });
  const catalog = useQuery({ queryKey: ["metric-catalog"], enabled: open, queryFn: () => api.get<MetricCatalogItem[]>(`/evaluation-metrics`) });
  const providers = useQuery({ queryKey: ["settings", "providers"], enabled: open, queryFn: () => api.get<{ items: { id: string; kind: string; enabled: boolean }[] }>(`/settings/providers`) });
  useQuery({ queryKey: ["sources", pid], enabled: open, queryFn: () => api.get<SourceDoc[]>(`/projects/${pid}/sources`) });

  const usable = datasets.filter((d) => d.review.reviewed > 0);
  const [versionId, setVersionId] = useState<string | null>(null);
  const [datasetId, setDatasetId] = useState<string | null>(initialDs);
  const [split, setSplit] = useState(initialSplit === "dev" || initialSplit === "train" ? initialSplit : ALL_SPLITS);
  const [confirmFinal, setConfirmFinal] = useState(false);
  const [mode, setMode] = useState<"retrieve" | "answer">("retrieve");
  const [picked, setPicked] = useState<string[] | null>(null);
  const [k, setK] = useState("5");
  const [timeout, setTimeoutS] = useState("30");
  const [maxCost, setMaxCost] = useState("");
  const costLimit = maxCost.trim() === "" ? null : Number(maxCost);
  const costError = costLimit !== null && (!Number.isFinite(costLimit) || costLimit < 0) ? "0 이상의 숫자를 입력하세요" : undefined;
  const [judge, setJudge] = useState({ provider_id: "", model: "" });
  const [confirmCost, setConfirmCost] = useState(false);
  const [executionCache, setExecutionCache] = useState(false);
  const [persistentCache,setPersistentCache] = useState(false);

  const vid = versionId ?? versions.data?.find((v) => v.active)?.id ?? versions.data?.[0]?.id ?? "";
  const did = datasetId ?? usable[0]?.id ?? "";
  const metrics = picked ?? ["recall", "hit", "mrr", "ndcg", ...(mode === "answer" ? ["abstention_accuracy", "citation_validity", "answer_exact_match", "answer_char_f1"] : [])];
  const body = {
    dataset_id: did,
    version_id: vid || undefined,
    split: split === ALL_SPLITS ? null : split,
    confirm_final: confirmFinal,
    mode,
    metrics,
    k: Number(k) || 5,
    limits: { timeout_s: Number(timeout) || 30, max_cost: costLimit },
    judge: metrics.includes("faithfulness_judge") ? judge : undefined,
    confirm_cost: confirmCost,
    execution_cache: split !== "test" && executionCache,
    execution_cache_persistent: split !== "test" && executionCache && persistentCache,
  };
  const pf = useQuery({
    queryKey: ["preflight", pid, body],
    enabled: open && !!did && !costError,
    queryFn: () => api.post<PreflightInfo>(`/projects/${pid}/evaluations:preflight`, body),
  });
  const run = useMutation({
    mutationFn: () => api.post<{ evaluation_id: string; job_id: string }>(`/projects/${pid}/evaluations`, body),
    onSuccess: (r) => nav(`/projects/${pid}/evaluations/${r.evaluation_id}`),
  });
  const toggle = (m: string) => setPicked(metrics.includes(m) ? metrics.filter((x) => x !== m) : [...metrics, m]);
  const blockers = pf.data?.blockers ?? [];
  const c = pf.data?.eligible_counts;

  return (
    <Dialog.Root open={open} onOpenChange={(o) => !o && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="modal__overlay" />
        <Dialog.Content className="drawer eval-drawer" aria-describedby={undefined}>
          <header className="row eval-drawer__head">
            <Dialog.Title className="modal__title">새 평가</Dialog.Title>
            <span className="muted">실행 전에 조건을 고정해요</span>
            <Dialog.Close asChild>
              <Button variant="ghost" size="sm">
                닫기
              </Button>
            </Dialog.Close>
          </header>

          {usable.length === 0 ? (
            <Notice tone="warn">
              검수 완료된 질문이 있는 평가셋이 없어요. <Link to={`/projects/${pid}/datasets`}>평가셋</Link>에서 검수를 먼저 마치세요.
            </Notice>
          ) : (
            <>
              <SelectField
                id="ev-target"
                label="평가 대상"
                value={vid}
                onChange={(e) => { setVersionId(e.target.value); setConfirmFinal(false); setConfirmCost(false); }}
                hint="저장된 구성 버전만 평가할 수 있어요(초안은 Builder에서 버전으로 저장)."
                options={(versions.data ?? []).map((v) => ({ value: v.id, label: `버전 v${v.seq}${v.active ? " (활성)" : ""}${v.note ? ` · ${v.note}` : ""}` }))}
              />
              <div className="grid-cols-2">
                <SelectField
                  id="ev-dataset"
                  label="평가셋"
                  value={did}
                  onChange={(e) => { setDatasetId(e.target.value); setConfirmFinal(false); setConfirmCost(false); }}
                  options={usable.map((d) => ({ value: d.id, label: `${d.name} v${d.version} · 검수 ${d.review.reviewed}문항${d.frozen ? " (잠김)" : ""}` }))}
                />
                <SelectField
                  id="ev-split"
                  label="split"
                  value={split}
                  onChange={(e) => {
                    setSplit(e.target.value);
                    setConfirmFinal(false);
                  }}
                  options={[
                    { value: ALL_SPLITS, label: "전체(검수 완료 · test 제외)" },
                    { value: "train", label: "train" },
                    { value: "dev", label: "dev" },
                    { value: "test", label: "test · 최종 평가" },
                  ]}
                />
              </div>
              {split === "test" && (
                <>
                  <Notice tone="warn">잠긴 평가셋에서만 최종 평가를 실행해요. 접수 즉시 사용 이력이 남으며 취소·실패 후에도 같은 test로 다시 실행할 수 없어요.</Notice>
                  <Checkbox id="ev-final" label="최종 후보와 평가 조건을 확인했어요 — test를 한 번만 사용합니다" checked={confirmFinal} onChange={(e) => setConfirmFinal(e.target.checked)} />
                </>
              )}

              <div className="field">
                <span className="field__label">평가 범위</span>
                <Segmented<"retrieve" | "answer">
                  label="평가 범위"
                  value={mode}
                  onChange={(v) => {
                    setMode(v);
                    setPicked(null);
                  }}
                  options={[
                    { value: "retrieve", label: "검색만" },
                    { value: "answer", label: "답변까지" },
                  ]}
                />
              </div>
              <div className="field">
                <span className="field__label">평가 항목</span>
                <div className="row wrap" role="group" aria-label="평가 항목">
                  {(catalog.data ?? []).map((m) => {
                    const needsAnswer = m.family !== "retrieval" && mode !== "answer";
                    const off = !m.available || needsAnswer;
                    return (
                      <button
                        key={m.id}
                        type="button"
                        className={`chip ${metrics.includes(m.id) ? "is-on" : ""}`}
                        aria-pressed={metrics.includes(m.id)}
                        disabled={off}
                        title={!m.available ? m.reason : needsAnswer ? "답변까지 평가할 때만 계산돼요" : undefined}
                        onClick={() => toggle(m.id)}
                      >
                        {METRIC_LABEL[m.id] ?? m.id}
                        {m.is_estimate ? " (추정)" : ""}
                      </button>
                    );
                  })}
                </div>
                <details><summary>평가 지표 설명</summary><div className="row wrap">{(catalog.data ?? []).map((m) => <span key={m.id}>{METRIC_LABEL[m.id] ?? m.id}<HelpButton term={`metric.${m.id}`} label={`지표 ${m.id}`} /></span>)}</div></details>
              </div>
              {metrics.includes("faithfulness_judge") && (
                <div className="grid-cols-2">
                  <SelectField
                    id="ev-judge"
                    label="판정 LLM 제공자"
                    value={judge.provider_id}
                    onChange={(e) => setJudge({ ...judge, provider_id: e.target.value })}
                    options={[{ value: "", label: "고르세요" }, ...(providers.data?.items ?? []).filter((p) => p.enabled).map((p) => ({ value: p.id, label: `${p.id} (${p.kind})` }))]}
                  />
                  <TextField id="ev-judge-model" label="판정 모델" value={judge.model} onChange={(e) => setJudge({ ...judge, model: e.target.value })} />
                </div>
              )}
              <div className="grid-cols-2">
                <TextField id="ev-k" label="k (상위 몇 개까지 볼지)" inputMode="numeric" value={k} onChange={(e) => setK(e.target.value)} />
                <TextField id="ev-timeout" label="문항당 제한 시간(초)" inputMode="decimal" value={timeout} onChange={(e) => setTimeoutS(e.target.value)} hint="검색·답변·판정이 시간을 공유해요. 마감 후 다음 단계를 시작하지 않고 시간 초과는 실패(0점)로 기록해요. 실행 중인 로컬 연산의 강제 종료는 지원하지 않아요." />
              </div>

              {mode === "answer" && (
                <TextField id="ev-max-cost" label="이번 평가 비용 한도(원)" inputMode="decimal" value={maxCost}
                  onChange={(e) => { setMaxCost(e.target.value); setConfirmCost(false); }}
                  error={costError}
                  hint="비워 두면 앱·프로젝트 한도만 적용해요. 0원은 유료 호출 금지예요. 생성·판정 추정 비용을 합산해 검사해요." />
              )}

              {split !== "test" && <><Checkbox id="ev-execution-cache" label="로컬 반복 연산 재사용 (실험 가속)" checked={executionCache} onChange={(e) => setExecutionCache(e.target.checked)} /><p className="field__hint">동일한 검색·재순위·추출 답변만 이번 작업 안에서 재사용해요. LLM 호출은 재사용하지 않아요. 캐시를 사용하지 않은 평가와 지연 시간을 직접 비교하지 마세요.</p>{executionCache&&<><Checkbox id="ev-persistent-cache" label="이전 평가의 검색 순위 캐시도 재사용" checked={persistentCache} onChange={e=>setPersistentCache(e.target.checked)}/><p className="field__hint">같은 프로젝트·색인·설정의 후보 ID와 점수만 로컬에 보존해요. 원문·질문·생성 답변은 저장하지 않아요.</p></>}</>}
              <section className="preflight" aria-label="실행 전 점검">
                <h3 className="preflight__title">실행 전 점검</h3>
                {pf.isLoading ? (
                  <Spinner label="점검 중" />
                ) : pf.isError ? (
                  <Notice tone="err">{errorMessage(pf.error)}</Notice>
                ) : c ? (
                  <ul className="preflight__list">
                    <li>
                      ✓ 문항 {c.total} · 정답 근거 있는 문항 {c.retrieval_eligible} (검색 지표 분모)
                    </li>
                    {c.unanswerable > 0 && <li className="preflight__warn">! 답 없음 문항 {c.unanswerable}개는 검색 지표에서 빠지고 보류 평가에만 쓰여요</li>}
                    {c.no_gold > 0 && <li className="preflight__warn">! 근거 없는 답변 가능 문항 {c.no_gold}개는 검색 지표에서 빠져요</li>}
                    {c.gold_remap_needed > 0 && <li className="preflight__warn">! 근거 재매핑이 필요한 문항 {c.gold_remap_needed}개 — 원문이 바뀌어 0점이 될 수 있어요</li>}
                    <li>
                      ✓ 예상 시간 약 {Math.max(1, Math.round(pf.data!.est_time_s))}초(추정) · 예상 비용{" "}
                      {pf.data!.est_cost === null ? "—" : `${pf.data!.est_cost.toLocaleString("ko-KR")}원(추정)`}
                    </li>
                    {blockers.map((b) => (
                      <li key={b.code} className="preflight__block" role="alert">
                        ✕ {b.message}
                      </li>
                    ))}
                  </ul>
                ) : null}
                {blockers.some((b) => b.code === "COST_CONFIRM_REQUIRED") && (
                  <Checkbox id="ev-cost" label="예상 비용을 확인했고 유료 API 호출에 동의해요" checked={confirmCost} onChange={(e) => setConfirmCost(e.target.checked)} />
                )}
              </section>
              {run.isError && <Notice tone="err">{errorMessage(run.error)}</Notice>}
              <footer className="row eval-drawer__foot">
                <Button variant="primary" disabled={!pf.data || !!costError || blockers.length > 0 || run.isPending} onClick={() => run.mutate()}>
                  평가 실행
                </Button>
              </footer>
            </>
          )}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
