// 자동 구성(P4-02): 목적만 고르면 후보를 같은 문항으로 비교해 첫 구성을 만든다. 새로고침해도 같은 작업을 이어 본다.
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type AutoDesign, type AutoMeasure, type AutoReading, type AutoResult, type AutoRun } from "../../api/client";
import { Badge, Button, Card, Notice, SelectField, Spinner, TextField } from "../../components/ui";
import { JOB_STATUS } from "../../components/status";
import { errorText, sx, tx, useLang } from "../../i18n/tx";

const STAGE: Record<string, () => string> = {
  snapshot: () => tx("자료 준비"), questions: () => tx("비교용 문항 만들기"), candidates: () => tx("검색 방법 비교"),
  chunking: () => tx("조각 크기 비교"), answer: () => tx("답변 방식 비교"), reading: () => tx("읽기 방법 비교"), apply: () => tx("구성 저장"),
};
const PLAN: Record<string, () => string> = {
  fast: () => tx("빠른 시작"), balanced: () => tx("균형"), quality: () => tx("품질 우선"), meaning: () => tx("의미 검색"),
};
const DECISION: Record<string, () => string> = {
  MEASURED_BETTER: () => tx("추천안보다 더 맞혔고 오답·보류·근거 없는 답은 늘지 않았어요."),
  RECOMMENDED_HELD: () => tx("추천안보다 뚜렷이 나은 후보가 없어 추천안을 골랐어요."),
  NOT_SEPARATED: () => tx("모든 후보의 점수가 같아 이 문항으로는 우열을 가리지 못했어요. 추천 규칙을 따랐어요."),
  TOO_FEW_QUESTIONS: () => tx("비교할 문항이 적어 측정값 대신 추천 규칙을 따랐어요."),
};
const READER: Record<string, () => string> = {
  "pdf.pypdf": () => tx("기본 읽기"), "pdf.layout": () => tx("표·좌표 보존 읽기"), "pdf.recovered": () => tx("표·단 복구 읽기"),
};
const DIMENSION: Record<string, () => string> = {
  parsing: () => tx("문서 읽기"), chunking: () => tx("조각 크기"), embedding: () => tx("의미 검색 모델"),
  retrieval: () => tx("검색"), rerank: () => tx("재정렬"), answer: () => tx("답변"),
};
const WHY: Record<string, (count?: number) => string> = {
  SAME_QUESTIONS: () => tx("같은 자료와 문항으로 비교했어요."),
  ALL_READ: () => tx("모두 읽혀서 다른 읽기 방법을 비교하지 않았어요."),
  PAGES_NEED_OCR: (count) => tx("글자가 없는 {0}쪽이 있어요. 자료 화면에서 OCR로 다시 읽으세요.", count),
  MODEL_NOT_INSTALLED: () => tx("의미 검색 모델이 설치되지 않아 로컬 핵심어 검색으로 만들었어요."),
  LARGE_CORPUS: () => tx("자료가 많아 이 비교는 건너뛰었어요."),
  TOO_FEW_QUESTIONS: () => tx("비교할 문항이 적어 건너뛰었어요."),
  ONE_READER: () => tx("PDF가 없어 비교할 읽기 방법이 없었어요."),
  KEPT_FOR_TEST: () => tx("PDF가 모두 최종 시험 몫이라 비교에 쓰지 않았어요."),
  MANUAL_READER: () => tx("직접 고른 읽기 설정이 있어 비교하지 않고 그대로 두었어요."),
  READ_FAILED: () => tx("다른 방법으로는 읽지 못해 비교하지 못했어요."),
  NO_TABLE: () => tx("표가 없어 비교할 것이 없었어요."),
};
const ACTIVE = ["queued", "running"];

export function AutoDesignPage() {
  useLang();
  const { pid = "" } = useParams();
  const qc = useQueryClient();
  const [purpose, setPurpose] = useState("");
  const [task, setTask] = useState("auto");
  const [priority, setPriority] = useState("balanced");
  const [again, setAgain] = useState(false);
  const base = `/projects/${pid}`;
  const q = useQuery({
    queryKey: ["auto-design", pid],
    queryFn: () => api.get<AutoDesign>(`${base}/auto-design`),
    refetchInterval: (x) => (ACTIVE.includes(x.state.data?.run?.status ?? "") ? 1000 : false),
  });
  const refresh = () => { setAgain(false); return qc.invalidateQueries({ queryKey: ["auto-design", pid] }); };
  const start = useMutation({ mutationFn: () => api.post<{ job_id: string }>(`${base}/auto-design`, { purpose, task, priority }), onSuccess: refresh });
  const act = useMutation({ mutationFn: (op: "cancel" | "retry") => api.post(`/jobs/${q.data!.run!.job_id}:${op}`), onSuccess: refresh });

  if (q.isLoading) return <div className="page"><Spinner /></div>;
  if (q.isError) return <div className="page"><Notice tone="err">{errorMessage(q.error)} <Button size="sm" onClick={() => void q.refetch()}>{tx("다시 확인")}</Button></Notice></div>;
  const { estimate, run } = q.data!;
  const working = !!run && ACTIVE.includes(run.status);
  const showForm = !run || again;
  return (
    <div className="page">
      <header className="page__head">
        <div>
          <h1 className="page__title">{tx("자동 구성")}</h1>
          <p className="page__sub">{tx("목적만 고르세요. 후보를 같은 문항으로 비교해 첫 구성을 만들어요.")}</p>
        </div>
        <Link to={`${base}/builder?recommend=1`}>{tx("직접 설정하기")}</Link>
      </header>
      {showForm && (
        <Card emphasis title={tx("실행 조건 확인")}>
          <div className="stack">
          <TextField id="auto-purpose" label={tx("무엇에 쓰나요? (선택)")} hint={tx("비워 두면 자료에서 찾아 답하는 용도로 만들어요.")} value={purpose} maxLength={2000} onChange={(e) => setPurpose(e.target.value)} />
          <div className="grid-2">
            <SelectField id="auto-task" label={tx("질문 종류")} value={task} onChange={(e) => setTask(e.target.value)} options={[
              { value: "auto", label: tx("자료를 보고 자동으로") }, { value: "technical", label: tx("모델명·오류 코드 찾기") }, { value: "temporal", label: tx("날짜·최신 내용") },
              { value: "complex", label: tx("여러 근거 비교") }, { value: "semantic", label: tx("뜻이 비슷한 내용 찾기") }, { value: "general", label: tx("일반 질문") },
            ]} />
            <SelectField id="auto-priority" label={tx("무엇이 더 중요한가요?")} value={priority} onChange={(e) => setPriority(e.target.value)} options={[
              { value: "balanced", label: tx("균형") }, { value: "quality", label: tx("품질") }, { value: "latency", label: tx("속도") },
            ]} />
          </div>
          <dl className="kv">
            <dt>{tx("사용할 자료")}</dt><dd>{tx("{0}개", estimate.documents)}</dd>
            <dt>{tx("예상 시간")}</dt><dd>{estimate.seconds === null ? tx("— · 이 프로젝트에서 아직 잰 적이 없어요") : tx("약 {0}초 · 지난 실행 기준", Math.max(1, Math.round(estimate.seconds)))}</dd>
            <dt>{tx("비용과 외부 전송")}</dt><dd>{tx("0원 · 외부로 보내지 않아요")}</dd>
            <dt>{tx("의미 검색 모델")}</dt><dd>{estimate.dense_ready ? tx("설치됨 · 함께 비교해요") : tx("설치 안 됨 · 로컬 핵심어 검색으로 만들어요")}</dd>
          </dl>
          {estimate.keeps_existing && <Notice>{tx("지금 구성은 바꾸지 않아요. 결과는 적용하지 않은 새 버전으로 남겨요.")}</Notice>}
          {estimate.documents === 0 && <Notice tone="warn">{tx("읽을 수 있는 자료가 없어요.")} <Link to={`${base}/sources`}>{tx("자료로 가기")}</Link></Notice>}
          {start.isError && <Notice tone="err">{errorMessage(start.error)}</Notice>}
          <div className="row wrap">
            <Button variant="primary" onClick={() => start.mutate()} disabled={start.isPending || estimate.documents === 0}>{start.isPending ? tx("시작하는 중…") : tx("로컬에서 시작")}</Button>
            {run && <Button variant="ghost" onClick={() => setAgain(false)}>{tx("이전 결과 보기")}</Button>}
          </div>
          </div>
        </Card>
      )}
      {!showForm && run && (
        <>
          {run.result && run.status === "succeeded" && <Result pid={pid} result={run.result} onAgain={() => setAgain(true)} />}
          {!working && run.status !== "succeeded" && (
            <Notice tone="err">
              {run.error ? errorText(run.error) : tx("자동 구성이 끝나지 않았어요.")} {tx("끝난 단계의 자료 준비는 남아 있어 다시 만들지 않아요. 비용은 들지 않았어요.")}{" "}
              <Button size="sm" onClick={() => act.mutate("retry")} disabled={act.isPending}>{tx("다시 실행")}</Button> <Button size="sm" variant="ghost" onClick={() => setAgain(true)}>{tx("조건 바꾸기")}</Button>
            </Notice>
          )}
          {act.isError && <Notice tone="err">{errorMessage(act.error)}</Notice>}
          <Progress pid={pid} run={run} working={working} onCancel={() => act.mutate("cancel")} />
        </>
      )}
    </div>
  );
}

function Progress({ pid, run, working, onCancel }: { pid: string; run: AutoRun; working: boolean; onCancel: () => void }) {
  const current = run.stages.find((x) => !x.done)?.stage;
  return (
    <Card title={tx("진행 상황")} actions={<Badge tone={JOB_STATUS[run.status].tone}>{JOB_STATUS[run.status].label}</Badge>}>
      <div className="progress" role="progressbar" aria-valuemin={0} aria-valuemax={run.progress.total} aria-valuenow={run.progress.done} aria-label={tx("진행률")}>
        <div className="progress__bar" style={{ width: `${(run.progress.done / run.progress.total) * 100}%` }} />
      </div>
      <ol className="stack" aria-live="polite">
        {run.stages.map((x) => (
          <li key={x.stage}>
            {STAGE[x.stage]?.() ?? x.stage} · <span className="muted">{x.done && x.reason ? `${tx("건너뜀")} · ${WHY[x.reason]?.() ?? x.reason}` : x.done ? tx("완료") : working && x.stage === current ? tx("진행 중") : tx("대기")}
              {x.stage === "snapshot" && x.done && ` · ${tx("자료 {0}개 · 조각 {1}개", x.documents, x.chunks)}`}
              {x.stage === "questions" && x.done && ` · ${tx("답 있는 문항 {0}개 · 답 없는 문항 {1}개", x.answerable, x.unanswerable)}`}</span>
          </li>
        ))}
      </ol>
      <div className="row wrap">
        <Link to={`/projects/${pid}/jobs`}>{tx("진행 내역 보기")}</Link>
        {working && <Button size="sm" onClick={onCancel} disabled={run.cancel_requested}>{run.cancel_requested ? tx("멈추는 중…") : tx("멈추기")}</Button>}
      </div>
    </Card>
  );
}

function Result({ pid, result, onAgain }: { pid: string; result: AutoResult; onAgain: () => void }) {
  const m = result.measured;
  const base = `/projects/${pid}`;
  const name = PLAN[result.picked]?.() ?? result.picked;
  return (
    <Card emphasis title={result.active ? tx("첫 구성을 만들었어요: {0}", name) : tx("제안 구성을 저장했어요: {0}", name)}>
      <p>{DECISION[result.decision]?.() ?? result.decision} {result.reasons.map(sx).join(" ")}</p>
      {!result.active && <Notice>{tx("지금 쓰는 구성은 그대로예요. 버전 비교에서 살펴본 뒤 적용하세요.")}</Notice>}
      <p>{tx("답 있는 문항 {0}개 중 맞음 {1} · 값 섞임 {2} · 틀림 {3} · 보류 {4}", m.answerable, m.right, m.mixed, m.wrong, m.held)}<br />{tx("답 없는 문항 {0}개 중 근거 없이 답함 {1}", m.unanswerable, m.unsupported)}</p>
      <Notice tone="warn">{tx("자동으로 만든 초안 문항으로 비교한 참고값이에요. 검수한 문항으로 평가하기 전에는 품질을 확정하지 않아요.")}</Notice>
      <div className="row wrap">
        {result.active ? <Link className="btn btn--primary btn--md" to={`${base}/playground`}>{tx("질문하기")}</Link> : <Link className="btn btn--primary btn--md" to={`${base}/builder/versions`}>{tx("버전 비교하기")}</Link>}
        <Link to={`${base}/datasets`}>{tx("평가 문항 만들기")}</Link>
        <Link to={`${base}/builder`}>{tx("전문가 편집")}</Link>
        <Button size="sm" variant="ghost" onClick={onAgain}>{tx("다시 구성하기")}</Button>
      </div>
      <details>
        <summary>{tx("비교한 후보와 비교하지 못한 항목")}</summary>
        <div className="table-scroll" tabIndex={0}>
          <table className="table">
            <thead><tr>{[tx("후보"), tx("맞음"), tx("값 섞임"), tx("틀림"), tx("보류"), tx("근거 없는 답"), tx("근거 찾음"), tx("p95 지연")].map((h) => <th key={h}>{h}</th>)}</tr></thead>
            <tbody>{result.alternatives.map((a) => <Row key={a.id} name={PLAN[a.id]?.() ?? a.id} m={a.measured} />)}</tbody>
          </table>
        </div>
        <ul className="stack">
          {result.dimensions.map((d) => (
            <li key={d.name}><strong>{DIMENSION[d.name]?.() ?? d.name}</strong> <Badge tone={d.compared ? "ok" : "neutral"}>{d.compared ? tx("비교함") : tx("비교 안 함")}</Badge> {WHY[d.reason]?.(d.count ?? undefined) ?? d.reason}{d.compared && !!d.scanned && ` ${WHY.PAGES_NEED_OCR!(d.scanned)}`}</li>
          ))}
        </ul>
        {result.reading && <Reading base={base} r={result.reading} />}
        <p className="muted">{tx("조각 최대 글자 {0} · 비용 0원 · 외부 호출 0회", result.chunk_chars)}</p>
      </details>
    </Card>
  );
}

/** 읽기 방법 비교는 제안이다. 다시 읽으면 근거 위치가 바뀌므로 사람이 자료 화면에서 직접 고른다. */
function Reading({ base, r }: { base: string; r: AutoReading }) {
  if (!r.rows || !r.current) return null;
  const now = READER[r.current]?.() ?? r.current;
  const best = r.picked && r.picked !== r.current ? (READER[r.picked]?.() ?? r.picked) : null;
  return (
    <section className="stack" aria-label={tx("읽기 방법 비교")}>
      <h3>{tx("읽기 방법 비교")}</h3>
      {best
        ? <Notice>{tx("추천 읽기 방법: {0}. 지금 방법({1})보다 더 맞혔고 오답·보류·근거 없는 답은 늘지 않았어요.", best, now)} {tx("자료는 바꾸지 않았어요. 다시 읽으면 근거 위치가 바뀌니 색인과 평가 문항을 다시 확인하세요.")} <Link to={`${base}/sources`}>{tx("자료에서 다시 읽기")}</Link></Notice>
        : <p>{r.decision ? tx("지금 읽기 방법({0})을 유지하세요. 더 맞힌 방법이 있어도 오답·보류·근거 없는 답이 늘면 권하지 않아요.", now) : WHY[r.reason ?? ""]?.() ?? r.reason}</p>}
      <div className="table-scroll" tabIndex={0}>
        <table className="table">
          <thead><tr>{[tx("읽기 방법"), tx("맞음"), tx("값 섞임"), tx("틀림"), tx("보류"), tx("근거 없는 답"), tx("근거 찾음"), tx("p95 지연")].map((h) => <th key={h}>{h}</th>)}</tr></thead>
          <tbody>{r.rows.map((x) => x.measured ? <Row key={x.id} name={READER[x.id]?.() ?? x.id} m={x.measured} /> : <tr key={x.id}><td>{READER[x.id]?.() ?? x.id}</td><td colSpan={7}>{tx("읽기 실패")}</td></tr>)}</tbody>
        </table>
      </div>
      <p className="muted">{tx("PDF {0}개를 같은 문항으로 쟀어요. 표 문항은 표를 되살린 읽기에서 만들어진 것이 많아요. OCR과 외부 판독은 비교하지 않았어요.", r.documents ?? 0)}</p>
    </section>
  );
}

const Row = ({ name, m }: { name: string; m: AutoMeasure }) => (
  <tr><td>{name}</td><td>{m.right}/{m.answerable}</td><td>{m.mixed}</td><td>{m.wrong}</td><td>{m.held}</td><td>{m.unsupported}/{m.unanswerable}</td><td>{m.gold_found}/{m.answerable}</td><td>{m.p95_ms === null ? "—" : `${m.p95_ms} ms`}</td></tr>
);
