import * as Dialog from "@radix-ui/react-dialog";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, apiUpload, errorMessage, type DatasetInfo, type MetricResultInfo, type RoutePlan } from "../../api/client";
import { Button, Card, Notice, SelectField, Spinner, Badge } from "../../components/ui";
import { RouteCard } from "../routing/RouteCard";
import { Modal } from "../../components/Modal";
import type { Spec } from "../builder/types";
import { tx, useLang, sx } from "../../i18n/tx";

interface SourceIdeas { snapshot_id: string | null; sampled_chars: number; total_chars: number; sampled_revisions: number; ready_revisions: number; sampled_documents: number; ready_documents: number; unready_documents: number; table_documents: number; ideas: { task: string; title: string; purpose: string; example_question: string; evidence: { revision_id: string; name: string; excerpt: string }[] }[] }

interface ConceptText {
  term: string;
  short: string;
  analogy: string;
  when_to_change: string;
}
interface Concept extends ConceptText {
  key: string;
  en: ConceptText;
  related: string[];
  related_terms: { key: string; label: string; label_en: string }[];
}
interface Insights {
  evaluation_id: string | null;
  metric_id: string | null;
  metric: MetricResultInfo | null;
}
interface Comparison {
  experiment_id: string;
  job_id: string;
}
interface ParamComparison {
  node_id: string;
  parameter: string;
  etag: number;
}
interface Choice {
  dataset_id: string;
  split: "dev" | "train";
}

export function formatMetric(m: MetricResultInfo | undefined | null): string {
  if (!m) return "—";
  if (m.value === null) return m.unsupported > 0 && m.eligible === 0 ? "N/A" : "—";
  return m.value.toFixed(2);
}

function ExperimentChoice({ pid, submit, pending, error, k = 5 }: { pid: string; submit: (choice: Choice) => void; pending: boolean; error: unknown; k?: number }) {
  useLang();
  const ds = useQuery({ queryKey: ["datasets", pid], queryFn: () => api.get<DatasetInfo[]>(`/projects/${pid}/datasets`) });
  const [did, setDid] = useState("");
  const [split, setSplit] = useState<"dev" | "train">("dev");
  const eligible = (ds.data ?? []).filter((d) => d.frozen && (d.splits.dev > 0 || d.splits.train > 0));
  const chosen = eligible.find((d) => d.id === did) ?? eligible[0];
  const selected = chosen?.splits[split] ? split : chosen?.splits.dev ? "dev" : "train";
  if (ds.isLoading) return <Spinner />;
  if (ds.isError) return <Notice tone="err">{errorMessage(ds.error)}</Notice>;
  if (!chosen) return <Notice tone="warn">{tx("비교하려면")}{" "}<Link to={`/projects/${pid}/datasets`}>{tx("검수한 평가셋을 잠그세요.")}</Link>{" "}{tx("dev 또는 train 문항이 필요해요.")}</Notice>;
  return <div className="learning-stack">
    <SelectField id="learning-dataset" label={tx("잠긴 평가셋")} value={chosen.id} onChange={(e) => setDid(e.target.value)} options={eligible.map((d) => ({ value: d.id, label: `${d.name} v${d.version}` }))} />
    <SelectField id="learning-split" label={tx("비교 split")} value={selected} onChange={(e) => setSplit(e.target.value as "dev" | "train")} options={["dev", "train"].filter((s) => chosen.splits[s as "dev" | "train"] > 0).map((s) => ({ value: s, label: tx("{0} · {1}문항", s, chosen.splits[s as "dev" | "train"]) }))} />
    <p className="field__hint">{tx("검색만 · k={0} · 같은 스냅샷·문항. 최종 test와 활성 버전은 변경하지 않아요.", k)}</p>
    {error ? <Notice tone="err">{errorMessage(error)}</Notice> : null}
    <Button variant="primary" disabled={pending} onClick={() => submit({ dataset_id: chosen.id, split: selected })}>{pending ? tx("접수 중…") : tx("세 구성 비교 실험 만들기")}</Button>
  </div>;
}

export function HelpButton({ term, label, evaluationId, parameter }: { term: string; label: string; evaluationId?: string; parameter?: ParamComparison }) {
  const lang = useLang();
  const { pid = "" } = useParams();
  const nav = useNavigate();
  const [active, setActive] = useState<string | null>(null);
  const [compare, setCompare] = useState(false);
  const concept = useQuery({ queryKey: ["glossary", active], enabled: active !== null, queryFn: () => api.get<Concept>(`/glossary/${encodeURIComponent(active!)}`), staleTime: Infinity });
  const text = lang === "en" ? concept.data?.en : concept.data;
  const actual = useQuery({
    queryKey: ["insights", pid, active, evaluationId],
    enabled: !!pid && !!active,
    queryFn: () => api.get<Insights>(`/projects/${pid}/insights?term=${encodeURIComponent(active!)}${evaluationId ? `&evaluation_id=${encodeURIComponent(evaluationId)}` : ""}`),
  });
  const create = useMutation({
    mutationFn: (choice: Choice) => api.post<Comparison>(`/projects/${pid}/learning:experiment`, { ...choice, ...parameter }),
    onSuccess: (r) => { setActive(null); nav(`/projects/${pid}/experiments/${r.experiment_id}?prepare=${r.job_id}`); },
  });
  return <Dialog.Root open={active !== null} onOpenChange={(open) => { if (create.isPending) return; setActive(open ? term : null); setCompare(false); create.reset(); }}>
    <Dialog.Trigger asChild><Button variant="ghost" size="sm" className="learning-help" aria-label={tx("{0} 도움말", label)} title={tx("{0} 도움말", label)}>?</Button></Dialog.Trigger>
    <Dialog.Portal>
      <Dialog.Overlay className="modal__overlay" />
      <Dialog.Content className="learning-drawer">
        <div className="row learning-drawer-head">
          <Dialog.Title className="modal__title">{text?.term ?? tx("개념 도움말")}</Dialog.Title>
          <Dialog.Close asChild><Button size="sm" disabled={create.isPending} aria-label={tx("개념 도움말 닫기")}>{tx("닫기")}</Button></Dialog.Close>
        </div>
        <Dialog.Description className="muted">{tx("개념을 이해하고 실제 프로젝트 결과와 연결해요.")}</Dialog.Description>
        {concept.isLoading ? <Spinner /> : concept.isError ? <Notice tone="err">{errorMessage(concept.error)}</Notice> : concept.data && <div className="learning-stack">
          <section><h3 className="section-title">{tx("한 줄 정의")}</h3><p>{text?.short}</p></section>
          <section><h3 className="section-title">{tx("비유")}</h3><p>{text?.analogy}</p></section>
          <Card title={tx("이 프로젝트의 실제 수치")}>
            {actual.isLoading ? <Spinner /> : actual.isError ? <Notice tone="err">{errorMessage(actual.error)}</Notice> : actual.data?.metric ? <>
              <strong className="metric-tile__value" data-testid="help-metric">{formatMetric(actual.data.metric)}</strong>
              <p>{actual.data.metric_id}{actual.data.metric.k ? `@${actual.data.metric.k}` : ""}{actual.data.metric.is_estimate ? tx(" · 추정") : ""}</p>
              <p className="muted">{tx("평가 {0} / {1} · 실패 {2} · N/A {3} · 제외 {4}", actual.data.metric.eligible, actual.data.metric.n, actual.data.metric.failed, actual.data.metric.unsupported, actual.data.metric.excluded)}</p>
              {actual.data.evaluation_id && <Link to={`/projects/${pid}/evaluations/${actual.data.evaluation_id}`}>{tx("수치의 평가 리포트")}</Link>}
            </> : <p className="muted">{actual.data?.metric_id ? tx("아직 해당 지표의 평가 결과가 없어요.") : tx("이 개념에 대응하는 직접 측정 지표가 없어요.")}</p>}
          </Card>
          <section><h3 className="section-title">{tx("언제 바꾸나요?")}</h3><p>{text?.when_to_change}</p></section>
          {pid && active === term && parameter && <section>
            <Button onClick={() => setCompare(!compare)}>{tx("설정값 3개로 비교하기")}</Button>
            {compare && <ExperimentChoice pid={pid} submit={(choice) => create.mutate(choice)} pending={create.isPending} error={create.error} />}
          </section>}
          {pid && (!parameter || active !== term) && <Link to={`/projects/${pid}/experiments`}>{tx("실험에서 비교하기")}</Link>}
          {!!concept.data.related_terms.length && <section><h3 className="section-title">{tx("관련 개념")}</h3><div className="row wrap">{concept.data.related_terms.map((r) => <Button key={r.key} size="sm" onClick={() => { setActive(r.key); setCompare(false); }}>{lang === "en" ? r.label_en : r.label}</Button>)}</div></section>}
        </div>}
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}

type Profile = "unknown" | "low" | "normal";
type Assessment = { mode: string; question_source: string; rules: string; official_criteria: string; source_name: string; primary_metric: string; k: number };
type AssessmentPlan = Assessment & { official_criteria_status: string; official_score: null; internal_search: { primary_metric: string; k: number; scope: string }; product_checks: string[]; steps: string[] };
const DEFAULT_ASSESSMENT: Assessment = { mode: "internal", question_source: "unknown", rules: "", official_criteria: "", source_name: "", primary_metric: "ndcg", k: 5 };
const LANGUAGES: Record<string, string> = { get ko() { return tx("한국어"); }, get en() { return tx("영어"); }, get mixed() { return tx("혼합"); }, get unknown() { return tx("미확인"); } };
interface Recommendation {
  rule_version: string;
  profile: Profile;
  recommended: string;
  warnings: string[];
  stats: { snapshot_id: string; documents: number; chunks: number; revisions: number; revised_documents: number; sampled_chunks: number; language: string; table_signal: boolean };
  candidates: { id: string; label: string; spec: Spec; reasons: string[]; tradeoffs: string[]; cost_est: number }[];
  assessment?: AssessmentPlan;
  design?: { task: string; task_label: string; classification: string; matched_signals: string[]; other_matches: string[]; metrics: string[]; case_types: string[]; prerequisites: string[]; available_comparison: string };
}

export function RecommendationWizard({ pid, open, onClose, onApply, dirty }: { pid: string; open: boolean; onClose: () => void; onApply: (spec: Spec) => void; dirty: boolean }) {
  useLang();
  const nav = useNavigate();
  const [profile, setProfile] = useState<Profile>("unknown");
  const [purpose, setPurpose] = useState("");
  const [task, setTask] = useState("auto");
  const [priority, setPriority] = useState("balanced");
  const [assessment, setAssessment] = useState<Assessment>(DEFAULT_ASSESSMENT);
  const [brief, setBrief] = useState({ purpose: "", task: "auto", priority: "balanced", assessment: DEFAULT_ASSESSMENT });
  const [extracted, setExtracted] = useState<{ truncated: boolean; needs_ocr_pages: number[] } | null>(null);
  const saved = useQuery({ queryKey: ["rag-brief", pid], enabled: open, queryFn: () => api.get<typeof brief | null>(`/projects/${pid}/rag-brief`) });
  const persist = useMutation({ mutationFn: (value: typeof brief) => api.put<typeof brief>(`/projects/${pid}/rag-brief`, value), onSuccess: (value) => { setPurpose(value.purpose); setTask(value.task); setPriority(value.priority); setAssessment(value.assessment ?? DEFAULT_ASSESSMENT); setBrief({...value, assessment:value.assessment ?? DEFAULT_ASSESSMENT}); setChoice(null); setCompare(false); saved.refetch(); } });
  const extract = useMutation({
    mutationFn: (file: File) => {
      const form = new FormData();
      form.append("file", file);
      return apiUpload<{ name: string; text: string; truncated: boolean; needs_ocr_pages: number[] }>(`/projects/${pid}/assessment:extract`, form);
    },
    onSuccess: (out) => {
      setAssessment((old) => ({ ...old, rules: out.text, source_name: out.name }));
      setExtracted(out);
    },
  });
  const edited = purpose !== brief.purpose || task !== brief.task || priority !== brief.priority || JSON.stringify(assessment) !== JSON.stringify(brief.assessment);
  const [choice, setChoice] = useState<string | null>(null);
  const [replace, setReplace] = useState(false);
  const [answerMode, setAnswerMode] = useState("extractive");
  const [ollamaModel, setOllamaModel] = useState("");
  const [recoverCitation, setRecoverCitation] = useState(false);
  const [buildPreparation, setBuildPreparation] = useState<{ key: string; result: { status: string; job_id: string | null } } | null>(null);
  const draft = useQuery({ queryKey: ["first-build-draft", pid], enabled: open, queryFn: () => api.get<{ etag: number; active_version_id: string | null }>(`/projects/${pid}/pipelines/default/draft`) });
  const [compare, setCompare] = useState(false);
  const rec = useQuery({
    queryKey: ["recommendations", pid, profile, brief],
    enabled: open,
    queryFn: () => api.post<Recommendation>(`/projects/${pid}/recommendations`, { profile, ...brief }),
  });
  const plan = useQuery({
    queryKey: ["assessment-plan", pid, brief.assessment],
    enabled: open,
    queryFn: () => api.post<AssessmentPlan>(`/projects/${pid}/assessment:plan`, brief.assessment),
  });
  const route = useQuery({
    queryKey: ["routing", pid, profile, brief.purpose, brief.task, brief.priority],
    enabled: open && !!rec.data,
    queryFn: () => api.post<RoutePlan>(`/projects/${pid}/routing`, { profile, purpose: brief.purpose, task: brief.task, priority: brief.priority, snapshot_id: rec.data?.stats.snapshot_id }),
  });
  const r = rec.data;
  const ideaSnapshot = r?.stats.snapshot_id;
  const ideas = useQuery({ queryKey: ["source-ideas", pid, ideaSnapshot], enabled: open && !!ideaSnapshot, queryFn: () => api.get<SourceIdeas>(`/projects/${pid}/source-ideas?snapshot_id=${encodeURIComponent(ideaSnapshot ?? "")}`) });
  const selected = r?.candidates.find((c) => c.id === choice) ?? r?.candidates.find((c) => c.id === r.recommended);
  const preparationKey = JSON.stringify([pid, selected?.id, r?.stats.snapshot_id, profile, brief, answerMode, ollamaModel.trim(), answerMode === "ollama" && recoverCitation]);
  const prepared = buildPreparation?.key === preparationKey ? buildPreparation.result : null;
  const firstJob = useQuery({ queryKey: ["first-build-job", pid, prepared?.job_id], enabled: !!prepared?.job_id, queryFn: () => api.get<{ status: string }>(`/jobs/${prepared?.job_id}`), refetchInterval: q => q.state.data && !["queued","running"].includes(q.state.data.status) ? false : 800 });
  const firstBuild = useMutation({
    mutationFn: async (phase: "prepare" | "finish") => ({ key: preparationKey, result: await api.post<{ status: string; job_id: string | null; version_id?: string }>(`/projects/${pid}/first-build`, { phase, snapshot_id: r?.stats.snapshot_id, candidate_id: selected?.id, profile, ...brief, ollama_model: answerMode === "ollama" ? ollamaModel.trim() : null, recover_missing_citation: answerMode === "ollama" && recoverCitation }) }),
    onSuccess: out => { if (out.result.status === "active") { onClose(); nav(`/projects/${pid}/playground`); } else setBuildPreparation(out); },
  });
  const firstReady = prepared?.status === "ready" || firstJob.data?.status === "succeeded";
  const firstFailed = firstJob.isError || ["failed","cancelled","partial"].includes(firstJob.data?.status ?? "");
  const canFirst = draft.data?.etag === 1 && !draft.data?.active_version_id && !dirty;
  const create = useMutation({
    mutationFn: (values: Choice) => api.post<Comparison>(`/projects/${pid}/recommendations:experiment`, { ...values, snapshot_id: r?.stats.snapshot_id, profile, ...brief }),
    onSuccess: (out) => { onClose(); nav(`/projects/${pid}/experiments/${out.experiment_id}?prepare=${out.job_id}`); },
  });
  return <Modal open={open} onOpenChange={(v) => { if (!v && !create.isPending && !firstBuild.isPending) onClose(); }} title={tx("어떤 RAG를 만들까요?")} description={tx("자료를 바탕으로 출발점을 골라요. 실제 품질은 테스트한 뒤 확인할 수 있어요.")} footer={<>
    <Button onClick={onClose} disabled={create.isPending || firstBuild.isPending}>{tx("닫기")}</Button>
    <Button variant={canFirst ? "secondary" : "primary"} disabled={!selected || edited || extract.isPending || rec.isFetching || (dirty && !replace) || create.isPending} onClick={() => { if (selected) onApply(selected.spec); }}>{tx("선택한 구성으로 시작")}</Button>
  </>}>
    <div className="learning-stack">
      <Card title={tx("이 자료로 만들 수 있는 것")}>
        {!ideaSnapshot ? <p className="muted">{tx("검색에 사용할 자료를 준비하면 추천을 보여 드려요.")}</p> : ideas.isLoading ? <Spinner label={tx("자료를 살펴보는 중")} /> : ideas.isError ? <Notice tone="warn">{errorMessage(ideas.error)} <Button size="sm" onClick={() => void ideas.refetch()}>{tx("다시 시도")}</Button></Notice> : ideas.data && <>
          <p className="muted">{tx("검색에 사용할 자료 {0}/{1}개 · 분석 문자 {2}/{3} · 외부 API 호출 없음 · 추천은 검증 전 가설이에요.", ideas.data.sampled_documents, ideas.data.ready_documents, ideas.data.sampled_chars.toLocaleString("ko-KR"), ideas.data.total_chars.toLocaleString("ko-KR"))}</p>
          {ideas.data.unready_documents > 0 && <Notice tone="warn">{tx("아직 읽지 못한 자료 {0}개는 추천에 포함하지 않았어요.", ideas.data.unready_documents)}</Notice>}
          {ideas.data.table_documents > 0 && <Notice>{tx("표 자료가 있어요. 수치 집계는 직접 계산을 활용하고 검색 답변과 별도로 확인하세요.")}</Notice>}
          {ideas.data.ideas.length === 0 && <p>{tx("추천할 텍스트가 부족해요. 아래에서 목적을 직접 입력할 수 있어요.")}</p>}
          {ideas.data.ideas.map(idea => <Card key={idea.task} title={sx(idea.title)}>
            <p>{sx(idea.purpose)}</p><p className="muted">{tx("예상 질문: {0}", sx(idea.example_question))}</p>
            <details><summary>{tx("추천에 사용한 원문")}</summary>{idea.evidence.map(e => <p key={e.revision_id}><strong>{e.name}</strong> · {e.excerpt}</p>)}</details>
            <Button disabled={ideas.data?.snapshot_id !== ideaSnapshot || persist.isPending || create.isPending || extract.isPending || rec.isFetching} onClick={() => { persist.mutate({ purpose: sx(idea.purpose), task: idea.task, priority, assessment }); }}>{tx("이 목적 사용하기")}</Button>
          </Card>)}
          <p className="field__hint">{tx("선택한 스냅샷의 처음·중간·끝 표본을 분석해요. 최대 60개 리비전, 100만 자 초과 리비전은 제외해요. 전체 내용 분석이나 품질 보장은 아니에요.")}</p>
        </>}
      </Card>
      <Card title={tx("프로젝트 목적")}>
        <label htmlFor="rag-purpose">{tx("공모전·프로그램 목적과 해결할 문제")}</label>
        <textarea id="rag-purpose" className="input" rows={4} maxLength={3000} value={purpose} onChange={(e) => setPurpose(e.target.value)} placeholder={tx("예: 프린터 매뉴얼에서 모델별 오류 해결 절차를 찾고 후속 질문에도 근거를 제공한다.")} />
        <SelectField id="rag-task" label={tx("주요 과업")} value={task} onChange={(e) => setTask(e.target.value)} options={[{value:"auto",label:tx("목적에서 추정")}, {value:"technical",label:tx("기술지원·매뉴얼")}, {value:"temporal",label:tx("규정·시행일·버전 비교")}, {value:"conversation",label:tx("대화형 검색")}, {value:"complex",label:tx("복합 질문·근거 연결")}, {value:"semantic",label:tx("의미 검색·문서 탐색")}, {value:"general",label:tx("일반 문서 검색")}]} />
        <SelectField id="rag-priority" label={tx("우선 목표")} value={priority} onChange={(e) => setPriority(e.target.value)} options={[{value:"balanced",label:tx("균형")}, {value:"quality",label:tx("검색 품질")}, {value:"latency",label:tx("응답 속도")}]} />
        <Button disabled={create.isPending || extract.isPending || persist.isPending || rec.isFetching || !edited || !Number.isInteger(assessment.k) || assessment.k < 1 || assessment.k > 100} onClick={() => persist.mutate({purpose, task, priority, assessment})}>{tx("목적 분석 및 설계 추천")}</Button>
        {saved.data && <Button disabled={persist.isPending || create.isPending} onClick={() => { const b = saved.data!; setPurpose(b.purpose); setTask(b.task); setPriority(b.priority); setAssessment(b.assessment ?? DEFAULT_ASSESSMENT); setBrief({...b, assessment:b.assessment ?? DEFAULT_ASSESSMENT}); setChoice(null); setCompare(false); }}>{tx("저장된 프로젝트 목적 불러오기")}</Button>}
        {persist.isError && <Notice tone="err">{errorMessage(persist.error)}</Notice>}
        {edited && <p className="field__hint">{tx("목적 변경을 반영하려면 다시 분석하세요.")}</p>}
      </Card>
      <details className="report-controls">
        <summary>{tx("고급 설정 · 공모전 평가 방식")}</summary>
      <Card title={tx("공모전·프로젝트 평가 방식")}>
        <SelectField id="assessment-mode" label={tx("평가 방식")} value={assessment.mode} onChange={(e) => setAssessment({ ...assessment, mode: e.target.value })} options={[{value:"internal",label:tx("일반 프로젝트·자체 평가")}, {value:"benchmark",label:tx("정량 평가형 대회")}, {value:"product",label:tx("자유 주제·서비스 공모전")}, {value:"mixed",label:tx("정량 평가 + 서비스 심사")}]} />
        <SelectField id="assessment-questions" label={tx("주최 측 평가 문항")} value={assessment.question_source} onChange={(e) => setAssessment({ ...assessment, question_source: e.target.value })} options={[{value:"unknown",label:tx("아직 모름")}, {value:"provided",label:tx("공개 문항 제공")}, {value:"partial",label:tx("일부 문항 제공")}, {value:"none",label:tx("제공되지 않음")}]} />
        <label htmlFor="assessment-file">{tx("공고문·평가 규격 파일 (선택, 5MB)")}</label>
        <input id="assessment-file" type="file" accept=".pdf,.docx,.txt,.md,.csv,.json" disabled={extract.isPending || create.isPending} onChange={(e) => { const file = e.target.files?.[0]; if (file) { setExtracted(null); extract.mutate(file); } e.target.value = ""; }} />
        {extract.isPending && <Spinner label={tx("공고문 텍스트 추출 중")} />}
        {extract.isError && <Notice tone="err">{errorMessage(extract.error)}</Notice>}
        {extracted && <Notice tone="warn">{assessment.source_name} · {tx("추출 완료 · 원문 대조 필요{0}{1}", extracted.truncated ? tx(" · 24,000자 이후 생략") : "", extracted.needs_ocr_pages.length ? tx(" · OCR 필요 페이지 ") + extracted.needs_ocr_pages.join(", ") : "")}</Notice>}
        <label htmlFor="assessment-rules">{tx("공고문·제출 규격·제약 (검토 후 입력)")}</label>
        <textarea id="assessment-rules" className="input" rows={4} maxLength={24000} value={assessment.rules} onChange={(e) => setAssessment({ ...assessment, rules: e.target.value })} />
        <label htmlFor="assessment-criteria">{tx("공식 심사 기준·배점 (알려진 내용만)")}</label>
        <textarea id="assessment-criteria" className="input" rows={3} maxLength={6000} value={assessment.official_criteria} onChange={(e) => setAssessment({ ...assessment, official_criteria: e.target.value })} placeholder={tx("예: 기술 구현 40%, 문제 해결 30%, 발표 30% (원문에 있을 때만)")} />
        <p className="field__hint">{tx("공고문은 검색 대상 자료에 포함하지 않아요. 자동 배점 추출·공식 점수 계산은 하지 않아요.")}</p>
        <SelectField id="assessment-metric" label={tx("내부 검색 실험 주 지표")} value={assessment.primary_metric} onChange={(e) => setAssessment({ ...assessment, primary_metric: e.target.value })} options={["ndcg","recall","mrr","hit","precision","map"].map((m) => ({value:m,label:m}))} />
        <label htmlFor="assessment-k">{tx("내부 검색 평가 K (1~100)")}</label>
        <input id="assessment-k" className="input" type="number" min={1} max={100} value={assessment.k} onChange={(e) => setAssessment({ ...assessment, k: Number(e.target.value) })} />
      </Card>
      </details>
      <SelectField id="resource-profile" label={tx("PC 자원 (직접 선택)")} value={profile} onChange={(e) => { setProfile(e.target.value as Profile); setChoice(null); }} options={[{ value: "unknown", label: tx("모름 · 기본 로컬 구성") }, { value: "low", label: tx("저사양 · 처리 부담 최소화") }, { value: "normal", label: tx("일반 · 두 검색 방식 비교") }]} />
      {plan.isFetching ? <Spinner label={tx("평가 계획 준비 중")} /> : plan.isError ? <Notice tone="err">{errorMessage(plan.error)}</Notice> : null}
        {plan.data && <Card title={tx("평가·제출 준비 계획")}>
          <p>{tx("공식 기준:")}{" "}{plan.data.official_criteria_status === "user_entered_unverified" ? tx("직접 입력 · 원문 확인 필요") : tx("미입력")}{" "}{tx("· 공식 점수 미측정")}</p>
          {plan.data.official_criteria && <p className="muted">{plan.data.official_criteria}</p>}
          <p>{tx("내부 검색 실험: {0}@{1} · {2}", plan.data.internal_search.primary_metric, plan.data.internal_search.k, sx(plan.data.internal_search.scope))}</p>
          <ul>{plan.data.steps.map((step) => <li key={step}>{sx(step)}</li>)}</ul>
          {!!plan.data.product_checks.length && <p>{tx("자체 서비스 검증: {0}", plan.data.product_checks.map((x) => sx(x)).join(" · "))}</p>}
          <Link to={`/projects/${pid}/datasets`}>{tx("제공 문항 가져오기 또는 자체 평가셋 만들기")}</Link>
          <Button disabled={edited || extract.isPending} onClick={() => {
            const url = URL.createObjectURL(new Blob([JSON.stringify({ purpose: brief.purpose, assessment: plan.data, design: r?.design ?? null }, null, 2)], { type: "application/json" }));
            const link = document.createElement("a");
            link.href = url; link.download = "rag-assessment-plan.json"; document.body.appendChild(link); link.click(); link.remove();
            window.setTimeout(() => URL.revokeObjectURL(url), 1000);
          }}>{tx("검증 계획 JSON 저장")}</Button>
        </Card>}
      {rec.isFetching ? <Spinner label={tx("스냅샷 통계 분석 중")} /> : rec.isError ? <Notice tone="err">{errorMessage(rec.error)} <Link to={`/projects/${pid}/sources`}>{tx("자료 확인")}</Link></Notice> : r && <>
        <Card title={tx("자료 분석 · 규칙 v{0}", r.rule_version)}>
          <p>{tx("자료 {0}개 · 청크 {1}개 · 표 신호", r.stats.documents, r.stats.chunks)}{" "}{r.stats.table_signal ? tx("있음") : tx("미발견")}{" "}{tx("· 개정 리비전 문서 {0}개", r.stats.revised_documents)}</p>
          <p className="muted">{tx("언어 추정: {0} · 청크 {1}개 분석. 자원은 자동 측정하지 않아요.", LANGUAGES[r.stats.language] ?? r.stats.language, r.stats.sampled_chunks)}</p>
        </Card>
        {r.design && <Card title={tx("추천 과업 · {0}", sx(r.design.task_label))}>
          <p>{r.design.classification === "explicit" ? tx("직접 선택한 과업") : tx("목적 문구의 키워드 기반 추정")} · {r.design.matched_signals.join(", ") || tx("자동 추정 근거 없음")}</p>
          {!!r.design.other_matches.length && <Notice tone="warn">{tx("다른 과업 신호도 있어요. 주요 과업을 직접 선택해 확인하세요.")}</Notice>}
          <h3 className="section-title">{tx("검증해야 할 질문 유형")}</h3><p>{r.design.case_types.map((x) => sx(x)).join(" · ")}</p>
          <h3 className="section-title">{tx("평가 목표")}</h3><p>{r.design.metrics.map((x) => sx(x)).join(" · ")}</p>
          <h3 className="section-title">{tx("추가 준비·미검증 기술")}</h3><ul>{r.design.prerequisites.map((item) => <li key={item}>{sx(item)}</li>)}</ul>
          <p className="field__hint">{tx("고정 스냅샷·검수 dev 문항·검색 k={0} · 외부 모델 호출 없음. 목표 지표 중 미구현 항목은 이번 비교에서 측정하지 않아요.", r.assessment?.k ?? 5)}</p>
        </Card>}
        {r.warnings.map((w) => <Notice key={w} tone="warn">{sx(w)}</Notice>)}
        {route.isError ? <Notice tone="warn">{errorMessage(route.error)} <Button size="sm" onClick={() => void route.refetch()}>{tx("다시 시도")}</Button></Notice> : route.data ? <RouteCard pid={pid} plan={route.data} onUse={onApply} disabled={edited || (dirty && !replace) || create.isPending || firstBuild.isPending} /> : <Spinner label={tx("알맞은 방법을 고르는 중")} />}
        <div role="radiogroup" aria-label={tx("추천 구성 선택")} className="learning-stack">
          {r.candidates.map((c) => {
            const active = selected?.id === c.id;
            return (
              <Card key={c.id} className={`choice-card ${active ? "is-selected" : ""}`}>
                <button type="button" role="radio" aria-checked={active} className="choice-card__head" onClick={() => setChoice(c.id)}>
                  <strong>{sx(c.label)}</strong>
                  {r.recommended === c.id && <Badge tone="ok">{tx("추천")}</Badge>}
                  {active && <Badge tone="neutral">{tx("선택됨")}</Badge>}
                </button>
                <p>{c.reasons.map((x) => sx(x)).join(" · ")}</p>
                <p className="muted">{tx("{0} · 외부 API 비용 {1}원", c.tradeoffs.map((x) => sx(x)).join(" · "), c.cost_est)}</p>
              </Card>
            );
          })}
        </div>
        {dirty && <label className="checkbox"><input type="checkbox" checked={replace} onChange={(e) => setReplace(e.target.checked)} />{tx("저장하지 않은 현재 변경을 추천 구성으로 교체할게요.")}</label>}
      </>}
      {/* 추천을 다시 불러오는 동안에도 같은 입력란을 유지한다. 화면에서 뺐다 다시 그리면 입력 중이던 글자가 사라진다. */}
      {canFirst && (rec.isFetching || (!rec.isError && !!r)) && <Card emphasis title={tx("첫 RAG 만들기")}>
        <p>{tx("검색 후 답을 만드는 방식을 선택하세요. 두 방식 모두 외부 유료 API를 사용하지 않아요.")}</p>
        <SelectField id="first-answer-mode" label={tx("답변 방식")} value={answerMode} disabled={firstBuild.isPending} onChange={e => { setAnswerMode(e.target.value); setRecoverCitation(false); }} options={[{value:"extractive",label:tx("설치 없이 원문 문장 찾기 (기본)")},{value:"ollama",label:tx("내 PC 모델로 답변 작성하기")}]} />
        {answerMode === "ollama" ? <><label htmlFor="first-ollama-model">{tx("설치된 Ollama 모델 이름")}</label><input id="first-ollama-model" className="input" value={ollamaModel} maxLength={200} disabled={firstBuild.isPending} onChange={e => setOllamaModel(e.target.value)} placeholder={tx("예: qwen2.5:1.5b")} /><Notice>{tx("앱이 실행되는 PC의 Ollama가 필요해요. 모델은 자동 설치하지 않아요. 자료 준비 및 구성 적용 전에 연결과 설치 여부를 확인해요. 답변 품질은 평가 전이에요.")}</Notice><label className="checkbox"><input type="checkbox" aria-describedby="first-recovery-hint" checked={recoverCitation} disabled={firstBuild.isPending} onChange={e => setRecoverCitation(e.target.checked)} /><span>{tx("인용 누락 시 로컬 모델로 한 번 다시 답변하기 (실험)")}</span></label><p id="first-recovery-hint" className="field__hint">{tx("기본값은 꺼짐. 인용을 빠뜨린 답변만 다시 요청하며 응답 시간이 늘어날 수 있어요. 유료 API에는 적용하지 않으며 정답을 보장하지 않아요.")}</p></> : <Notice>{tx("복합 질문이나 요약에는 원문 추출만으로 답하기 어려울 수 있어요. 첫 질문 후 평가를 통해 품질을 확인하세요.")}</Notice>}
        <Button variant="primary" disabled={!selected || edited || persist.isPending || rec.isFetching || firstBuild.isPending || create.isPending || (answerMode === "ollama" && !ollamaModel.trim()) || (!!prepared && !firstReady && !firstFailed)} onClick={() => firstBuild.mutate(firstReady ? "finish" : "prepare")}>{firstReady ? tx("첫 구성 적용하고 질문하기") : prepared && !firstFailed ? tx("자료를 준비하고 있어요…") : tx("자료 준비하기")}</Button>
        {prepared && <p className="muted" role="status">{firstReady ? tx("준비됐어요. 첫 구성을 적용할 수 있어요.") : firstFailed ? tx("준비 상태를 확인하지 못했어요. 다시 시도하거나 실행 이력을 확인하세요.") : tx("색인을 만드는 중이에요.")}</p>}
        {firstJob.isError && <Notice tone="warn">{errorMessage(firstJob.error)} <Button size="sm" onClick={() => void firstJob.refetch()}>{tx("상태 다시 확인")}</Button></Notice>}
        {firstBuild.isError && <Notice tone="err">{errorMessage(firstBuild.error)}</Notice>}
        {prepared && <Button size="sm" onClick={() => setBuildPreparation(null)}>{tx("다른 구성으로 준비")}</Button>}
      </Card>}
      {!rec.isFetching && !rec.isError && r && <>
        <Button disabled={edited || create.isPending || firstBuild.isPending} onClick={() => setCompare(!compare)}>{tx("세 구성 모두 실험으로")}</Button>
        {compare && !edited && <ExperimentChoice pid={pid} submit={(values) => create.mutate(values)} pending={create.isPending} error={create.error} k={r.assessment?.k ?? 5} />}
      </>}
    </div>
  </Modal>;
}
