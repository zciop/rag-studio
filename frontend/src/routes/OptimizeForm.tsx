// 단계별 자동 최적화(P1-01) 시작 화면. 탐색은 dev, 채택 판정은 따로 둔 test 문항에서 한 번만 한다.
import { useState, type ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type DatasetInfo, type OptimizePreflight, type ResearchRun } from "../api/client";
import { Button, Card, Checkbox, Notice, SelectField, TextField } from "../components/ui";
import { useI18n } from "../i18n";
import { errorText, sx } from "../i18n/tx";

const STAGES = ["chunking", "embedding", "search", "rerank", "generation"] as const;
const LIMITS = [
  ["max_candidates", "stageCandidates", 1, 6], ["max_evaluations", "evaluations", 2, 40], ["max_minutes", "minutes", 1, 720], ["max_p95_ms", "p95", 1, 600000],
] as const;

export function OptimizeForm({ pid, datasets, actions }: { pid: string; datasets: DatasetInfo[]; actions: ReactNode }) {
  const { t } = useI18n();
  const nav = useNavigate();
  const qc = useQueryClient();
  const dev = datasets.filter((d) => d.splits.dev > 0);
  const final = datasets.filter((d) => d.splits.test > 0);
  const [pickedDev, setDev] = useState("");
  const [pickedFinal, setFinal] = useState("");
  const [mode, setMode] = useState("retrieve");
  const [k, setK] = useState("5");
  const [off, setOff] = useState<string[]>([]);
  const [cache, setCache] = useState(true);
  const [limits, setLimits] = useState<Record<string, string>>({ max_candidates: "3", max_evaluations: "20", max_minutes: "60", max_p95_ms: "5000" });
  const [lost, setLost] = useState("10");
  const [agreed, setAgreed] = useState("");

  const dataset = dev.find((d) => d.id === pickedDev)?.id ?? dev[0]?.id ?? "";
  const finalSet = final.find((d) => d.id === pickedFinal)?.id ?? final[0]?.id ?? "";
  const usable = STAGES.filter((s) => s !== "generation" || mode === "answer");
  const stages = usable.filter((s) => !off.includes(s));
  const body = {
    dataset_id: dataset, final_dataset_id: finalSet, mode, k: Number(k), stages, cache,
    limits: { ...Object.fromEntries(Object.entries(limits).map(([name, v]) => [name, Number(v)])), max_lost_answers: Number(lost) / 100 },
  };
  // 확인은 그때 본 설정에만 유효하다.
  const key = JSON.stringify(body);
  const path = `/projects/${pid}/research:optimize`;
  const check = useMutation({ mutationFn: async () => ({ key, result: await api.post<OptimizePreflight>(`${path}-preflight`, body) }) });
  const checked = check.data?.key === key ? check.data.result : undefined;
  const start = useMutation({
    mutationFn: () => api.post<ResearchRun>(path, { ...body, confirmed: true }),
    onSuccess: (r) => { void qc.invalidateQueries({ queryKey: ["research", pid] }); nav(`/projects/${pid}/research/${r.id}`); },
  });
  const valid = !!dataset && !!finalSet && !!stages.length && Number(k) >= 1 && Number(k) <= 20
    && [...Object.values(limits), lost].every((v) => v !== "" && Number.isFinite(Number(v)) && Number(v) >= 0);
  const option = (d: DatasetInfo, split: "dev" | "test") => ({ value: d.id, label: t("optimize.datasetOption", { name: d.name, version: d.version, split, n: d.splits[split] }) });

  return (
    <Card title={t("research.new")} actions={actions}>
      <p className="muted">{t("optimize.sub")}</p>
      {(!dev.length || !final.length) && <Notice tone="warn">{t("optimize.noDataset")} <Link to={`/projects/${pid}/datasets`}>{t("research.openDatasets")}</Link></Notice>}
      <div className="grid-cols-2">
        <SelectField id="optimize-dev" label={t("optimize.dev")} hint={t("optimize.devHint")} value={dataset} onChange={(e) => setDev(e.target.value)} options={dev.map((d) => option(d, "dev"))} />
        <SelectField id="optimize-final" label={t("optimize.final")} hint={t("optimize.finalHint")} value={finalSet} onChange={(e) => setFinal(e.target.value)} options={final.map((d) => option(d, "test"))} />
        <SelectField id="optimize-mode" label={t("research.mode")} value={mode} onChange={(e) => setMode(e.target.value)} options={[{ value: "retrieve", label: t("research.modeRetrieve") }, { value: "answer", label: t("research.modeAnswer") }]} />
        <TextField id="optimize-k" label={t("research.k")} type="number" min={1} max={20} value={k} onChange={(e) => setK(e.target.value)} />
      </div>
      <fieldset className="field">
        <legend className="field__label">{t("optimize.stages")}</legend>
        <div className="row">
          {usable.map((s) => (
            <Checkbox key={s} id={`optimize-${s}`} label={t(`optimize.stage.${s}`)} checked={!off.includes(s)} onChange={(e) => setOff(e.target.checked ? off.filter((x) => x !== s) : [...off, s])} />
          ))}
        </div>
      </fieldset>
      <details className="report-controls">
        <summary>{t("research.limits")}</summary>
        <div className="grid-cols-2">
          {LIMITS.map(([name, text, min, max]) => (
            <TextField key={name} id={`optimize-${name}`} label={t(`research.${text}`)} type="number" min={min} max={max} value={limits[name]} onChange={(e) => setLimits({ ...limits, [name]: e.target.value })} />
          ))}
          {mode === "answer" && <TextField id="optimize-lost" label={t("optimize.lost")} type="number" min={0} max={100} value={lost} onChange={(e) => setLost(e.target.value)} />}
        </div>
        <Checkbox id="optimize-cache" label={t("optimize.cache")} checked={cache} onChange={(e) => setCache(e.target.checked)} />
      </details>
      {checked?.blocker && <Notice tone="warn">{errorText(checked.blocker)}</Notice>}
      {checked?.warnings?.map((w) => <Notice key={w} tone="warn">{sx(w)}</Notice>)}
      {checked?.ready && (
        <Notice>
          {t("optimize.ready", { dev: checked.dev_cases ?? 0, final: checked.review_cases ?? 0, runs: checked.max_case_runs ?? 0 })}
          <ul>{checked.stages?.map((s) => <li key={s.stage}>{t(`optimize.stage.${s.stage}`)}: {s.candidates.join(", ") || t("optimize.noCandidates")}</li>)}</ul>
        </Notice>
      )}
      {checked?.ready && <Checkbox id="optimize-confirm" label={t("optimize.confirm")} checked={agreed === key} onChange={(e) => setAgreed(e.target.checked ? key : "")} />}
      {(check.isError || start.isError) && <Notice tone="err">{errorMessage(start.error ?? check.error)}</Notice>}
      <div className="row">
        <Button disabled={!valid || check.isPending} onClick={() => check.mutate()}>{t("research.preflight")}</Button>
        <Button variant="primary" disabled={!valid || !checked?.ready || agreed !== key || start.isPending} onClick={() => start.mutate()}>{t("optimize.start")}</Button>
      </div>
    </Card>
  );
}
