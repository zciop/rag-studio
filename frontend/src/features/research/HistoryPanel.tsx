// 연구 기록 찾기·비교(P5-06). 조건과 비교 선택은 주소에 두어, 기록을 열었다 돌아와도 남는다.
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { keepPreviousData, useQueries, useQuery } from "@tanstack/react-query";
import { api, errorMessage, type ResearchStatus } from "../../api/client";
import { Badge, Button, Card, Checkbox, Notice, SelectField, Spinner, TextField, type Tone } from "../../components/ui";
import { useI18n } from "../../i18n";
import { formatDateTime, formatNumber } from "../../i18n/format";
import { causeText, comparable, metricValue, reasons, side } from "./shared";
import type { HistoryItem, Replay } from "./types";

const FILTERS = ["q", "status", "snapshot", "cause", "since", "until"] as const;
type Filter = (typeof FILTERS)[number];
const STATUSES: ResearchStatus[] = ["running", "interrupted", "failed", "cancelled", "completed", "awaiting_approval", "approved", "rolled_back"];

/** 날짜 칸의 하루는 보는 사람의 시간대다. 끝날은 그날 끝까지 넣는다. */
function edge(day: string, end: boolean): string {
  const d = new Date(`${day}T00:00:00`);
  if (end) d.setDate(d.getDate() + 1);
  return Number.isNaN(d.getTime()) ? day : d.toISOString();
}

export function HistoryPanel({ pid, all, selected, tone, title }: {
  pid: string; all: HistoryItem[]; selected?: string; tone: Record<ResearchStatus, Tone>; title: (r: HistoryItem) => string;
}) {
  const { t } = useI18n();
  const [first, setParams] = useSearchParams();
  // 주소는 한 박자 늦게 바뀌므로 고른 값은 여기서 바로 보이고, 주소에는 따라 적는다.
  const [params, setHeld] = useState(first);
  const [typed, setTyped] = useState(params.get("q") ?? "");
  const at = (k: Filter) => params.get(k) ?? "";
  const put = (changes: Partial<Record<Filter | "pick", string>>) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(changes)) if (v) next.set(k, v); else next.delete(k);
    setHeld(next);
    setParams(next, { replace: true });
  };
  useEffect(() => {
    if (typed.trim() === at("q")) return;
    const timer = setTimeout(() => put({ q: typed.trim() }), 300);
    return () => clearTimeout(timer);
  // 글자를 적거나 다른 조건이 바뀔 때만 다시 기다린다. put은 렌더마다 새로 만들어지므로 뺀다.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [typed, params]);

  const query = new URLSearchParams(FILTERS.filter((k) => at(k)).map((k) => [k, k === "since" || k === "until" ? edge(at(k), k === "until") : at(k)])).toString();
  const found = useQuery({
    queryKey: ["research", pid, "found", query, all.map((r) => r.status).join()], enabled: !!query, placeholderData: keepPreviousData,
    queryFn: () => api.get<HistoryItem[]>(`/projects/${pid}/research?${query}`),
  });
  const rows = query ? found.data ?? [] : all;
  const picked = (params.get("pick") ?? "").split(",").filter((id) => all.some((r) => r.id === id)).slice(0, 2);
  const pick = (id: string, on: boolean) => put({ pick: (on ? [...picked, id].slice(-2) : picked.filter((x) => x !== id)).join(",") });
  const versions = [...new Map(all.filter((r) => r.sources.snapshot_id).map((r) => [r.sources.snapshot_id!, r.sources.seq])).entries()];
  const causes = [...new Set(all.flatMap((r) => Object.keys(r.failures?.causes ?? {})))].sort();
  const any = { value: "", label: t("replay.any") };
  const kept = params.toString();

  return (
    <Card className="replay-panel" title={t("research.history")} actions={!!query && !found.isPending && <span className="muted" role="status">{t("replay.found", { n: rows.length, total: all.length })}</span>}>
      {!all.length ? <p className="muted">{t("research.empty")}</p> : (
        <>
          <div className="replay-filters" role="search" aria-label={t("replay.filters")}>
            <TextField id="history-q" type="search" label={t("replay.q")} hint={t("replay.qHint")} maxLength={200} value={typed} onChange={(e) => setTyped(e.target.value)} />
            <SelectField id="history-status" label={t("replay.status")} value={at("status")} onChange={(e) => put({ status: e.target.value })} options={[any, ...STATUSES.map((s) => ({ value: s, label: t(`research.status.${s}`) }))]} />
            <SelectField id="history-snapshot" label={t("replay.sources")} value={at("snapshot")} onChange={(e) => put({ snapshot: e.target.value })} options={[any, ...versions.map(([id, seq]) => ({ value: id, label: seq === null ? id : `v${seq}` }))]} />
            <SelectField id="history-cause" label={t("replay.cause")} value={at("cause")} onChange={(e) => put({ cause: e.target.value })} options={[any, ...causes.map((c) => ({ value: c, label: causeText(t, c) }))]} />
            <TextField id="history-since" type="date" label={t("replay.since")} max={at("until") || undefined} value={at("since")} onChange={(e) => put({ since: e.target.value })} />
            <TextField id="history-until" type="date" label={t("replay.until")} min={at("since") || undefined} value={at("until")} onChange={(e) => put({ until: e.target.value })} />
          </div>
          {!!query && <Button size="sm" onClick={() => { setTyped(""); put(Object.fromEntries(FILTERS.map((k) => [k, ""]))); }}>{t("replay.clear")}</Button>}
          {found.isError && !!query && <Notice tone="err">{errorMessage(found.error)}</Notice>}
          {!!query && found.isPending && <Spinner />}
          {!!query && found.isSuccess && !rows.length && <p>{t("replay.none")}</p>}
          <p className="muted">{t("replay.pickHint")}</p>
          <ul className="replay-list">
            {rows.map((r) => {
              const s = r.sources;
              const name = title(r);
              const blocked = r.status !== "running" && r.blockers.length > 0;
              return (
                <li key={r.id} aria-current={r.id === selected ? "true" : undefined}>
                  <div className="replay-list__main">
                    <strong>{name}</strong> <Badge tone={tone[r.status]}>{t(`research.status.${r.status}`)}</Badge>{" "}
                    {s.deleted > 0 && <Badge tone="warn">{t("replay.deleted", { n: s.deleted })}</Badge>}
                    <div className="muted">{formatDateTime(r.created_at)} · {t(`research.source.${r.source}`)} · {s.missing || s.seq === null ? t("replay.sourceMissing") : t("replay.sourceLine", { seq: s.seq, n: s.total ?? "—" })}{r.failures && ` · ${t("replay.failures", r.failures as unknown as Record<string, number>)}`}</div>
                    {s.deleted > 0 && <div className="muted">{t("replay.deletedNames", { names: s.deleted_names.map((x) => x ?? t("replay.unnamed")).join(", ") })}</div>}
                    {blocked && <div className="muted">{t("replay.cannot", { why: reasons(t, r.blockers.map((code) => ({ code }))).join(" ") })}</div>}
                  </div>
                  <div className="replay-list__acts">
                    <Checkbox id={`pick-${r.id}`} label={t("replay.compare")} aria-label={t("replay.pick", { name: `${name} (${formatDateTime(r.created_at)})` })} checked={picked.includes(r.id)} onChange={(e) => pick(r.id, e.target.checked)} />
                    <Link className="btn btn--secondary btn--sm" to={{ pathname: `/projects/${pid}/research/${r.id}`, search: kept }} aria-label={`${t("replay.open")}: ${name} (${formatDateTime(r.created_at)})`}>{t("replay.open")}</Link>
                  </div>
                </li>
              );
            })}
          </ul>
          {picked.length === 2 && <Compare pid={pid} ids={picked} rows={all} title={title} close={() => put({ pick: "" })} />}
        </>
      )}
    </Card>
  );
}

function Compare({ pid, ids, rows, title, close }: { pid: string; ids: string[]; rows: HistoryItem[]; title: (r: HistoryItem) => string; close: () => void }) {
  const { t } = useI18n();
  const got = useQueries({ queries: ids.map((id) => ({ queryKey: ["research", pid, id, "replay", rows.find((r) => r.id === id)!.status], queryFn: () => api.get<Replay>(`/projects/${pid}/research/${id}/replay`) })) });
  const failed = got.find((x) => x.isError);
  if (failed) return <Notice tone="err">{errorMessage(failed.error)}</Notice>;
  const [a, b] = got.map((x) => x.data);
  if (!a || !b) return <Spinner />;
  const pair = [a, b];
  const none = t("replay.notRecorded");
  const scoreOf = (r: Replay, role: "baseline" | "candidate") => {
    const e = side(r, role);
    const name = r.primary_metric;
    const m = name ? e?.metrics?.[name] : undefined;
    return m ? `${name} ${t("replay.scoreCell", { value: metricValue(m), n: m.eligible ?? "—" })}` : none;
  };
  const count = (r: Replay, k: "worsened" | "improved") => (r.regressions ? `${r.regressions[k]} / ${r.regressions.compared}` : none);
  const lines: [string, (r: Replay, i: number) => string][] = [
    ["when", (r) => formatDateTime(r.created_at)],
    ["status", (r) => t(`research.status.${r.status}`)],
    ["sources", (r) => (r.sources.missing || r.sources.seq === null ? none : t("replay.sourceLine", { seq: r.sources.seq, n: r.sources.total ?? "—" }))],
    ["dataset", (r) => (r.dataset ? `${r.dataset.name} v${r.dataset.version}` : none)],
    ["baseline", (r) => scoreOf(r, "baseline")],
    ["candidate", (r) => scoreOf(r, "candidate")],
    ["improved", (r) => count(r, "improved")],
    ["regressed", (r) => count(r, "worsened")],
    ["cost", (r) => (r.cost.evaluations === null ? none : t("research.won", { n: formatNumber(r.cost.evaluations) }))],
    ["reproducible", (r) => (r.reproduce.possible ? t("replay.possible") : `${t("replay.impossible")}: ${reasons(t, r.reproduce.blockers).join(" ")}`)],
  ];
  return (
    <section aria-label={t("replay.compare")}>
      <div className="row"><h3 className="section-title">{t("replay.compare")}</h3><Button size="sm" onClick={close}>{t("replay.compareClose")}</Button></div>
      {!comparable(a, b) && <Notice tone="warn">{t("replay.compareDiffers")}</Notice>}
      <div className="table-scroll" role="region" aria-label={`${t("replay.compare")}: ${t("replay.item")}`} tabIndex={0}>
        <table className="table replay-table">
          <thead><tr><th scope="col">{t("replay.item")}</th>{pair.map((r, i) => <th key={r.id} scope="col">{i + 1}. {title(rows.find((x) => x.id === r.id)!)}</th>)}</tr></thead>
          <tbody>{lines.map(([k, cell]) => <tr key={k}><th scope="row">{t(`replay.${k}`)}</th>{pair.map((r, i) => <td key={r.id}>{cell(r, i)}</td>)}</tr>)}</tbody>
        </table>
      </div>
    </section>
  );
}
