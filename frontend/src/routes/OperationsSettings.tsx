// STEP12: 실제 모델·DB·컴퓨팅·백업·진단·회귀 API 연결
import { useState } from "react";
import { UnsavedGuard } from "../components/UnsavedGuard";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { api, ApiError, csrfHeaders, errorMessage, type EvaluationListItem, type Project, type SystemInfo } from "../api/client";
import { Badge, Button, Card, Checkbox, Notice, SelectField, Spinner, TextField } from "../components/ui";
import { Modal } from "../components/Modal";
import { tx, useLang, localeTag, sx } from "../i18n/tx";

type Model = { read_only?: boolean; id: string; name: string; repository: string; status: "installed" | "missing"; test_model: string;
  artifact: { revision: string; license: string | null; size: number; files: Record<string, { size: number; sha256: string }> } | null;
  usage: { project_id: string; name: string; drafts: string[]; versions: string[]; indexes: { id: string; status: string; revisions: string[] }[] }[] };
type Db = { dialect: string; connected: boolean; journal_mode: string | null; integrity_ok: boolean | null; vector_extension: boolean; vector_backend: string };
type Resources = { cpu_threads: number | null; ram_bytes: number | null; gpu: string | null; disk_free: number; concurrent_jobs: number; embedding_batch: number; memory_limit: number | null };
type Compute = { embedding_batch: number; concurrent_jobs: number };
type Storage = { projects: number; models: number; backups: number; disk_free: number };
type Backup = { id: string; project_id: string | null; project_name: string; created_at: string | null; size: number; sha256: string | null };
type Imported = { project_id: string; source_project_id: string; archive_sha256: string; safety_backup?: Backup | null };
type Diagnostic = { checks: { label: string; ok: boolean | null }[]; versions: Record<string, string | null>; python: string };
type Regression = { compared: number; status: string; worse: { case_id: string; metric: string; before: number; after: number }[] };

function bytes(n: number | null) {
  return n === null ? "—" : n >= 1024 ** 3 ? (n / 1024 ** 3).toFixed(2) + " GiB" : (n / 1024 ** 2).toFixed(2) + " MiB";
}
function Result({ ok }: { ok: boolean | null }) {
  useLang();
  return <Badge tone={ok === null ? "neutral" : ok ? "ok" : "err"}>{ok === null ? tx("— 미측정") : ok ? tx("정상") : tx("확인 필요")}</Badge>;
}
function ErrorNotice({ error }: { error: unknown }) {
  return error ? <Notice tone="err">{errorMessage(error)}</Notice> : null;
}
async function checkedResponse(res: Response) {
  if (!res.ok) {
    const json = await res.json().catch(() => null);
    if (json?.error) throw new ApiError(res.status, json.error);
    throw new Error(tx("요청 실패"));
  }
  return res;
}

function Library() {
  return <><ModelCard endpoint="/models" /><ModelCard endpoint="/models/cross" />
    <ModelCard endpoint="/models/optional/onnx.bge_m3_q8" /><ModelCard endpoint="/models/optional/onnx.bge_reranker_v2_m3_q8" />
    {["ko_gate", "ko_span", "en"].map((key) => <ModelCard key={key} endpoint={`/models/optional/reader.${key}`} />)}</>;
}

function ModelCard({endpoint}:{endpoint:string}) {
  useLang();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["model-library",endpoint], queryFn: () => api.get<Model>(endpoint) });
  const [confirm, setConfirm] = useState<"install" | "delete" | null>(null);
  const [agreed, setAgreed] = useState(false);
  const install = useMutation({ mutationFn: (id: string) => api.post<Model>(`/models/${id}:download`, { confirm: true }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["model-library"] }); setConfirm(null); } });
  const del = useMutation({ mutationFn: (id: string) => api.del<Model>(`/models/${id}?confirm=true`),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["model-library"] }); setConfirm(null); } });
  const verify = useMutation({ mutationFn: (id: string) => api.post<{ valid: boolean }>(`/models/${id}:verify`) });
  if (q.isError) return <ErrorNotice error={q.error} />;
  if (!q.data) return <Spinner />;
  const m = q.data;
  const busy = install.isPending || del.isPending || verify.isPending;
  return <>
    <Card title={endpoint==="/models/cross"?tx("Cross-Encoder 재순위 모델"):endpoint==="/models"?tx("모델 라이브러리"):sx(m.name)}>
      <p>{m.read_only ? tx("배포에 포함한 경량 모델이에요. 변경은 로컬에서 모델을 검증한 뒤 다시 배포해야 해요.") : tx("로컬에서 사용하는 모델이에요. 설치된 모델만 Studio에서 실행해요.")}</p>
      <div className="row"><strong>{sx(m.name)}</strong><Badge tone={m.artifact ? "ok" : "warn"}>{m.artifact ? tx("설치됨") : tx("설치 필요")}</Badge></div>
      <dl className="kv"><dt>{tx("저장소")}</dt><dd>{m.repository}</dd><dt>{tx("용량")}</dt><dd>{bytes(m.artifact?.size ?? null)}</dd><dt>{tx("라이선스")}</dt><dd>{m.artifact?.license ?? "—"}</dd><dt>revision</dt><dd className="mono">{m.artifact?.revision ?? "—"}</dd></dl>
      <div className="row">
        <Button variant="primary" disabled={busy || m.read_only} onClick={() => { setAgreed(false); setConfirm("install"); }}>{m.artifact ? tx("설치 파일 복구") : tx("모델 다운로드")}</Button>
        <Button disabled={!m.artifact || busy} onClick={() => verify.mutate(m.id)}>{tx("SHA-256 검사")}</Button>
        <Button variant="danger" disabled={!m.artifact || busy || m.read_only} onClick={() => { setAgreed(false); setConfirm("delete"); }}>{tx("모델 삭제")}</Button>
      </div>
      {verify.data && <Notice tone={verify.data.valid ? "ok" : "err"}>{verify.data.valid ? tx("설치 파일의 해시가 기록과 일치해요.") : tx("해시가 일치하지 않아요. 설치 파일을 복구하세요.")}</Notice>}
      <ErrorNotice error={verify.error} />
      {m.artifact && <details><summary>{tx("파일별 SHA-256")}</summary>{Object.entries(m.artifact.files).map(([name, v]) => <p key={name} className="muted">{name} · {bytes(v.size)} · {v.sha256}</p>)}</details>}
      <p className="muted">{sx(m.test_model)}</p>
    </Card>
    <Card title={tx("영향받는 프로젝트")}>
      {m.usage.length === 0 ? <p className="muted">{tx("이 모델을 참조하는 프로젝트가 없어요.")}</p> : m.usage.map((u) => <div key={u.project_id}>
        <Link to={`/projects/${u.project_id}/builder`}>{u.name}</Link>
        <p className="muted">{tx("초안 {0}개 · 저장 버전 {1}개 · 색인 {2}개", u.drafts.length, u.versions.length, u.indexes.length)}</p>
        {u.indexes.map((x) => <p key={x.id} className="muted mono">{x.id} · {x.status === "model_missing" ? tx("모델 설치 필요") : x.status}</p>)}
      </div>)}
    </Card>
    <Modal open={confirm !== null} onOpenChange={(open) => { if (!open && !busy) setConfirm(null); }} title={confirm === "delete" ? tx("모델을 삭제할까요?") : tx("모델을 다운로드할까요?")}
      description={confirm === "delete" ? tx("원문·색인은 보존되지만 영향을 받는 검색 구성을 실행할 수 없어요. 같은 revision을 설치하면 다시 사용할 수 있어요.") : tx("Hugging Face 공개 저장소에서 모델 파일을 받아요. 프로젝트 자료·API 키는 보내지 않아요.")}
      footer={<><Button disabled={busy} onClick={() => setConfirm(null)}>{tx("취소")}</Button><Button variant={confirm === "delete" ? "danger" : "primary"} disabled={!agreed || busy}
        onClick={() => confirm === "delete" ? del.mutate(m.id) : install.mutate(m.id)}>{busy ? tx("처리 중…") : confirm === "delete" ? tx("삭제") : tx("다운로드")}</Button></>}>
      {confirm === "delete" && <p>{tx("영향받는 프로젝트 {0}개 · 색인 {1}개", m.usage.length, m.usage.reduce((n, u) => n + u.indexes.length, 0))}</p>}
      <Checkbox id={endpoint==="/models/cross"?"cross-model-confirm":endpoint==="/models"?"model-confirm":`${m.id}-confirm`} checked={agreed} onChange={(e) => setAgreed(e.target.checked)} label={tx("영향 범위와 작업 내용을 확인했어요.")} />
      <ErrorNotice error={install.error ?? del.error} />
    </Modal>
  </>;
}

function Database() {
  useLang();
  const q = useQuery({ queryKey: ["db-info"], queryFn: () => api.get<Db>("/storage/db") });
  const check = useMutation({ mutationFn: () => api.post<Db>("/storage/db:check") });
  const d = check.data ?? q.data;
  if (q.isError) return <ErrorNotice error={q.error} />;
  if (!d) return <Spinner />;
  return <><Card title={tx("데이터베이스 상태")}>
    <dl className="kv"><dt>{tx("DB 종류")}</dt><dd>{d.dialect}</dd><dt>{tx("연결")}</dt><dd><Result ok={d.connected} /></dd><dt>{tx("저널 모드")}</dt><dd>{d.journal_mode ?? "N/A"}</dd><dt>{tx("무결성 검사")}</dt><dd><Result ok={d.integrity_ok} /></dd></dl>
    <Button onClick={() => check.mutate()} disabled={check.isPending}>{check.isPending ? tx("검사 중…") : tx("무결성 검사")}</Button><ErrorNotice error={check.error} />
  </Card><Card title={tx("벡터 저장 방식")}><dl className="kv"><dt>{tx("현재 백엔드")}</dt><dd>{d.vector_backend === "pgvector" ? tx("pgvector 정확 검색") : tx("NumPy 정확 검색")}</dd><dt>{tx("pgvector 확장")}</dt><dd>{d.vector_extension ? tx("설치 확인") : tx("미설치 / 해당 없음")}</dd></dl><Notice>{tx("로컬은 NumPy를 사용해요. 원격 pgvector 실서비스 연결은 배포 단계에서 확인해야 해요. 벡터 백엔드는 실행 모드에 따라 결정돼요.")}</Notice></Card></>;
}

function ComputePanel() {
  useLang();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["resources"], queryFn: () => api.get<Resources>("/system/resources") });
  const cfg = useQuery({ queryKey: ["settings", "compute"], queryFn: () => api.get<Compute>("/settings/compute") });
  const [edit, setEdit] = useState<string | null>(null);
  const save = useMutation({ mutationFn: (batch: number) => api.patch<Compute>("/settings/compute", { embedding_batch: batch }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["settings", "compute"] }); setEdit(null); } });
  if (q.isError || cfg.isError) return <ErrorNotice error={q.error ?? cfg.error} />;
  if (!q.data || !cfg.data) return <Spinner />;
  const r = q.data, batch = edit ?? String(cfg.data.embedding_batch), n = Number(batch);
  const valid = Number.isInteger(n) && n >= 1 && n <= 128;
  return <><UnsavedGuard dirty={batch !== String(cfg.data.embedding_batch)} /><Card title={tx("이 PC의 컴퓨팅 자원")}><dl className="kv"><dt>{tx("논리 CPU")}</dt><dd>{r.cpu_threads ?? "—"}</dd><dt>{tx("설치 RAM")}</dt><dd>{bytes(r.ram_bytes)}</dd><dt>GPU</dt><dd>{tx("— 미측정")}</dd><dt>{tx("디스크 여유")}</dt><dd>{bytes(r.disk_free)}</dd></dl></Card>
  <Card title={tx("실행 설정")}><TextField id="compute-batch" label={tx("ONNX 임베딩 배치 크기")} type="number" min={1} max={128} value={batch} onChange={(e) => setEdit(e.target.value)}
    hint={tx("작업이 없을 때 변경할 수 있어요. 다음 임베딩 실행에 적용돼요.")} error={!valid ? tx("1~128 사이 정수를 입력하세요.") : null} />
    <p>{tx("동시 작업 1개(로컬 worker 고정) · 메모리 상한 — 미지원")}</p><Button variant="primary" disabled={!valid || save.isPending} onClick={() => save.mutate(n)}>{tx("저장")}</Button>
    {save.isSuccess && <Notice tone="ok">{tx("실행 설정을 저장했어요.")}</Notice>}<ErrorNotice error={save.error} /></Card></>;
}

export function ProjectArchiveActions({ pid }: { pid: string }) {
  useLang();
  const [agree, setAgree] = useState(false);
  const save = useMutation({ mutationFn: () => api.post<Backup>(`/projects/${pid}:backup`) });
  const download = useMutation({ mutationFn: async () => {
    const res = await checkedResponse(await fetch(`/api/v1/projects/${pid}:export-project`, { method: "POST", headers: csrfHeaders() }));
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement("a"); a.href = url; a.download = `${pid}.rsproj`; a.click(); URL.revokeObjectURL(url);
  } });
  return <Card title={tx("백업·프로젝트 이동")}>
    <p>{tx("원문·스냅샷·색인·평가 이력을 포함해요. 앱 비밀 설정, 비용 원장, 별도 생성 패키지와 설치 모델은 제외해요. 원문 자체에 민감 정보가 있으면 파일에도 남아요.")}</p>
    <Checkbox id="archive-consent" label={tx("원문이 포함된 파일을 이 PC에 저장하는 것을 확인했어요.")} checked={agree} onChange={(e) => setAgree(e.target.checked)} />
    <div className="row"><Button disabled={!agree || save.isPending} onClick={() => save.mutate()}>{tx("백업 만들기")}</Button><Button disabled={!agree || download.isPending} onClick={() => download.mutate()}>{tx(".rsproj 내보내기")}</Button><Link to="/settings/storage">{tx("저장소·백업")}</Link></div>
    {save.data && <Notice tone="ok">{tx("백업을 만들었어요.")}{" "}<a href={`/api/v1/backups/${save.data.id}/download`}>{tx("파일 받기")}</a></Notice>}
    <ErrorNotice error={save.error ?? download.error} />
  </Card>;
}

function StoragePanel() {
  useLang();
  const nav = useNavigate(), qc = useQueryClient();
  const q = useQuery({ queryKey: ["storage-info"], queryFn: () => api.get<Storage>("/storage") });
  const backups = useQuery({ queryKey: ["backups"], queryFn: () => api.get<Backup[]>("/backups") });
  const projects = useQuery({ queryKey: ["projects", "backup-select"], queryFn: () => api.get<Project[]>("/projects?include_archived=true") });
  const [pid, setPid] = useState(""), [file, setFile] = useState<File | null>(null), [restore, setRestore] = useState<Backup | null>(null);
  const [agreed, setAgreed] = useState(false);
  const refresh = () => { qc.invalidateQueries({ queryKey: ["backups"] }); qc.invalidateQueries({ queryKey: ["storage-info"] }); qc.invalidateQueries({ queryKey: ["projects"] }); };
  const create = useMutation({ mutationFn: () => api.post<Backup>("/backups", { project_id: pid }), onSuccess: refresh });
  const clear = useMutation({ mutationFn: () => api.post<{ removed: number }>("/storage/cache:clear"), onSuccess: refresh });
  const recover = useMutation({ mutationFn: (id: string) => api.post<Imported>(`/backups/${id}:restore`, { confirm: true }),
    onSuccess: (v) => { refresh(); setRestore(null); nav(`/projects/${v.project_id}`); } });
  const imp = useMutation({ mutationFn: async (source: File) => {
    const form = new FormData(); form.append("file", source);
    const res = await checkedResponse(await fetch("/api/v1/projects:import", { method: "POST", headers: csrfHeaders(), body: form }));
    return (await res.json()).data as Imported;
  }, onSuccess: (v) => { refresh(); nav(`/projects/${v.project_id}`); } });
  if (q.isError) return <ErrorNotice error={q.error} />;
  return <>
    <Card title={tx("저장소 사용량")}>{q.data ? <dl className="kv"><dt>{tx("프로젝트 파일")}</dt><dd>{bytes(q.data.projects)}</dd><dt>{tx("모델")}</dt><dd>{bytes(q.data.models)}</dd><dt>{tx("백업")}</dt><dd>{bytes(q.data.backups)}</dd><dt>{tx("디스크 여유")}</dt><dd>{bytes(q.data.disk_free)}</dd></dl> : <Spinner />}
      <Button disabled={clear.isPending} onClick={() => clear.mutate()}>{tx("중단된 모델 다운로드 임시 파일 비우기")}</Button>
      {clear.data && <Notice tone="ok">{tx("임시 폴더 {0}개를 정리했어요. 원문과 색인은 유지돼요.", clear.data.removed)}</Notice>}<ErrorNotice error={clear.error} />
    </Card>
    <Card title={tx("프로젝트 백업")}>
      <SelectField id="backup-project" label={tx("백업할 프로젝트")} value={pid} onChange={(e) => setPid(e.target.value)} options={[{ value: "", label: tx("선택하세요") }, ...(projects.data ?? []).map((p) => ({ value: p.id, label: p.name }))]} />
      <Button variant="primary" disabled={!pid || create.isPending} onClick={() => create.mutate()}>{tx("선택 프로젝트 백업")}</Button><ErrorNotice error={create.error ?? projects.error} />
      {create.data && <Notice tone="ok">{tx("백업을 만들었어요.")}</Notice>}
      <ErrorNotice error={backups.error} />
      {backups.data?.length === 0 && <p className="muted">{tx("아직 백업이 없어요.")}</p>}
      {(backups.data ?? []).map((b) => <div key={b.id}>
        <strong>{b.project_name}</strong><p className="muted">{b.created_at ? new Date(b.created_at).toLocaleString(localeTag()) : "—"} · {bytes(b.size)}</p>
        <div className="row">{b.sha256 && <a href={`/api/v1/backups/${b.id}/download`}>{tx("파일 받기")}</a>}<Button size="sm" disabled={!b.sha256} onClick={() => { setAgreed(false); setRestore(b); }}>{tx("복원…")}</Button></div>
        {b.sha256 && <details><summary>{tx("백업 SHA-256")}</summary><p className="muted">{b.sha256}</p></details>}
      </div>)}
    </Card>
    <Card title={tx(".rsproj 가져오기")}>
      <Notice>{tx("신뢰하는 파일만 선택하세요. 새 프로젝트로 가져와 원본을 덮어쓰지 않아요. 비용 한도는 0원으로 초기화돼요. 원문에는 민감 정보가 포함될 수 있어요.")}</Notice>
      <TextField id="import-file" label={tx("프로젝트 파일 (.rsproj)")} type="file" accept=".rsproj" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
      <Button variant="primary" disabled={!file || imp.isPending} onClick={() => file && imp.mutate(file)}>{imp.isPending ? tx("검증·가져오는 중…") : tx("새 프로젝트로 가져오기")}</Button><ErrorNotice error={imp.error} />
      <p className="muted">{tx("압축 256MiB 이하 · 원문과 색인 해시 검사 · 자동 동기화 없음")}</p>
    </Card>
    <Modal open={restore !== null} onOpenChange={(open) => { if (!open && !recover.isPending) setRestore(null); }} title={tx("백업에서 복원할까요?")}
      description={tx("현재 원본이 있으면 먼저 자동 백업을 만들고 새 프로젝트에 복원해요. 원본을 덮어쓰지 않아요.")}
      footer={<><Button disabled={recover.isPending} onClick={() => setRestore(null)}>{tx("취소")}</Button><Button variant="primary" disabled={!agreed || recover.isPending} onClick={() => restore && recover.mutate(restore.id)}>{tx("새 프로젝트에 복원")}</Button></>}>
      <p>{restore?.project_name}</p><Checkbox id="restore-confirm" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} label={tx("복원 내용을 확인했어요.")} /><ErrorNotice error={recover.error} />
    </Modal>
  </>;
}

function System() {
  useLang();
  const q = useQuery({ queryKey: ["system-info"], queryFn: () => api.get<SystemInfo>("/system/info") });
  const d = useMutation({ mutationFn: () => api.post<Diagnostic>("/system:diagnose") });
  return <><Card title={tx("시스템 정보")}>{q.data ? <dl className="kv"><dt>{tx("앱 버전")}</dt><dd>{q.data.app_version}</dd><dt>Python</dt><dd>{q.data.python}</dd><dt>{tx("운영체제")}</dt><dd>{q.data.os}</dd><dt>{tx("실행 모드")}</dt><dd>{q.data.mode}</dd></dl> : <Spinner />}<ErrorNotice error={q.error} /></Card>
    <Card title={tx("환경 진단")}><p>{tx("쓰기 권한·한글 경로·DB 연결·WAL·포트를 실제로 검사해요. 진단 결과에 비밀값은 넣지 않아요.")}</p>
      <Button variant="primary" disabled={d.isPending} onClick={() => d.mutate()}>{d.isPending ? tx("검사 중…") : tx("환경 진단 실행")}</Button><ErrorNotice error={d.error} />
      {d.data && <><dl className="kv">{d.data.checks.map((x) => <div className="row" key={x.label}><dt>{sx(x.label)}</dt><dd><Result ok={x.ok} /></dd></div>)}</dl><dl className="kv">{Object.entries(d.data.versions).map(([name, v]) => <div className="row" key={name}><dt>{name}</dt><dd>{v ?? "—"}</dd></div>)}</dl></>}
    </Card></>;
}

export function OperationsSettings({ section }: { section: string }) {
  switch (section) {
    case "library": return <Library />;
    case "database": return <Database />;
    case "compute": return <ComputePanel />;
    case "storage": return <StoragePanel />;
    case "system": return <System />;
    default: return null;
  }
}

export function RegressionPanel({ pid, eid, comparable }: { pid: string; eid: string; comparable: string[] }) {
  useLang();
  const [base, setBase] = useState("");
  const list = useQuery({ queryKey: ["evaluations", pid], queryFn: () => api.get<EvaluationListItem[]>(`/projects/${pid}/evaluations`) });
  const result = useMutation({ mutationFn: () => api.post<Regression>(`/projects/${pid}/regression`, { baseline_id: base, candidate_id: eid }) });
  const choices = (list.data ?? []).filter((e) => e.id !== eid && e.ended_at && e.executed === e.total && comparable.includes(e.id));
  return <Card title={tx("회귀 검사")}>
    <p>{tx("이 결과가 기준 평가보다 악화된 문항을 찾아요. 같은 스냅샷·평가셋·지표 조건만 비교해요.")}</p>
    <SelectField id="regression-baseline" label={tx("기준 평가")} value={base} onChange={(e) => { setBase(e.target.value); result.reset(); }} options={[{ value: "", label: tx("기준 평가 선택") }, ...choices.map((e) => ({ value: e.id, label: e.id + " · " + new Date(e.created_at).toLocaleString(localeTag()) }))]} />
    <Button disabled={!base || result.isPending} onClick={() => result.mutate()}>{tx("악화 문항 검사")}</Button><ErrorNotice error={list.error ?? result.error} />
    {result.data && <><Notice tone={result.data.worse.length ? "warn" : "neutral"}>{result.data.status === "unmeasured" ? tx("비교 가능한 문항 지표가 없어요 — 미측정") : tx("비교 지표 {0}개 · 악화 {1}건", result.data.compared, result.data.worse.length)}</Notice>
      {result.data.worse.length > 0 && <div className="table-scroll" tabIndex={0}><table className="table"><thead><tr><th>{tx("문항 ID")}</th><th>{tx("지표")}</th><th>{tx("기준")}</th><th>{tx("현재")}</th></tr></thead><tbody>{result.data.worse.map((x) => <tr key={x.case_id + x.metric}><td>{x.case_id}</td><td>{x.metric}</td><td>{x.before.toFixed(2)}</td><td>{x.after.toFixed(2)}</td></tr>)}</tbody></table></div>}</>}
  </Card>;
}
