// 사람 검수(P5-05): 블라인드 양식을 내려받아 나눠 주고, 돌아온 파일을 읽는다. 실제 참여자와 예행은 늘 따로 보인다.
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage } from "../../api/client";
import { Badge, Button, Card, Checkbox, Notice, SelectField, Spinner, TextField } from "../../components/ui";
import { useI18n } from "../../i18n";
import { metricNumber } from "./report";
import type { Review, ReviewKind, ReviewScore } from "./types";

type Imported = Review & { imported: { kind: ReviewKind; raters: string[] } };

export function HumanReviewPanel({ pid, rid, status }: { pid: string; rid: string; status: string }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const path = `/projects/${pid}/research/${rid}/human-review`;
  const key = ["research", pid, rid, "human-review", status];
  const query = useQuery({ queryKey: key, queryFn: () => api.get<Review>(path) });
  const [kind, setKind] = useState<ReviewKind>("study");
  const [raters, setRaters] = useState("3");
  const [file, setFile] = useState<File | null>(null);
  const [people, setPeople] = useState(false);
  const save = (r: Review) => qc.setQueryData(key, r);
  const make = useMutation({ mutationFn: () => api.post<Review>(`${path}:create`, { kind, raters: Number(raters) }), onSuccess: save });
  const read = useMutation({
    mutationFn: async () => api.post<Imported>(`${path}:import`, { text: await file!.text(), confirm_people: people }),
    onSuccess: (r) => { save(r); setPeople(false); },
  });
  if (query.isError) return <Card className="replay-panel" title={t("replay.h.title")}><Notice tone="err">{errorMessage(query.error)} <Button size="sm" onClick={() => void query.refetch()}>{t("research.retry")}</Button></Notice></Card>;
  if (!query.data) return <Card className="replay-panel" title={t("replay.h.title")}><Spinner /></Card>;
  const r = query.data;
  const p = r.preview;
  const count = Number(raters);
  return (
    <Card className="replay-panel" title={t("replay.h.title")} actions={<Badge tone={r.study.raters ? "ok" : "neutral"}>{t("replay.h.real", { n: r.study.raters })}</Badge>}>
      <p className="muted">{t("replay.h.sub")}</p>
      {!r.study.raters && <p>{t("replay.r.humanZero")}</p>}
      {!r.available && <p>{t(`replay.h.why.${r.reason}`)}</p>}
      {r.available && p && (
        <>
          <p>{t("replay.h.preview", { answers: p.answers, baseline: p.no_answer.baseline ?? 0, candidate: p.no_answer.candidate ?? 0, hidden: Object.values(p.hidden).reduce((a, b) => a + b, 0) })}</p>
          <p className="muted">{t("replay.h.check")}</p>
          <div className="grid-cols-2">
            <SelectField id="human-kind" label={t("replay.h.kind")} value={kind} onChange={(e) => setKind(e.target.value as ReviewKind)} hint={kind === "rehearsal" ? t("replay.h.rehearsalNote") : undefined} options={[{ value: "study", label: t("replay.h.study") }, { value: "rehearsal", label: t("replay.h.rehearsal") }]} />
            <TextField id="human-raters" label={t("replay.h.raters")} type="number" min={1} max={20} value={raters} onChange={(e) => setRaters(e.target.value)} />
          </div>
          <Button disabled={make.isPending || !Number.isInteger(count) || count < 1 || count > 20 || r[kind].responses > 0} onClick={() => make.mutate()}>{t("replay.h.make")}</Button>
          {make.isError && <Notice tone="err">{errorMessage(make.error)}</Notice>}
        </>
      )}
      <Side path={path} kind="study" score={r.study} />
      <Side path={path} kind="rehearsal" score={r.rehearsal} />
      {!!(r.study.forms.length || r.rehearsal.forms.length) && (
        <>
          <div className="field">
            <label className="field__label" htmlFor="human-file">{t("replay.h.file")}</label>
            <input id="human-file" className="input" type="file" accept=".tsv,text/tab-separated-values" onChange={(e) => { setFile(e.target.files?.[0] ?? null); setPeople(false); read.reset(); }} />
          </div>
          <Checkbox id="human-people" label={t("replay.h.people")} checked={people} onChange={(e) => setPeople(e.target.checked)} />
          <Button disabled={!file || read.isPending} onClick={() => read.mutate()}>{t("replay.h.import")}</Button>
          {read.isError && <Notice tone="err">{errorMessage(read.error)}</Notice>}
          {read.isSuccess && <Notice tone="ok">{t("replay.h.imported", { list: read.data.imported.raters.join(", ") })}</Notice>}
        </>
      )}
    </Card>
  );
}

function Side({ path, kind, score: s }: { path: string; kind: ReviewKind; score: ReviewScore }) {
  const { t } = useI18n();
  if (!s.forms.length) return null;
  const label = t(`replay.h.${kind}`);
  const facts: [string, string | number][] = [
    ["participants", t("replay.h.participantsValue", { n: s.raters, planned: s.planned_raters })],
    ["responses", s.responses], ["missing", s.missing],
    ["agreement", metricNumber(s.agreement.exact)], ["alpha", s.agreement.exact !== null && s.agreement.alpha === null ? "N/A" : metricNumber(s.agreement.alpha)],
  ];
  return (
    <section aria-label={label}>
      <h3 className="section-title">{label}</h3>
      {kind === "rehearsal" && <Notice tone="warn">{t("replay.h.rehearsalNote")}</Notice>}
      <dl className="replay-facts">{facts.map(([k, v]) => <div key={k}><dt>{t(`replay.h.${k}`)}</dt><dd>{v}</dd></div>)}</dl>
      <p className="muted">{t("replay.h.alphaHint", { n: s.agreement.tasks })}</p>
      <div className="table-scroll" role="region" aria-label={`${label}: ${t("replay.h.mean")}`} tabIndex={0}>
        <table className="table replay-table">
          <thead><tr><th scope="col">{t("replay.h.setup")}</th><th scope="col">{t("replay.h.mean")}</th></tr></thead>
          <tbody>{s.systems.map((x) => <tr key={x.system}><td>{t(`replay.role.${x.system}`)}</td><td>{t("replay.scoreCell", { value: metricNumber(x.mean), n: `${x.rated}/${x.answers}` })}</td></tr>)}</tbody>
        </table>
      </div>
      <details className="report-controls">
        <summary>{t("replay.h.forms")}</summary>
        <div className="row wrap">
          {s.forms.flatMap((code) => (["ko", "en"] as const).map((lang) => (
            <a key={`${code}-${lang}`} className="btn btn--secondary btn--sm" download={`review-${code}.${lang}.html`} href={`/api/v1${path}/forms/${code}?lang=${lang}`}>{t(lang === "ko" ? "replay.h.formKo" : "replay.h.formEn", { code })}</a>
          )))}
        </div>
        <p className="muted">{t("replay.h.keyHint")}</p>
        <a className="btn btn--secondary btn--sm" download={`review-key-${kind}.json`} href={`/api/v1${path}/key?kind=${kind}`}>{t("replay.h.key")}</a>
      </details>
    </section>
  );
}
