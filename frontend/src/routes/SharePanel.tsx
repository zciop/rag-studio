// 내보내기와 여러 명의 평가(P1-02). 내용을 먼저 보고, 같은 내용(지문)에만 동의가 유효하다.
import { useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, errorMessage, type CrowdPreview, type CrowdScores, type TracePreview } from "../api/client";
import { Button, Card, Checkbox, Notice, SelectField } from "../components/ui";
import { useI18n } from "../i18n";

async function download(path: string, body: unknown, name: string) {
  const res = await fetch(`/api/v1${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!res.ok) {
    const json = await res.json().catch(() => null);
    throw new ApiError(res.status, json?.error ?? { code: "HTTP_ERROR", message: `HTTP ${res.status}`, retryable: true, request_id: "-" });
  }
  const url = URL.createObjectURL(await res.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function Hidden({ hidden }: { hidden: Record<string, number> }) {
  const { t } = useI18n();
  const items = Object.entries(hidden).filter(([, n]) => n).map(([k, n]) => `${k} ${n}`);
  return <><p>{items.length ? t("share.hidden", { items: items.join(", ") }) : t("share.hiddenNone")}</p><p className="field__hint">{t("share.check")}</p></>;
}

export function SharePanel({ pid, eid, crowd }: { pid: string; eid: string; crowd?: CrowdScores }) {
  const { t } = useI18n();
  const base = `/projects/${pid}/evaluations/${eid}`;
  return (
    <Card title={t("share.title")}>
      <p className="muted">{t("share.sub")}</p>
      <div className="share-grid">
        <Crowd base={base} eid={eid} scores={crowd} />
        <Trace base={base} eid={eid} />
      </div>
    </Card>
  );
}

function Crowd({ base, eid, scores }: { base: string; eid: string; scores?: CrowdScores }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const [ok, setOk] = useState(false);
  const [picked, setPicked] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const preview = useMutation({ mutationFn: () => api.post<CrowdPreview>(`${base}/crowd:preview`), onMutate: () => setOk(false) });
  const save = useMutation({ mutationFn: () => download(`${base}/crowd:export`, { preview_sha256: preview.data?.sha256 }, `${eid}-tasks.tsv`) });
  const load = useMutation({
    mutationFn: async (file: File) => api.post<{ tasks: number; rejected: number }>(`${base}/crowd:import`, { text: await file.text() }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["evaluation"] }),
  });
  const p = preview.data;
  const error = preview.error ?? save.error ?? load.error;
  return (
    <section className="share-col" aria-label={t("share.crowd")}>
      <strong>{t("share.crowd")}</strong>
      <p className="muted">{t("share.crowdHint")}</p>
      {scores && <p>{scores.rated ? t("share.crowdScore", { mean: scores.mean?.toFixed(2) ?? "—", rated: scores.rated, total: scores.total, agreement: scores.agreement?.toFixed(2) ?? "—" }) : t("share.crowdNone", { total: scores.total })} <span className="muted">{t("share.apart")}</span></p>}
      {!!scores?.single_rater && <p className="field__hint">{t("share.single", { n: scores.single_rater })}</p>}
      <div className="row"><Button disabled={preview.isPending} onClick={() => preview.mutate()}>{t("share.preview")}</Button></div>
      {p && <>
        <p>{t("share.tasks", { n: p.tasks })}{p.skipped > 0 && ` · ${t("share.skipped", { n: p.skipped })}`}</p>
        <Hidden hidden={p.hidden} />
        {!!p.rows.length && <details><summary>{t("share.all", { n: p.rows.length })}</summary>{p.rows.map((row, i) => <dl key={i} className="kv">{Object.entries(row).map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>)}</details>}
        <Checkbox id="crowd-ok" label={t("share.approveCrowd")} checked={ok} onChange={(e) => setOk(e.target.checked)} />
        <div className="row"><Button variant="primary" disabled={!ok || !p.tasks || save.isPending} onClick={() => save.mutate()}>{t("share.download")}</Button></div>
      </>}
      <div className="file-pick">
        <label className="field__label" htmlFor="crowd-file">{t("share.import")}</label>
        <input ref={fileRef} id="crowd-file" className="sr-only" type="file" accept=".tsv,.txt" disabled={load.isPending} onChange={(e) => { const file = e.target.files?.[0]; e.target.value = ""; if (file) { setPicked(file.name); load.mutate(file); } }} />
        <div className="file-pick__row">
          <Button size="sm" disabled={load.isPending} onClick={() => fileRef.current?.click()}>{t("share.chooseFile")}</Button>
          <span className="file-pick__name muted">{picked ?? t("share.noFile")}</span>
        </div>
      </div>
      {load.data && <Notice tone="ok">{t("share.imported", { tasks: load.data.tasks, rejected: load.data.rejected })}</Notice>}
      {error && <Notice tone="err">{errorMessage(error)}</Notice>}
    </section>
  );
}

function Trace({ base, eid }: { base: string; eid: string }) {
  const { t } = useI18n();
  const [text, setText] = useState(false);
  const [region, setRegion] = useState("us");
  const [ok, setOk] = useState(false);
  const preview = useMutation({ mutationFn: () => api.post<TracePreview>(`${base}/trace:preview`, { include_text: text }), onMutate: () => setOk(false) });
  const send = useMutation({
    mutationFn: () => api.post<{ sent: number }>(`${base}/trace:send`, { include_text: text, preview_sha256: preview.data?.sha256, region, confirm_external: ok }),
    onSettled: () => setOk(false),
  });
  const p = preview.data;
  const error = preview.error ?? send.error;
  return (
    <section className="share-col" aria-label={t("share.trace")}>
      <strong>{t("share.trace")}</strong>
      <p className="muted">{t("share.traceHint")}</p>
      <Checkbox id="trace-text" label={t("share.withText")} checked={text} onChange={(e) => { setText(e.target.checked); preview.reset(); send.reset(); setOk(false); }} />
      <div className="row"><Button disabled={preview.isPending} onClick={() => preview.mutate()}>{t("share.preview")}</Button></div>
      {p && <>
        <p>{t("share.runs", { questions: p.questions, runs: p.runs })}</p>
        <Hidden hidden={p.hidden} />
        <details><summary>{t("share.sample")}</summary><pre className="mono review-preview" tabIndex={0}>{JSON.stringify(p.sample[0], null, 2)}</pre></details>
        <p className="field__hint">{t("share.traceAll")}</p>
        <div className="row"><a className="btn btn--secondary" href={`/api/v1${base}/trace.jsonl?include_text=${text}`} download={`${eid}-trace.jsonl`}>{t("share.file")}</a></div>
        <SelectField id="trace-region" label={t("share.region")} value={region} onChange={(e) => { setRegion(e.target.value); setOk(false); }} options={[{ value: "us", label: "LangSmith US" }, { value: "eu", label: "LangSmith EU" }]} />
        <Checkbox id="trace-ok" label={t("share.approveTrace")} checked={ok} onChange={(e) => setOk(e.target.checked)} />
        <div className="row"><Button disabled={!ok || send.isPending} onClick={() => send.mutate()}>{t("share.send")}</Button></div>
        <p className="field__hint">{t("share.traceNote")}</p>
      </>}
      {send.data && <Notice tone="ok">{t("share.sent", { n: send.data.sent })}</Notice>}
      {error && <Notice tone="err">{errorMessage(error)}</Notice>}
    </section>
  );
}
