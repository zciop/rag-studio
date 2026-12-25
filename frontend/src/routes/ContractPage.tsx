// 제품 계약: 목적·사용자·자료·성공 조건·공식 평가 규격을 버전으로 저장하고, 같은 규격의 실측값으로만 판정한다.
import { useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type DatasetInfo, type MetricCatalogItem, type ProductContract, type ProductContractDetail, type SnapshotInfo } from "../api/client";
import { Badge, Button, Card, Notice, SelectField, Spinner, TextField, type Tone } from "../components/ui";
import { useToast } from "../components/Toast";
import { useI18n, type I18nValue } from "../i18n";
import { METRIC_LABEL } from "./EvaluationsPage";

const LATENCY = "latency_p95_ms";
const STATUS_TONE: Record<"met" | "unmet" | "unmeasured", Tone> = { met: "ok", unmet: "err", unmeasured: "neutral" };

interface Row { key: number; metric: string; op: ">=" | "<="; target: string; note: string }

export function ContractPage() {
  const { pid = "" } = useParams();
  const { t } = useI18n();
  const contract = useQuery({ queryKey: ["contract", pid], queryFn: () => api.get<ProductContractDetail | null>(`/projects/${pid}/contract`) });
  const history = useQuery({ queryKey: ["contract", pid, "versions"], queryFn: () => api.get<ProductContract[]>(`/projects/${pid}/contract/versions`) });
  const snapshots = useQuery({ queryKey: ["snapshots", pid], queryFn: () => api.get<SnapshotInfo[]>(`/projects/${pid}/snapshots`) });
  const datasets = useQuery({ queryKey: ["datasets", pid], queryFn: () => api.get<DatasetInfo[]>(`/projects/${pid}/datasets`) });
  const metrics = useQuery({ queryKey: ["metric-catalog"], queryFn: () => api.get<MetricCatalogItem[]>("/evaluation-metrics") });
  const failed = [contract, history, snapshots, datasets, metrics].find((q) => q.isError);
  const ready = contract.data !== undefined && snapshots.data && datasets.data && metrics.data;
  return (
    <div className="page">
      <header className="page__head">
        <div>
          <h1 className="page__title">{t("contract.title")}</h1>
          <p className="page__sub">{t("contract.sub")}</p>
        </div>
      </header>
      {failed && <Notice tone="err">{errorMessage(failed.error)} <Button size="sm" onClick={() => void failed.refetch()}>{t("contract.retry")}</Button></Notice>}
      {!failed && !ready && <Spinner />}
      {ready && (
        <>
          {contract.data ? <Judgement pid={pid} contract={contract.data} /> : <Notice>{t("contract.empty")}</Notice>}
          <ContractForm key={contract.data?.id ?? "new"} pid={pid} current={contract.data ?? null} snapshots={snapshots.data!} datasets={datasets.data!.filter((d) => d.frozen)} metrics={metrics.data!} />
        </>
      )}
      {!!history.data?.length && <History rows={history.data} />}
    </div>
  );
}

function metricLabel(id: string, { t, lang }: Pick<I18nValue, "t" | "lang">) {
  return id === LATENCY ? t("contract.latency") : lang === "ko" ? METRIC_LABEL[id] ?? id : id;
}

function Judgement({ pid, contract }: { pid: string; contract: ProductContractDetail }) {
  const { t, lang } = useI18n();
  const { judgement: j, pins } = contract;
  const num = (v: number) => v.toLocaleString(lang === "ko" ? "ko-KR" : "en-US", { maximumFractionDigits: 4 });
  return (
    <Card title={`${t("contract.judgement")} · ${t("contract.version", { seq: contract.seq })}`} actions={<Badge tone={pins.valid ? "ok" : "err"}>{t(pins.valid ? "contract.pinsOk" : "contract.pinsBroken")}</Badge>}>
      {!pins.valid && <Notice tone="err">{pins.problems.map((p) => t(`contract.problem.${p}`)).join(" ")}</Notice>}
      {!j.criteria.length ? <p className="muted">{t("contract.noCriteria")}</p> : (
        <>
          <p className="muted">
            {j.evaluation_id ? t("contract.source") : t("contract.noEvaluation")}{" "}
            {j.evaluation_id && !j.is_active_version && t("contract.notActive")}{" "}
            {j.evaluation_id && <Link to={`/projects/${pid}/evaluations/${j.evaluation_id}`}>{t("contract.openEvaluation")}</Link>}
          </p>
          <div className="compare-table-wrap" role="region" aria-label={t("contract.judgement")} tabIndex={0}>
            <div className="table-scroll" tabIndex={0}><table className="table">
              <thead>
                <tr>{["metric", "target", "measured", "n", "status"].map((k) => <th key={k} scope="col">{t(`contract.${k}`)}</th>)}</tr>
              </thead>
              <tbody>
                {j.criteria.map((c) => (
                  <tr key={c.metric}>
                    <td>{metricLabel(c.metric, { t, lang })}</td>
                    <td>{num(c.target)} {t(c.op === ">=" ? "contract.opMin" : "contract.opMax")}</td>
                    <td>{c.value === null ? "—" : num(c.value)}{c.is_estimate && ` (${t("contract.estimate")})`}</td>
                    <td>{c.n ?? "—"}</td>
                    <td><Badge tone={STATUS_TONE[c.status]}>{t(`contract.${c.status}`)}</Badge></td>
                  </tr>
                ))}
              </tbody>
            </table></div>
          </div>
        </>
      )}
    </Card>
  );
}

function ContractForm({ pid, current, snapshots, datasets, metrics }: {
  pid: string;
  current: ProductContractDetail | null;
  snapshots: SnapshotInfo[];
  datasets: DatasetInfo[];
  metrics: MetricCatalogItem[];
}) {
  const { t, lang } = useI18n();
  const toast = useToast();
  const qc = useQueryClient();
  const c = current?.content;
  const [text, setText] = useState({ purpose: c?.purpose ?? "", users: c?.users ?? "", materials: c?.materials ?? "" });
  const [snapshotId, setSnapshotId] = useState(c?.snapshot?.snapshot_id ?? "");
  const [ev, setEv] = useState({ dataset: c?.evaluation?.dataset.dataset_id ?? "", split: c?.evaluation?.split ?? "", mode: c?.evaluation?.mode ?? "answer", k: String(c?.evaluation?.k ?? 5) });
  const nextKey = useRef(c?.criteria.length ?? 0);
  const [rows, setRows] = useState<Row[]>(() => (c?.criteria ?? []).map((r, key) => ({ key, metric: r.metric, op: r.op, target: String(r.target), note: r.note })));
  const setRow = (key: number, patch: Partial<Row>) => setRows((all) => all.map((r) => (r.key === key ? { ...r, ...patch } : r)));
  const pinnedDataset = !!snapshotId && !!ev.dataset;
  const choices = [...metrics.filter((m) => !pinnedDataset || ev.mode === "answer" || m.family === "retrieval").map((m) => m.id), LATENCY];

  const save = useMutation({
    mutationFn: () =>
      api.post<ProductContractDetail>(`/projects/${pid}/contract`, {
        base_seq: current?.seq ?? 0,
        ...text,
        snapshot_id: snapshotId || null,
        criteria: rows.map(({ metric, op, target, note }) => ({ metric, op, target: Number(target), note })),
        evaluation: pinnedDataset ? { dataset_id: ev.dataset, split: ev.split || null, mode: ev.mode, k: Number(ev.k) } : null,
      }),
    onSuccess: (saved) => {
      void qc.invalidateQueries({ queryKey: ["contract", pid] });
      toast({ tone: "ok", message: saved.seq === current?.seq ? t("contract.unchanged") : t("contract.saved", { seq: saved.seq }) });
    },
  });
  const valid = text.purpose.trim() && text.users.trim() && rows.every((r) => r.target.trim() && Number(r.target) >= 0) && Number(ev.k) >= 1;

  return (
    <form onSubmit={(e) => { e.preventDefault(); if (valid && !save.isPending) save.mutate(); }}>
      <Card title={t("contract.basics")}>
        {(["purpose", "users", "materials"] as const).map((name) => (
          <div className="field" key={name}>
            <label className="field__label" htmlFor={`contract-${name}`}>{t(`contract.${name}`)}</label>
            <textarea id={`contract-${name}`} className="input textarea" rows={name === "users" ? 2 : 3} maxLength={name === "users" ? 1000 : 2000} required={name !== "materials"} value={text[name]} onChange={(e) => setText({ ...text, [name]: e.target.value })} />
          </div>
        ))}
        <SelectField id="contract-snapshot" label={t("contract.snapshot")} value={snapshotId} onChange={(e) => setSnapshotId(e.target.value)}
          options={[{ value: "", label: t("contract.none") }, ...snapshots.map((s) => ({ value: s.id, label: t("contract.snapshotOption", { seq: s.seq, docs: s.revision_ids.length, chunks: s.chunk_count }) }))]} />
      </Card>
      <Card title={t("contract.evaluation")}>
        <SelectField id="contract-dataset" label={t("contract.dataset")} hint={t("contract.datasetHint")} disabled={!snapshotId} value={snapshotId ? ev.dataset : ""} onChange={(e) => setEv({ ...ev, dataset: e.target.value })}
          options={[{ value: "", label: t("contract.none") }, ...datasets.map((d) => ({ value: d.id, label: `${d.name} v${d.version} · ${t("contract.cases", { n: d.case_count })}` }))]} />
        {pinnedDataset && (
          <div className="grid-3">
            <SelectField id="contract-split" label={t("contract.split")} value={ev.split} onChange={(e) => setEv({ ...ev, split: e.target.value as typeof ev.split })}
              options={[{ value: "", label: t("contract.splitAll") }, ...["train", "dev", "test"].map((s) => ({ value: s, label: s }))]} />
            <SelectField id="contract-mode" label={t("contract.mode")} value={ev.mode} onChange={(e) => setEv({ ...ev, mode: e.target.value as typeof ev.mode })}
              options={[{ value: "answer", label: t("contract.modeAnswer") }, { value: "retrieve", label: t("contract.modeRetrieve") }]} />
            <TextField id="contract-k" label={t("contract.k")} type="number" min={1} max={100} value={ev.k} onChange={(e) => setEv({ ...ev, k: e.target.value })} />
          </div>
        )}
      </Card>
      <Card title={t("contract.criteria")}>
        <p className="muted">{t("contract.criteriaHint")}</p>
        {rows.map((r, i) => (
          <div className="row" key={r.key} role="group" aria-label={`${t("contract.criteria")} ${i + 1}`}>
            <SelectField id={`contract-metric-${r.key}`} label={t("contract.metric")} value={r.metric} onChange={(e) => setRow(r.key, { metric: e.target.value, op: e.target.value === LATENCY ? "<=" : ">=" })}
              options={[...new Set([r.metric, ...choices.filter((id) => !rows.some((x) => x.metric === id))])].map((id) => ({ value: id, label: metricLabel(id, { t, lang }) }))} />
            <SelectField id={`contract-op-${r.key}`} label={t("contract.op")} value={r.op} onChange={(e) => setRow(r.key, { op: e.target.value as Row["op"] })}
              options={[{ value: ">=", label: t("contract.opMin") }, { value: "<=", label: t("contract.opMax") }]} />
            <TextField id={`contract-target-${r.key}`} label={t("contract.target")} type="number" min={0} step="any" required value={r.target} onChange={(e) => setRow(r.key, { target: e.target.value })} />
            <Button size="sm" onClick={() => setRows(rows.filter((x) => x.key !== r.key))}>{t("contract.remove", { n: i + 1 })}</Button>
          </div>
        ))}
        <Button size="sm" disabled={rows.length >= Math.min(20, choices.length)} onClick={() => {
          const metric = choices.find((id) => !rows.some((r) => r.metric === id));
          if (metric) setRows([...rows, { key: nextKey.current++, metric, op: metric === LATENCY ? "<=" : ">=", target: "", note: "" }]);
        }}>{t("contract.add")}</Button>
      </Card>
      {save.isError && <Notice tone="err">{errorMessage(save.error)}</Notice>}
      <div className="action-bar">
        <Button type="submit" variant="primary" disabled={!valid || save.isPending}>{t("contract.save")}</Button>
      </div>
    </form>
  );
}

function History({ rows }: { rows: ProductContract[] }) {
  const { t, lang } = useI18n();
  return (
    <Card title={t("contract.history")}>
      <ul className="stack">
        {rows.map((r) => (
          <li key={r.id}>
            <strong>{t("contract.version", { seq: r.seq })}</strong> · {new Date(r.created_at).toLocaleString(lang === "ko" ? "ko-KR" : "en-US", { dateStyle: "short", timeStyle: "short" })}
            <div className="muted">{r.content.purpose}</div>
            <div className="muted">{t("contract.fingerprint")} <code>{r.content_hash.slice(0, 12)}</code></div>
          </li>
        ))}
      </ul>
    </Card>
  );
}
