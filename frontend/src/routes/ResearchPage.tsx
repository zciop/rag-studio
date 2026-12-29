// 연구 에이전트(P0-03): 한도 확인 → 실행 → 관찰·가설·실측을 나눠 보기 → 승인. 추천은 실측 결과로만 나온다.
import { HistoryPanel } from "../features/research/HistoryPanel";
import { HumanReviewPanel } from "../features/research/HumanReviewPanel";
import { ReplayPanel } from "../features/research/ReplayPanel";
import type { HistoryItem } from "../features/research/types";
import { AdoptionProblem } from "../features/adoption/Adoption";
import { useEffect, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api, errorMessage, type DatasetInfo, type EvaluationListItem, type ResearchChange, type ResearchEvidence, type ResearchHypothesis,
  type ResearchListItem, type ResearchPlanner, type ResearchPaired, type ResearchPreflight, type ResearchReview, type ResearchRound, type ResearchRun,
  type ResearchSource, type ResearchStatus, type ResearchStep,
} from "../api/client";
import { Badge, Button, Card, Checkbox, Notice, Segmented, SelectField, Spinner, TextField, type Tone } from "../components/ui";
import { useI18n, type I18nValue } from "../i18n";
import { OptimizeForm } from "./OptimizeForm";
import { sx, errorText } from "../i18n/tx";

type T = Pick<I18nValue, "t" | "lang">;

const STATUS_TONE: Record<ResearchStatus, Tone> = {
  running: "progress", interrupted: "warn", failed: "err", cancelled: "neutral", completed: "ok", awaiting_approval: "warn", approved: "ok", rolled_back: "neutral",
};
// 실제 실행만 초록이다. Mock을 실측처럼 보이게 하지 않는다.
const SOURCE_TONE: Record<ResearchSource, Tone> = { engine: "ok", rules: "neutral", mock: "warn", local: "progress", external: "warn" };
const OUTCOME_TONE: Record<string, Tone> = { improved: "ok", rejected: "err", incomplete: "warn", pending: "progress" };
const LIMITS = [
  ["max_rounds", "rounds", 1, 3], ["max_candidates", "candidates", 1, 4], ["max_evaluations", "evaluations", 2, 24],
  ["max_minutes", "minutes", 1, 240], ["max_p95_ms", "p95", 1, 600000],
] as const;

const SENDS = ["purpose", "dev_questions", "failure_labels", "metric_values"]; // 진단은 구성과 자료 통계를 보내지 않는다

const show = (v: unknown) => (v === null || v === undefined ? "—" : typeof v === "object" ? JSON.stringify(v) : String(v));
const score = (v: number | null | undefined) => (v === null || v === undefined ? "—" : v.toFixed(3));

function changeText(c: ResearchChange, t: T["t"]) {
  const key = { set: "paramChanged", add_node: "nodeAdded", replace_node: "nodeReplaced", remove_node: "nodeRemoved" }[c.op];
  return t(`research.${key}`, { node: c.node, parameter: c.parameter ?? "", before: show(c.before), after: show(c.after) });
}

function Changes({ rows }: { rows: ResearchChange[] }) {
  const { t } = useI18n();
  return rows.length ? <ul>{rows.map((c) => <li key={`${c.op}-${c.node}-${c.parameter ?? ""}`}>{changeText(c, t)}</li>)}</ul> : <>—</>;
}

function Table({ label, head, children }: { label: string; head: string[]; children: ReactNode }) {
  return (
    <div className="compare-table-wrap" role="region" aria-label={label} tabIndex={0}>
      <div className="table-scroll" tabIndex={0}><table className="table">
        <thead><tr>{head.map((h) => <th key={h} scope="col">{h}</th>)}</tr></thead>
        <tbody>{children}</tbody>
      </table></div>
    </div>
  );
}

export function ResearchPage() {
  const { pid = "", rid } = useParams();
  const { t } = useI18n();
  const base = `/projects/${pid}`;
  const list = useQuery({
    queryKey: ["research", pid], queryFn: () => api.get<HistoryItem[]>(`${base}/research`),
    refetchInterval: (q) => (q.state.data?.some((r) => r.status === "running") ? 2000 : false),
  });
  const planners = useQuery({ queryKey: ["research-planners"], queryFn: () => api.get<ResearchPlanner[]>("/research-planners") });
  const datasets = useQuery({ queryKey: ["datasets", pid], queryFn: () => api.get<DatasetInfo[]>(`${base}/datasets`) });
  const evaluations = useQuery({ queryKey: ["evaluations", pid], queryFn: () => api.get<EvaluationListItem[]>(`${base}/evaluations`) });
  const failed = [list, planners, datasets, evaluations].find((q) => q.isError);
  const ready = list.data && planners.data && datasets.data && evaluations.data;
  const selected = rid ?? list.data?.[0]?.id;
  const busy = !!list.data?.some((r) => r.status === "running" || r.status === "interrupted");
  const qc = useQueryClient();
  useEffect(() => {
    if (!busy) void qc.invalidateQueries({ queryKey: ["evaluations", pid], exact: true }); // 연구가 만든 평가도 진단할 수 있게 한다
  }, [busy, pid, qc]);
  // 기록 화면에서는 찾기를, 기록 하나를 열었을 때는 그 내용을 먼저 보인다.
  const history = ready && <HistoryPanel pid={pid} all={list.data!} selected={selected} tone={STATUS_TONE} title={(r) => runTitle(r, t)} />;
  return (
    <div className="page page--wide">
      <header className="page__head">
        <div>
          <h1 className="page__title">{t("research.title")}</h1>
          <p className="page__sub">{t("research.sub")}</p>
        </div>
      </header>
      {failed && <Notice tone="err">{errorMessage(failed.error)} <Button size="sm" onClick={() => void failed.refetch()}>{t("research.retry")}</Button></Notice>}
      {!failed && !ready && <Spinner />}
      {ready && !busy && (
        <StartForm
          pid={pid}
          planners={planners.data!}
          frozen={datasets.data!.filter((d) => d.frozen)}
          evaluations={evaluations.data!.filter((e) => e.split === "dev" && e.ended_at && e.executed === e.total)}
        />
      )}
      {!rid && history}
      {ready && selected && <RunDetail key={selected} pid={pid} rid={selected} />}
      {rid && history}
    </div>
  );
}

function StartForm({ pid, planners, frozen, evaluations }: { pid: string; planners: ResearchPlanner[]; frozen: DatasetInfo[]; evaluations: EvaluationListItem[] }) {
  const datasets = frozen.filter((d) => d.splits.dev > 0);
  const { t, lang } = useI18n();
  const nav = useNavigate();
  const qc = useQueryClient();
  const [kind, setKind] = useState<"improve" | "optimize" | "diagnose">("improve");
  const [purpose, setPurpose] = useState("");
  const [pickedDataset, setDataset] = useState("");
  const [review, setReview] = useState("");
  const [pickedEvaluation, setEvaluation] = useState("");
  const [mode, setMode] = useState("retrieve");
  const [k, setK] = useState("5");
  const [method, setMethod] = useState("rules");
  const [model, setModel] = useState("");
  const [limits, setLimits] = useState<Record<string, string>>({ max_rounds: "2", max_candidates: "3", max_evaluations: "12", max_minutes: "30", max_p95_ms: "5000", max_model_calls: "12", max_cost: "0" });
  const [agreed, setAgreed] = useState("");
  const [paidAgreed, setPaidAgreed] = useState("");

  const dataset = datasets.find((d) => d.id === pickedDataset)?.id ?? datasets[0]?.id ?? "";
  const evaluation = evaluations.find((e) => e.id === pickedEvaluation)?.id ?? evaluations[0]?.id ?? "";
  const id = (p: ResearchPlanner) => p.provider_id ?? p.kind;
  const planner = planners.find((p) => id(p) === method) ?? planners[0];
  const label = (p: ResearchPlanner) => t(`research.planner.${p.source}`, { id: p.provider_id ?? "" });
  const blocked = planners.filter((p) => !p.available);
  const uses = planner.kind === "provider";
  const external = planner.source === "external";
  const improve = kind === "improve";

  const settings = {
    purpose: purpose.trim(),
    planner: uses ? { kind: "provider", provider_id: planner.provider_id, model: model.trim() } : { kind: planner.kind },
    limits: Object.fromEntries(Object.entries(limits).filter(([name]) => (name !== "max_model_calls" || uses) && (name !== "max_cost" || external)).map(([name, v]) => [name, Number(v)])),
  };
  const body = improve
    ? { ...settings, dataset_id: dataset, review_dataset_id: review || null, mode, k: Number(k) }
    : { ...settings, evaluation_id: evaluation };
  // 확인은 그때 본 설정에만 유효하다. 무엇이든 바꾸면 다시 점검하고 다시 동의한다.
  const key = JSON.stringify(body);
  const check = useMutation({ mutationFn: async () => ({ key, result: await api.post<ResearchPreflight>(`/projects/${pid}/research:preflight`, body) }) });
  const checked = check.data?.key === key ? check.data.result : undefined;
  const start = useMutation({
    mutationFn: () => api.post<ResearchRun>(`/projects/${pid}/research${improve ? "" : ":diagnose"}`, { ...body, ...(improve ? { confirmed: true } : {}), confirm_cost: external && paidAgreed === key }),
    onSuccess: (r) => { void qc.invalidateQueries({ queryKey: ["research", pid] }); nav(`/projects/${pid}/research/${r.id}`); },
  });
  const valid = (improve ? !!settings.purpose && !!dataset : !!evaluation) && (!uses || !!model.trim()) && Object.values(settings.limits).every((n) => Number.isFinite(n) && n >= 0) && Number(k) >= 1 && Number(k) <= 20;
  const canStart = valid && !start.isPending && (!external || paidAgreed === key) && (!improve || (!!checked?.ready && agreed === key));
  const others = datasets.filter((d) => d.id !== dataset);
  const option = (d: DatasetInfo) => ({ value: d.id, label: t("research.datasetOption", { name: d.name, version: d.version, n: d.splits.dev }) });

  const kinds = <Segmented label={t("research.kind")} value={kind} onChange={setKind} options={[{ value: "improve", label: t("research.kindImprove") }, { value: "optimize", label: t("optimize.kind") }, { value: "diagnose", label: t("research.kindDiagnose") }]} />;
  if (kind === "optimize") return <OptimizeForm pid={pid} datasets={frozen} actions={kinds} />;
  return (
    <Card title={t("research.new")} actions={kinds}>
      <div className="field">
        <label className="field__label" htmlFor="research-purpose">{t("research.purpose")}</label>
        <textarea id="research-purpose" className="input textarea" rows={2} maxLength={2000} value={purpose} placeholder={t("research.purposePlaceholder")} onChange={(e) => setPurpose(e.target.value)} />
      </div>
      {improve ? (
        <>
          {!datasets.length && <Notice tone="warn">{t("research.noDataset")} <Link to={`/projects/${pid}/datasets`}>{t("research.openDatasets")}</Link></Notice>}
          <div className="grid-cols-2">
            <SelectField id="research-dataset" label={t("research.dataset")} hint={t("research.datasetHint")} value={dataset} onChange={(e) => { setDataset(e.target.value); if (e.target.value === review) setReview(""); }} options={datasets.map(option)} />
            <SelectField id="research-review" label={t("research.reviewDataset")} hint={t("research.reviewHint")} value={review} onChange={(e) => setReview(e.target.value)} options={[{ value: "", label: t("research.none") }, ...others.map(option)]} />
            <SelectField id="research-mode" label={t("research.mode")} value={mode} onChange={(e) => setMode(e.target.value)} options={[{ value: "retrieve", label: t("research.modeRetrieve") }, { value: "answer", label: t("research.modeAnswer") }]} />
            <TextField id="research-k" label={t("research.k")} type="number" min={1} max={20} value={k} onChange={(e) => setK(e.target.value)} />
          </div>
        </>
      ) : evaluations.length ? (
        <SelectField id="research-evaluation" label={t("research.evaluation")} value={evaluation} onChange={(e) => setEvaluation(e.target.value)}
          options={evaluations.map((x) => ({ value: x.id, label: t("research.evaluationOption", { date: when(x.created_at, lang), mode: t(x.mode === "answer" ? "research.modeAnswer" : "research.modeRetrieve"), n: x.total }) }))} />
      ) : <Notice tone="warn">{t("research.noEvaluation")}</Notice>}
      <div className="grid-cols-2">
        <SelectField id="research-planner" label={t("research.planner")} value={id(planner)} onChange={(e) => setMethod(e.target.value)}
          hint={<>{t("research.plannerHint")}{!!blocked.length && <> {t("research.plannerBlocked", { list: blocked.map((p) => `${label(p)} (${t(`research.reason.${sx(p.reason)}`)})`).join(", ") })}</>}</>}
          options={planners.filter((p) => p.available).map((p) => ({ value: id(p), label: label(p) }))} />
        {uses && <TextField id="research-model" label={t("research.model")} value={model} maxLength={200} onChange={(e) => setModel(e.target.value)} />}
      </div>
      <details className="report-controls">
        <summary>{t("research.limits")}</summary>
        <div className="grid-cols-2">
          {LIMITS.filter(([name]) => improve || name === "max_minutes").map(([name, text, min, max]) => (
            <TextField key={name} id={`research-${name}`} label={t(`research.${text}`)} type="number" min={min} max={max} value={limits[name]} onChange={(e) => setLimits({ ...limits, [name]: e.target.value })} />
          ))}
          {uses && <TextField id="research-max_model_calls" label={t("research.calls")} type="number" min={1} max={30} value={limits.max_model_calls} onChange={(e) => setLimits({ ...limits, max_model_calls: e.target.value })} />}
        </div>
      </details>
      {external && <TextField id="research-max_cost" label={t("research.cost")} type="number" min={0} value={limits.max_cost} onChange={(e) => setLimits({ ...limits, max_cost: e.target.value })} />}
      {checked?.blocker && <Notice tone="warn">{errorText(checked.blocker)}</Notice>}
      {checked?.ready && (
        <Notice>
          {t("research.ready", { dev: checked.dev_cases ?? 0, review: checked.review_cases ?? 0, runs: checked.max_case_runs ?? 0, cost: checked.max_cost_estimate ?? 0 })} · {t(`research.baseline.${checked.baseline}`)}
          {" "}{checked.sends?.length ? t("research.sends", { list: checked.sends.map((x) => t(`research.send.${x}`)).join(", ") }) : t("research.sendsNone")}
        </Notice>
      )}
      {external && !improve && <Notice>{t("research.sends", { list: SENDS.map((x) => t(`research.send.${x}`)).join(", ") })}</Notice>}
      {improve && checked?.ready && <Checkbox id="research-confirm" label={t("research.confirmLimits")} checked={agreed === key} onChange={(e) => setAgreed(e.target.checked ? key : "")} />}
      {external && (!improve || checked?.ready) && <Checkbox id="research-confirm-cost" label={t("research.confirmCost")} checked={paidAgreed === key} onChange={(e) => setPaidAgreed(e.target.checked ? key : "")} />}
      {(check.isError || start.isError) && <Notice tone="err">{errorMessage(start.error ?? check.error)}</Notice>}
      <div className="row">
        {improve && <Button disabled={!valid || check.isPending} onClick={() => check.mutate()}>{t("research.preflight")}</Button>}
        <Button variant="primary" disabled={!canStart} onClick={() => start.mutate()}>{t(improve ? "research.start" : "research.startDiagnose")}</Button>
      </div>
    </Card>
  );
}

function runTitle(r: ResearchListItem, t: T["t"]) {
  return r.purpose || t(r.kind === "optimize" ? "optimize.kind" : "research.kindDiagnose");
}

const signed = (v: number) => `${v >= 0 ? "+" : ""}${v.toFixed(3)}`;

function Interval({ p }: { p: ResearchPaired }) {
  const { t } = useI18n();
  return <>{signed(p.diff)} [{signed(p.ci95[0])}, {signed(p.ci95[1])}]<div className="muted">{t("optimize.pairs", { n: p.n, better: p.better, worse: p.worse })}{p.small_sample && ` · ${t("optimize.small")}`}</div></>;
}

function when(iso: string, lang: T["lang"]) {
  return new Date(iso).toLocaleString(lang === "ko" ? "ko-KR" : "en-US", { dateStyle: "short", timeStyle: "short" });
}

function RunDetail({ pid, rid }: { pid: string; rid: string }) {
  const { t, lang } = useI18n();
  const qc = useQueryClient();
  const path = `/projects/${pid}/research/${rid}`;
  const run = useQuery({ queryKey: ["research", pid, rid], queryFn: () => api.get<ResearchRun>(path), refetchInterval: (q) => (q.state.data?.status === "running" ? 1000 : false) });
  const act = useMutation({
    mutationFn: ({ verb, body }: { verb: string; body?: unknown }) => api.post<ResearchRun>(`${path}:${verb}`, body),
    onSuccess: (r) => { qc.setQueryData(["research", pid, rid], r); void qc.invalidateQueries({ queryKey: ["research", pid], exact: true }); },
  });
  if (run.isError) return <Notice tone="err">{errorMessage(run.error)} <Button size="sm" onClick={() => void run.refetch()}>{t("research.retry")}</Button></Notice>;
  if (!run.data) return <Spinner />;
  const r = run.data;
  const evidence = r.steps.filter((s) => s.kind === "evidence").at(-1)?.detail as unknown as ResearchEvidence | undefined;
  const num = (n: number | null) => (n === null ? "—" : n.toLocaleString(lang === "ko" ? "ko-KR" : "en-US"));
  return (
    <>
      <Card title={runTitle(r, t)} actions={<><Badge tone={SOURCE_TONE[r.source]}>{t(`research.source.${r.source}`)}{r.model && ` · ${r.model}`}</Badge><Badge tone={STATUS_TONE[r.status]}>{t(`research.status.${r.status}`)}</Badge></>}>
        <div role="status">{r.status === "running" ? <Spinner label={t("research.status.running")} /> : r.reason && <p>{sx(r.reason)}</p>}</div>
        {r.source === "mock" && <Notice tone="warn">{t("research.mockNotice")}</Notice>}
        <p className="muted">{t("research.usage", { evaluations: r.used_evaluations ?? 0, calls: r.usage.model_calls, external: r.usage.external_calls, tokens: r.usage.tokens_in === null && r.usage.tokens_out === null ? "—" : num((r.usage.tokens_in ?? 0) + (r.usage.tokens_out ?? 0)), cost: r.usage.cost === null ? "—" : t("research.won", { n: num(r.usage.cost) }) })}</p>
        <h3 className="section-title">{t("research.steps")}</h3>
        <ol className="stack">{r.steps.map((s) => <Step key={s.seq} step={s} />)}</ol>
        {act.isError && <AdoptionProblem key={act.submittedAt} error={act.error} pending={act.isPending} onAccept={(accept) => act.mutate({ verb: act.variables!.verb, body: { ...(act.variables!.body as object), accept } })} />}
        <div className="row wrap">
          {r.status === "awaiting_approval" && <Button variant="primary" onClick={() => { const at = document.getElementById("research-approval"); at?.scrollIntoView({ block: "start" }); at?.focus({ preventScroll: true }); }}>{t("replay.reviewCta")}</Button>}
          {(r.status === "running" || r.status === "interrupted") && <Button disabled={act.isPending} onClick={() => act.mutate({ verb: "cancel" })}>{t("research.cancel")}</Button>}
          {r.kind === "optimize" && r.status !== "running" && !!r.rounds?.length && (
            <>
              <a className="btn btn--secondary btn--sm" href={`/api/v1${path}/report`} download={`${rid}-report.json`}>{t("optimize.reportJson")}</a>
              <a className="btn btn--secondary btn--sm" href={`/api/v1${path}/cases.csv`} download={`${rid}-cases.csv`}>{t("optimize.casesCsv")}</a>
            </>
          )}
          {r.status === "interrupted" && <Button variant="primary" disabled={act.isPending} onClick={() => act.mutate({ verb: "resume" })}>{t("research.resume")}</Button>}
        </div>
      </Card>
      {(r.status === "awaiting_approval" || r.status === "approved") && <div id="research-approval" role="group" aria-label={t("research.approval")} tabIndex={-1}><Approval run={r} pending={act.isPending} act={(verb, body) => act.mutate({ verb, body })} /></div>}
      {!!r.rounds?.length && <Rounds pid={pid} rounds={r.rounds} pareto={r.pareto ?? []} />}
      {r.review && <Review review={r.review} />}
      {evidence && <Evidence evidence={evidence} />}
      {!!r.hypotheses?.length && <Hypotheses rows={r.hypotheses} />}
      {r.status !== "running" && <ReplayPanel pid={pid} run={r} />}
      {r.status !== "running" && <HumanReviewPanel pid={pid} rid={rid} status={r.status} />}
    </>
  );
}

function Step({ step }: { step: ResearchStep }) {
  const { t } = useI18n();
  const d = step.detail as Record<string, never>;
  const candidates = (step.kind === "design" ? step.detail.candidates : []) as { id: string; label: string; status: string; blocked_reason: string | null; picked: boolean }[];
  return (
    <li>
      <strong>{t(`research.step.${step.kind}`)}</strong> <Badge tone={SOURCE_TONE[step.source]}>{t(`research.source.${step.source}`)}</Badge>
      {step.kind === "goal" && <div className="muted">{d.rationale}</div>}
      {step.kind === "profile" && <div className="muted">{t("research.profileLine", { documents: d.documents, chunks: d.chunks })}{((d.warnings ?? []) as string[]).map((w) => ` · ${sx(w)}`)}</div>}
      {step.kind === "design" && <div className="muted">{t("research.designReady", { picked: candidates.filter((c) => c.picked).length, total: candidates.length })}{candidates.filter((c) => c.status === "blocked").map((c) => ` · ${t("research.designBlocked", { label: c.label, reason: sx(c.blocked_reason ?? "") })}`)}</div>}
      {step.kind === "evidence" && <div className="muted">{t("research.evidenceLine", { total: d.total, failed: d.failed })}</div>}
      {step.kind === "stage" && <div className="muted">{t(`optimize.stage.${d.stage}`)}: {d.skipped}</div>}
      {step.model?.error && <div className="muted">{t("research.fallback", { message: errorText(step.model.error) })}</div>}
    </li>
  );
}

function Rounds({ pid, rounds, pareto }: { pid: string; rounds: ResearchRound[]; pareto: string[] }) {
  const { t } = useI18n();
  const staged = rounds.some((x) => x.stage);
  return (
    <Card title={t("research.rounds.title")} actions={<Badge tone="ok">{t("research.source.engine")}</Badge>}>
      <p className="muted">{t(staged ? "optimize.roundsHint" : "research.rounds.hint")}</p>
      {rounds.map((x) => (
        <section key={x.experiment_id}>
          <h3 className="section-title"><Link to={`/projects/${pid}/experiments/${x.experiment_id}`}>{x.name}</Link></h3>
          <Table label={x.name} head={[t("research.candidate"), t("research.change"), "recall", x.primary_metric, ...(staged ? [t("optimize.interval"), t("optimize.read")] : []), t("research.latency"), t("research.scored"), t("research.verdict")]}>
            {x.candidates.map((c) => (
              <tr key={c.version_id}>
                <td>{sx(c.label)}</td>
                <td><Changes rows={c.diff} /></td>
                <td>{score(c.metrics?.recall?.value)}</td>
                <td>{score(c.metrics?.[x.primary_metric]?.value)}</td>
                {staged && <td>{c.paired ? <Interval p={c.paired} /> : "—"}</td>}
                {staged && <td>{c.context_chars?.toFixed(0) ?? "—"}</td>}
                <td>{c.p95_ms?.toFixed(1) ?? "—"}</td>
                <td>{c.executed ?? 0}/{c.total ?? 0}</td>
                <td>
                  <Badge tone={OUTCOME_TONE[c.outcome] ?? "neutral"}>{t(c.version_id === x.accepted_version_id ? "research.selected" : `research.outcome.${c.outcome}`)}</Badge>
                  {pareto.includes(c.version_id) && <> <Badge>{t("optimize.pareto")}</Badge></>}
                  {!!c.reasons.length && <div className="muted">{c.reasons.join(" · ")}</div>}
                </td>
              </tr>
            ))}
          </Table>
        </section>
      ))}
    </Card>
  );
}

function Evidence({ evidence }: { evidence: ResearchEvidence }) {
  const { t } = useI18n();
  return (
    <Card title={t("research.evidence")}>
      <p className="muted">{t(evidence.external ? "research.evidenceExternal" : "research.evidenceHint")}</p>
      <p>{t("research.evidenceLine", { total: evidence.total, failed: evidence.failed })} {Object.entries(evidence.by_stage).map(([s, n]) => <span key={s}><Badge>{t("research.stageCount", { stage: t(`research.stage.${s}`), n })}</Badge>{" "}</span>)}</p>
      {!!evidence.cases.length && (
        <ul className="stack">
          {evidence.cases.slice(0, 12).map((c) => <li key={c.ref}><strong>{c.ref}</strong> · {t(`research.stage.${c.stage}`)}{c.cause_label && ` · ${c.cause_label}`} · {c.question}{c.note && <div className="muted">{sx(c.note)}</div>}</li>)}
        </ul>
      )}
    </Card>
  );
}

function Hypotheses({ rows }: { rows: ResearchHypothesis[] }) {
  const { t } = useI18n();
  return (
    <Card title={t("research.hypotheses")}>
      <p className="muted">{t("research.hypothesesHint")}</p>
      <Table label={t("research.hypotheses")} head={[t("research.hypothesis"), t("research.stage"), t("research.basis"), t("research.change"), t("research.result")]}>
        {rows.map((h) => (
          <tr key={h.id}>
            <td><strong>{h.id}</strong> <Badge tone={SOURCE_TONE[h.source]}>{t(`research.source.${h.source}`)}</Badge><div>{h.statement}</div></td>
            <td>{t(`research.stage.${h.stage}`)}</td>
            <td>{t(`research.basis.${h.basis}`, { n: h.cases.length })}</td>
            <td><Changes rows={h.changes} /></td>
            <td><Badge tone={OUTCOME_TONE[h.outcome] ?? "neutral"}>{t(`research.outcome.${h.outcome}`)}</Badge>{h.problem && <div className="muted">{h.problem}</div>}</td>
          </tr>
        ))}
      </Table>
    </Card>
  );
}

function Review({ review }: { review: ResearchReview }) {
  const { t } = useI18n();
  const title = t(review.paired ? "optimize.finalTitle" : "research.review");
  const metrics = Object.keys(review.candidate.metrics).filter((m) => review.candidate.metrics[m].value !== null || review.baseline.metrics[m]?.value != null);
  return (
    <Card title={title} actions={<Badge tone="ok">{t("research.source.engine")}</Badge>}>
      <Notice tone={review.passed ? "ok" : review.paired ? "warn" : "err"}>{t(`${review.paired ? "optimize.final" : "research.review"}${review.passed ? "Passed" : "Failed"}`, { n: review.cases })} {review.reasons.join(" · ")}</Notice>
      {review.paired && <p>{review.paired.metric}: {score(review.paired.before)} → {score(review.paired.after)} · <Interval p={review.paired} /></p>}
      {!!review.answers?.before && <p>{t("optimize.answers", { before: review.answers.before, after: review.answers.after, lost: review.answers.lost.length })}</p>}
      <Table label={title} head={[t("research.candidate"), ...metrics, t("research.latency"), ...(review.paired ? [t("optimize.memory"), t("optimize.read")] : [])]}>
        {(["baseline", "candidate"] as const).map((role) => (
          <tr key={role}>
            <td>{t(role === "baseline" ? "research.outcome.baseline" : "research.approval")}</td>
            {metrics.map((m) => <td key={m}>{score(review[role].metrics[m]?.value)}</td>)}
            <td>{review[role].p95_ms?.toFixed(1) ?? "—"}</td>
            {review.paired && <><td>{review[role].peak_rss_mib ?? "—"}</td><td>{review[role].context_chars?.toFixed(0) ?? "—"}</td></>}
          </tr>
        ))}
      </Table>
    </Card>
  );
}

function Approval({ run, pending, act }: { run: ResearchRun; pending: boolean; act: (verb: string, body: unknown) => void }) {
  const { t } = useI18n();
  const [confirm, setConfirm] = useState(false);
  const [unreviewed, setUnreviewed] = useState(false);
  const applied = run.status === "approved";
  return (
    <Card emphasis title={t("research.approval")}>
      {applied && <Notice tone="ok">{t("research.applied")}</Notice>}
      <h3 className="section-title">{t("research.approvalDiff")}</h3>
      <Changes rows={run.recommended_diff ?? []} />
      {!applied && run.pins_snapshot && <p className="muted">{t("research.pinsSnapshot")}</p>}
      {!applied && !run.review && <><Notice tone="warn">{t("research.unreviewed")}</Notice><Checkbox id="research-unreviewed" label={t("research.acceptUnreviewed")} checked={unreviewed} onChange={(e) => setUnreviewed(e.target.checked)} /></>}
      {!applied && run.sources_changed && <Notice tone="warn">{t("research.sourcesChanged")}</Notice>}
      <Checkbox id="research-approve" label={t(applied ? "research.confirmRollback" : "research.confirmApprove")} checked={confirm} onChange={(e) => setConfirm(e.target.checked)} />
      <div className="row">
        <Button variant={applied ? "secondary" : "primary"} disabled={!confirm || pending || (!applied && ((!run.review && !unreviewed) || !!run.sources_changed))}
          onClick={() => { setConfirm(false); act(applied ? "rollback" : "approve", applied ? { confirmed: true } : { confirmed: true, accept_unreviewed: unreviewed }); }}>
          {t(applied ? "research.rollback" : "research.approve")}
        </Button>
      </div>
    </Card>
  );
}
