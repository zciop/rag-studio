// 저장된 기록만으로 분모·회귀·한계·재현 조건을 되살려 보인다. 여는 것만으로는 구성도 모델도 건드리지 않는다.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type ResearchRun } from "../../api/client";
import { Badge, Button, Card, Notice, Spinner } from "../../components/ui";
import { useI18n } from "../../i18n";
import type { Lang } from "../../i18n/messages";
import { formatDateTime, formatNumber } from "../../i18n/format";
import { sx } from "../../i18n/tx";
import { buildReport, rerunText } from "./report";
import { download, metricValue, reasons } from "./shared";
import type { Measured, Replay, Review } from "./types";

const PAIRED = new Set(["baseline", "candidate", "review_baseline", "review_candidate"]);

export function ReplayPanel({ pid, run }: { pid: string; run: ResearchRun }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const path = `/projects/${pid}/research/${run.id}`;
  const query = useQuery({
    queryKey: ["research", pid, run.id, "replay", run.status], queryFn: () => api.get<Replay>(`${path}/replay`),
    refetchInterval: (q) => (q.state.data?.reruns.some((x) => x.pairs.some((p) => p.status === "running")) ? 1500 : false),
  });
  const rerun = useMutation({
    mutationFn: () => api.post<Replay>(`${path}:rerun`),
    onSettled: () => { void qc.invalidateQueries({ queryKey: ["research", pid, run.id, "replay"] }); void qc.invalidateQueries({ queryKey: ["evaluations", pid] }); },
  });
  const report = useMutation({
    mutationFn: async (lang: Lang) => download(`${run.id}-report.${lang}.md`, buildReport(run, query.data!, await api.get<Review>(`${path}/human-review`), lang), "text/markdown;charset=utf-8"),
  });
  if (query.isError) return <Card className="replay-panel" title={t("replay.title")}><Notice tone="err">{errorMessage(query.error)} <Button size="sm" onClick={() => void query.refetch()}>{t("research.retry")}</Button></Notice></Card>;
  if (!query.data) return <Card className="replay-panel" title={t("replay.title")}><Spinner /></Card>;
  const r = query.data;
  const g = r.regressions;
  const won = (v: number | null) => (v === null ? t("replay.notRecorded") : t("research.won", { n: formatNumber(v) }));
  const running = r.reruns.some((x) => x.pairs.some((p) => p.status === "running"));
  const main = r.evaluations.filter((e) => PAIRED.has(e.role));
  const others = r.evaluations.filter((e) => !PAIRED.has(e.role));
  const why = reasons(t, r.reproduce.blockers);
  return (
    <Card className="replay-panel" title={t("replay.title")} actions={<Badge tone={r.reproduce.possible ? "ok" : "warn"}>{t("replay.reproducible")}: {t(r.reproduce.possible ? "replay.possible" : "replay.impossible")}</Badge>}>
      <p className="muted">{t("replay.sub")}</p>
      <div className="row wrap">
        <Button size="sm" disabled={report.isPending} onClick={() => report.mutate("ko")}>{t("replay.reportKo")}</Button>
        <Button size="sm" disabled={report.isPending} onClick={() => report.mutate("en")}>{t("replay.reportEn")}</Button>
      </div>
      {report.isError && <Notice tone="err">{errorMessage(report.error)}</Notice>}

      <h3 className="section-title">{t("replay.measured")}</h3>
      {main.length ? <MeasuredTable label={t("replay.measured")} rows={main} primary={r.primary_metric} /> : <p>{t("replay.notRecorded")}</p>}
      {!!others.length && <details className="report-controls"><summary>{t("replay.role.other")} ({others.length})</summary><MeasuredTable label={t("replay.role.other")} rows={others} primary={r.primary_metric} /></details>}

      <h3 className="section-title">{t("replay.regressions")}</h3>
      {!g ? <p className="muted">{t("replay.regressionUnknown")}</p> : (
        <>
          <p>{t("replay.regressionLine", { n: g.compared, improved: g.improved, worsened: g.worsened, invalid: g.invalid })}</p>
          {g.cases.length ? (
            <ul>{g.cases.map((c) => <li key={c.case_id}>{c.question ?? t("replay.notRecorded")} <span className="muted">{c.metrics.map((m) => `${m.metric} ${formatNumber(m.before, { maximumFractionDigits: 3 })} → ${formatNumber(m.after, { maximumFractionDigits: 3 })}`).join(" · ")}</span></li>)}</ul>
          ) : <p className="muted">{t("replay.regressionNone")}</p>}
        </>
      )}

      <h3 className="section-title">{t("replay.limits")}</h3>
      {r.caveats.length ? <ul>{r.caveats.map((c) => <li key={c}>{t(`replay.caveat.${c}`)}</li>)}</ul> : <p>{t("replay.r.none")}</p>}
      <p className="muted">{t("replay.cost")}: {t("replay.costLine", { evaluations: won(r.cost.evaluations), planner: won(r.cost.planner.cost) })}</p>

      <h3 className="section-title">{t("replay.command")}</h3>
      {r.reproduce.possible && r.reproduce.command ? (
        <>
          <p className="mono replay-command">{r.reproduce.command}</p>
          <p className="muted">{t("replay.commandHint")}</p>
        </>
      ) : <Notice tone="warn"><strong>{t("replay.blocked")}</strong><ul>{why.map((x) => <li key={x}>{x}</li>)}</ul></Notice>}
      {!!r.reproduce.notes.length && <><p>{t("replay.notes")}</p><ul>{r.reproduce.notes.map((n) => <li key={n}>{t(`replay.note.${n}`)}</li>)}</ul></>}
      {r.reproduce.possible && <><p className="muted">{t("replay.rerunHint")}</p><Button disabled={rerun.isPending || running} onClick={() => rerun.mutate()}>{t("replay.rerun")}</Button></>}
      {rerun.isError && <Notice tone="err">{errorMessage(rerun.error)}</Notice>}
      {!!r.reruns.length && (
        <div aria-live="polite">
          <h3 className="section-title">{t("replay.reruns")}</h3>
          <ul className="stack">
            {r.reruns.map((x) => x.pairs.map((p) => (
              <li key={p.again}>
                <Badge tone={p.status === "running" ? "progress" : p.same ? "ok" : p.status === "done" ? "warn" : "err"}>{t(`replay.role.${p.role}`)}</Badge>{" "}
                {rerunText(t, p)} <span className="muted">{formatDateTime(x.at)}</span>
              </li>
            )))}
          </ul>
        </div>
      )}

      <details className="report-controls">
        <summary>{t("replay.conditions")}</summary>
        {main.filter((e) => !e.missing).map((e) => <Conditions key={e.evaluation_id} e={e} />)}
        <h4>{t("replay.documents")}</h4>
        {r.sources.documents.length ? (
          <ul>{r.sources.documents.map((d) => <li key={d.revision_id}>{d.name ?? t("replay.unnamed")} {d.deleted && <Badge tone="warn">{t("replay.gone")}</Badge>} <span className="mono muted replay-hash">{d.sha256 ?? t("replay.notRecorded")}</span></li>)}</ul>
        ) : <p>{t("replay.notRecorded")}</p>}
      </details>
    </Card>
  );
}

function MeasuredTable({ label, rows, primary }: { label: string; rows: Measured[]; primary: string | null }) {
  const { t } = useI18n();
  return (
    <div className="table-scroll" role="region" aria-label={label} tabIndex={0}>
      <table className="table replay-table">
        <thead><tr>{["role", "version", "split", "ran", "score", "other", "matches"].map((h) => <th key={h} scope="col">{t(`replay.${h}`)}</th>)}</tr></thead>
        <tbody>
          {rows.map((e) => {
            const name = <td>{t(`replay.role.${e.role}`)}{e.role === "other" && e.label && <div className="muted">{sx(e.label)}</div>}</td>;
            if (e.missing) return <tr key={e.evaluation_id}>{name}<td colSpan={6}>{t("replay.evaluationGone")}</td></tr>;
            const metrics = Object.entries(e.metrics ?? {}).filter(([, m]) => m.value !== null || m.eligible || m.unsupported).sort(([a], [b]) => Number(b === primary) - Number(a === primary));
            return (
              <tr key={e.evaluation_id}>
                {name}
                <td>{e.version_seq ? `v${e.version_seq}` : t("replay.notRecorded")}</td>
                <td>{e.split ?? t("replay.notRecorded")} · {t(e.mode === "answer" ? "research.modeAnswer" : "research.modeRetrieve")} · k={e.k}</td>
                <td>{e.executed}/{e.total}</td>
                <td>{metrics.length ? metrics.map(([m, v]) => <div key={m}>{m} {t("replay.scoreCell", { value: metricValue(v), n: v.eligible ?? "—" })}</div>) : "—"}</td>
                <td>{metrics.length ? metrics.map(([m, v]) => <div key={m}>{t("replay.otherCell", { excluded: v.excluded ?? "—", unsupported: v.unsupported ?? "—", failed: v.failed ?? "—" })}</div>) : "—"}</td>
                <td>{e.matches_record === true ? t("replay.matchYes") : e.matches_record === false ? <Badge tone="err">{t("replay.matchNo")}</Badge> : t("replay.notRecorded")}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function Conditions({ e }: { e: Measured }) {
  const { t } = useI18n();
  const p = e.reproduction;
  const none = t("replay.notRecorded");
  const rows: [string, string][] = [
    ["code", p?.code_sha256 ?? none],
    ["environment", p?.environment ? `RAG Studio ${p.environment.app} · Python ${p.environment.python} · ${p.environment.system}` : none],
    ["config", p?.config_hash ?? none], ["dataset", p?.dataset_sha256 ?? none], ["prompt", p?.prompt_sha256 ?? none],
    ["evaluator", p?.evaluator ? t("replay.evaluatorValue", { metric: p.evaluator.metric_def_version ?? none, rules: p.evaluator.answer_rules_version ?? none }) : none],
    ["seed", p?.seed === null || p?.seed === undefined ? none : String(p.seed)], ["result", e.result_sha256 ?? none],
  ];
  return (
    <>
      <h4>{t(`replay.role.${e.role}`)}</h4>
      <dl className="replay-facts">{rows.map(([k, v]) => <div key={k}><dt>{t(`replay.${k}`)}</dt><dd className="mono replay-hash">{v}</dd></div>)}</dl>
    </>
  );
}
