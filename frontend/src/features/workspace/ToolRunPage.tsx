// 도구 실행 결과. 근거는 볼 때마다 원문에서 다시 읽어 맞춰 본다. 정답은 답한 문제만 서버가 돌려준다.
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type ToolEvidence, type ToolRunView } from "../../api/client";
import { Badge, Button, Card, Notice, Spinner, TextField } from "../../components/ui";
import { JOB_STATUS } from "../../components/status";
import { errorText, tx, txLang, useLang } from "../../i18n/tx";
import { adoptionReason, DecisionBadge } from "../adoption/Adoption";
import { HELD, STATE, TOOL } from "./labels";

const ACTIVE = ["queued", "running"];
const FILE: Record<string, [string, () => string][]> = {
  practice: [["questions", () => tx("문제지 내려받기")], ["answers", () => tx("정답지 내려받기")]],
  claims: [["report", () => tx("보고서 내려받기")]],
  needs: [["report", () => tx("보고서 내려받기")]],
  pipeline: [["report", () => tx("보고서 내려받기")], ["config", () => tx("설정 내려받기")]],
};
const OUTCOME: Record<string, () => string> = {
  right: () => tx("맞음"), mixed: () => tx("값 섞임"), wrong: () => tx("틀림"), held: () => tx("보류"), unsupported: () => tx("근거 없는 답"),
  refused: () => tx("답 없음을 맞게 알림"), answered: () => tx("답함"), failed: () => tx("실패"),
};

function State({ id }: { id: string }) {
  return <Badge tone={STATE[id]?.tone}>{STATE[id]?.label() ?? id}</Badge>;
}

function Evidence({ pid, rows }: { pid: string; rows: ToolEvidence[] }) {
  return <>{rows.map((e) => (
    <blockquote key={`${e.revision_id}-${e.char_start}`} className="quote-card">
      {e.verified ? <p className="quote-card__text">{e.quote}</p> : <p><State id="UNKNOWN" /> {tx("원문과 맞지 않아 보여 주지 않아요.")}</p>}
      <p className="muted"><Link to={`/projects/${pid}/sources/${e.document_id}/review`}>{e.name ?? "—"}</Link>{e.page ? ` · ${tx("{0}쪽", e.page)}` : ""}</p>
    </blockquote>
  ))}</>;
}

export function ToolRunPage() {
  useLang();
  const { pid = "", rid = "" } = useParams();
  const url = `/projects/${pid}/tool-runs/${rid}`;
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["tool-run", pid, rid], queryFn: () => api.get<ToolRunView>(url), refetchInterval: (x) => (ACTIVE.includes(x.state.data?.status ?? "") ? 1000 : false) });
  const cancel = useMutation({ mutationFn: () => api.post(`/jobs/${q.data!.job_id}:cancel`), onSuccess: () => q.refetch() });
  if (q.isLoading) return <div className="page"><Spinner /></div>;
  if (q.isError) return <div className="page"><Notice tone="err">{errorMessage(q.error)}</Notice></div>;
  const r = q.data!;
  const finished = r.status === "succeeded" || r.status === "partial";
  return (
    <div className="page workspace">
      <p className="muted"><Link to={`/projects/${pid}/tools`}>{tx("작업 도구")}</Link></p>
      <header className="page__head">
        <div><h1 className="page__title">{TOOL[r.tool_id]?.name() ?? r.tool_id}</h1>
          <p className="page__sub">{tx("이 컴퓨터에서 실행 · 외부 호출 {0}회 · 비용 {1}원", r.external_calls, r.cost)}</p></div>
        <span role="status"><Badge tone={JOB_STATUS[r.status].tone}>{r.status === "partial" ? tx("완료 · 확인할 것 있음") : JOB_STATUS[r.status].label}</Badge></span>
      </header>
      {ACTIVE.includes(r.status) && <Notice tone="progress">{tx("자료를 읽고 있어요. 화면을 닫아도 계속돼요.")} <Button size="sm" disabled={cancel.isPending} onClick={() => cancel.mutate()}>{tx("멈추기")}</Button></Notice>}
      {!finished && !ACTIVE.includes(r.status) && <Notice tone="err">{r.error ? errorText(r.error) : tx("끝까지 실행하지 못했어요. 결과로 남긴 것은 없어요.")} <Link to={`/projects/${pid}/tools#${r.tool_id}`}>{tx("다시 시작하기")}</Link></Notice>}
      {finished && r.stale && <Notice tone="warn">{tx("이 결과를 만든 뒤에 자료가 바뀌었어요. 새 자료는 들어 있지 않아요.")} <Link to={`/projects/${pid}/tools#${r.tool_id}`}>{tx("다시 시작하기")}</Link></Notice>}
      {finished && <>
        {r.tool_id === "practice" && <Practice pid={pid} run={r} onChange={(v) => { qc.setQueryData(["tool-run", pid, rid], v); }} />}
        {r.tool_id === "claims" && <Claims pid={pid} run={r} />}
        {r.tool_id === "needs" && <Needs pid={pid} run={r} />}
        {r.tool_id === "pipeline" && <Pipeline pid={pid} run={r} />}
        {r.held.length > 0 && <Card title={tx("근거가 없거나 더 봐야 하는 것")}>
          <ul className="stack">{r.held.map((h, i) => <li key={i}><State id={h.status} /> {h.item && h.item !== "reproduction" && <strong>{h.item}</strong>} {HELD[h.reason_code]?.() ?? tx("자동 확인에서 걸려 문제로 내지 않았어요.")}</li>)}</ul>
        </Card>}
        <div className="row wrap">{FILE[r.tool_id]!.map(([kind, label]) => <a key={kind} className="btn btn--secondary btn--md" href={`/api/v1${url}/file?kind=${kind}&lang=${txLang()}`} download>{label()}</a>)}</div>
      </>}
    </div>
  );
}

function Practice({ pid, run, onChange }: { pid: string; run: ToolRunView; onChange: (v: ToolRunView) => void }) {
  const [onlyWrong, setOnlyWrong] = useState(false);
  const items = run.result.items ?? [];
  const solved = run.solved ?? {};
  const wrong = run.wrong ?? [];
  const shown = onlyWrong ? items.filter((x) => wrong.includes(x.id)) : items;
  return <>
    <p aria-live="polite">{tx("{0}문제 중 {1}문제 풂 · 맞음 {2} · 다시 볼 문제 {3}", items.length, Object.keys(solved).length, Object.keys(solved).length - wrong.length, wrong.length)}</p>
    {(wrong.length > 0 || onlyWrong) && <div className="row"><Button size="sm" aria-pressed={onlyWrong} onClick={() => setOnlyWrong(!onlyWrong)}>{onlyWrong ? tx("모든 문제 보기") : tx("틀린 문제만 다시 풀기")}</Button></div>}
    {onlyWrong && shown.length === 0 && <Notice tone="ok">{tx("틀린 문제를 모두 다시 풀었어요.")}</Notice>}
    {shown.map((x) => <PracticeItem key={`${x.id}-${onlyWrong}`} retry={onlyWrong} pid={pid} run={run} number={items.indexOf(x) + 1} id={x.id} question={x.question ?? ""} onChange={onChange} />)}
  </>;
}

function PracticeItem({ retry, pid, run, number, id, question, onChange }: { retry: boolean; pid: string; run: ToolRunView; number: number; id: string; question: string; onChange: (v: ToolRunView) => void }) {
  const [text, setText] = useState("");
  const last = run.solved?.[id];
  const [before] = useState(retry ? last?.tries ?? 0 : 0); // 다시 풀 때는 지난 정답을 접어 둔다
  const result = last && <div className="stack">
    <p>{last.grade === "right" ? <Badge tone="ok">{tx("맞음")}</Badge> : last.grade === "NEEDS_REVIEW" ? <State id="NEEDS_REVIEW" /> : <Badge tone="err">{last.grade === "mixed" ? tx("값 섞임") : tx("틀림")}</Badge>} {last.response && tx("내 답: {0}", last.response)}</p>
    <p>{tx("정답")}: <strong>{last.answer}</strong></p>
    <Evidence pid={pid} rows={last.evidence} />
  </div>;
  const submit = useMutation({ mutationFn: (response: string) => api.post<ToolRunView>(`/projects/${pid}/tool-runs/${run.id}/attempts`, { item: id, response }), onSuccess: (v) => { setText(""); onChange(v); } });
  return (
    <Card title={`${number}. ${question}`}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); if (text.trim() && !submit.isPending) submit.mutate(text); }}>
        <TextField id={`answer-${id}`} label={tx("{0}번 답", number)} value={text} maxLength={500} onChange={(e) => setText(e.target.value)} />
        <div className="row wrap"><Button type="submit" variant="primary" disabled={!text.trim() || submit.isPending}>{tx("채점하기")}</Button>
          {!last && <Button variant="ghost" disabled={submit.isPending} onClick={() => submit.mutate("")}>{tx("모르겠어요 · 정답 보기")}</Button>}</div>
        {submit.isError && <Notice tone="err">{errorMessage(submit.error)}</Notice>}
      </form>
      {last && (last.tries > before ? <div role="status">{result}</div> : <details><summary>{tx("지난 답과 정답 보기")}</summary>{result}</details>)}
    </Card>
  );
}

function Claims({ pid, run }: { pid: string; run: ToolRunView }) {
  return <>
    {run.result.auto && <Notice>{tx("주장을 적지 않아 자료에서 자주 나오는 내용을 골랐어요.")}</Notice>}
    {(run.result.items ?? []).map((x) => (
      <Card key={x.id} title={x.claim} actions={<State id={x.status!} />}>
        <div className="stack">
          {x.documents!.map((d) => <div key={d.document_id}><p><State id={d.status} /></p><Evidence pid={pid} rows={d.evidence} /></div>)}
          {!!x.missing?.length && <p className="muted">{tx("이 주장을 다루지 않은 자료: {0}", x.missing.join(", "))}</p>}
        </div>
      </Card>
    ))}
  </>;
}

function Needs({ pid, run }: { pid: string; run: ToolRunView }) {
  const items = run.result.items ?? [];
  const quote = (id: string) => items.find((x) => x.id === id)?.evidence?.[0]?.quote ?? id;
  const hypotheses = run.result.hypotheses ?? [];
  return <>
    {([["problem", tx("사용자 문제")], ["requirement", tx("요구사항")]] as const).map(([kind, title]) => {
      const rows = items.filter((x) => x.kind === kind);
      return rows.length > 0 && <Card key={kind} title={title}><div className="stack">{rows.map((x) => <div key={x.id}><p className="mono">{x.id}</p><Evidence pid={pid} rows={x.evidence!} /></div>)}</div></Card>;
    })}
    {hypotheses.length > 0 && <Card title={tx("확인하지 않은 추론")}>
      <p className="muted">{tx("같은 낱말이 나와 이어 본 것이에요. 자료에 적힌 사실이 아니니 직접 확인하세요.")}</p>
      <ul className="stack">{hypotheses.map((h) => <li key={h.id}><State id={h.status} /> {tx("‘{0}’을 들어주면 ‘{1}’이 줄어들 수 있어요.", quote(h.requirement), quote(h.problem))}</li>)}</ul>
    </Card>}
  </>;
}

function Pipeline({ pid, run }: { pid: string; run: ToolRunView }) {
  const { reproduction: p, measured, candidates = [], config } = run.result;
  if (!p || !config) return null;
  return <>
    <Card emphasis title={p.same === null ? tx("다시 잰 결과를 비교하지 못했어요") : p.same ? tx("같은 조건으로 다시 재니 결과가 같았어요") : tx("다시 재니 {0}문항의 결과가 달랐어요", p.changed_cases.length)}>
      <p>v{config.seq} · {tx("{0}문항", p.cases)}</p>
      {measured && <p>{Object.entries(measured).map(([k, n]) => `${OUTCOME[k]?.() ?? k} ${n}`).join(" · ")}</p>}
      <div className="row wrap"><Link to={`/projects/${pid}/evaluations/${p.original}`}>{tx("기준 평가 보기")}</Link><Link to={`/projects/${pid}/evaluations/${p.again}`}>{tx("다시 잰 평가 보기")}</Link></div>
      <details><summary>{tx("자세한 근거")}</summary><p className="mono">{config.config_hash}</p>{p.result_sha256?.map((h, i) => <p key={i} className="mono">{h}</p>)}</details>
    </Card>
    {candidates.length > 0 && <Card title={tx("다른 버전과 비교")}><ul className="stack">{candidates.map((c) => (
      <li key={c.version_id}><strong>v{c.seq}</strong> <DecisionBadge decision={c.decision} /> {[...new Map(c.reasons.map((r) => [r.code, r])).values()].map(adoptionReason).join(" · ")}</li>))}</ul></Card>}
  </>;
}
