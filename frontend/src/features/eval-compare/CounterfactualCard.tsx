// 반사실 보고(v6 D04): 같은 질문에서 기준 A와 바꾼 구성을 짝지어 문항 전이 · 음성 대조군 · 교란 변수를 보여 준다.
// 서버는 기존 평가 결과만 다시 읽고 구성을 바꾸지 않는다. 이 카드는 증명이 아니라 판단 자료이고, 적용은 적용 기준(adoption)만 정한다.
// 미측정은 —(절대 규칙 2). 채점된 문항이 없으면 차이를 숫자로 적지 않는다.
import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, ApiError, errorMessage, type CounterfactualField, type CounterfactualReport, type CounterfactualTransition, type ExperimentCandidate } from "../../api/client";
import { Badge, Button, Card, EmptyState, Notice, SelectField, Spinner, type Tone } from "../../components/ui";
import { METRIC_LABEL } from "../../routes/EvaluationsPage";
import { formatNumber } from "../../i18n/format";
import { sx, tx, useLang } from "../../i18n/tx";
import { formatDelta, formatValue } from "./format";

const TRANSITION_LABEL: Record<CounterfactualTransition, () => string> = {
  pass_pass: () => tx("통과→통과"),
  pass_fail: () => tx("통과→실패"),
  fail_pass: () => tx("실패→통과"),
  fail_fail: () => tx("실패→실패"),
};

/** 서버가 기록한 조건 이름(counterfactual.FIELDS)의 사람이 읽는 이름. 모르는 이름은 그대로 보인다. */
export function fieldLabel(field: string): string {
  switch (field) {
    case "config_hash": return tx("구성 해시");
    case "snapshot_id": return tx("스냅샷");
    case "index_id": return tx("색인");
    case "dataset_id": return tx("평가셋 ID");
    case "dataset_version": return tx("평가셋 버전");
    case "split": return tx("문항 구분(split)");
    case "case_set": return tx("문항 집합");
    case "case_input_sha256": return tx("문항 입력 해시");
    case "conversation": return tx("대화 맥락");
    case "mode": return tx("평가 방식");
    case "metrics": return tx("지표");
    case "metric_def_version": return tx("지표 정의 버전");
    case "answer_rules_version": return tx("답변 규칙 버전");
    case "judge": return tx("판정기");
    case "limits": return tx("실행 한도");
    case "execution_cache": return tx("실행 캐시");
    case "external": return tx("외부 실행");
    case "models": return tx("모델");
    case "prompt_sha256": return tx("프롬프트 해시");
    case "code_sha256": return tx("코드 해시");
    case "code_mixed": return tx("코드 섞임");
    case "environment_sha256": return tx("실행 환경 해시");
    case "source_revisions": return tx("원문 리비전");
    default: return field; // k·seed 등은 이름 그대로가 가장 정확하다
  }
}

/** 기록된 값. 긴 값은 서버가 {sha256, size}로 줄여 보낸다. 기록이 없으면 —. */
function shownValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "object" && value !== null && "sha256" in value) {
    const v = value as { sha256: string; size?: number };
    return `sha256 ${v.sha256.slice(0, 12)}…${v.size !== undefined ? ` (${v.size})` : ""}`;
  }
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

const percent = (x: number | null) => formatNumber(x, { style: "percent", maximumFractionDigits: 1 });

/** 409·422 오류를 할 일로 바꾼다. 모르는 오류는 서버 글(영어 화면에서는 영어)을 그대로 보인다. */
export function counterfactualProblem(error: unknown): { message: string; details: string[] } {
  if (!(error instanceof ApiError)) return { message: errorMessage(error), details: [] };
  const reasons = Array.isArray(error.body.details?.reasons) ? (error.body.details.reasons as unknown[]).map((r) => sx(String(r))) : [];
  switch (error.body.code) {
    case "NO_BASELINE": return { message: tx("기준 후보 A가 없어요. 지금 구성을 먼저 후보로 넣어 주세요."), details: [] };
    case "NO_INTERVENTION_ARM": return { message: tx("기준과 구성이 다른 후보를 먼저 넣어 주세요."), details: [] };
    case "COUNTERFACTUAL_UNPAIRED": return { message: tx("같은 질문·같은 스냅샷으로 잰 후보끼리만 비교할 수 있어요."), details: reasons };
    case "CANDIDATE_NOT_READY": return { message: tx("후보 평가가 아직 끝나지 않았어요. 끝나면 다시 열어 주세요."), details: [] };
    case "CANDIDATE_INCOMPLETE": return { message: tx("모든 문항을 평가한 후보만 비교할 수 있어요. 다시 실행한 뒤 열어 주세요."), details: [] };
    case "INTERVENTION_IS_CONTROL": return { message: tx("고른 후보는 기준과 구성이 같아요. 구성이 다른 후보를 골라 주세요."), details: [] };
    case "INTERVENTION_IS_BASELINE": return { message: tx("기준 A가 아닌 후보를 골라 주세요."), details: [] };
    default: return { message: errorMessage(error), details: reasons };
  }
}

function TransitionTable({ report }: { report: CounterfactualReport }) {
  const t = report.paired.transitions;
  const a = report.baseline.label;
  const b = report.candidate.label;
  const cell = (key: CounterfactualTransition) => (
    <td className="num" data-transition={key}><strong>{t[key]}</strong> <span className="muted">{TRANSITION_LABEL[key]()}</span></td>
  );
  return (
    <div className="table-scroll" tabIndex={0} role="group" aria-label={tx("문항 전이")}><table className="table">
      <thead><tr><th scope="col">{tx("문항 전이")}</th><th scope="col" className="num">{tx("{0} 통과", b)}</th><th scope="col" className="num">{tx("{0} 실패", b)}</th></tr></thead>
      <tbody>
        <tr><th scope="row">{tx("{0} 통과", a)}</th>{cell("pass_pass")}{cell("pass_fail")}</tr>
        <tr><th scope="row">{tx("{0} 실패", a)}</th>{cell("fail_pass")}{cell("fail_fail")}</tr>
      </tbody>
    </table></div>
  );
}

function MetricLine({ report }: { report: CounterfactualReport }) {
  const m = report.paired.metric;
  const name = METRIC_LABEL[m.name] ?? m.name;
  if (m.n === 0 || m.baseline === null || m.candidate === null)
    return <p className="report__lead">{tx("{0}: 채점된 문항이 없어 차이를 알 수 없어요.", name)}</p>;
  return (
    <p className="report__lead">
      {tx("{0}: {1} → {2} · 차이 {3} (95% 구간 {4} ~ {5}) · p={6} · 채점 {7}문항", name, formatValue(m.baseline, "score"), formatValue(m.candidate, "score"), formatDelta(m.delta, "score"), formatDelta(m.ci95?.[0], "score"), formatDelta(m.ci95?.[1], "score"), m.p_value === null ? "—" : m.p_value.toFixed(3), m.n)}
    </p>
  );
}

const CONTROL: Record<CounterfactualReport["negative_control"]["status"], { tone: Tone; label: () => string }> = {
  passed: { tone: "ok", label: () => tx("실행함·통과") },
  failed: { tone: "err", label: () => tx("움직임") },
  missing: { tone: "warn", label: () => tx("없음") },
  incomplete: { tone: "progress", label: () => tx("아직 안 끝남") },
  unpaired: { tone: "warn", label: () => tx("짝을 지을 수 없음") },
};

function NegativeControl({ nc }: { nc: CounterfactualReport["negative_control"] }) {
  const st = CONTROL[nc.status] ?? CONTROL.missing;
  const who = nc.arm?.label ?? "—";
  let body: ReactNode;
  if (nc.status === "passed") body = tx("구성을 바꾸지 않은 다시 실행({0})에서 결과가 그대로였어요.", who);
  else if (nc.status === "failed") body = tx("구성을 바꾸지 않은 다시 실행({0})에서도 {1}문항의 통과 여부와 {2}문항의 점수가 달라졌어요. 측정 잡음이나 교란을 먼저 확인해 주세요.", who, nc.flipped ?? "—", nc.changed_cases ?? "—");
  else if (nc.status === "incomplete") body = tx("대조군({0}) 평가가 아직 끝나지 않았어요.", who);
  else if (nc.status === "unpaired") body = <>{tx("대조군({0})은 기준과 질문이나 스냅샷이 달라 짝을 지을 수 없어요.", who)} {(nc.reasons ?? []).map((r) => sx(r)).join(" · ")}</>;
  else body = tx("아무것도 바꾸지 않은 다시 실행이 없어요. 후보 A의 ‘다시 실행’을 누르면 대조군이 생겨요.");
  return (
    <section data-control={nc.status}>
      <h3 className="section-title">{tx("음성 대조군")} <Badge tone={st.tone}>{st.label()}</Badge></h3>
      <p className="muted">{body}</p>
    </section>
  );
}

function Confounders({ report }: { report: CounterfactualReport }) {
  const c = report.confounders;
  const iv = c.intervention;
  const changed = iv.spec_changes === null ? tx("버전 기록이 없어 알 수 없어요") : iv.variables.length ? iv.variables.join(", ") : "—";
  const confounded = c.fields.filter((f) => f.confounder);
  const unknown = c.fields.filter((f) => f.status === "unknown");
  const item = (f: CounterfactualField, badge: ReactNode, detail?: string) => (
    <li key={f.field}>{fieldLabel(f.field)} <span className="mono muted">{f.field}</span> {badge}{detail && <div className="muted mono">{detail}</div>}</li>
  );
  return (
    <section>
      <h3 className="section-title">{tx("개입 말고 달라진 조건")}</h3>
      <p>{tx("바꾼 것(개입): {0}", changed)}</p>
      {confounded.length + unknown.length === 0 ? (
        <p className="muted">{tx("확인한 조건 {0}개 중 개입 말고 달라진 조건은 없어요.", c.fields.length)}</p>
      ) : (
        <ul className="stack" aria-label={tx("개입 말고 달라진 조건")}>
          {confounded.map((f) => item(f, <Badge tone="err">{tx("다름")}</Badge>, tx("기준 {0} · 후보 {1}", shownValue(f.baseline), shownValue(f.candidate))))}
          {unknown.map((f) => item(f, <Badge tone="warn">{tx("기록 없음")}</Badge>))}
        </ul>
      )}
    </section>
  );
}

function VerdictLine({ report }: { report: CounterfactualReport }) {
  const v = report.verdict;
  return (
    <div data-evidence={String(v.evidence)}>
      {v.evidence ? (
        <Notice tone="neutral"><p><strong>{tx("통제된 비교에서 차이가 확인됐어요")}</strong></p><p>{tx("같은 평가셋 안의 비교라 독립 자료로 검증한 것은 아니에요.")}</p></Notice>
      ) : (
        <Notice tone="warn">
          <p><strong>{tx("아직 근거로 쓸 수 없어요")}</strong></p>
          {v.controlled && <p>{tx("조건은 통제됐지만 차이가 우연일 수 있어요.")}</p>}
          {v.reasons.length > 0 && <ul>{v.reasons.map((r) => <li key={r}>{sx(r)}</li>)}</ul>}
        </Notice>
      )}
      <p className="field__hint">{tx("이 보고는 판단을 돕는 자료일 뿐 증명이 아니에요. 구성을 실제로 적용할지는 적용 기준만 정해요.")}</p>
    </div>
  );
}

export function CounterfactualReportView({ report }: { report: CounterfactualReport }) {
  useLang();
  const p = report.paired;
  return (
    <div className="stack">
      <p>{tx("{0} → {1} · 같은 질문 {2}개", report.baseline.label, report.candidate.label, p.n)}</p>
      <TransitionTable report={report} />
      <p className="muted">{tx("바뀐 문항 {0}개 · 통과율 {1} → {2}", p.flipped, percent(p.pass_rate.baseline), percent(p.pass_rate.candidate))}</p>
      <MetricLine report={report} />
      {p.metric.small_sample && <Notice tone="warn">{tx("채점 문항이 {0}개라 표본이 작아요(30개 미만). 구간이 넓어 작은 차이는 확인하기 어려워요.", p.metric.n)}</Notice>}
      <NegativeControl nc={report.negative_control} />
      <Confounders report={report} />
      <VerdictLine report={report} />
    </div>
  );
}

/** 실험 화면의 카드. 누르기 전에는 부르지 않는다. 후보 평가가 바뀌면(stamp) 다시 부른다. */
export function CounterfactualCard({ pid, xid, candidates }: { pid: string; xid: string; candidates: ExperimentCandidate[] }) {
  useLang();
  const [asked, setAsked] = useState(false);
  const [candidate, setCandidate] = useState("");
  const done = candidates.filter((c) => (c.status === "succeeded" || c.status === "partial") && c.total > 0 && c.executed === c.total);
  const choices = done.filter((c) => c.label !== "A");
  const stamp = done.map((c) => `${c.id}:${c.runs}`).join(",");
  const q = useQuery({
    queryKey: ["exp-counterfactual", pid, xid, candidate, stamp],
    enabled: asked,
    retry: false,
    queryFn: () => api.get<CounterfactualReport>(`/projects/${pid}/experiments/${xid}/counterfactual${candidate ? `?candidate=${encodeURIComponent(candidate)}` : ""}`),
  });
  const badge = q.data ? (q.data.verdict.evidence ? <Badge tone="ok">{tx("통제된 차이 확인")}</Badge> : <Badge tone="warn">{tx("근거로 쓰지 않아요")}</Badge>) : undefined;
  const problem = q.isError ? counterfactualProblem(q.error) : null;
  return (
    <Card title={tx("반사실 보고")} actions={badge}>
      <p className="muted">{tx("같은 질문에서 기준 A와 바꾼 구성을 짝지어, 무엇이 바뀌었는지와 그 변화를 믿을 만한지 함께 보여 줘요. 구성은 바꾸지 않아요.")}</p>
      {done.length < 2 ? (
        <EmptyState title={tx("아직 비교할 후보가 없어요")} body={tx("기준 A와 구성을 바꾼 후보의 평가가 모두 끝나면 볼 수 있어요.")} />
      ) : (
        <>
          <div className="row wrap">
            {choices.length > 0 && (
              <SelectField id="cf-candidate" label={tx("비교할 후보")} value={candidate} onChange={(ev) => setCandidate(ev.target.value)}
                options={[{ value: "", label: tx("자동 선택 (구성이 다른 첫 후보)") }, ...choices.map((c) => ({ value: c.id, label: `${c.label} · v${c.version_seq ?? "?"}` }))]} />
            )}
            <Button variant="primary" disabled={q.isFetching} onClick={() => setAsked(true)}>{tx("보고 보기")}</Button>
          </div>
          {asked && q.isLoading && <Spinner />}
          {problem && (
            <Notice tone="err">
              <p>{problem.message}</p>
              {problem.details.length > 0 && <ul>{problem.details.map((d) => <li key={d}>{d}</li>)}</ul>}
            </Notice>
          )}
          {q.data && <CounterfactualReportView report={q.data} />}
        </>
      )}
    </Card>
  );
}
