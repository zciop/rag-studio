// P16 자동 최적화: 실제 dev 검색 실험, 비용 0원, preview 및 승인.
import { useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type DatasetInfo, type MetricResultInfo, type PipelineVersionInfo } from "../api/client";
import { Button, Card, Checkbox, Notice, SelectField, TextField } from "../components/ui";
import { AdoptionProblem } from "../features/adoption/Adoption";
import { LoadProblems } from "../components/LoadProblems";
import { tx, useLang, errorText } from "../i18n/tx";

type Preview = { baseline_runs?: number; strategy: "grid" | "bayesian"; comparison_case_cap: number; trial_limit: number; reindex_candidates: number; candidates: number; dev_cases: number; screen_cases: number; survivors: number; planned_case_runs: number; estimated_seconds: number; estimated_cost: number; budget_may_stop: boolean };
type Candidate = { build_ms?: number | null; index_id?: string | null; id: string; changes: { node_id: string; parameter: string; value: number }[]; state: string; executed: number; metric: MetricResultInfo; p95_ms: number | null; feasible: boolean; regression?: { complete: boolean; passed: boolean; worsened_ids: string[]; invalid_ids: string[] } };
type Result = { baseline?: { executed: number; metric: MetricResultInfo } | null; comparison_key: string | null; conditions: Record<string, unknown> & { strategy: "grid" | "bayesian" }; comparison_case_cap: number; id: string; job_id: string; status: string; error: { message: string } | null; dev_cases: number; planned_case_runs: number; executed_case_runs: number; candidates: Candidate[]; recommended: string | null; pareto: string[]; applied_version_id: string | null };
type Version = PipelineVersionInfo & { spec: { nodes: { id: string; type: string; params: Record<string, unknown> }[] } };
const allowed: Record<string, string[]> = { "index.bm25": ["k1", "b"], "retrieve.bm25": ["k"], "retrieve.dense": ["k"], "retrieve.sparse": ["k"], "fuse.rrf": ["k", "top", "dense_weight"], "query.expand": ["max_queries"], "rerank.lexical": ["top"], "expand.parent": ["window"] };

export function OptimizationPage() {
  useLang();
  const { pid = "" } = useParams();
  const qc = useQueryClient();
  const base = `/projects/${pid}`;
  const ds = useQuery({ queryKey: ["datasets", pid], queryFn: () => api.get<DatasetInfo[]>(`${base}/datasets`) });
  const vs = useQuery({ queryKey: ["optimization-versions", pid], queryFn: () => api.get<Version[]>(`${base}/pipelines/default/versions`) });
  const list = useQuery({ queryKey: ["optimizations", pid], queryFn: () => api.get<Result[]>(`${base}/optimizations`), refetchInterval: (q) => q.state.data?.some((r) => ["queued", "running"].includes(r.status)) ? 1000 : false });
  const [did, setDid] = useState("");
  const [vid, setVid] = useState("");
  const [variables, setVariables] = useState([{ id: 0, field: "", values: "2,5,10" }]);
  const nextVariableId = useRef(1);
  const [strategy, setStrategy] = useState<"grid" | "bayesian">("grid");
  const [maxRuns, setMaxRuns] = useState("200");
  const [seconds, setSeconds] = useState("120");
  const [quality, setQuality] = useState("0");
  const [latency, setLatency] = useState("30000");
  const [confirm, setConfirm] = useState(false);
  const [selected, setSelected] = useState("");
  const frozen = (ds.data ?? []).filter((d) => d.frozen && d.splits.dev > 0);
  const dataset = did || frozen[0]?.id || "";
  const version = vid || vs.data?.find((v) => v.active)?.id || vs.data?.[0]?.id || "";
  const nodes = vs.data?.find((v) => v.id === version)?.spec.nodes ?? [];
  const fields = nodes.flatMap((n) => (allowed[n.type] ?? []).map((p) => ({ value: `${n.id}:${p}`, label: `${n.id} · ${p}` })));
  const effective = variables.map((v, i) => ({ ...v, field: fields.some((x) => x.value === v.field) ? v.field : i === 0 ? fields[0]?.value ?? "" : "" }));
  const space = effective.map((v) => {
    const [node_id, parameter] = v.field.split(":");
    return { node_id, parameter, values: v.values.split(",").map((x) => Number(x.trim())) };
  });
  const valid = !!dataset && !!version && effective.every((v) => !!v.field && v.values.split(",").every((x) => x.trim() !== "")) && new Set(effective.map((v) => v.field)).size === effective.length && space.every((v) => v.values.length <= 8 && new Set(v.values).size === v.values.length && v.values.every((x) => Number.isFinite(x) && x >= 0 && (v.parameter === "k1" || v.parameter === "b" || (v.parameter === "dense_weight" && x <= 1) || (v.parameter !== "dense_weight" && Number.isInteger(x))))) && Number.isInteger(Number(maxRuns)) && Number(maxRuns) > 0 && Number(maxRuns) <= 10000 && Number(seconds) > 0 && Number(seconds) <= 600 && quality.trim() !== "" && Number(quality) >= 0 && Number(quality) <= 1 && Number(latency) > 0 && Number(latency) <= 600000;
  const body = { dataset_id: dataset, version_id: version, strategy, space, max_case_runs: Number(maxRuns), max_seconds: Number(seconds), min_quality: Number(quality), max_p95_ms: Number(latency), max_cost: 0 };
  const key = JSON.stringify(body);
  const preview = useMutation({ mutationFn: () => api.post<Preview>(`${base}/optimizations:preview`, body) });
  const [previewKey, setPreviewKey] = useState("");
  const submit = useMutation({ mutationFn: () => api.post<Result>(`${base}/optimizations`, body), onSuccess: (r) => { setSelected(r.id); void qc.invalidateQueries({ queryKey: ["optimizations", pid] }); } });
  const result = list.data?.find((r) => r.id === selected) ?? list.data?.[0];
  const apply = useMutation({ mutationFn: (accept: string[]) => api.post(`${base}/optimizations/${result?.id}:apply`, { candidate_id: result?.recommended, confirm, accept }), onSuccess: () => { setConfirm(false); void qc.invalidateQueries({ queryKey: ["optimizations", pid] }); } });
  const currentPreview = previewKey === key ? preview.data : undefined;
  const comparable = result ? (list.data ?? []).find((r) => {
    if (r.id === result.id || r.status !== "succeeded" || result.status !== "succeeded" || r.conditions.strategy === result.conditions.strategy || r.comparison_case_cap !== result.comparison_case_cap) return false;
    return !!result.comparison_key && r.comparison_key === result.comparison_key;
  }) : undefined;
  return (
    <div className="page page--wide">
      <header className="page__head"><div><h1 className="page__title">{tx("자동 최적화")}</h1><p className="page__sub">{tx("잠긴 dev 데이터에서 기준과 후보를 비교해 문항별 하락이 없는 구성만 승인할 수 있어요.")}</p></div></header>
      <LoadProblems queries={[ds, vs]} />
      <Notice tone="neutral">{tx("검색 전용 · 유료 생성 없이 0원. 격자+가지치기 또는 Optuna TPE를 선택할 수 있어요. 같은 조건에서 두 전략을 비교하세요.")}</Notice>
      <Card title={tx("탐색 조건")}>
        {!frozen.length && <Notice tone="warn"><Link to={`${base}/datasets`}>{tx("평가셋")}</Link>{tx("에서 dev가 있는 버전을 잠그세요.")}</Notice>}
        <div className="grid-cols-2">
          <SelectField id="opt-dataset" label={tx("잠긴 평가셋")} value={dataset} onChange={(e) => setDid(e.target.value)} options={frozen.map((d) => ({ value: d.id, label: `${d.name} v${d.version} · dev ${d.splits.dev}` }))} />
          <SelectField id="opt-version" label={tx("기준 구성")} value={version} onChange={(e) => { setVid(e.target.value); setVariables([{ id: 0, field: "", values: "2,5,10" }]); }} options={(vs.data ?? []).map((v) => ({ value: v.id, label: `v${v.seq} · ${v.note ?? v.id}` }))} />
          <TextField id="opt-runs" label={tx("최대 문항 실행 수")} type="number" min="1" value={maxRuns} onChange={(e) => setMaxRuns(e.target.value)} />
          <TextField id="opt-seconds" label={tx("실행 제한(초)")} type="number" min="1" max="600" value={seconds} onChange={(e) => setSeconds(e.target.value)} />
          <TextField id="opt-quality" label={tx("최소 nDCG@5")} type="number" min="0" max="1" step="0.01" value={quality} onChange={(e) => setQuality(e.target.value)} />
          <TextField id="opt-latency" label={tx("최대 p95 지연(ms)")} type="number" min="1" value={latency} onChange={(e) => setLatency(e.target.value)} />
        </div>
        <SelectField id="opt-strategy" label={tx("탐색 전략")} value={strategy} onChange={(e) => setStrategy(e.target.value as "grid" | "bayesian")} options={[{ value: "grid", label: tx("격자 + 가지치기 (기본)") }, { value: "bayesian", label: "Bayesian · Optuna TPE" }]} />
        <h3 className="section-title">{tx("탐색 공간")}</h3>
        {effective.map((v, i) => (
          <div key={v.id} className="grid-cols-2">
            <SelectField id={`opt-param-${v.id}`} label={tx("탐색 파라미터 {0}", i + 1)} value={v.field} onChange={(e) => setVariables((old) => old.map((x) => x.id === v.id ? { ...x, field: e.target.value, values: e.target.value.endsWith(":dense_weight") ? "0.25,0.5,0.75" : x.values } : x))} options={[{ value: "", label: tx("선택하세요") }, ...fields.filter((x) => x.value === v.field || !effective.some((other) => other.id !== v.id && other.field === x.value))]} />
            <TextField id={`opt-values-${v.id}`} label={tx("탐색 값 {0} (쉼표 구분)", i + 1)} value={v.values} onChange={(e) => setVariables((old) => old.map((x) => x.id === v.id ? { ...x, values: e.target.value } : x))} />
            {i > 0 && <Button size="sm" onClick={() => setVariables((old) => old.filter((x) => x.id !== v.id))}>{tx("파라미터 {0} 제거", i + 1)}</Button>}
          </div>
        ))}
        <div className="row">
          <Button disabled={variables.length >= Math.min(4, fields.length)} onClick={() => { const id = nextVariableId.current++; setVariables((old) => [...old, { id, field: "", values: "2,5" }]); }}>{tx("파라미터 추가")}</Button>
        </div>
        <p className="muted">{tx("최대 4개 파라미터, 각 8개 값. 모든 조합을 합쳐 후보 16개까지 탐색할 수 있어요.")}</p>
        <div className="row">
          <Button disabled={!valid || preview.isPending} onClick={() => { setPreviewKey(key); preview.mutate(); }}>{tx("실행 전 점검")}</Button>
          <Button variant="primary" disabled={!valid || !currentPreview || preview.isPending || submit.isPending} onClick={() => submit.mutate()}>{tx("탐색 실행")}</Button>
        </div>
        {preview.isError && <Notice tone="err">{errorMessage(preview.error)}</Notice>}
        {submit.isError && <Notice tone="err">{errorMessage(submit.error)}</Notice>}
        {currentPreview && <Notice tone={currentPreview.budget_may_stop ? "warn" : "neutral"}>{tx("후보 {0}개 · dev {1}문항 ·", currentPreview.candidates, currentPreview.dev_cases)}{" "}{currentPreview.strategy === "grid" ? tx("선별 {0}문항 후 {1}개 후보", currentPreview.screen_cases, currentPreview.survivors) : tx("완전 평가 최대 {0}개 후보", currentPreview.trial_limit)}{" "}{tx("· 재색인 대상 {0}개 · 기준 검증 {1}회 포함 · 예정 {2}회 · 공통 상한 {3}회 · 예상 {4}초(추정) · 0원.", currentPreview.reindex_candidates, currentPreview.baseline_runs ?? 0, currentPreview.planned_case_runs, currentPreview.comparison_case_cap, currentPreview.estimated_seconds)}{" "}{currentPreview.budget_may_stop && tx("설정한 실행 한도에서 중단될 수 있어요.")}</Notice>}
      </Card>
      <Card title={tx("실행 결과")}>
        {list.isError && <Notice tone="err">{errorMessage(list.error)}</Notice>}
        {result ? <>
          <SelectField id="opt-history" label={tx("탐색 이력")} value={result.id} onChange={(e) => { setSelected(e.target.value); setConfirm(false); }} options={(list.data ?? []).map((r) => ({ value: r.id, label: `${r.id} · ${r.status}` }))} />
          {result.baseline ? <Notice tone="neutral">{tx("기준 점수 {0} · {1}/{2}문항. 기준 대비 평가 지표가 하락하거나 실패한 문항이 있으면 적용할 수 없어요.", result.baseline.metric.value?.toFixed(3) ?? "—", result.baseline.executed, result.dev_cases)}</Notice> : <Notice tone="warn">{tx("기준 비교 기록이 없어요. 적용하려면 다시 탐색하세요.")}</Notice>}
          <p>{result.conditions.strategy === "grid" ? tx("격자+가지치기") : "Optuna TPE"}{" "}{tx("· 실행 {0} / {1}회 · 공통 상한 {2}회 · {3} ·", result.executed_case_runs, result.planned_case_runs, result.comparison_case_cap, result.status)}{" "}<Link to={`${base}/jobs`}>{tx("실행 이력·취소")}</Link></p>
          {result.error && <Notice tone="warn">{errorText(result.error)}</Notice>}
          {comparable && <section aria-label={tx("동일 조건 전략 비교")}>
            <h3 className="section-title">{tx("동일 조건 전략 비교")}</h3>
            <div className="table-scroll" tabIndex={0}><table className="table"><thead><tr><th>{tx("전략")}</th><th>{tx("실제 실행")}</th><th>{tx("추천 품질")}</th><th>p95(ms)</th></tr></thead><tbody>
              {[result, comparable].map((r) => { const best = r.candidates.find((c) => c.id === r.recommended); return <tr key={r.id}><td>{r.conditions.strategy === "grid" ? tx("격자+가지치기") : "Optuna TPE"}</td><td>{r.executed_case_runs}/{r.comparison_case_cap}</td><td>{best?.metric.value?.toFixed(3) ?? "—"}</td><td>{best?.p95_ms?.toFixed(1) ?? "—"}</td></tr>; })}
            </tbody></table></div>
            <p className="muted">{tx("상한은 같지만 TPE는 완전 평가 단위로 실행하므로 실제 사용량이 다를 수 있어요. 이 dev 결과만으로 우월한 전략을 일반화하지 않아요.")}</p>
          </section>}
          <div className="table-scroll" tabIndex={0}><table className="table"><thead><tr><th>{tx("후보")}</th><th>{tx("상태")}</th><th>{tx("평가 문항")}</th><th>nDCG</th><th>p95(ms)</th><th>{tx("신규 색인(ms)")}</th><th>{tx("판정")}</th></tr></thead><tbody>
            {result.candidates.map((c) => <tr key={c.id}><td>{c.changes.map((v) => `${v.node_id}.${v.parameter}=${v.value}`).join(" · ")}</td><td>{c.state}</td><td>{c.executed}/{result.dev_cases}</td><td>{c.metric.value?.toFixed(3) ?? "—"}</td><td>{c.p95_ms?.toFixed(1) ?? "—"}</td><td>{c.build_ms?.toFixed(1) ?? "—"}</td><td>{result.recommended === c.id ? tx("추천") : result.pareto.includes(c.id) ? "Pareto" : c.feasible ? tx("제약 충족") : c.regression?.complete && !c.regression.passed ? tx("회귀 차단 ({0}문항)", c.regression.worsened_ids.length + c.regression.invalid_ids.length) : "—"}</td></tr>)}
          </tbody></table></div>
          {result.applied_version_id ? <Notice tone="ok">{tx("승인한 새 버전이 적용됐어요: {0}", result.applied_version_id)}</Notice> : result.recommended && <>
            <Checkbox id="opt-approve" label={tx("추천 후보를 새 활성 버전으로 적용할게요")} checked={confirm} onChange={(e) => setConfirm(e.target.checked)} />
            <Button variant="primary" disabled={!confirm || apply.isPending} onClick={() => apply.mutate([])}>{tx("승인·적용")}</Button>
          </>}
          {apply.isError && <AdoptionProblem key={apply.submittedAt} error={apply.error} pending={apply.isPending} onAccept={(accept) => apply.mutate(accept)} />}
        </> : <p className="muted">{tx("아직 실행 결과가 없어요.")}</p>}
      </Card>
    </div>
  );
}
