// P02 자료 · 처리 상태
import { useEffect, useRef, useState, type DragEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api,
  apiUpload,
  errorMessage,
  type QualityIssueItem,
  type SnapshotInfo,
  type SourceDoc,
  type UploadResult,
} from "../api/client";
import { Badge, Button, Card, Checkbox, EmptyState, Notice, Segmented, SelectField, Spinner, TextField } from "../components/ui";
import { LoadProblems } from "../components/LoadProblems";
import { parseTableQuestion } from "../features/tables/questionPlan";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { VisionReader } from "../features/vision/VisionReader";
import { DEFAULT_OPTIONS, ExcelOptionsPanel, ExcelSql, optionsProblem, optionsQuery, ResultNotes, type ExcelLayout, type ExcelOptions, type Measure, type ResultLayout, type SheetNotes } from "./ExcelTools";
import { SourceAnalysisCard } from "../features/auto/SourceAnalysisCard";
import { SourceRiskCard } from "../features/auto/SourceRiskCard";
import { formatBytes, PARSE_STATUS } from "../components/status";
import { tx, useLang } from "../i18n/tx";

type Filter = "all" | "attention" | "pending" | "error";
const MAX_BYTES = 200 * 1024 * 1024;
const ACCEPT = ".pdf,.docx,.txt,.md,.csv,.json,.xlsx,.png,.jpg,.jpeg";

export function SourcesPage() {
  const { t } = useI18n();
  const { pid = "" } = useParams();
  const nav = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const input = useRef<HTMLInputElement>(null);
  const [filter, setFilter] = useState<Filter>("all");
  const [selected, setSelected] = useState<string | null>(null);
  const [drag, setDrag] = useState(false);
  const [maxChars, setMaxChars] = useState("800");
  const [chunkMethod, setChunkMethod] = useState("paragraph");
  const [suggest, setSuggest] = useState(true);
  const [snapshotJob, setSnapshotJob] = useState<string | null>(null);
  const [guided, setGuided] = useState(false);

  const docs = useQuery({
    queryKey: ["sources", pid],
    queryFn: () => api.get<SourceDoc[]>(`/projects/${pid}/sources`),
    refetchInterval: (q) => ((q.state.data ?? []).some((d) => d.status === "pending") ? 1000 : false),
  });
  const issues = useQuery({
    queryKey: ["issues", pid],
    queryFn: () => api.get<QualityIssueItem[]>(`/projects/${pid}/quality-issues`),
    refetchInterval: () => ((docs.data ?? []).some((d) => d.status === "pending") ? 1500 : false),
  });
  const snapshots = useQuery({ queryKey: ["snapshots", pid], queryFn: () => api.get<SnapshotInfo[]>(`/projects/${pid}/snapshots`) });
  const snapshotProgress = useQuery({ queryKey: ["snapshot-progress", pid, snapshotJob], enabled: !!snapshotJob, queryFn: () => api.get<{ status: string }>(`/jobs/${snapshotJob}`), refetchInterval: (q) => q.state.data && !["queued", "running"].includes(q.state.data.status) ? false : 800 });
  useEffect(() => { if (snapshotProgress.data?.status === "succeeded") void qc.invalidateQueries({ queryKey: ["snapshots", pid] }); }, [snapshotProgress.data?.status, qc, pid]);
  useEffect(() => { if (guided && snapshotProgress.data?.status === "succeeded") { void qc.invalidateQueries({queryKey:["snapshots",pid]}); nav(`/projects/${pid}/builder?recommend=1`); } }, [guided, snapshotProgress.data?.status, nav, pid, qc]);
  // 처리 중 개수가 바뀌면(특히 0이 되는 순간) 품질 이슈·개요를 마지막으로 다시 불러온다
  const pendingCount = (docs.data ?? []).filter((d) => d.status === "pending").length;
  useEffect(() => {
    qc.invalidateQueries({ queryKey: ["issues", pid] });
    qc.invalidateQueries({ queryKey: ["overview", pid] });
  }, [pendingCount, pid, qc]);

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["sources", pid] });
    qc.invalidateQueries({ queryKey: ["issues", pid] });
    qc.invalidateQueries({ queryKey: ["overview", pid] });
  };

  const upload = useMutation({
    mutationFn: (files: File[]) => {
      const form = new FormData();
      files.forEach((f) => form.append("files", f));
      return apiUpload<UploadResult>(`/projects/${pid}/sources`, form);
    },
    onSuccess: (r) => {
      refresh();
      const acc = r.results.filter((x) => x.status === "accepted").length;
      const dup = r.results.filter((x) => x.status === "duplicate");
      const rej = r.results.filter((x) => x.status === "rejected");
      toast({ tone: rej.length ? "err" : "ok", message: tx("{0}개를 올렸어요{1}{2}", acc, dup.length ? tx(" · 같은 내용 {0}개는 건너뛰었어요", dup.length) : "", rej.length ? tx(" · {0}개는 올리지 못했어요: {1}", rej.length, rej.map((x) => `${x.name}(${x.error?.message})`).join(", ")) : "") });
    },
    onError: (e) => toast({ tone: "err", message: errorMessage(e) }),
  });

  const pick = (list: FileList | null) => {
    if (!list || list.length === 0) return;
    const files = Array.from(list);
    const big = files.filter((f) => f.size > MAX_BYTES);
    if (big.length) toast({ tone: "err", message: tx("200 MB를 넘는 파일은 올릴 수 없어요: {0}", big.map((f) => f.name).join(", ")) });
    const ok = files.filter((f) => f.size <= MAX_BYTES);
    if (ok.length) upload.mutate(ok);
  };

  const reparse = useMutation({
    mutationFn: ({ doc, options }: { doc: string; options: Record<string, unknown> }) => api.post<{ job_id: string }>(`/projects/${pid}/sources/${doc}:reparse`, options),
    onSuccess: () => {
      refresh();
      toast({ tone: "neutral", message: tx("새 파싱 리비전을 만들었어요. 이전 원문·스냅샷·평가 근거는 유지돼요.") });
    },
    onError: (e) => toast({ tone: "err", message: errorMessage(e) }),
  });
  const resolve = useMutation({
    mutationFn: ({ id, resolution }: { id: string; resolution: string }) => api.post(`/projects/${pid}/quality-issues/${id}:resolve`, { resolution }),
    onSuccess: refresh,
    onError: (e) => toast({ tone: "err", message: errorMessage(e) }),
  });
  const snapshot = useMutation({
    mutationFn: (easy: boolean) => api.post<{ job_id: string }>(`/projects/${pid}/snapshots`, { chunk_config: easy ? { max_chars: 800, method: "paragraph" } : { max_chars: Number(maxChars), method: chunkMethod } }),
    onSuccess: (r) => {
      setSnapshotJob(r.job_id);
      toast({ tone: "neutral", message: tx("스냅샷을 만드는 중이에요. 끝나면 목록에 나타나요."), action: { label: tx("실행 이력 보기"), onClick: () => nav(`/projects/${pid}/jobs`) } });
      window.setTimeout(() => qc.invalidateQueries({ queryKey: ["snapshots", pid] }), 1500);
    },
    onError: (e) => toast({ tone: "err", message: errorMessage(e) }),
  });

  if (docs.isLoading) return <Spinner />;
  if (docs.isError) return <Notice tone="err">{errorMessage(docs.error)}</Notice>;
  const all = docs.data ?? [];
  const openIssues = issues.data ?? [];
  const attention = new Set(openIssues.map((i) => i.document_id));
  const shown = all.filter((d) =>
    filter === "all" ? true : filter === "attention" ? attention.has(d.id) || d.status === "needs_ocr" || d.status === "error" : filter === "pending" ? d.status === "pending" : d.status === "error",
  );
  const sel = all.find((d) => d.id === selected) ?? null;
  const selIssues = openIssues.filter((i) => i.document_id === sel?.id);
  const pending = all.filter((d) => d.status === "pending").length;
  const nextSeq = (snapshots.data?.[0]?.seq ?? 0) + 1;
  // 자료가 바뀌면 분석과 위험을 다시 받는다.
  const stamp = `${docs.dataUpdatedAt && all.map((d) => `${d.id}${d.status}${d.current_revision?.id}`).join()}${upload.submittedAt}${upload.status}${openIssues.length}`;
  const maxErr = Number.isNaN(Number(maxChars)) || Number(maxChars) < 50 ? tx("50 이상의 숫자를 입력하세요") : null;

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDrag(false);
    pick(e.dataTransfer.files);
  };

  return (
    <div className="page page--wide">
      {suggest && snapshots.data?.length === 1 && <Notice tone="neutral">{tx("첫 스냅샷이 준비됐어요.")}{" "}<Link to={`/projects/${pid}/builder?recommend=1`}>{tx("추천 구성 보기")}</Link> <Button size="sm" variant="ghost" onClick={() => setSuggest(false)}>{tx("제안 닫기")}</Button></Notice>}
      <header className="page__head">
        <div>
          <h1 className="page__title">{tx("자료")}</h1>
          <p className="page__sub">
            {tx("자료 {0}개 · 처리 중 {1}개 · 확인 필요 {2}건 · 스냅샷 {3}개", all.length, pending, openIssues.length, snapshots.data?.length ?? 0)}
          </p>
        </div>
      </header>
      <LoadProblems queries={[issues, snapshots]} />

      <div
        className={`drop ${drag ? "drop--active" : ""}`}
        onDragOver={(e) => {
          e.preventDefault();
          setDrag(true);
        }}
        onDragLeave={() => setDrag(false)}
        onDrop={onDrop}
      >
        <p>{tx("여기에 파일을 끌어 놓거나")}</p>
        <Button variant={all.some((d) => d.status === "parsed") ? "secondary" : "primary"} onClick={() => input.current?.click()} disabled={upload.isPending}>
          {upload.isPending ? tx("올리는 중…") : tx("파일 선택")}
        </Button>
        <input ref={input} type="file" multiple accept={ACCEPT} hidden aria-label={tx("자료 파일 선택")} onChange={(e) => { pick(e.target.files); e.target.value = ""; }} />
        <p className="muted">{tx("PDF·DOCX·TXT·MD·CSV·JSON·XLSX · 파일당 200 MB까지 · PNG/JPG는 15 MB·로컬 OCR 설치 필요 · 같은 내용은 자동으로 알려 드려요")}</p>
      </div>

      <SourceAnalysisCard pid={pid} stamp={stamp} busy={upload.isPending || reparse.isPending} onUpload={() => input.current?.click()} onRetry={(doc) => reparse.mutate({ doc, options: {} })} />
      <SourceRiskCard pid={pid} stamp={stamp} />
      {all.some(d => d.status === "parsed") && <Card title={tx("추천을 보고 직접 고르기")}>
        <p>{tx("자료를 살펴보고 쓸 주제와 검색 구성을 추천해요. 처음이라면 기본 설정으로 시작해도 돼요.")}</p>
        {openIssues.length > 0 && <p className="muted">{tx("아래 ‘확인 필요’ 항목부터 확인해 주세요. 읽지 못한 자료는 검색에서 빠질 수 있어요.")}</p>}
        <Button disabled={pending > 0 || snapshot.isPending || snapshotProgress.data?.status === "running" || snapshotProgress.data?.status === "queued"} onClick={() => { setGuided(true); setSnapshotJob(null); snapshot.mutate(true); }}>{tx("추천받고 시작하기")}</Button>
        {guided && snapshotJob && snapshotProgress.data?.status !== "succeeded" && <p role="status" className="muted">{["failed","cancelled","partial"].includes(snapshotProgress.data?.status ?? "") ? tx("자료 준비가 끝나지 않았어요. 실행 이력에서 원인을 확인하고 다시 시도해 주세요.") : tx("검색에 사용할 자료를 준비하고 있어요.")}</p>}
      </Card>}
      {openIssues.length > 0 && (
        <Card title={tx("확인 필요 {0}건", openIssues.length)}>
          <ul className="issues">
            {openIssues.map((i) => (
              <li key={i.id} className="issue">
                <Badge tone={i.severity === "error" ? "err" : "warn"}>{i.severity === "error" ? tx("오류") : tx("확인")}</Badge>
                <button type="button" className="link" onClick={() => setSelected(i.document_id)}>
                  {i.document_name}
                </button>
                <span className="issue__msg">{i.message}</span>
                <span className="row">
                  {(i.kind === "duplicate_text" || i.kind === "similar_document") && (
                    <>
                      <Button size="sm" onClick={() => resolve.mutate({ id: i.id, resolution: "link" })}>{tx("대표 문서에 연결")}</Button>
                      <Button size="sm" onClick={() => resolve.mutate({ id: i.id, resolution: "keep_separate" })}>{tx("별도 보관")}</Button>
                    </>
                  )}
                  {i.kind === "ocr_needed" && (
                    <Button size="sm" onClick={() => reparse.mutate({ doc: i.document_id, options: { ocr: true, ocr_profile: "default" } })}>{tx("OCR로 다시 읽기")}</Button>
                  )}
                  <Button size="sm" variant="ghost" onClick={() => resolve.mutate({ id: i.id, resolution: "ignore" })}>{tx("무시")}</Button>
                </span>
              </li>
            ))}
          </ul>
        </Card>
      )}

      <div className="grid-2 source-workspace">
        <Card
          title={tx("파일")}
          actions={
            <Segmented<Filter>
              label={tx("상태 필터")}
              value={filter}
              onChange={setFilter}
              options={[
                { value: "all", label: tx("전체 {0}", all.length) },
                { value: "attention", label: tx("확인 필요") },
                { value: "pending", label: tx("처리 중") },
                { value: "error", label: tx("오류") },
              ]}
            />
          }
        >
          {all.length === 0 ? (
            <EmptyState title={tx("아직 자료가 없어요")} body={tx("위에서 파일을 올리면 바로 처리해요.")} />
          ) : shown.length === 0 ? (
            <EmptyState title={tx("조건에 맞는 자료가 없어요")} />
          ) : (
            <div className="table-scroll" tabIndex={0}><table className="table">
              <thead>
                <tr>
                  <th>{tx("이름")}</th>
                  <th>{tx("버전")}</th>
                  <th>{tx("형식")}</th>
                  <th>{tx("쪽·블록")}</th>
                  <th>{tx("상태")}</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((d) => {
                  const r = d.current_revision;
                  const st = PARSE_STATUS[d.status];
                  return (
                    <tr key={d.id} aria-selected={d.id === selected} className={d.id === selected ? "is-selected" : ""} onClick={() => setSelected(d.id)}>
                      <td>
                        <button type="button" className="link" onClick={() => setSelected(d.id)}>
                          {d.name}
                        </button>
                        {d.origin && <div className="muted">{t("feeds.from", { origin: d.origin.origin })}{d.origin.state !== "current" && ` · ${t(`feeds.state.${d.origin.state}`)}`}</div>}
                      </td>
                      <td>v{r?.seq ?? "—"}</td>
                      <td>{r?.kind.toUpperCase() ?? "—"}</td>
                      <td>
                        {r?.page_count ? tx("{0}쪽 · ", r.page_count) : ""}{tx("블록 {0}", r?.block_count ?? "—")}
                      </td>
                      <td>
                        <Badge tone={st.tone}>{st.label}</Badge>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table></div>
          )}
        </Card>

        <Card title={sel ? sel.name : tx("선택한 자료")}>
          {!sel ? (
            <p className="muted">{tx("표에서 자료를 고르면 처리 결과와 해결 방법이 보여요.")}</p>
          ) : (
            <>
              <dl className="kv">
                <dt>{tx("상태")}</dt>
                <dd>
                  <Badge tone={PARSE_STATUS[sel.status].tone}>{PARSE_STATUS[sel.status].label}</Badge>
                </dd>
                <dt>{tx("버전")}</dt>
                <dd>{tx("v{0} (총 {1}개)", sel.current_revision?.seq, sel.revision_count)}</dd>
                <dt>{tx("크기")}</dt>
                <dd>{sel.current_revision ? formatBytes(sel.current_revision.size) : "—"}</dd>
                <dt>{tx("글자 수")}</dt>
                <dd>{sel.current_revision?.char_count?.toLocaleString("ko-KR") ?? "—"}</dd>
                <dt>{tx("파서")}</dt>
                <dd>{sel.current_revision?.parser ?? "—"}</dd>
                <dt>SHA-256</dt>
                <dd className="mono">{sel.current_revision?.sha256.slice(0, 16)}…</dd>
              </dl>
              {sel.current_revision?.parse_error && sel.status === "error" && (
                <Notice tone="err">
                  {sel.current_revision.parse_error.message} ({sel.current_revision.parse_error.code})
                </Notice>
              )}
              {selIssues.map((i) => (
                <Notice key={i.id} tone="warn">
                  {i.message}
                </Notice>
              ))}
              <div className="row wrap">
                <Button variant="primary" disabled={!sel.current_revision?.block_count} onClick={() => nav(`/projects/${pid}/sources/${sel.id}/review`)}>
                  {tx("원문과 나란히 검수")}
                </Button>
                {sel.current_revision?.kind === "pdf" && <Button disabled={sel.status === "pending"} onClick={() => nav(`/projects/${pid}/sources/${sel.id}/review?view=regions`)}>{tx("읽기 점검")}</Button>}
                {sel.current_revision?.kind === "csv" && (
                  <Button disabled={reparse.isPending || sel.status === "pending"} onClick={() => reparse.mutate({ doc: sel.id, options: { csv_header: sel.current_revision?.parse_options.csv_header === false } })}>
                    {sel.current_revision?.parse_options.csv_header === false ? tx("1행을 머리글로") : tx("1행을 데이터로")}
                  </Button>
                )}
                {sel.current_revision && ["png","jpg","jpeg"].includes(sel.current_revision.kind) && <><Notice>{tx("이미지 OCR은 글자 추출만 지원해요. 손글씨·숫자·표는 원문과 대조하세요. Tesseract 및 한국어 언어팩, Pillow가 필요해요.")}</Notice><Button disabled={reparse.isPending || sel.status === "pending"} onClick={()=>reparse.mutate({doc:sel.id,options:{image_psm:11,image_engine:"tesseract"}})}>{tx("이미지 다시 읽기 (흩어진 글자)")}</Button><Button disabled={reparse.isPending || sel.status === "pending"} onClick={()=>reparse.mutate({doc:sel.id,options:{image_psm:6,image_engine:"tesseract"}})}>{tx("이미지 다시 읽기 (한 블록)")}</Button><Button disabled={reparse.isPending || sel.status === "pending"} onClick={()=>reparse.mutate({doc:sel.id,options:{image_engine:"paddle"}})}>{tx("한국어 PaddleOCR로 다시 읽기 (실험)")}</Button><Button disabled={reparse.isPending || sel.status === "pending"} onClick={()=>reparse.mutate({doc:sel.id,options:{image_engine:"paddle-contrast"}})}>{tx("명암 보정 후 다시 읽기 (실험)")}</Button><p className="muted">{tx("로컬 모델을 따로 설치해야 해요. 기존 리비전은 그대로 남고, 결과는 원문과 대조해 보세요.")}</p></>}
                {sel.current_revision?.kind === "pdf" && <><Button disabled={reparse.isPending || sel.status === "pending"} onClick={() => reparse.mutate({ doc: sel.id, options: { pdf_layout: true } })}>{t("pdf.layout")}</Button><Button disabled={reparse.isPending || sel.status === "pending"} onClick={() => reparse.mutate({ doc: sel.id, options: { pdf_layout: false, ocr: false } })}>{t("pdf.plain")}</Button><Button disabled={reparse.isPending || sel.status === "pending"} onClick={() => reparse.mutate({ doc: sel.id, options: { ocr: true, ocr_profile: "default" } })}>{tx("OCR로 다시 읽기")}</Button><Button disabled={reparse.isPending || sel.status === "pending"} onClick={() => reparse.mutate({ doc: sel.id, options: { ocr: true, ocr_profile: "ko-tesseract" } })}>{tx("한국어 OCR 실험 (로컬 Tesseract)")}</Button><Button disabled={reparse.isPending || sel.status === "pending"} onClick={()=>reparse.mutate({doc:sel.id,options:{ocr:true,ocr_profile:"ko-paddle"}})}>{tx("스캔 쪽 PaddleOCR (실험)")}</Button></>}
                {sel.current_revision && ["pdf", "png", "jpg", "jpeg"].includes(sel.current_revision.kind) && (
                  <VisionReader key={`vision-${sel.id}`} pid={pid} docId={sel.id} kind={sel.current_revision.kind} disabled={reparse.isPending || sel.status === "pending"} onRun={(options) => reparse.mutate({ doc: sel.id, options })} />
                )}
              </div>
            </>
          )}
        </Card>
      </div>

      {sel?.current_revision && ["png","jpg","jpeg"].includes(sel.current_revision.kind) && <ImageQuestion key={sel.current_revision.id} pid={pid} docId={sel.id} revisionId={sel.current_revision.id} />}
      {sel?.status==="parsed"&&sel.current_revision?.kind==="xlsx"&&<FormulaCell key={`formula-${sel.current_revision.id}`} pid={pid} docId={sel.id} revisionId={sel.current_revision.id}/>}
      {sel?.status === "parsed" && (sel.current_revision?.kind === "csv" || sel.current_revision?.kind === "xlsx") && (
        <StructuredTable key={`table-${sel.current_revision.id}`} pid={pid} docId={sel.id} revisionId={sel.current_revision.id} kind={sel.current_revision.kind} />
      )}
      <div className="action-bar" aria-label={tx("자료 스냅샷 설정")}>
        <span className="muted">
          {snapshots.data?.[0]
            ? tx("최근 스냅샷 {0} · 청크 {1}개 · 제외 {2}개 · 콘텐츠 {3} · {4}", snapshots.data[0].seq, snapshots.data[0].chunk_count, snapshots.data[0].excluded.length, snapshots.data[0].content_hash.slice(0, 8), snapshots.data[0].provenance_hash ? tx("근거 지문 {0}", snapshots.data[0].provenance_hash.slice(0, 8)) : tx("근거 지문 미기록"))
            : tx("스냅샷이 아직 없어요 — 구성과 평가는 스냅샷 기준으로 실행해요.")}
        </span>
        <span className="row">
          <SelectField id="chunk-method" label={tx("청킹 방식")} value={chunkMethod} options={[{value:"paragraph",label:tx("문단 기준 (기본)")},{value:"fixed",label:tx("글자 수 기준")},{value:"structure",label:tx("문서 구조 기준 (제목·표·레코드)")}]} onChange={e=>setChunkMethod(e.target.value)} />
          <TextField id="max-chars" label={tx("청크 최대 글자")} hint={tx("검색 단위의 최대 길이. 크기를 바꾸면 새 스냅샷·색인이 필요해요.")} value={maxChars} onChange={(e) => setMaxChars(e.target.value)} error={maxErr} inputMode="numeric" />
          <Button variant="primary" disabled={all.length === 0 || pending > 0 || !!maxErr || snapshot.isPending} onClick={() => { setGuided(false); snapshot.mutate(false); }} title={pending > 0 ? tx("처리 중인 자료가 끝나면 만들 수 있어요") : undefined}>
            {tx("스냅샷 {0} 만들기", nextSeq)}
          </Button>
        </span>
      </div>
      <p className="muted">
        <Link to={`/projects/${pid}/jobs`}>{tx("실행 이력")}</Link>{tx("에서 처리 진행과 실패 이유를 볼 수 있어요.")}
      </p>
    </div>
  );
}

type TableOperation = "count" | "sum" | "avg" | "min" | "max";
type TableFilter = { column: string; op: string; value: string };
const FILTER_OPTIONS = [{value:"eq",get label() { return tx("같음"); }},{value:"ne",get label() { return tx("다름"); }},{value:"gt",get label() { return tx("초과"); }},{value:"gte",get label() { return tx("이상"); }},{value:"lt",get label() { return tx("미만"); }},{value:"lte",get label() { return tx("이하"); }},{value:"empty",get label() { return tx("빈 값"); }},{value:"not_empty",get label() { return tx("값 있음"); }}];
type TableSchema = { columns: string[]; rows: number; revision_id: string; sha256: string; sheets?: string[]; sheet?: string | null; layout?: ExcelLayout | null; sql_available?: boolean };
type TableGroup = { key: string; value: string | null; matched_rows: number; record_numbers: number[]; group_cells?: string[]; value_cells?: string[]; currency?: string | null };
type TableResult = { group_by?: string; groups?: TableGroup[]; operation: TableOperation; value: string | null; matched_rows: number; record_numbers: number[]; revision_id: string; sha256: string; sheet?: string; header_row?: number; value_cells?: string[]; filter_columns?: Record<string,string>; layout?: ResultLayout; measure?: Measure };

function StructuredTable({ pid, docId, revisionId, kind }: { pid: string; docId: string; revisionId: string; kind: "csv" | "xlsx" }) {
  useLang();
  const excel = kind === "xlsx";
  const [sheet, setSheet] = useState("");
  const [options, setOptions] = useState<ExcelOptions>(DEFAULT_OPTIONS);
  const headerRow = options.header_row;
  const endpoint = `/projects/${pid}/sources/${docId}/revisions/${revisionId}/${excel ? "xlsx-table" : "table"}`;
  const suffix = excel && sheet ? `?sheet=${encodeURIComponent(sheet)}&${optionsQuery(options)}` : "";
  const sheets = useQuery({ queryKey: ["xlsx-sheets", pid, docId, revisionId], enabled: excel, queryFn: () => api.get<TableSchema>(endpoint) });
  const [operation, setOperation] = useState<TableOperation>("count");
  const [column, setColumn] = useState("");
  const [groupBy, setGroupBy] = useState("");
  const [filters, setFilters] = useState<TableFilter[]>([]);
  const [expanded, setExpanded] = useState(false);
  const [tableQuestion, setTableQuestion] = useState("");
  const [planError, setPlanError] = useState("");
  const schema = useQuery({ queryKey: ["structured-table", pid, docId, revisionId, sheet, options], enabled: !excel || (!!sheet && Number.isInteger(headerRow) && headerRow >= 1 && headerRow <= 100 && !optionsProblem(options)), queryFn: () => api.get<TableSchema>(endpoint + suffix) });
  const run = useMutation({ mutationFn: () => api.post<TableResult>(endpoint + ":query" + suffix, {
    operation, column: operation === "count" ? null : column, group_by: groupBy || null,
    filters,
  }), onSuccess: () => setExpanded(false) });
  const columns = [{ value: "", label: tx("선택 안 함") }, ...(schema.data?.columns ?? []).map((v) => ({ value: v, label: v }))];
  const result = run.data;
  const resetTable = () => { setOperation("count"); setColumn(""); setGroupBy(""); setFilters([]); setTableQuestion(""); setPlanError(""); run.reset(); setExpanded(false); };
  const updateFilter = (index: number, patch: Partial<TableFilter>) => { setFilters(old => old.map((f, i) => i === index ? {...f, ...patch} : f)); run.reset(); };
  const validHeader = Number.isInteger(headerRow) && headerRow >= 1 && headerRow <= 100;
  const validOptions = validHeader && !optionsProblem(options);
  const mixedTotal = !!result?.groups && result.value === null && result.groups.some(g => g.value !== null);
  return (
    <>
    <Card title={tx("표 자료 직접 계산")} actions={<Badge tone="neutral">{tx("읽기 전용")}</Badge>}>
      <p className="muted">{excel ? tx("원본 Excel의 선택 시트에서 직접 계산해요. 선택한 머리글 행을 기준으로 읽어요. 병합 칸이나 수식이 있는 시트는 표 읽기 설정에서 읽는 방법을 고르기 전에는 계산하지 않아요.") : tx("LLM이나 임베딩 없이 원본 CSV에서 정확히 계산해요. 현재 리비전만 조회하며, RAG 평가 결과와는 별개예요.")}</p>
      {excel && (sheets.isLoading ? <Spinner /> : sheets.isError ? <Notice tone="warn">{errorMessage(sheets.error)}</Notice> : <SelectField id="xlsx-sheet" label={tx("계산할 시트")} value={sheet} options={[{value:"",label:tx("시트 선택")},...(sheets.data?.sheets ?? []).map(v=>({value:v,label:v}))]} disabled={run.isPending} onChange={e=>{setSheet(e.target.value);setOptions(DEFAULT_OPTIONS);resetTable();}} />)}
      {excel && sheet && <TextField id="xlsx-header-row" label={tx("머리글 행 번호 (1~100)")} value={String(headerRow || "")} disabled={run.isPending} onChange={e=>{setOptions(old=>({...old,header_row:Number(e.target.value)}));resetTable();}} />}
      {excel && sheet && <ExcelOptionsPanel value={options} columns={schema.data?.columns ?? []} layout={schema.data?.layout} disabled={run.isPending} onChange={next=>{setOptions(next);resetTable();}} />}
      {excel && !sheet ? <p className="muted">{tx("시트를 선택하면 사용할 열을 보여 줘요.")}</p> : excel && !validHeader ? <Notice tone="warn">{tx("머리글 행 번호를 1~100 사이 정수로 입력하세요.")}</Notice> : excel && !validOptions ? null : schema.isLoading ? <Spinner /> : schema.isError ? <Notice tone="warn">{errorMessage(schema.error)}</Notice> : (
        <>
          <p className="muted">{tx("전체 {0}개 레코드 · {1}개 열", schema.data?.rows.toLocaleString("ko-KR"), schema.data?.columns.length)}</p>
          <details><summary>{tx("질문으로 계산 조건 설정")}</summary>
            <p className="muted">{tx("지원 형식: \"지역\"별 \"매출\" 합계 또는 \"지역\"별 개수, 조건 \"연도\" = \"2026\". 실제 열 이름을 큰따옴표 안에 넣어 주세요. 해석된 조건을 확인한 뒤 직접 계산을 누르세요.")}</p>
            <TextField id="table-question" label={tx("표 계산 질문")} value={tableQuestion} disabled={run.isPending} onChange={e=>{setTableQuestion(e.target.value);setPlanError("");}} />
            <Button size="sm" disabled={run.isPending||!tableQuestion.trim()||!schema.data} onClick={()=>{
              try { const plan=parseTableQuestion(tableQuestion,schema.data?.columns??[]);setOperation(plan.operation);setColumn(plan.column??"");setGroupBy(plan.group_by??"");setFilters(plan.filters);setPlanError("");run.reset(); }
              catch(e){setPlanError(e instanceof Error?e.message:tx("질문 형식을 확인하세요"));}
            }}>{tx("계산 조건에 반영")}</Button>
            {planError&&<Notice tone="warn">{planError}</Notice>}
          </details>
          <div className="grid-2">
            <SelectField id="table-operation" label={tx("계산 방식")} value={operation} options={[{value:"count",label:tx("개수 (COUNT)")},{value:"sum",label:tx("합계 (SUM)")},{value:"avg",label:tx("평균 (AVG)")},{value:"min",label:tx("최솟값 (MIN)")},{value:"max",label:tx("최댓값 (MAX)")}]} disabled={run.isPending} onChange={(e) => { setOperation(e.target.value as TableOperation); run.reset(); }} />
            <SelectField id="table-column" label={tx("계산할 열")} value={column} options={columns} disabled={operation === "count" || run.isPending} onChange={(e) => { setColumn(e.target.value); run.reset(); }} />
          </div>
          <SelectField id="table-group-by" label={tx("그룹별 계산 (선택)")} value={groupBy} options={columns} disabled={run.isPending} onChange={e=>{setGroupBy(e.target.value);run.reset();}} />
          <div className="stack">
            <p className="muted">{tx("조건은 모두 만족하는 행만 계산해요. 숫자 비교는 숫자로 저장된 값에 적용해요.")}</p>
            {filters.map((f,i)=><div key={i} className="grid-2"><SelectField id={`table-filter-column-${i}`} label={tx("조건 {0} 열", i+1)} value={f.column} options={columns} disabled={run.isPending} onChange={e=>updateFilter(i,{column:e.target.value})}/><SelectField id={`table-filter-op-${i}`} label={tx("비교 방식")} value={f.op} options={FILTER_OPTIONS} disabled={run.isPending} onChange={e=>updateFilter(i,{op:e.target.value,value:""})}/>{!["empty","not_empty"].includes(f.op) && <TextField id={`table-filter-value-${i}`} label={tx("조건 값")} value={f.value} disabled={run.isPending} onChange={e=>updateFilter(i,{value:e.target.value})}/>}<Button size="sm" disabled={run.isPending} onClick={()=>{setFilters(old=>old.filter((_,j)=>i!==j));run.reset();}}>{tx("조건 {0} 삭제", i+1)}</Button></div>)}
            <Button size="sm" disabled={run.isPending || filters.length>=8} onClick={()=>{setFilters(old=>[...old,{column:"",op:"eq",value:""}]);run.reset();}}>{tx("조건 추가 ({0}/8)", filters.length)}</Button>
          </div>
          <div className="row"><Button variant="primary" disabled={run.isPending || !schema.data || (operation !== "count" && !column) || filters.some(f=>!f.column || (["gt","gte","lt","lte"].includes(f.op) && !f.value.trim()))} onClick={() => run.mutate()}>{run.isPending ? tx("계산 중…") : tx("직접 계산")}</Button><span className="muted">{tx("외부 모델 호출 없음")}</span></div>
          {!!run.error && <Notice tone="err">{errorMessage(run.error)}</Notice>}
          {result && <div className="stack" aria-live="polite">
            <dl className="kv"><dt>{tx("계산 결과")}</dt><dd className="mono" style={{overflowWrap:"anywhere"}}>{result.value ?? (mixedTotal ? "—" : tx("해당하는 레코드 없음"))}</dd><dt>{tx("일치 레코드")}</dt><dd>{tx("{0}개", result.matched_rows.toLocaleString("ko-KR"))}</dd><dt>{tx("원문 지문")}</dt><dd className="mono">{result.sha256.slice(0,16)}…</dd></dl>
            <ResultNotes layout={result.layout} measure={result.measure} mixed={mixedTotal} />
            {result.groups && <div className="stack"><p className="muted">{tx("{0} 기준 {1}개 그룹", result.group_by, result.groups.length)}</p><div className="table-scroll" tabIndex={0}><table className="table"><thead><tr><th>{tx("그룹")}</th><th>{tx("계산값")}</th><th>{tx("행 수")}</th></tr></thead><tbody>{result.groups.map(group=><tr key={group.key}><td>{group.key || tx("(빈 값)")}</td><td className="mono">{group.value ?? tx("없음")}{group.currency ? ` ${group.currency}` : ""}</td><td>{group.matched_rows}</td></tr>)}</tbody></table></div>{result.groups.map(group=><details key={group.key}><summary>{group.key || tx("(빈 값)")}{" "}{tx("근거 보기")}</summary><p className="mono review-preview">{(excel ? group.value_cells?.length ? group.value_cells : group.group_cells : group.record_numbers)?.slice(0,200).join(", ") || tx("없음")}{" "}{tx("· 전체 {0}행", group.matched_rows)}</p></details>)}</div>}
            {result.operation === "avg" && <p className="muted">{tx("평균은 Decimal 120자리 정밀도로 계산돼요.")}</p>}
            <Button size="sm" onClick={() => setExpanded(v => !v)}>{expanded ? tx("레코드 번호 닫기") : tx("근거 레코드 번호 보기")}</Button>
            {expanded && <div className="mono review-preview" style={{overflowWrap:"anywhere"}}>{result.record_numbers.slice(0,200).join(", ") || tx("없음")}{result.record_numbers.length > 200 && tx(" … (전체 {0}개 중 200개 표시)", result.record_numbers.length)}</div>}
            {excel ? <><p className="muted">{tx("시트: {0} · 머리글 {1}행 · 번호는 실제 Excel 행 번호예요.", result.sheet, result.header_row ?? 1)}</p>{expanded && <p className="mono review-preview" style={{overflowWrap:"anywhere"}}>{tx("계산 셀:")}{" "}{result.value_cells?.slice(0,200).join(", ") || tx("개수 집계는 행 기준")}{(result.value_cells?.length ?? 0) > 200 && " …"}{result.filter_columns && Object.keys(result.filter_columns).length > 0 && tx(" · 조건 열: {0}", Object.entries(result.filter_columns).map(([name,letter])=>`${name} (${letter})`).join(", "))}</p>}</> : <p className="muted">{tx("번호는 빈 행을 제외한 CSV 레코드 순서이며 물리적인 파일 줄 번호와 다를 수 있어요.")}</p>}
          </div>}
        </>
      )}
    </Card>
    {excel && sheet && validOptions && schema.data && <ExcelSql key={`sql:${sheet}`} endpoint={endpoint} sheet={sheet} options={options} sheets={sheets.data?.sheets ?? []} available={schema.data.sql_available ?? false} />}
    {excel && sheet && validOptions && schema.data && <ExcelJoin key={`${sheet}:${JSON.stringify(options)}`} endpoint={endpoint} leftSheet={sheet} leftOptions={options} leftColumns={schema.data.columns} sheets={sheets.data?.sheets ?? []} />}
    </>
  );
}

type JoinCell = { sheet: string; cell: string };
type JoinResult = {
  value: string | null; matched_rows: number; joined_rows: number; unmatched_left_rows: number;
  left_rows: number; right_rows: number; sha256: string; value_cells: JoinCell[];
  groups?: { key: string; value: string | null; matched_rows: number; currency?: string | null; currency_missing?: boolean }[];
  layouts?: SheetNotes[];
  join_pairs: { left_row: number; right_row: number; left_key_cell: JoinCell; right_key_cell: JoinCell }[];
};

function ExcelJoin({endpoint,leftSheet,leftOptions,leftColumns,sheets}: {
  endpoint:string; leftSheet:string; leftOptions:ExcelOptions; leftColumns:string[]; sheets:string[];
}) {
  const [right,setRight]=useState("");
  const [rightHeader,setRightHeader]=useState(1);
  const [leftKey,setLeftKey]=useState("");
  const [rightKey,setRightKey]=useState("");
  const [operation,setOperation]=useState<TableOperation>("count");
  const [column,setColumn]=useState("");
  const [groupBy,setGroupBy]=useState("");
  const [showEvidence,setShowEvidence]=useState(false);
  const [joinFilters,setJoinFilters]=useState<TableFilter[]>([]);
  const validHeader=Number.isInteger(rightHeader)&&rightHeader>=1&&rightHeader<=100;
  const schema=useQuery({queryKey:["xlsx-join-schema",endpoint,right,rightHeader],enabled:!!right&&validHeader,
    queryFn:()=>api.get<TableSchema>(endpoint+`?sheet=${encodeURIComponent(right)}&header_row=${rightHeader}`)});
  const run=useMutation({mutationFn:()=>api.post<JoinResult>(endpoint+":join",{
    left_sheet:leftSheet,right_sheet:right,left_header_row:leftOptions.header_row,left_options:leftOptions,right_header_row:rightHeader,
    left_key:leftKey,right_key:rightKey,query:{operation,column:operation==="count"?null:column,group_by:groupBy||null,filters:joinFilters},
  }),onSuccess:()=>setShowEvidence(false)});
  const options=(values:string[])=>[{value:"",label:tx("선택")},...values.map(v=>({value:v,label:v}))];
  const joinedColumns=[{value:"",label:tx("선택 안 함")},
    ...leftColumns.map(v=>({value:"left."+v,label:leftSheet+" · "+v})),
    ...(schema.data?.columns??[]).map(v=>({value:"right."+v,label:right+" · "+v}))];
  const resetRight=()=>{setRightKey("");setColumn("");setGroupBy("");setJoinFilters([]);run.reset();};
  const result=run.data;
  const {t}=useI18n();
  const joinMixed=!!result?.groups&&result.value===null&&result.groups.some(g=>g.value!==null);
  return <Card title={tx("두 시트 연결 계산")} actions={<Badge tone="neutral">{tx("읽기 전용")}</Badge>}>
    <p className="muted">{tx("기준 시트 {0}의 각 행을 다른 시트의 고유 키와 연결해 계산해요. 빈 키와 일치하지 않는 행은 제외하고, 연결 시트에 중복 키가 있으면 계산하지 않아요.", leftSheet)}</p>
    <SelectField id="join-right-sheet" label={tx("연결할 시트")} value={right} options={options(sheets.filter(v=>v!==leftSheet))} disabled={run.isPending} onChange={e=>{setRight(e.target.value);setRightHeader(1);resetRight();}}/>
    {right&&<>
      <TextField id="join-right-header" label={tx("연결 시트 머리글 행 (1~100)")} value={String(rightHeader||"")} disabled={run.isPending} onChange={e=>{setRightHeader(Number(e.target.value));resetRight();}}/>
      {!validHeader&&<Notice tone="warn">{tx("머리글은 1~100 사이 정수로 입력하세요.")}</Notice>}
      {schema.isLoading&&validHeader&&<Spinner/>}
      {schema.isError&&<Notice tone="warn">{errorMessage(schema.error)}</Notice>}
      {schema.data&&validHeader&&<>
        <div className="grid-2">
          <SelectField id="join-left-key" label={leftSheet+tx(" 연결 기준 열")} value={leftKey} options={options(leftColumns)} disabled={run.isPending} onChange={e=>{setLeftKey(e.target.value);run.reset();}}/>
          <SelectField id="join-right-key" label={right+tx(" 고유 키 열")} value={rightKey} options={options(schema.data.columns)} disabled={run.isPending} onChange={e=>{setRightKey(e.target.value);run.reset();}}/>
          <SelectField id="join-operation" label={tx("계산 방식")} value={operation} options={[{value:"count",label:tx("개수")},{value:"sum",label:tx("합계")},{value:"avg",label:tx("평균")},{value:"min",label:tx("최솟값")},{value:"max",label:tx("최댓값")}]} disabled={run.isPending} onChange={e=>{setOperation(e.target.value as TableOperation);run.reset();}}/>
          <SelectField id="join-value-column" label={tx("계산할 열")} value={column} options={joinedColumns} disabled={operation==="count"||run.isPending} onChange={e=>{setColumn(e.target.value);run.reset();}}/>
        </div>
        <SelectField id="join-group-by" label={tx("그룹별 계산 (선택)")} value={groupBy} options={joinedColumns} disabled={run.isPending} onChange={e=>{setGroupBy(e.target.value);run.reset();}}/>
        <div className="stack">
          {joinFilters.map((f,i)=><div key={i} className="grid-2">
            <SelectField id={`join-filter-col-${i}`} label={tx("조건 {0} 열", i+1)} value={f.column} options={joinedColumns} disabled={run.isPending} onChange={e=>{setJoinFilters(old=>old.map((v,j)=>i===j?{...v,column:e.target.value}:v));run.reset();}}/>
            <SelectField id={`join-filter-op-${i}`} label={tx("비교 방식")} value={f.op} options={FILTER_OPTIONS} disabled={run.isPending} onChange={e=>{setJoinFilters(old=>old.map((v,j)=>i===j?{...v,op:e.target.value,value:""}:v));run.reset();}}/>
            {!["empty","not_empty"].includes(f.op)&&<TextField id={`join-filter-val-${i}`} label={tx("조건 값")} value={f.value} disabled={run.isPending} onChange={e=>{setJoinFilters(old=>old.map((v,j)=>i===j?{...v,value:e.target.value}:v));run.reset();}}/>}
            <Button size="sm" disabled={run.isPending} onClick={()=>{setJoinFilters(old=>old.filter((_,j)=>i!==j));run.reset();}}>{tx("조건 삭제")}</Button>
          </div>)}
          <Button size="sm" disabled={run.isPending||joinFilters.length>=8} onClick={()=>{setJoinFilters(old=>[...old,{column:"",op:"eq",value:""}]);run.reset();}}>{tx("연결 조건 추가 ({0}/8)", joinFilters.length)}</Button>
        </div>
        <Button variant="primary" disabled={run.isPending||!leftKey||!rightKey||(operation!=="count"&&!column)||joinFilters.some(f=>!f.column||(["gt","gte","lt","lte"].includes(f.op)&&!f.value.trim()))} onClick={()=>run.mutate()}>{run.isPending?tx("연결 계산 중…"):tx("연결하여 계산")}</Button>
      </>}
    </>}
    {run.isError&&<Notice tone="err">{errorMessage(run.error)}</Notice>}
    {result&&<div className="stack" aria-live="polite">
      <dl className="kv"><dt>{tx("계산 결과")}</dt><dd className="mono" style={{overflowWrap:"anywhere"}}>{result.value??(joinMixed?"—":tx("일치하는 행 없음"))}</dd><dt>{tx("연결된 행")}</dt><dd>{result.joined_rows} / {result.left_rows}</dd><dt>{tx("연결되지 않은 행")}</dt><dd>{result.unmatched_left_rows}</dd><dt>{tx("계산 행")}</dt><dd>{result.matched_rows}</dd><dt>{tx("원문 지문")}</dt><dd className="mono">{result.sha256.slice(0,16)}…</dd></dl>
      {joinMixed&&<ResultNotes mixed/>}
      {result.groups?.some(g=>g.currency_missing)&&<Notice tone="warn">{t("excel.joinCurrencyMissing")}</Notice>}
      {result.layouts?.map(l=><ResultNotes key={l.sheet} sheet={l.sheet} layout={l} mixed={false}/>)}
      {result.groups&&<div className="table-scroll" tabIndex={0}><table className="table"><thead><tr><th>{tx("그룹")}</th><th>{tx("계산값")}</th><th>{tx("행 수")}</th></tr></thead><tbody>{result.groups.map(g=><tr key={g.key}><td>{g.key||tx("(빈 값)")}</td><td>{g.value??tx("없음")}{g.currency?` ${g.currency}${g.currency_missing?"?":""}`:""}</td><td>{g.matched_rows}</td></tr>)}</tbody></table></div>}
      <Button size="sm" onClick={()=>setShowEvidence(v=>!v)}>{showEvidence?tx("연결 근거 닫기"):tx("연결 근거 보기")}</Button>
      {showEvidence&&<div className="stack"><p className="muted">{tx("양쪽 시트의 실제 키 셀 · 처음 200건 표시")}</p><div className="table-scroll" tabIndex={0}><table className="table"><thead><tr><th>{tx("기준 시트 셀")}</th><th>{tx("연결 시트 셀")}</th></tr></thead><tbody>{result.join_pairs.slice(0,200).map(p=><tr key={p.left_row}><td>{p.left_key_cell.sheet}!{p.left_key_cell.cell}</td><td>{p.right_key_cell.sheet}!{p.right_key_cell.cell}</td></tr>)}</tbody></table></div><p className="mono review-preview">{tx("계산 셀:")}{" "}{result.value_cells.slice(0,200).map(c=>c.sheet+"!"+c.cell).join(", ")||tx("행 개수 집계")}</p></div>}
    </div>}
  </Card>;
}

function ImageQuestion({pid,docId,revisionId}: {pid:string;docId:string;revisionId:string}) {
  useLang();
  const [question,setQuestion]=useState("");
  const [confirm,setConfirm]=useState(false);
  const endpoint=`/projects/${pid}/sources/${docId}/revisions/${revisionId}/image:question`;
  const run=useMutation({mutationFn:()=>api.post<{answer:string|null;status:string;model:string;sha256:string;verified:boolean}>(endpoint,{question,confirm_local:confirm})});
  return <Card title={tx("이미지 내용 질문 (실험)")}>
    <Notice>{tx("OCR 결과와 별개로 이미지 자체를 로컬 시각 모델에서 읽어요. Qwen2.5-VL 3B 및 Ollama 0.7 이상이 필요해요. 답변은 미검증이며 색인에 자동 추가하지 않아요.")}</Notice>
    <TextField id="image-question" label={tx("이미지나 차트에 대한 질문")} value={question} disabled={run.isPending} onChange={e=>{setQuestion(e.target.value);run.reset();}} />
    <Checkbox id="image-local-consent" label={tx("이 이미지를 내 컴퓨터의 로컬 시각 모델로 전달하는 데 동의해요")} checked={confirm} disabled={run.isPending} onChange={e=>{setConfirm(e.target.checked);run.reset();}} />
    <Button variant="primary" disabled={!confirm||!question.trim()||question.length>1000||run.isPending} onClick={()=>run.mutate()}>{run.isPending?tx("이미지 분석 중…"):tx("이미지에 질문하기")}</Button>
    {run.isError&&<Notice tone="err">{errorMessage(run.error)}</Notice>}
    {run.data&&<div className="stack" aria-live="polite"><Badge tone="warn">{tx("미검증 시각 답변")}</Badge><p>{run.data.answer??tx("이미지에서 답을 확인하지 못했어요.")}</p><Link to={`/projects/${pid}/sources/${docId}/review?rev=${encodeURIComponent(revisionId)}`}>{tx("원본 이미지 확인")}</Link><p className="muted">{tx("{0} · 원문 지문 {1} · 근거 범위 전체 이미지", run.data.model, run.data.sha256.slice(0,16))}</p></div>}
  </Card>;
}


type FormulaResult={sheet:string;cell:string;value:string;dependencies:{cell:string;source:string;value:string}[];sha256:string};
function FormulaCell({pid,docId,revisionId}:{pid:string;docId:string;revisionId:string}) {
  useLang();
  const endpoint=`/projects/${pid}/sources/${docId}/revisions/${revisionId}/xlsx-table`;
  const [sheet,setSheet]=useState("");
  const [cell,setCell]=useState("");
  const sheets=useQuery({queryKey:["xlsx-sheets",pid,docId,revisionId],queryFn:()=>api.get<TableSchema>(endpoint)});
  const run=useMutation({mutationFn:()=>api.post<FormulaResult>(endpoint+":formula",{sheet,cell:cell.trim().toUpperCase()})});
  return <Card title={tx("Excel 셀 수식 확인")} actions={<Badge tone="neutral">{tx("제한 계산")}</Badge>}>
    <p className="muted">{tx("같은 시트의 숫자·사칙연산·SUM/AVERAGE/MIN/MAX와 범위 참조만 지원해요. Excel 전체 수식과 동일한 결과를 보장하지 않아요.")}</p>
    <SelectField id="formula-sheet" label={tx("시트")} value={sheet} options={[{value:"",label:tx("선택")},...(sheets.data?.sheets??[]).map(v=>({value:v,label:v}))]} disabled={run.isPending} onChange={e=>{setSheet(e.target.value);run.reset();}}/>
    <TextField id="formula-cell" label={tx("셀 주소 (예: D12)")} value={cell} disabled={run.isPending} onChange={e=>{setCell(e.target.value);run.reset();}}/>
    <Button disabled={!sheet||!/^[$]?[A-Za-z]{1,3}[$]?[1-9][0-9]{0,5}$/.test(cell.trim())||run.isPending} onClick={()=>run.mutate()}>{run.isPending?tx("계산 중…"):tx("수식 계산 및 근거 확인")}</Button>
    {(run.isError||sheets.isError)&&<Notice tone="warn">{errorMessage(run.error??sheets.error)}</Notice>}
    {run.data&&<div className="stack" aria-live="polite"><p><strong>{run.data.sheet}!{run.data.cell} = {run.data.value}</strong></p><p className="muted">{tx("원본 해시 {0} · 참조 {1}셀", run.data.sha256.slice(0,16), run.data.dependencies.length)}</p><details><summary>{tx("계산에 사용한 셀과 수식")}</summary><div className="table-scroll" tabIndex={0}><table className="table"><thead><tr><th>{tx("셀")}</th><th>{tx("원본")}</th><th>{tx("계산값")}</th></tr></thead><tbody>{run.data.dependencies.map(d=><tr key={d.cell}><td>{d.cell}</td><td>{d.source}</td><td>{d.value}</td></tr>)}</tbody></table></div></details></div>}
  </Card>;
}
