// 작업 도구(P4-06): 역할과 상관없이 모두 쓸 수 있다. 이 컴퓨터에서만 실행하고, 근거 없는 것은 결과와 따로 보인다.
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, errorMessage, type PurposeView, type ToolInfo, type ToolRunSummary } from "../../api/client";
import { Badge, Button, Card, Notice, Spinner, TextField } from "../../components/ui";
import { JOB_STATUS, formatTime } from "../../components/status";
import { tx, useLang } from "../../i18n/tx";
import { MISSING, ROLE, TOOL } from "./labels";

export function ToolsPage() {
  useLang();
  const { pid = "" } = useParams();
  const base = `/projects/${pid}`;
  const list = useQuery({ queryKey: ["tools", pid], queryFn: () => api.get<ToolInfo[]>(`${base}/tools`), refetchOnMount: "always" });
  const purpose = useQuery({ queryKey: ["purpose", pid], queryFn: () => api.get<PurposeView>(`${base}/purpose`) });
  const runs = useQuery({ queryKey: ["tool-runs", pid], queryFn: () => api.get<ToolRunSummary[]>(`${base}/tool-runs`), refetchOnMount: "always" });
  const picked = purpose.data?.advice.tools.map((t) => t.id) ?? [];
  const rank = (id: string) => (picked.includes(id) ? picked.indexOf(id) : picked.length);
  return (
    <div className="page workspace">
      <header className="page__head">
        <div>
          <h1 className="page__title">{tx("작업 도구")}</h1>
          <p className="page__sub">{tx("자료에 적힌 문장과 실제 평가 기록만 써요. 외부로 보내지 않고 비용도 들지 않아요.")}</p>
        </div>
        <Link to={`${base}/purpose`}>{tx("목적 정하기")}</Link>
      </header>
      {list.isLoading && <Spinner />}
      {list.isError && <Notice tone="err">{errorMessage(list.error)} <Button size="sm" onClick={() => void list.refetch()}>{tx("다시 확인")}</Button></Notice>}
      {[...(list.data ?? [])].sort((a, b) => rank(a.id) - rank(b.id)).map((t) => <Tool key={t.id} pid={pid} tool={t} suggested={picked.includes(t.id)} />)}
      {!!runs.data?.length && (
        <Card title={tx("지난 결과")}>
          <ul className="stack">{runs.data.map((r) => (
            <li key={r.id} className="row wrap"><Link to={`${base}/tools/${r.id}`}>{TOOL[r.tool_id]?.name() ?? r.tool_id}</Link>
              <Badge tone={JOB_STATUS[r.status].tone}>{JOB_STATUS[r.status].label}</Badge><time className="muted" dateTime={r.created_at}>{formatTime(r.created_at)}</time></li>
          ))}</ul>
        </Card>
      )}
    </div>
  );
}

function Tool({ pid, tool, suggested }: { pid: string; tool: ToolInfo; suggested: boolean }) {
  const nav = useNavigate();
  const [count, setCount] = useState("10");
  const [claims, setClaims] = useState("");
  const lines = claims.split("\n").map((x) => x.trim()).filter(Boolean);
  const body = tool.id === "practice" ? { count: Number(count) } : tool.id === "claims" ? { claims: lines } : {};
  const valid = tool.id === "practice" ? Number.isInteger(Number(count)) && Number(count) >= 1 && Number(count) <= 30 : lines.length <= 20 && lines.every((x) => x.length <= 500);
  const run = useMutation({ mutationFn: () => api.post<ToolRunSummary>(`/projects/${pid}/tools/${tool.id}:run`, body), onSuccess: (r) => nav(`/projects/${pid}/tools/${r.id}`) });
  const label = TOOL[tool.id]!;
  return (
    <div id={tool.id}><Card title={label.name()} actions={suggested ? <Badge tone="ok">{tx("추천")}</Badge> : undefined}>
      <div className="stack">
        <p>{label.what()}</p>
        <p className="muted">{tx("많이 쓰는 분: {0}", tool.roles.map((r) => ROLE[r]?.() ?? r).join(", "))}</p>
        {tool.id === "practice" && <TextField id="practice-count" label={tx("문제 수")} type="number" min="1" max="30" value={count} onChange={(e) => setCount(e.target.value)} error={valid ? null : tx("1에서 30 사이로 적으세요")} />}
        {tool.id === "claims" && <div className="field"><label className="field__label" htmlFor="claims-text">{tx("확인할 주장 (한 줄에 하나, 최대 20개)")}</label>
          <textarea id="claims-text" className="input" rows={4} value={claims} onChange={(e) => setClaims(e.target.value)} aria-describedby="claims-hint" />
          <p id="claims-hint" className="field__hint">{tx("비워 두면 여러 자료에 함께 나오는 내용을 골라 비교해요.")}</p>
          {!valid && <p className="field__error" role="alert">{tx("주장은 20개까지, 하나에 500자까지예요")}</p>}</div>}
        {tool.missing.map((m) => <Notice key={m} tone="warn">{MISSING[m]?.text() ?? m} {MISSING[m] && <Link to={`/projects/${pid}/${MISSING[m].to}`}>{MISSING[m].link()}</Link>}</Notice>)}
        {run.isError && <Notice tone="err">{errorMessage(run.error)}</Notice>}
        <div className="row"><Button variant={suggested ? "primary" : "secondary"} disabled={!tool.ready || !valid || run.isPending} onClick={() => run.mutate()}>{run.isPending ? tx("시작하는 중…") : tx("{0} 시작", label.name())}</Button></div>
      </div>
    </Card></div>
  );
}
