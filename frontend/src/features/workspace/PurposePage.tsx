// 목적 대화(P4-05): 하나씩 묻고, 모르는 것은 모른다고 둔다. 답은 서버에 저장해 새로고침해도 이어진다.
// 구성은 여기서 만들지 않고 기존 자동 구성에 넘긴다. 설명 깊이를 바꿔도 안전 규칙은 같다.
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, errorMessage, type PurposeView } from "../../api/client";
import { Badge, Button, Card, Checkbox, Notice, Spinner, TextField } from "../../components/ui";
import { architectureName, routeReason } from "../routing/RouteCard";
import { tx, useLang } from "../../i18n/tx";
import { MISSING, ROLE, TOOL } from "./labels";
import { Opportunities } from "./Opportunities";

const GOAL: Record<string, () => string> = {
  ask: () => tx("자료에서 답 찾기"), practice: () => tx("문제 풀며 복습하기"), compare: () => tx("여러 자료 비교하기"), build: () => tx("RAG를 만들고 평가하기"),
  plan: () => tx("문제와 요구사항 정리하기"), numbers: () => tx("표의 숫자 계산하기"), changes: () => tx("바뀐 내용 확인하기"),
};
const STEP: Record<string, { ask: () => string; why: () => string; options?: Record<string, () => string> }> = {
  target: { ask: () => tx("어디에 만들까요?"), why: () => tx("새 프로젝트를 고르면 지금 자료와 구성은 그대로 남아요."), options: { current: () => tx("이 프로젝트를 고칠게요"), new: () => tx("새 프로젝트로 만들게요") } },
  purpose: { ask: () => tx("무엇을 하려고 하나요?"), why: () => tx("하고 싶은 일을 평소 말로 적으면 돼요.") },
  role: { ask: () => tx("어떤 일을 하시나요?"), why: () => tx("추천하는 도구의 순서만 달라져요. 쓸 수 있는 기능과 안전 규칙은 모두 같아요."), options: ROLE },
  goals: { ask: () => tx("이루고 싶은 일을 모두 고르세요"), why: () => tx("여러 개를 골라도 돼요."), options: GOAL },
  personal: { ask: () => tx("자료에 개인정보가 있나요?"), why: () => tx("모르면 건너뛰세요. 답과 상관없이 외부로 보내기 전에는 자료를 다시 확인해요."), options: { yes: () => tx("있어요"), no: () => tx("없어요") } },
  external: { ask: () => tx("자료를 외부 서비스로 보내도 되나요?"), why: () => tx("‘물어보고 정할게요’를 골라도 지금 허락한 것은 아니에요. 보낼 때마다 다시 물어요."), options: { never: () => tx("보내지 않을게요"), ask: () => tx("물어보고 정할게요") } },
  budget: { ask: () => tx("돈을 써도 되나요?"), why: () => tx("‘물어보고 정할게요’를 골라도 비용 한도와 실행 전 확인은 그대로예요."), options: { free: () => tx("무료로만 쓸게요"), ask: () => tx("물어보고 정할게요") } },
  expertise: { ask: () => tx("설명은 어떻게 볼까요?"), why: () => tx("설명의 자세함만 달라져요."), options: { simple: () => tx("쉽게"), detailed: () => tx("자세히") } },
};
const LABEL: Record<string, () => string> = {
  target: () => tx("만들 곳"), purpose: () => tx("하려는 일"), role: () => tx("역할"), goals: () => tx("목표"), personal: () => tx("개인정보"),
  external: () => tx("외부 전송"), budget: () => tx("비용"), expertise: () => tx("설명"),
};
const CANNOT: Record<string, () => string> = {
  AGENT: () => tx("스스로 판단해 일을 처리하는 에이전트는 없어요. 자료에서 찾아 답하고 정리하는 일까지 해요."),
  AGENTIC: () => tx("스스로 판단해 일을 처리하는 에이전트는 없어요. 자료에서 찾아 답하고 정리하는 일까지 해요."),
  SEND: () => tx("메일이나 메시지를 대신 보내지 않아요. 결과를 내려받아 직접 보내세요."),
  LIVE_WEB: () => tx("질문할 때 인터넷을 검색하지 않아요. 필요한 쪽은 자료로 먼저 가져오세요."),
  MAKE_MEDIA: () => tx("그림이나 영상, 음성을 만들지 않아요."),
};
const BASIS: Record<string, (n: number) => string> = {
  rule: () => tx("아직 평가하지 않았어요. 자료의 모양과 답을 보고 규칙으로 고른 출발점이에요."),
  compared: (n) => tx("자동으로 만든 초안 문항 {0}개로 비교한 참고값이에요. 품질을 확정한 것은 아니에요.", n),
  confirmed: (n) => tx("지금 구성은 최종 시험 문항 {0}개로 평가했어요.", n),
};

export function PurposePage() {
  useLang();
  const { pid = "" } = useParams();
  const base = `/projects/${pid}`;
  const qc = useQueryClient();
  const key = ["purpose", pid];
  const q = useQuery({ queryKey: key, queryFn: () => api.get<PurposeView>(`${base}/purpose`), refetchOnMount: "always" });
  const [editing, setEditing] = useState<string | null>(null);
  const [name, setName] = useState("");
  const send = useMutation({
    mutationFn: ({ op, body }: { op: string; body: Record<string, unknown> }) => api.post<PurposeView>(`${base}/purpose${op}`, { revision: q.data!.revision, ...body }),
    onSuccess: (v) => { setEditing(null); qc.setQueryData(key, v); void qc.invalidateQueries({ queryKey: ["projects"] }); },
    // 다른 창에서 먼저 고쳤으면 최신 답을 불러와 이어 간다
    onError: (e) => { if (e instanceof ApiError && e.body.code === "PURPOSE_CHANGED") void q.refetch(); },
  });
  if (q.isLoading) return <div className="page"><Spinner /></div>;
  if (q.isError) return <div className="page"><Notice tone="err">{errorMessage(q.error)} <Button size="sm" onClick={() => void q.refetch()}>{tx("다시 확인")}</Button></Notice></div>;
  const v = q.data!;
  const value = (id: string) => v.steps.find((s) => s.id === id)!.value;
  const current = v.status === "cancelled" ? null : editing ?? (v.status === "completed" ? null : v.next);
  const detailed = value("expertise") === "detailed";
  const isNew = value("target") === "new";
  const done = v.steps.filter((s) => s.state !== "open").length;
  const show = (id: string, x: string | string[]) => x === "UNKNOWN" ? tx("모름") : Array.isArray(x) ? x.map((g) => GOAL[g]?.() ?? g).join(", ") : STEP[id]!.options?.[x]?.() ?? x;

  return (
    <div className="page workspace">
      <header className="page__head">
        <div>
          <h1 className="page__title">{tx("목적 정하기")}</h1>
          <p className="page__sub">{tx("몇 가지만 답하면 맞는 구성과 도구를 추천해요. 모르는 것은 건너뛰어도 돼요.")}</p>
        </div>
        <Link to={`${base}/tools`}>{tx("작업 도구 보기")}</Link>
      </header>
      {send.isError && <Notice tone="err">{errorMessage(send.error)}</Notice>}
      {v.status === "cancelled" && <Notice tone="warn">{tx("멈춘 대화예요. 답은 남아 있어요.")} <Button size="sm" disabled={send.isPending} onClick={() => send.mutate({ op: ":resume", body: {} })}>{tx("이어서 하기")}</Button></Notice>}
      {v.status === "completed" && v.result && (
        <Notice tone="ok">
          {v.result.project_id !== pid ? <>{tx("새 프로젝트를 만들었어요. 이 프로젝트는 그대로예요.")} <Link to={`/projects/${v.result.project_id}/sources`}>{tx("새 프로젝트에 자료 넣기")}</Link></>
            : v.result.job_id ? <>{tx("답을 저장하고 자동 구성을 시작했어요.")} <Link to={`${base}/auto`}>{tx("진행 상황 보기")}</Link></>
              : <>{tx("답을 저장했어요. 구성은 바꾸지 않았어요.")}</>}
        </Notice>
      )}
      {current && <Question key={`${current}-${v.revision}`} id={current} view={v} busy={send.isPending} position={v.steps.findIndex((s) => s.id === current) + 1}
        onAnswer={(x) => send.mutate({ op: "", body: { answers: { [current]: x } } })} onSkip={() => send.mutate({ op: "", body: { skip: [current] } })}
        onClose={editing ? () => setEditing(null) : undefined} />}

      <Card title={tx("지금까지의 답")} actions={<span className="muted">{done}/{v.steps.length}</span>}>
        <ul className="stack">
          {v.steps.map((s) => (
            <li key={s.id} className="row wrap">
              <strong>{LABEL[s.id]!()}</strong>
              <span>{show(s.id, s.value)}</span>
              {s.state === "skipped" && <Badge>{tx("건너뜀")}</Badge>}
              {v.status !== "cancelled" && s.id !== current && <Button size="sm" variant="ghost" aria-label={tx("{0} 고치기", LABEL[s.id]!())} onClick={() => setEditing(s.id)}>{tx("고치기")}</Button>}
            </li>
          ))}
        </ul>
        {v.status === "open" && <Button size="sm" variant="ghost" disabled={send.isPending} onClick={() => send.mutate({ op: ":cancel", body: {} })}>{tx("대화 멈추기")}</Button>}
      </Card>

      <Advice pid={pid} view={v} detailed={detailed} />

      {v.status === "open" && (
        <Card title={tx("이대로 시작할까요?")}>
          <div className="stack">
            {v.unknown.length > 0 && <p>{tx("모르는 채로 두는 것: {0}. 짐작해서 채우지 않아요.", v.unknown.map((x) => LABEL[x]!()).join(", "))}</p>}
            {isNew ? <TextField id="purpose-name" label={tx("새 프로젝트 이름 (선택)")} value={name} maxLength={60} onChange={(e) => setName(e.target.value)} />
              : v.advice.keeps_existing && <Notice>{tx("지금 구성은 바꾸지 않아요. 결과는 적용하지 않은 새 버전으로 남겨요.")}</Notice>}
            {!isNew && v.advice.documents === 0 && <Notice tone="warn">{tx("읽을 수 있는 자료가 없어요.")} <Link to={`${base}/sources`}>{tx("자료로 가기")}</Link></Notice>}
            <p className="muted">{tx("이 컴퓨터에서만 실행해요. 비용은 0원이고 외부로 보내지 않아요.")}</p>
            <div className="row wrap">
              {isNew ? <Button variant="primary" disabled={send.isPending} onClick={() => send.mutate({ op: ":complete", body: { name: name.trim() || null } })}>{tx("새 프로젝트 만들기")}</Button> : <>
                <Button variant="primary" disabled={send.isPending || v.advice.documents === 0} onClick={() => send.mutate({ op: ":complete", body: { build: true } })}>{tx("이 답으로 자동 구성 시작")}</Button>
                <Button disabled={send.isPending} onClick={() => send.mutate({ op: ":complete", body: {} })}>{tx("답만 저장")}</Button>
              </>}
            </div>
          </div>
        </Card>
      )}
    </div>
  );
}

function Question({ id, view, busy, position, onAnswer, onSkip, onClose }: { id: string; view: PurposeView; busy: boolean; position: number; onAnswer: (v: unknown) => void; onSkip: () => void; onClose?: () => void }) {
  const step = STEP[id]!;
  const saved = view.steps.find((s) => s.id === id)!.value;
  const [text, setText] = useState(id === "purpose" && saved !== "UNKNOWN" ? String(saved) : "");
  const [picked, setPicked] = useState<string[]>(Array.isArray(saved) ? saved : []);
  const hints = id === "role" ? view.suggested.role : id === "goals" ? view.suggested.goals : [];
  return (
    <Card emphasis title={step.ask()} actions={<span className="muted">{tx("질문 {0}/{1}", position, view.steps.length)}</span>}>
      <div className="stack">
        <p className="muted">{step.why()}</p>
        {hints.length > 0 && <p>{tx("적은 글을 보면 이쪽 같아요: {0}. 맞는지 직접 골라 주세요.", hints.map((x) => step.options![x]?.() ?? x).join(", "))}</p>}
        {id === "purpose" && <div className="field"><label className="field__label" htmlFor="purpose-text">{tx("하려는 일")}</label>
          <textarea id="purpose-text" className="input" rows={3} maxLength={2000} value={text} onChange={(e) => setText(e.target.value)} placeholder={tx("예: 강의 자료로 시험 공부를 하고 싶어요")} /></div>}
        {id === "goals" && <fieldset className="stack"><legend className="sr-only">{step.ask()}</legend>{Object.entries(GOAL).map(([g, label]) => (
          <Checkbox key={g} id={`goal-${g}`} label={label()} checked={picked.includes(g)} onChange={(e) => setPicked(e.target.checked ? [...picked, g] : picked.filter((x) => x !== g))} />))}</fieldset>}
        {id === "goals" && <Opportunities view={view.discovered} labels={GOAL} picked={picked} busy={busy} onToggle={(g) => setPicked(picked.includes(g) ? picked.filter((x) => x !== g) : [...picked, g])} />}
        <div className="row wrap">
          {id === "purpose" && <Button variant="primary" disabled={busy || !text.trim()} onClick={() => onAnswer(text)}>{tx("다음")}</Button>}
          {id === "goals" && <Button variant="primary" disabled={busy || picked.length === 0} onClick={() => onAnswer(picked)}>{tx("다음")}</Button>}
          {step.options && id !== "goals" && Object.entries(step.options).map(([x, label]) => <Button key={x} disabled={busy} aria-pressed={saved === x} onClick={() => onAnswer(x)}>{label()}</Button>)}
          <Button variant="ghost" disabled={busy} onClick={onSkip}>{tx("모르겠어요 · 건너뛰기")}</Button>
          {onClose && <Button variant="ghost" onClick={onClose}>{tx("닫기")}</Button>}
        </div>
      </div>
    </Card>
  );
}

function Advice({ pid, view, detailed }: { pid: string; view: PurposeView; detailed: boolean }) {
  const a = view.advice;
  const known = a.architecture !== "UNKNOWN";
  const asked = a.unsupported.filter((x) => x.requested);
  const rest = a.unsupported.filter((x) => !x.requested);
  return (
    <Card title={tx("추천")}>
      <div className="stack">
        {known ? <><p><strong>{a.approach === "rag" ? architectureName(a.architecture) : a.approach === "sheet" ? tx("표에서 바로 계산하기") : tx("자료를 직접 읽기")}</strong></p>
          <p>{a.reasons.map(routeReason).join(" ")}</p></>
          : <p>{tx("아직 추천할 수 없어요. 자료를 넣고 준비가 끝나면 알려 드려요.")} <Link to={`/projects/${pid}/sources`}>{tx("자료로 가기")}</Link></p>}
        {a.before.map((r) => <Notice key={r.code} tone="warn">{routeReason(r)}</Notice>)}
        {known && <p className="muted">{BASIS[a.basis.kind]?.(a.basis.cases)}</p>}
        {asked.map((x) => <Notice key={x.id} tone="warn">{CANNOT[x.id]?.() ?? x.id}</Notice>)}
        {a.tools.length > 0 && <div><h3 className="section-title">{tx("맞는 도구")}</h3><ul className="stack">{a.tools.map((t) => (
          <li key={t.id}><Link to={`/projects/${pid}/tools#${t.id}`}>{TOOL[t.id]!.name()}</Link> {t.missing.map((m) => MISSING[m]?.text()).join(" ")}</li>))}</ul></div>}
        <details open={detailed}>
          <summary>{tx("자세한 근거")}</summary>
          <p className="mono">{a.architecture} · {a.basis.kind} · {a.reasons.map((r) => r.code).join(", ")}</p>
          {rest.map((x) => <p key={x.id}>{CANNOT[x.id]?.() ?? x.id}</p>)}
        </details>
      </div>
    </Card>
  );
}
