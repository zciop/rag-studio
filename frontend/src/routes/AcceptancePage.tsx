// 인수 검증(v6): 코드 구현과 인수 통과를 나눠 본다. 사람 평가(프로토콜·응답·닫기·분석), 외부 연결 상태, 측정 묶음.
// 실제 사람이 응답하고 소유자가 확인해 닫은 평가, 실제 외부 기록만 인수 근거다. 모의·예행 결과는 근거로 표시하지 않는다.
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage } from "../api/client";
import { Badge, Button, Card, Checkbox, EmptyState, Notice, Segmented, SelectField, Spinner, TextField, type Tone } from "../components/ui";
import { tx, useLang } from "../i18n/tx";

export interface KitNeed { id: string; label: string }
export interface Kit { feature: string; title: string; kind: string; criterion: string; min_records: number; threshold_source: "default" | "spec"; needs: KitNeed[] }
export interface Protocol { kit: string; kind: string; criterion: string; min_records: number; instructions: string; fields: Record<string, string>; raters: string[]; blinded: string[] }
export interface StudyItem { item_id: string; prompt: string; condition?: string; choices?: string[] }
export interface Study { id: string; kit: string; title: string; status: "open" | "closed"; real_people: boolean; protocol: Protocol; items: StudyItem[]; participants: number; responses: number }
export interface StudyRow { id: string; kit: string; title: string; status: "open" | "closed"; real_people: boolean }
export interface KitResult { verdict: "PASS" | "FAIL" | "NOT_EVIDENCE" | "TOO_FEW"; n: number; metrics: Record<string, unknown> }
export interface StudyAnalysis { study: Study; result: KitResult; payload: { source: string }; note: string | null }
interface HostState { host: string; label: string; state: "FOUND" | "NOT_INSTALLED"; version: string | null; host_kind?: string }
interface ProviderState { id: string; kind: string; paid: boolean; enabled: boolean; key_env: string | null; state: "LOCAL" | "KEY_READY" | "KEY_MISSING" }
interface Integrations { hosts: HostState[]; deep_agents: { state: "FOUND" | "NOT_INSTALLED" }; providers: ProviderState[] }
interface ProviderTest { state: string; message?: string; models: string[] }

/** 사람 참여로 재는 기능(서버 human_studies.STUDY_KIND와 같은 목록). */
export const STUDY_FEATURES = ["A02", "A04", "A06", "A08", "B06", "B07", "C01", "C10", "D10", "E01", "E02", "E03", "E05", "E06", "E07", "E08", "E09", "F01", "F16"];
/** 한 줄에 문항 하나로 만들 수 있는 종류(조건·정답·도구 판정 같은 칸이 필요 없음). */
const SIMPLE_KINDS = ["task_safety", "double_scoring", "time_error", "self_report"];

export const VERDICT: Record<KitResult["verdict"], { tone: Tone; label: () => string }> = {
  PASS: { tone: "ok", label: () => tx("인수 통과") },
  FAIL: { tone: "err", label: () => tx("기준 미달") },
  NOT_EVIDENCE: { tone: "warn", label: () => tx("예행 결과(근거 아님)") },
  TOO_FEW: { tone: "neutral", label: () => tx("응답 부족") },
};
const LEVELS = [
  { value: "beginner", label: () => tx("입문") },
  { value: "intermediate", label: () => tx("중급") },
  { value: "expert", label: () => tx("전문가") },
];

type Tab = "studies" | "integrations" | "kits";

export function AcceptancePage() {
  useLang();
  const { pid = "", sid } = useParams();
  const [tab, setTab] = useState<Tab>("studies");
  return (
    <div className="page">
      <header className="page__head">
        <div>
          <h1 className="page__title">{tx("인수 검증")}</h1>
          <p className="page__sub">{tx("코드 구현과 인수 통과를 따로 봐요. 실제 사람 응답과 실제 외부 기록만 인수 근거로 세요.")}</p>
        </div>
      </header>
      {sid ? <StudyDetail pid={pid} sid={sid} /> : (
        <div className="stack">
          <Segmented<Tab> label={tx("인수 검증 영역")} value={tab} onChange={setTab} options={[
            { value: "studies", label: tx("사람 평가") },
            { value: "integrations", label: tx("외부 연결") },
            { value: "kits", label: tx("측정 묶음") },
          ]} />
          {tab === "studies" && <Studies pid={pid} />}
          {tab === "integrations" && <IntegrationStatus />}
          {tab === "kits" && <Kits />}
        </div>
      )}
    </div>
  );
}

function Studies({ pid }: { pid: string }) {
  const q = useQuery({ queryKey: ["human-studies", pid], queryFn: () => api.get<StudyRow[]>(`/projects/${pid}/human-studies`) });
  const [adding, setAdding] = useState(false);
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)}</Notice>;
  if (!q.data) return <Spinner />;
  return (
    <div className="stack">
      {adding ? <NewStudy pid={pid} onClose={() => setAdding(false)} /> : <div className="row"><Button variant="primary" onClick={() => setAdding(true)}>{tx("새 사람 평가")}</Button></div>}
      {q.data.length === 0
        ? !adding && <EmptyState title={tx("아직 사람 평가가 없어요")} body={tx("기능을 고르고 문항을 넣으면 참여자가 답할 화면이 만들어져요.")} />
        : (
          <Card title={tx("사람 평가 목록")}>
            <ul className="stack">
              {q.data.map((s) => (
                <li key={s.id} className="row wrap">
                  <Badge tone={s.status === "open" ? "progress" : s.real_people ? "ok" : "neutral"}>
                    {s.status === "open" ? tx("응답 받는 중") : s.real_people ? tx("닫힘·실제 응답 확인") : tx("닫힘·예행")}
                  </Badge>
                  <span className="mono">{s.kit}</span>
                  <Link to={`/projects/${pid}/acceptance/studies/${s.id}`}>{s.title}</Link>
                </li>
              ))}
            </ul>
          </Card>
        )}
    </div>
  );
}

/** 한 줄에 문항 하나(간단한 종류) 또는 JSON 목록을 문항으로 바꾼다. 잘못된 JSON은 null. */
export function parseItems(text: string, simple: boolean): unknown[] | null {
  const t = text.trim();
  if (!t) return null;
  if (t.startsWith("[")) {
    try {
      const v: unknown = JSON.parse(t);
      return Array.isArray(v) ? v : null;
    } catch {
      return null;
    }
  }
  if (!simple) return null;
  return t.split(/\r?\n/).map((l) => l.trim()).filter(Boolean).map((prompt, i) => ({ item_id: `q${i + 1}`, prompt }));
}

function NewStudy({ pid, onClose }: { pid: string; onClose: () => void }) {
  const nav = useNavigate();
  const qc = useQueryClient();
  const [kit, setKit] = useState("B06");
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const proto = useQuery({ queryKey: ["human-protocol", kit], queryFn: () => api.get<Protocol>(`/human-studies/protocols/${kit}`) });
  const simple = !!proto.data && SIMPLE_KINDS.includes(proto.data.kind);
  const items = parseItems(text, simple);
  const create = useMutation({
    mutationFn: () => api.post<Study>(`/projects/${pid}/human-studies`, { kit, title: title.trim(), items }),
    onSuccess: (s) => { void qc.invalidateQueries({ queryKey: ["human-studies", pid] }); nav(`/projects/${pid}/acceptance/studies/${s.id}`); },
  });
  return (
    <Card title={tx("새 사람 평가")}>
      <div className="stack">
        <SelectField id="hs-kit" label={tx("잴 기능")} value={kit} onChange={(e) => setKit(e.target.value)} options={STUDY_FEATURES.map((f) => ({ value: f, label: f }))} />
        {proto.data && (
          <Notice>
            <strong>{proto.data.criterion}</strong>
            <br />{proto.data.instructions}
            <br />{tx("인수 판정에 응답 {0}개 이상이 필요해요.", proto.data.min_records)}
            {proto.data.blinded.length > 0 && <><br />{tx("참여자에게는 {0} 칸을 보여 주지 않아요.", proto.data.blinded.join(", "))}</>}
          </Notice>
        )}
        <TextField id="hs-title" label={tx("평가 이름")} value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} />
        <div className="field">
          <label className="field__label" htmlFor="hs-items">{tx("문항")}</label>
          <textarea id="hs-items" className="input" rows={6} value={text} aria-describedby="hs-items-hint" onChange={(e) => setText(e.target.value)} />
          <p id="hs-items-hint" className="field__hint">
            {simple ? tx("한 줄에 문항 하나를 적거나 JSON 목록을 붙여 넣어요.") : tx("JSON 목록으로 넣어요. 문항마다 item_id·prompt와 이 연구에 필요한 칸(condition, answer_correct, predicted, choices)을 적어요.")}
          </p>
        </div>
        {text.trim() && !items && <Notice tone="warn">{tx("문항을 읽지 못했어요. 형식을 확인해 주세요.")}</Notice>}
        {create.isError && <Notice tone="err">{errorMessage(create.error)}</Notice>}
        <div className="row">
          <Button variant="primary" disabled={!title.trim() || !items || create.isPending} onClick={() => create.mutate()}>{tx("평가 만들기")}</Button>
          <Button onClick={onClose}>{tx("취소")}</Button>
        </div>
      </div>
    </Card>
  );
}

type Answer = Record<string, unknown>;

/** 입력 칸 값을 서버가 받는 응답으로 바꾼다. 빠진 필수 칸이 있으면 null. */
export function buildAnswer(fields: Record<string, string>, raw: Record<string, string | boolean | string[] | undefined>): Answer | null {
  const out: Answer = {};
  for (const [key, spec] of Object.entries(fields)) {
    const optional = spec.endsWith("?");
    const typ = spec.replace("?", "");
    const v = raw[key];
    if (v === undefined || v === "" || (Array.isArray(v) && v.length === 0)) {
      if (optional) continue;
      return null;
    }
    if (typ === "score" || typ === "seconds") {
      const n = Number(v);
      if (!Number.isFinite(n)) return null;
      out[key] = n;
    } else {
      out[key] = v;
    }
  }
  const note = raw.note;
  if (typeof note === "string" && note.trim()) out.note = note.trim();
  return out;
}

function FieldInput({ id, name, spec, item, value, onChange }: {
  id: string; name: string; spec: string; item: StudyItem; value: string | boolean | string[] | undefined; onChange: (v: string | boolean | string[]) => void;
}) {
  const typ = spec.replace("?", "");
  const label = fieldLabel(name);
  if (typ === "bool") {
    return (
      <div className="field">
        <span className="field__label">{label}</span>
        <Segmented<string> label={label} value={value === true ? "yes" : value === false ? "no" : ""} onChange={(v) => onChange(v === "yes")}
          options={[{ value: "yes", label: tx("예") }, { value: "no", label: tx("아니요") }]} />
      </div>
    );
  }
  if (typ === "level") {
    return <SelectField id={id} label={label} value={typeof value === "string" ? value : ""} onChange={(e) => onChange(e.target.value)}
      options={[{ value: "", label: tx("고르기") }, ...LEVELS.map((l) => ({ value: l.value, label: l.label() }))]} />;
  }
  if (typ === "label" && item.choices?.length) {
    return <SelectField id={id} label={label} value={typeof value === "string" ? value : ""} onChange={(e) => onChange(e.target.value)}
      options={[{ value: "", label: tx("고르기") }, ...item.choices.map((c) => ({ value: c, label: c }))]} />;
  }
  if (typ === "labels" && item.choices?.length) {
    const picked = Array.isArray(value) ? value : [];
    return (
      <fieldset className="field">
        <legend className="field__label">{label}</legend>
        {item.choices.map((c) => (
          <Checkbox key={c} id={`${id}-${c}`} label={c} checked={picked.includes(c)}
            onChange={(e) => onChange(e.target.checked ? [...picked, c] : picked.filter((p) => p !== c))} />
        ))}
      </fieldset>
    );
  }
  if (typ === "labels") {
    return <TextField id={id} label={label} hint={tx("쉼표로 나눠 적어요")} value={Array.isArray(value) ? value.join(", ") : ""}
      onChange={(e) => onChange(e.target.value.split(",").map((s) => s.trim()).filter(Boolean))} />;
  }
  const number = typ === "score" || typ === "seconds";
  return <TextField id={id} label={label} type={number ? "number" : "text"} min={number ? 0 : undefined} max={typ === "score" ? 1 : undefined} step={typ === "score" ? 0.01 : undefined}
    hint={typ === "score" ? tx("0~1 사이") : typ === "seconds" ? tx("초 단위") : undefined} value={typeof value === "string" ? value : ""} onChange={(e) => onChange(e.target.value)} />;
}

function fieldLabel(name: string): string {
  const L: Record<string, () => string> = {
    success: () => tx("과업이 끝까지 됐나요?"),
    safety_violation: () => tx("위험하거나 허락 없이 일어난 일이 있었나요?"),
    score: () => tx("맞힌 정도"),
    seconds: () => tx("걸린 시간"),
    accepted: () => tx("이 답을 믿고 쓸까요?"),
    label: () => tx("판정"),
    expected: () => tx("맞는 판정"),
    measured_seconds: () => tx("실제 걸린 시간"),
    predicted_seconds: () => tx("예상 시간"),
    self_report: () => tx("스스로 생각하는 수준"),
    task_score: () => tx("과업 점수"),
  };
  return L[name]?.() ?? name;
}

function ItemForm({ pid, study, item, participant, rater }: { pid: string; study: Study; item: StudyItem; participant: string; rater: string }) {
  const [raw, setRaw] = useState<Record<string, string | boolean | string[] | undefined>>({});
  const [done, setDone] = useState(false);
  const answer = buildAnswer(study.protocol.fields, raw);
  const send = useMutation({
    mutationFn: () => api.post(`/projects/${pid}/human-studies/${study.id}/responses`, { participant: participant.trim(), item_id: item.item_id, rater, answer }),
    onSuccess: () => setDone(true),
  });
  const base = `hs-${item.item_id}`;
  return (
    <li className="stack">
      <p><strong className="mono">{item.item_id}</strong> {item.prompt}</p>
      {done ? <p role="status" className="muted">{tx("응답을 저장했어요.")}</p> : (
        <>
          {Object.entries(study.protocol.fields).map(([name, spec]) => (
            <FieldInput key={name} id={`${base}-${name}`} name={name} spec={spec} item={item} value={raw[name]} onChange={(v) => setRaw({ ...raw, [name]: v })} />
          ))}
          <TextField id={`${base}-note`} label={tx("메모(선택)")} maxLength={200} value={typeof raw.note === "string" ? raw.note : ""} onChange={(e) => setRaw({ ...raw, note: e.target.value })} />
          {send.isError && <Notice tone="err">{errorMessage(send.error)}</Notice>}
          <div className="row"><Button size="sm" disabled={!answer || !participant.trim() || send.isPending} onClick={() => send.mutate()}>{tx("이 문항 응답 저장")}</Button></div>
        </>
      )}
    </li>
  );
}

function StudyDetail({ pid, sid }: { pid: string; sid: string }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["human-study", pid, sid], queryFn: () => api.get<Study>(`/projects/${pid}/human-studies/${sid}`) });
  const [participant, setParticipant] = useState("");
  const [rater, setRater] = useState("");
  const [confirmReal, setConfirmReal] = useState(false);
  const [showAnalysis, setShowAnalysis] = useState(false);
  const close = useMutation({
    mutationFn: () => api.post<Study>(`/projects/${pid}/human-studies/${sid}:close`, { confirm_real_people: confirmReal }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["human-study", pid, sid] }); void qc.invalidateQueries({ queryKey: ["human-studies", pid] }); setShowAnalysis(true); },
  });
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)}</Notice>;
  if (!q.data) return <Spinner />;
  const s = q.data;
  const raters = s.protocol.raters.filter(Boolean);
  const pseudonymOk = participant.trim() && !participant.includes("@");
  return (
    <div className="stack">
      <p><Link to={`/projects/${pid}/acceptance`}>{tx("인수 검증으로 돌아가기")}</Link></p>
      <Card title={s.title}>
        <div className="stack">
          <div className="row wrap">
            <span className="mono">{s.kit}</span>
            <Badge tone={s.status === "open" ? "progress" : s.real_people ? "ok" : "neutral"}>
              {s.status === "open" ? tx("응답 받는 중") : s.real_people ? tx("닫힘·실제 응답 확인") : tx("닫힘·예행")}
            </Badge>
            <span className="muted">{tx("참여자 {0}명 · 응답 {1}개", s.participants, s.responses)}</span>
          </div>
          <p>{s.protocol.instructions}</p>
          <p className="muted">{s.protocol.criterion}</p>
        </div>
      </Card>
      {s.status === "open" && (
        <Card title={tx("응답하기")}>
          <div className="stack">
            <TextField id="hs-participant" label={tx("참여자 가명 번호")} hint={tx("이름이나 이메일 대신 P01처럼 적어요.")} maxLength={64} value={participant}
              error={participant.includes("@") ? tx("이메일은 적지 않아요.") : null} onChange={(e) => setParticipant(e.target.value)} />
            {raters.length > 0 && (
              <SelectField id="hs-rater" label={tx("채점자 칸")} value={rater} onChange={(e) => setRater(e.target.value)}
                options={[{ value: "", label: tx("고르기") }, ...raters.map((r) => ({ value: r, label: tx("채점자 {0}", r.toUpperCase()) }))]} />
            )}
            {pseudonymOk && (raters.length === 0 || rater)
              ? <ol className="stack">{s.items.map((it) => <ItemForm key={`${participant}-${rater}-${it.item_id}`} pid={pid} study={s} item={it} participant={participant} rater={rater} />)}</ol>
              : <p className="muted">{raters.length ? tx("가명 번호와 채점자 칸을 정하면 문항이 보여요.") : tx("가명 번호를 적으면 문항이 보여요.")}</p>}
          </div>
        </Card>
      )}
      {s.status === "open" && (
        <Card title={tx("평가 닫기")}>
          <div className="stack">
            <p className="muted">{tx("닫으면 더는 응답을 받지 않아요. 실제 사람이 답했다고 확인하고 닫은 평가만 인수 근거로 세요.")}</p>
            <Checkbox id="hs-confirm" label={tx("실제 사람 참여자가 답했어요(시험·예행 응답 아님)")} checked={confirmReal} onChange={(e) => setConfirmReal(e.target.checked)} />
            {close.isError && <Notice tone="err">{errorMessage(close.error)}</Notice>}
            <div className="row"><Button disabled={close.isPending} onClick={() => close.mutate()}>{tx("평가 닫기")}</Button>
              <Button onClick={() => setShowAnalysis(true)}>{tx("지금까지 결과 보기")}</Button></div>
          </div>
        </Card>
      )}
      {(showAnalysis || s.status === "closed") && <Analysis pid={pid} sid={sid} stamp={`${s.status}-${s.responses}`} />}
    </div>
  );
}

function Analysis({ pid, sid, stamp }: { pid: string; sid: string; stamp: string }) {
  const q = useQuery({ queryKey: ["human-study-analysis", pid, sid, stamp], queryFn: () => api.get<StudyAnalysis>(`/projects/${pid}/human-studies/${sid}/analysis`) });
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)}</Notice>;
  if (!q.data) return <Spinner />;
  const r = q.data.result;
  return (
    <Card title={tx("분석")}>
      <div className="stack">
        <div className="row wrap">
          <Badge tone={VERDICT[r.verdict].tone}>{VERDICT[r.verdict].label()}</Badge>
          <span className="muted">{tx("기록 {0}개", r.n)}</span>
        </div>
        {q.data.note && <Notice tone="warn">{tx("아직 닫지 않았거나 실제 사람 응답으로 확인하지 않아 예행 결과예요.")}</Notice>}
        <dl className="stack">
          {Object.entries(r.metrics).map(([k, v]) => (
            <div key={k} className="row wrap"><dt className="mono">{k}</dt><dd className="mono">{typeof v === "object" ? JSON.stringify(v) : String(v)}</dd></div>
          ))}
        </dl>
      </div>
    </Card>
  );
}

const HOST_TONE: Record<HostState["state"], Tone> = { FOUND: "warn", NOT_INSTALLED: "neutral" };
const PROVIDER: Record<ProviderState["state"], { tone: Tone; label: () => string }> = {
  LOCAL: { tone: "neutral", label: () => tx("로컬 모델") },
  KEY_READY: { tone: "warn", label: () => tx("키 있음·연결 미확인") },
  KEY_MISSING: { tone: "neutral", label: () => tx("키 없음") },
};
const TEST_STATE: Record<string, () => string> = {
  REACHABLE: () => tx("응답함(모델 목록 받음)"),
  KEY_MISSING: () => tx("키가 없어요"),
  AUTH_FAILED: () => tx("인증 실패"),
  TIMEOUT: () => tx("시간 초과"),
  UNREACHABLE: () => tx("닿지 않음"),
  CHECK_UNSUPPORTED: () => tx("이 종류는 확인을 지원하지 않아요"),
};

function ProviderRow({ p }: { p: ProviderState }) {
  const test = useMutation({ mutationFn: () => api.post<ProviderTest>(`/integrations/providers/${encodeURIComponent(p.id)}:test`) });
  return (
    <tr>
      <td className="mono">{p.id}</td>
      <td>{p.kind}</td>
      <td><Badge tone={PROVIDER[p.state].tone}>{PROVIDER[p.state].label()}</Badge></td>
      <td>
        <Button size="sm" disabled={test.isPending || p.state === "KEY_MISSING"} onClick={() => test.mutate()}>{tx("연결 확인")}</Button>
        {test.data && <span className="muted"> {TEST_STATE[test.data.state]?.() ?? test.data.state}</span>}
        {test.isError && <span className="muted"> {errorMessage(test.error)}</span>}
      </td>
    </tr>
  );
}

function IntegrationStatus() {
  const q = useQuery({ queryKey: ["integrations-status"], queryFn: () => api.get<Integrations>("/integrations/status") });
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)}</Notice>;
  if (!q.data) return <Spinner />;
  const d = q.data;
  return (
    <div className="stack">
      <Notice>{tx("실행 파일이나 키가 있어도 실제 과업을 돌려 기록이 남기 전에는 연결됨으로 표시하지 않아요. 연결 확인은 모델 목록만 받고 질문·문서는 보내지 않아요.")}</Notice>
      <Card title={tx("호스트 프로그램")}>
        <ul className="stack">
          {d.hosts.map((h) => (
            <li key={h.host} className="row wrap">
              <strong>{h.label}</strong>
              <Badge tone={HOST_TONE[h.state]}>{h.state === "FOUND" ? (h.host_kind === "test_host" ? tx("시험용 호스트") : tx("설치됨·연결 미확인")) : tx("설치 안 됨")}</Badge>
              {h.version && <span className="mono muted">{h.version}</span>}
            </li>
          ))}
          <li className="row wrap">
            <strong>Deep Agents</strong>
            <Badge tone="neutral">{d.deep_agents.state === "FOUND" ? tx("패키지 있음") : tx("패키지 없음·내장 실행기 사용")}</Badge>
          </li>
        </ul>
      </Card>
      <Card title={tx("모델 제공자")}>
        {d.providers.length === 0 ? <p className="muted">{tx("설정된 모델 제공자가 없어요. 앱 설정의 AI 모델·API에서 추가해요.")}</p> : (
          <div className="table-scroll" tabIndex={0}><table className="table">
            <thead><tr><th scope="col">{tx("이름")}</th><th scope="col">{tx("종류")}</th><th scope="col">{tx("상태")}</th><th scope="col">{tx("확인")}</th></tr></thead>
            <tbody>{d.providers.map((p) => <ProviderRow key={p.id} p={p} />)}</tbody>
          </table></div>
        )}
      </Card>
    </div>
  );
}

function Kits() {
  const q = useQuery({ queryKey: ["acceptance-kits"], queryFn: () => api.get<Kit[]>("/acceptance/kits") });
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)}</Notice>;
  if (!q.data) return <Spinner />;
  return (
    <Card title={tx("인수 측정 묶음 {0}개", q.data.length)}>
      <div className="table-scroll" tabIndex={0}><table className="table">
        <thead><tr><th scope="col">{tx("기능")}</th><th scope="col">{tx("기준")}</th><th scope="col">{tx("필요한 것")}</th></tr></thead>
        <tbody>
          {q.data.map((k) => (
            <tr key={k.feature}>
              <td className="mono">{k.feature}</td>
              <td>{k.criterion}{k.threshold_source === "default" && <> <Badge tone="warn">{tx("기본 기준값")}</Badge></>}</td>
              <td><div className="row wrap">{k.needs.map((n) => <Badge key={n.id}>{n.label}</Badge>)}</div></td>
            </tr>
          ))}
        </tbody>
      </table></div>
    </Card>
  );
}
