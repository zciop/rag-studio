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
import { LoadProblems } from "../components/LoadProblems";

import { HelpButton } from "../features/learning/Learning";
import { tx, useLang, sx, localeTag } from "../i18n/tx";

export const METRIC_LABEL: Record<string, string> = {
  recall: "Recall",
  hit: "Hit",
  precision: "Precision",
  mrr: "MRR",
  map: "MAP",
  ndcg: "nDCG",
  get abstention_accuracy() { return tx("보류 정확도"); },
  get citation_validity() { return tx("인용 유효성"); },
  get faithfulness_judge() { return tx("근거 충실성 · LLM 판정"); },
  get answer_exact_match() { return tx("정답 문자열 일치"); },
  get answer_char_f1() { return tx("정답 문자 F1"); },
  get answer_lang_f1() { return tx("정답 F1 · 언어별"); },
  get answer_overall_f1() { return tx("답변·보류 통합 F1"); },
  get answer_value_match() { return tx("정답 값만 답한 비율"); },
  get key_fact_recall() { return tx("핵심 사실 포함률"); },
};

function fmtTime(iso: string) {
  return new Date(iso).toLocaleString(localeTag(), { dateStyle: "short", timeStyle: "short" });
}

export function EvaluationsPage() {
  useLang();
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
          <h1 className="page__title">{tx("평가")}</h1>
          <p className="page__sub">{tx("검수한 평가셋으로 파이프라인 버전을 평가해요. 실행 전에 문항 수·색인·시간·비용을 점검하고, 결과에는 항상 기준이 되는 문항 수를 함께 보여 줘요.")}</p>
        </div>
        <div className="row">
          <Link className="btn btn--secondary" to={`/projects/${pid}/compare`}>
            {tx("A/B 비교 카드")}
          </Link>
          <Button variant="primary" onClick={() => setParams({ new: "1" })}>
            {tx("새 평가")}
          </Button>
        </div>
      </header>
      <LoadProblems queries={[datasets]} />
      <Card title={tx("평가 기록")}>
        {evals.isLoading ? (
          <Spinner />
        ) : evals.isError ? (
          <Notice tone="err">{errorMessage(evals.error)}</Notice>
        ) : !evals.data?.length ? (
          <EmptyState title={tx("아직 평가가 없어요")} body={tx("‘새 평가’에서 조건을 고르고, 실행 전 점검을 확인한 뒤 실행해요.")} />
        ) : (
          <div className="table-scroll" tabIndex={0}><table className="table">
            <thead>
              <tr>
                <th>{tx("평가")}</th>
                <th>{tx("평가셋")}</th>
                <th>{tx("범위")}</th>
                <th>{tx("실행")}</th>
                <th>{tx("시작")}</th>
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
                    {e.split ?? tx("전체")} · {e.mode === "answer" ? tx("답변까지") : tx("검색만")} · k={e.k}
                  </td>
                  <td>
                    {e.executed} / {e.total}
                    {!e.ended_at && <Badge tone="progress">{tx("진행 중")}</Badge>}
                  </td>
                  <td className="muted">{fmtTime(e.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table></div>
        )}
      </Card>
      <EvalDrawer key={String(open)} open={open} onClose={() => setParams({})} pid={pid} datasets={datasets.data ?? []} initialDs={params.get("ds")} initialSplit={params.get("split")} />
    </div>
  );
}

const ALL_SPLITS = "__all__";

function EvalDrawer({ open, onClose, pid, datasets, initialDs, initialSplit }: { open: boolean; onClose: () => void; pid: string; datasets: DatasetInfo[]; initialDs: string | null; initialSplit: string | null }) {
  useLang();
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
  const costError = costLimit !== null && (!Number.isFinite(costLimit) || costLimit < 0) ? tx("0 이상의 숫자를 입력하세요") : undefined;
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
            <Dialog.Title className="modal__title">{tx("새 평가")}</Dialog.Title>
            <span className="muted">{tx("실행 전에 조건을 고정해요")}</span>
            <Dialog.Close asChild>
              <Button variant="ghost" size="sm">
                {tx("닫기")}
              </Button>
            </Dialog.Close>
          </header>
      <LoadProblems queries={[versions, catalog, providers]} />

          {usable.length === 0 ? (
            <Notice tone="warn">
              {tx("검수 완료된 질문이 있는 평가셋이 없어요.")}{" "}<Link to={`/projects/${pid}/datasets`}>{tx("평가셋")}</Link>{tx("에서 검수를 먼저 마치세요.")}
            </Notice>
          ) : (
            <>
              <SelectField
                id="ev-target"
                label={tx("평가 대상")}
                value={vid}
                onChange={(e) => { setVersionId(e.target.value); setConfirmFinal(false); setConfirmCost(false); }}
                hint={tx("저장된 버전만 평가할 수 있어요. 초안은 Builder에서 ‘버전으로 저장’을 눌러 주세요.")}
                options={(versions.data ?? []).map((v) => ({ value: v.id, label: tx("버전 v{0}{1}{2}", v.seq, v.active ? tx(" (활성)") : "", v.note ? ` · ${v.note}` : "") }))}
              />
              <div className="grid-cols-2">
                <SelectField
                  id="ev-dataset"
                  label={tx("평가셋")}
                  value={did}
                  onChange={(e) => { setDatasetId(e.target.value); setConfirmFinal(false); setConfirmCost(false); }}
                  options={usable.map((d) => ({ value: d.id, label: tx("{0} v{1} · 검수 {2}문항{3}", d.name, d.version, d.review.reviewed, d.frozen ? tx(" (잠김)") : "") }))}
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
                    { value: ALL_SPLITS, label: tx("전체(검수 완료 · test 제외)") },
                    { value: "train", label: "train" },
                    { value: "dev", label: "dev" },
                    { value: "test", label: tx("test · 최종 평가") },
                  ]}
                />
              </div>
              {split === "test" && (
                <>
                  <Notice tone="warn">{tx("최종 평가는 잠긴 평가셋에서만 실행해요. 실행하는 즉시 사용 기록이 남고, 취소하거나 실패해도 같은 test로 다시 실행할 수 없어요.")}</Notice>
                  <Checkbox id="ev-final" label={tx("최종 후보와 평가 조건을 확인했어요 — test는 한 번만 써요")} checked={confirmFinal} onChange={(e) => setConfirmFinal(e.target.checked)} />
                </>
              )}

              <div className="field">
                <span className="field__label">{tx("평가 범위")}</span>
                <Segmented<"retrieve" | "answer">
                  label={tx("평가 범위")}
                  value={mode}
                  onChange={(v) => {
                    setMode(v);
                    setPicked(null);
                  }}
                  options={[
                    { value: "retrieve", label: tx("검색만") },
                    { value: "answer", label: tx("답변까지") },
                  ]}
                />
              </div>
              <div className="field">
                <span className="field__label">{tx("평가 항목")}</span>
                <div className="row wrap" role="group" aria-label={tx("평가 항목")}>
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
                        title={!m.available ? m.reason : needsAnswer ? tx("답변까지 평가할 때만 계산돼요") : undefined}
                        onClick={() => toggle(m.id)}
                      >
                        {METRIC_LABEL[m.id] ?? m.id}
                        {m.is_estimate ? tx(" (추정)") : ""}
                      </button>
                    );
                  })}
                </div>
                <details><summary>{tx("평가 지표 설명")}</summary><div className="row wrap">{(catalog.data ?? []).map((m) => <span key={m.id}>{METRIC_LABEL[m.id] ?? m.id}<HelpButton term={`metric.${m.id}`} label={tx("지표 {0}", m.id)} /></span>)}</div></details>
              </div>
              {metrics.includes("faithfulness_judge") && (
                <div className="grid-cols-2">
                  <SelectField
                    id="ev-judge"
                    label={tx("판정 LLM 제공자")}
                    value={judge.provider_id}
                    onChange={(e) => setJudge({ ...judge, provider_id: e.target.value })}
                    options={[{ value: "", label: tx("고르세요") }, ...(providers.data?.items ?? []).filter((p) => p.enabled).map((p) => ({ value: p.id, label: `${p.id} (${p.kind})` }))]}
                  />
                  <TextField id="ev-judge-model" label={tx("판정 모델")} value={judge.model} onChange={(e) => setJudge({ ...judge, model: e.target.value })} />
                </div>
              )}
              <div className="grid-cols-2">
                <TextField id="ev-k" label={tx("k (몇 개까지 찾을지)")} inputMode="numeric" value={k} onChange={(e) => setK(e.target.value)} />
                <TextField id="ev-timeout" label={tx("문항당 제한 시간(초)")} inputMode="decimal" value={timeout} onChange={(e) => setTimeoutS(e.target.value)} hint={tx("검색·답변·판정이 같은 시간을 나눠 써요. 시간이 끝나면 다음 단계를 시작하지 않고, 시간 초과는 실패(0점)로 기록해요. 실행 중인 로컬 연산은 강제로 끌 수 없어요.")} />
              </div>

              {mode === "answer" && (
                <TextField id="ev-max-cost" label={tx("이번 평가 비용 한도(원)")} inputMode="decimal" value={maxCost}
                  onChange={(e) => { setMaxCost(e.target.value); setConfirmCost(false); }}
                  error={costError}
                  hint={tx("비워 두면 앱과 프로젝트 한도만 적용해요. 0원이면 유료 호출을 하지 않아요. 생성·판정 예상 비용을 합쳐서 검사해요.")} />
              )}

              {split !== "test" && <><Checkbox id="ev-execution-cache" label={tx("로컬 반복 연산 재사용 (실험 가속)")} checked={executionCache} onChange={(e) => setExecutionCache(e.target.checked)} /><p className="field__hint">{tx("같은 검색·재순위·추출 답변만 이번 작업 안에서 다시 써요. LLM 호출은 다시 쓰지 않아요. 캐시를 쓰지 않은 평가와 응답 시간을 직접 비교하지 마세요.")}</p>{executionCache&&<><Checkbox id="ev-persistent-cache" label={tx("이전 평가의 검색 순위 캐시도 재사용")} checked={persistentCache} onChange={e=>setPersistentCache(e.target.checked)}/><p className="field__hint">{tx("같은 프로젝트·색인·설정의 후보 ID와 점수만 이 PC에 보관해요. 원문·질문·생성 답변은 저장하지 않아요.")}</p></>}</>}
              <section className="preflight" aria-label={tx("실행 전 점검")}>
                <h3 className="preflight__title">{tx("실행 전 점검")}</h3>
                {pf.isLoading ? (
                  <Spinner label={tx("점검 중")} />
                ) : pf.isError ? (
                  <Notice tone="err">{errorMessage(pf.error)}</Notice>
                ) : c ? (
                  <ul className="preflight__list">
                    <li>
                      {tx("✓ 문항 {0} · 정답 근거 있는 문항 {1} (검색 지표 분모)", c.total, c.retrieval_eligible)}
                    </li>
                    {c.unanswerable > 0 && <li className="preflight__warn">{tx("! 답 없음 문항 {0}개는 검색 지표에서 빠지고 보류 평가에만 쓰여요", c.unanswerable)}</li>}
                    {c.no_gold > 0 && <li className="preflight__warn">{tx("! 근거 없는 답변 가능 문항 {0}개는 검색 지표에서 빠져요", c.no_gold)}</li>}
                    {c.gold_remap_needed > 0 && <li className="preflight__warn">{tx("! 근거 재매핑이 필요한 문항 {0}개 — 원문이 바뀌어 0점이 될 수 있어요", c.gold_remap_needed)}</li>}
                    <li>
                      {tx("✓ 예상 시간 약 {0}초(추정) · 예상 비용", Math.max(1, Math.round(pf.data!.est_time_s)))}{" "}
                      {pf.data!.est_cost === null ? "—" : tx("{0}원(추정)", pf.data!.est_cost.toLocaleString("ko-KR"))}
                    </li>
                    {blockers.map((b) => (
                      <li key={b.code} className="preflight__block" role="alert">
                        ✕ {sx(b.message)}
                      </li>
                    ))}
                  </ul>
                ) : null}
                {blockers.some((b) => b.code === "COST_CONFIRM_REQUIRED") && (
                  <Checkbox id="ev-cost" label={tx("예상 비용을 확인했고 유료 API 호출에 동의해요")} checked={confirmCost} onChange={(e) => setConfirmCost(e.target.checked)} />
                )}
              </section>
              {run.isError && <Notice tone="err">{errorMessage(run.error)}</Notice>}
              <footer className="row eval-drawer__foot">
                <Button variant="primary" disabled={!pf.data || !!costError || blockers.length > 0 || run.isPending} onClick={() => run.mutate()}>
                  {tx("평가 실행")}
                </Button>
              </footer>
            </>
          )}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
