// G03: 구성만 재사용. 성능은 참고 메타데이터, 원문·문항·실행 이력 미복사.
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api, errorMessage, type Project } from "../api/client";
import { Badge, Button, Card, EmptyState, Notice, SelectField, Spinner, TextField } from "../components/ui";
import { Modal } from "../components/Modal";
import { type Draft, type Spec, type NodeTypeInfo } from "../features/builder/types";
import { translate, useI18n } from "../i18n";
import { NewProjectModal } from "./NewProjectModal";
import { sx, templateText, tx, txLang, useLang } from "../i18n/tx";

export type TemplateInfo = { id: string; name: string; purpose: string; spec: Spec; config_hash: string; source: string;
  required_models: string[]; cost_est: number | null; use_count: number; warnings: string[];
  recorded_metrics: { metric: string; value: number; eligible: number; n: number; dataset: string; version: number; split: string | null; k: number } | null };
type LibraryModel = { id: string; status: string; artifact: { size: number } | null };
const query = () => api.get<TemplateInfo[]>("/templates");
const defaultQuery = () => api.get<{ template_id: string }>("/templates/default");
const cost = (t: TemplateInfo) => t.cost_est === null ? tx("— 미측정") : tx("0원 · 외부 LLM 없음");

function nodeLabel(type: string, types: NodeTypeInfo[] | undefined): string {
  const key = `node.${type}.label`;
  const named = translate(txLang(), key);
  return named === key ? types?.find((v) => v.type === type)?.label ?? type : named;
}

function Preview({ t }: { t: TemplateInfo }) {
  useLang();
  const types = useQuery({ queryKey: ["node-types"], queryFn: () => api.get<NodeTypeInfo[]>("/node-types") });
  const model = useQuery({ queryKey: ["model-library"], queryFn: () => api.get<LibraryModel>("/models"), enabled: t.required_models.includes("onnx.e5_small_q8") });
  const m = t.recorded_metrics;
  return <Card title={templateText(t, t.name)}>
    <p>{templateText(t, t.purpose) || tx("용도 미입력")}</p>
    <dl className="kv"><dt>{tx("출처")}</dt><dd>{sx(t.source)}</dd><dt>{tx("노드")}</dt><dd>{tx("{0}개", t.spec.nodes.length)}</dd><dt>{tx("구성 해시")}</dt><dd className="mono">{t.config_hash}</dd><dt>{tx("사용 중인 프로젝트")}</dt><dd>{tx("{0}개", t.use_count)}</dd><dt>{tx("예상 API 비용")}</dt><dd>{cost(t)}</dd></dl>
    <h3 className="section-title">{tx("저장 당시 검색 성능")}</h3>
    {m ? <><p>{tx("Recall@{0} {1} · 평가 {2}/{3}문항", m.k, m.value.toFixed(2), m.eligible, m.n)}</p><p className="muted">{m.dataset} v{m.version} · {m.split ?? tx("전체")}</p></> : <p className="muted">{tx("— 미측정")}</p>}
    <Notice>{tx("참고 기록이에요. 내 자료에서는 다시 평가해야 해요.")}</Notice>
    <h3 className="section-title">{tx("필요한 모델")}</h3>
    {!t.required_models.length && <p>{tx("별도 모델 설치 없음")}</p>}
    {t.required_models.map((id) => <div className="row wrap" key={id}><span>{id}</span>{id === "hash" ? <Badge tone="warn">{tx("테스트용")}</Badge> : id === "onnx.e5_small_q8" ? <><Badge tone={model.data?.status === "installed" ? "ok" : "warn"}>{model.data ? model.data.status === "installed" ? tx("설치됨") : tx("설치 필요") : tx("— 확인 중")}</Badge><span className="muted">{model.data?.artifact ? (model.data.artifact.size / 1024 ** 2).toFixed(1) + " MiB" : tx("용량 — 미확인")}</span><Link to="/settings/library">{tx("모델 관리")}</Link></> : <><Badge>{tx("설치 여부 — 미측정")}</Badge><Link to="/settings/models">{tx("AI 모델·API")}</Link></>}</div>)}
    {model.isError && <Notice tone="warn">{tx("모델 설치 상태를 확인하지 못했어요.")}</Notice>}
    <h3 className="section-title">{tx("구성 미리보기")}</h3>
    {(["offline", "online"] as const).map((lane) => <div key={lane}><p className="muted">{lane === "offline" ? tx("구축 레인") : tx("질문 레인")}</p><div className="row wrap">{t.spec.nodes.filter((n) => t.spec.lanes[lane].includes(n.id)).map((n) => <Badge key={n.id}>{nodeLabel(n.type, types.data)} · {n.id}</Badge>)}</div></div>)}
    <details><summary>{tx("연결 및 파라미터 (JSON)")}</summary><pre className="json" tabIndex={0}>{JSON.stringify(t.spec, null, 2)}</pre></details>
    {t.warnings.map((w) => <Notice key={w} tone="warn">{sx(w)}</Notice>)}
  </Card>;
}

export function SaveTemplateButton({ pid, vid, seq }: { pid: string; vid: string; seq: number }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false), [name, setName] = useState(""), [purpose, setPurpose] = useState("");
  const m = useMutation({ mutationFn: () => api.post<TemplateInfo>(`/projects/${pid}/templates`, { version_id: vid, name, purpose }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["templates"] }); } });
  return <><Button size="sm" onClick={() => { m.reset(); setName(""); setPurpose(""); setOpen(true); }}>{t("builder.template.save")}</Button>
    <Modal open={open} onOpenChange={(v) => !m.isPending && setOpen(v)} title={t("builder.template.modalTitle", { seq })} description={t("builder.template.modalDesc")}
      footer={<><Button onClick={() => setOpen(false)} disabled={m.isPending}>{t("builder.template.close")}</Button>{!m.data && <Button variant="primary" disabled={!name.trim() || m.isPending} onClick={() => m.mutate()}>{t("builder.template.submit")}</Button>}</>}>
      {m.data ? <><Notice tone="ok">{t("builder.template.saved")}</Notice>{m.data.warnings.map((w) => <Notice tone="warn" key={w}>{sx(w)}</Notice>)}<Link to="/templates" onClick={() => setOpen(false)}>{t("builder.template.viewLibrary")}</Link></> :
        <><TextField id={`tpl-name-${vid}`} label={t("builder.template.name")} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} /><TextField id={`tpl-purpose-${vid}`} label={t("builder.template.purpose")} value={purpose} maxLength={400} onChange={(e) => setPurpose(e.target.value)} />{m.isError && <Notice tone="err">{errorMessage(m.error)}</Notice>}</>}
    </Modal></>;
}

export function TemplatesPage() {
  useLang();
  const qc = useQueryClient(), nav = useNavigate(), [search] = useSearchParams();
  const q = useQuery({ queryKey: ["templates"], queryFn: query });
  const [selected, setSelected] = useState(""), [newOpen, setNewOpen] = useState(false), [applyOpen, setApplyOpen] = useState(false);
  const [pid, setPid] = useState(search.get("project") ?? ""), [file, setFile] = useState<File | null>(null);
  const projects = useQuery({ queryKey: ["projects", "template-apply"], queryFn: () => api.get<Project[]>("/projects"), enabled: applyOpen });
  const draft = useQuery({ queryKey: ["template-draft", pid], queryFn: () => api.get<Draft>(`/projects/${pid}/pipelines/default/draft`), enabled: applyOpen && !!pid, staleTime: 0 });
  const t = q.data?.find((v) => v.id === selected) ?? q.data?.[0];
  const [fileError, setFileError] = useState("");
  const imp = useMutation({ mutationFn: async (source: File) => {
    if (source.size > 1024 * 1024) throw new Error(tx("JSON 파일은 1MiB 이하로 선택하세요."));
    let value: unknown;
    try { value = JSON.parse(await source.text()); } catch { throw new Error(tx("JSON 형식을 확인하세요.")); }
    return api.post<TemplateInfo>("/templates:import", value);
  }, onSuccess: (v) => { qc.invalidateQueries({ queryKey: ["templates"] }); setSelected(v.id); setFile(null); } });
  const exportTemplate = useMutation({ mutationFn: async (id: string) => {
    const body = await api.get<unknown>(`/templates/${id}/export`);
    const url = URL.createObjectURL(new Blob([JSON.stringify(body, null, 2)], { type: "application/json" }));
    const a = document.createElement("a"); a.href = url; a.download = `${id}.json`; a.click(); URL.revokeObjectURL(url);
  } });
  const apply = useMutation({ mutationFn: () => api.post<Draft>(`/templates/${t!.id}:apply`, { project_id: pid, etag: draft.data!.etag, confirm: true }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["draft", pid] }); qc.invalidateQueries({ queryKey: ["templates"] }); setApplyOpen(false); nav(`/projects/${pid}/builder`); } });
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)}</Notice>;
  if (!q.data || !t) return <Spinner />;
  return <div className="page page--wide">
    <header className="page__head"><div><h1 className="page__title">{tx("템플릿 라이브러리")}</h1><p className="page__sub">{tx("검증된 구성을 다른 프로젝트에 복사하세요. 원문과 평가 실행은 다시 준비해요.")}</p></div><Link to="/settings/pipeline">{tx("기본 템플릿 설정")}</Link></header>
    <div className="grid-cols-2">
      <Card title={tx("구성 목록")}>
        {q.data.map((v) => <button type="button" key={v.id} className="template-choice choice" aria-pressed={v.id === t.id} onClick={() => setSelected(v.id)}>
          <span className="choice__title">{templateText(v, v.name)}</span><span className="choice__body">{templateText(v, v.purpose) || tx("용도 미입력")}</span>
          <span className="muted">{tx("{0} · {1}개 노드 ·", sx(v.source), v.spec.nodes.length)}{" "}{v.recorded_metrics ? `Recall ${v.recorded_metrics.value.toFixed(2)} (${v.recorded_metrics.eligible}/${v.recorded_metrics.n})` : tx("성능 —")}</span>
        </button>)}
        <div className="field"><TextField id="template-json" label={tx("템플릿 JSON 파일")} type="file" accept=".json,application/json" onChange={(e) => { setFile(e.target.files?.[0] ?? null); setFileError(""); imp.reset(); }} /></div>
        <Button disabled={!file || imp.isPending} onClick={() => file && imp.mutate(file, { onError: (e) => setFileError(e instanceof Error ? e.message : tx("가져오지 못했어요.")) })}>{tx("JSON 가져오기")}</Button>
        {fileError && <Notice tone="err">{fileError}</Notice>}
        {imp.isSuccess && <Notice tone="ok">{tx("템플릿을 가져왔어요.")}</Notice>}
      </Card>
      <div><Preview t={t} /><Card title={tx("이 구성 사용하기")}><div className="row wrap"><Button variant="primary" onClick={() => setNewOpen(true)}>{tx("이 템플릿으로 새 프로젝트")}</Button><Button onClick={() => { apply.reset(); setApplyOpen(true); }}>{tx("현재 프로젝트에 적용")}</Button><Button disabled={exportTemplate.isPending} onClick={() => exportTemplate.mutate(t.id)}>{tx("JSON 내보내기")}</Button></div>{exportTemplate.isError && <Notice tone="err">{errorMessage(exportTemplate.error)}</Notice>}</Card></div>
    </div>
    <NewProjectModal mode={newOpen ? "template" : null} templateId={t.id} onClose={() => setNewOpen(false)} />
    <Modal open={applyOpen} onOpenChange={(v) => !apply.isPending && setApplyOpen(v)} title={tx("프로젝트 초안에 적용")} description={tx("현재 저장된 초안을 이 구성으로 교체해요. 저장 버전·활성 버전·원문·평가 기록은 유지돼요.")}
      footer={<><Button disabled={apply.isPending} onClick={() => setApplyOpen(false)}>{tx("취소")}</Button><Button variant="primary" disabled={!pid || !draft.data || draft.isFetching || draft.isError || apply.isPending || !projects.data?.some((p) => p.id === pid)} onClick={() => apply.mutate()}>{tx("초안 교체 확인")}</Button></>}>
      <SelectField id="template-target" label={tx("적용할 프로젝트")} value={pid} onChange={(e) => setPid(e.target.value)} options={[{ value: "", label: tx("프로젝트 선택") }, ...(projects.data ?? []).map((p) => ({ value: p.id, label: p.name }))]} />
      {projects.data?.length === 0 && <EmptyState title={tx("프로젝트가 없어요")} body={tx("새 프로젝트를 먼저 만들어 주세요.")} />}
      {draft.data && <p className="muted">{tx("기존 초안 노드 {0}개 → 새 구성 {1}개", draft.data.spec.nodes.length, t.spec.nodes.length)}</p>}
      {draft.isFetching && <Spinner />}{(apply.isError || draft.isError || projects.isError) && <Notice tone="err">{errorMessage(apply.error ?? draft.error ?? projects.error)}</Notice>}
    </Modal>
  </div>;
}

export function DefaultTemplatePanel() {
  useLang();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["templates"], queryFn: query });
  const def = useQuery({ queryKey: ["default-template"], queryFn: defaultQuery });
  const [edit, setEdit] = useState<string | null>(null);
  const save = useMutation({ mutationFn: (id: string) => api.patch<{ template_id: string }>("/templates/default", { template_id: id }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["default-template"] }); setEdit(null); } });
  if (q.isError || def.isError) return <Notice tone="err">{errorMessage(q.error ?? def.error)}</Notice>;
  if (!q.data || !def.data) return <Spinner />;
  const id = edit ?? def.data.template_id;
  const t = q.data.find((x) => x.id === id);
  return <><Card title={tx("새 프로젝트 기본 템플릿")}><SelectField id="default-template" label={tx("기본 구성")} value={id} onChange={(e) => setEdit(e.target.value)} options={q.data.map((v) => ({ value: v.id, label: tx("{0} · 사용 {1}개", templateText(v, v.name), v.use_count) }))} />
    <Notice>{tx("새 프로젝트에만 복사돼요. 기존 초안이나 저장 버전에는 전파되지 않아요. 샘플 프로젝트는 비교 재현을 위해 고정 구성을 사용해요.")}</Notice>
    <div className="row"><Button variant="primary" disabled={save.isPending || id === def.data.template_id} onClick={() => save.mutate(id)}>{tx("기본값 저장")}</Button><Link to="/templates">{tx("템플릿 관리")}</Link></div>
    {save.isSuccess && <Notice tone="ok">{tx("기본 템플릿을 저장했어요.")}</Notice>}{save.isError && <Notice tone="err">{errorMessage(save.error)}</Notice>}</Card>{t && <Preview t={t} />}</>;
}
