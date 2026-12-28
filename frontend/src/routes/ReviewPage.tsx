// P03 문서 검수 · 원문 대조 Split View
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type Block, type CellReviewData, type ChunkItem, type Revision, type SnapshotInfo } from "../api/client";
import { Badge, Button, Card, EmptyState, Notice, Segmented, Spinner } from "../components/ui";
import { LoadProblems } from "../components/LoadProblems";
import { CellComparison } from "../features/evidence/CellComparison";
import { RegionRecovery } from "../features/recovery/RegionRecovery";
import { cellRange } from "../features/evidence/sourceLink";
import { useI18n } from "../i18n";
import { tx, useLang } from "../i18n/tx";

// pdfjs는 원본 보기를 열 때만 불러온다(번들 분리)
const PdfPage = lazy(() => import("../components/PdfPage").then((m) => ({ default: m.PdfPage })));

interface DocDetail {
  id: string;
  name: string;
  current_revision_id: string | null;
  revisions: Revision[];
}

type View = "text" | "original" | "cells" | "regions";
const VIEWS: readonly string[] = ["cells", "regions"];

export function ReviewPage() {
  useLang();
  const { pid = "", doc = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const [view, setView] = useState<View>(VIEWS.includes(params.get("view") ?? "") ? (params.get("view") as View) : "text");
  const [selected, setSelected] = useState<string | null>(null);
  const qc = useQueryClient();
  const listRef = useRef<HTMLOListElement>(null);

  const detail = useQuery({ queryKey: ["source", pid, doc], queryFn: () => api.get<DocDetail>(`/projects/${pid}/sources/${doc}`),
    // 승인한 칸으로 새 버전을 만드는 동안만 상태를 다시 본다.
    refetchInterval: (q) => (q.state.data?.revisions.some((r) => r.id === params.get("rev") && r.parse_status === "pending") ? 1000 : false) });
  const revId = params.get("rev") ?? detail.data?.current_revision_id ?? "";
  const rev = detail.data?.revisions.find((r) => r.id === revId);
  const ready = !!rev && rev.parse_status !== "pending";
  const cells = useQuery({
    queryKey: ["cells", pid, doc, revId],
    enabled: ready,
    queryFn: () => api.get<CellReviewData>(`/projects/${pid}/sources/${doc}/revisions/${revId}/cells`),
  });
  const isImage = !!rev && ["png","jpg","jpeg"].includes(rev.kind);
  const pages = rev?.page_count ?? null;
  const page = pages ? Math.min(Math.max(Number(params.get("page") ?? 1), 1), pages) : null;

  const blocks = useQuery({
    queryKey: ["blocks", pid, doc, revId, page],
    enabled: ready,
    queryFn: () => api.get<{ blocks: Block[] }>(`/projects/${pid}/sources/${doc}/revisions/${revId}/blocks${page ? `?page=${page}` : ""}`),
  });
  const snapshots = useQuery({ queryKey: ["snapshots", pid], queryFn: () => api.get<SnapshotInfo[]>(`/projects/${pid}/snapshots`) });
  const snap = snapshots.data?.find((s) => s.revision_ids.includes(revId));
  const chunks = useQuery({
    queryKey: ["chunks", pid, snap?.id, revId, page],
    enabled: !!snap && !!revId,
    queryFn: () =>
      api.get<{ total: number; items: ChunkItem[] }>(`/projects/${pid}/chunks?snapshot_id=${snap!.id}&revision_id=${revId}${page ? `&page=${page}` : ""}&limit=1000`),
  });
  const items = useMemo(() => (chunks.data?.items ?? []).filter((c) => c.revision_id === revId), [chunks.data, revId]);
  const sel = items.find((c) => c.id === selected) ?? null;
  const [dismissedRange, setDismissedRange] = useState("");
  const rangeKey = `${doc}:${revId}:${params.get("start")}:${params.get("end")}`;
  const start = Number(params.get("start") ?? -1), end = Number(params.get("end") ?? -1);
  const linkedRange = dismissedRange !== rangeKey && Number.isSafeInteger(start) && Number.isSafeInteger(end) && start >= 0 && end > start ? {char_start:start,char_end:end} : null;
  const linkedVisible = !!linkedRange && (blocks.data?.blocks ?? []).some(b => b.locator.char_start < end && b.locator.char_end > start);

  // 칸 주소가 있으면 범위 안에서 그 칸만 강조한다. 하나로 정해지지 않으면 범위까지만 보인다.
  const cell = params.get("cell");
  const cellHits = linkedRange && cell ? (blocks.data?.blocks ?? []).filter((b) => b.locator.char_start < end && b.locator.char_end > start).flatMap((b) => {
    const at = cellRange(b.text, cell);
    return at ? [{ char_start: b.locator.char_start + at.start, char_end: b.locator.char_start + at.end }] : [];
  }) : [];
  const cellHit = cellHits.length === 1 ? cellHits[0]! : null;
  const markKey = linkedVisible ? `${rangeKey}:${cellHit?.char_start ?? ""}` : "";
  useEffect(() => {
    if (markKey) document.querySelector("mark.evidence")?.scrollIntoView({ block: "center" });
  }, [markKey, view]);

  // 키보드로 청크 이동(↑/↓)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!items.length || (e.key !== "ArrowDown" && e.key !== "ArrowUp")) return;
      if ((e.target as HTMLElement)?.tagName === "INPUT") return;
      e.preventDefault();
      const i = items.findIndex((c) => c.id === selected);
      const next = e.key === "ArrowDown" ? Math.min(i + 1, items.length - 1) : Math.max(i - 1, 0);
      setDismissedRange(rangeKey);
      setSelected(items[next].id);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [items, selected, rangeKey]);

  useEffect(() => {
    if (selected) document.getElementById(`chunk-${selected}`)?.scrollIntoView({ block: "nearest" });
  }, [selected]);

  if (detail.isLoading) return <Spinner />;
  if (detail.isError) return <Notice tone="err">{errorMessage(detail.error)}</Notice>;
  if (!rev) return <Notice tone="err">{tx("리비전을 찾을 수 없어요.")}</Notice>;

  const current = detail.data!.revisions.find((r) => r.id === detail.data!.current_revision_id);
  const hasCells = (cells.data?.counts.total ?? 0) > 0;
  const raw = `/api/v1/projects/${pid}/sources/${doc}/revisions/${rev.id}/raw`;
  const original = rev.kind === "pdf" ? (
    <Suspense fallback={<Spinner label={tx("원본 뷰어를 여는 중")} />}><PdfPage url={raw} page={page ?? 1} /></Suspense>
  ) : isImage ? (
    <img alt={tx("원본 이미지")} src={raw} style={{ maxWidth: "100%", height: "auto" }} />
  ) : (
    <iframe className="raw-frame" title={tx("원본 파일")} src={raw} sandbox="" />
  );

  const openRevision = (id: string) => {
    const next = new URLSearchParams(params);
    next.set("rev", id);
    for (const k of ["start", "end", "cell"]) next.delete(k); // 앞 버전의 위치다
    setParams(next);
    void qc.invalidateQueries({ queryKey: ["source", pid, doc] });
  };
  const goPage = (n: number) => {
    const next = new URLSearchParams(params);
    next.set("page", String(n));
    setParams(next);
    setSelected(null);
    setDismissedRange(rangeKey);
  };

  return (
    <div className="page page--wide">
      <header className="page__head">
        <div>
          <h1 className="page__title">{detail.data!.name}</h1>
          <p className="page__sub">
            {tx("v{0} · {1} · 블록 {2}개 ·", rev.seq, rev.kind.toUpperCase(), rev.block_count ?? "—")}{" "}{snap ? tx("스냅샷 {0} 기준 청크 {1}개", snap.seq, chunks.data?.total ?? "…") : tx("스냅샷 없음")}
          </p>
        </div>
        <div className="row wrap">
          {params.get("run") && <Link className="btn btn--secondary btn--md" to={`/projects/${pid}/playground?run=${encodeURIComponent(params.get("run")!)}`}>{tx("답변으로 돌아가기")}</Link>}
          {params.get("eid") && params.get("crid") && <Link className="btn btn--secondary btn--md" to={`/projects/${pid}/evaluations/${params.get("eid")}/cases/${params.get("crid")}`}>{tx("실패 분석으로 돌아가기")}</Link>}
          <Link to={`/projects/${pid}/sources`}>{tx("자료 목록으로")}</Link>
        </div>
      </header>
      <LoadProblems queries={[blocks, snapshots, chunks]} />

      {current && current.id !== rev.id && <Notice tone="warn">{tx("과거 버전 v{0}을 보고 있어요. 지금 쓰는 버전은 v{1}이에요.", rev.seq, current.seq)} <Link to={`/projects/${pid}/sources/${doc}/review?rev=${current.id}`}>{tx("지금 버전 보기")}</Link></Notice>}
      {!ready && <p role="status">{tx("새 버전을 만드는 중이에요.")}</p>}
      <div className="row wrap review-toolbar">
        <Segmented<View>
          label={tx("보기")}
          value={view}
          onChange={setView}
          options={[
            { value: "text", label: tx("추출 텍스트") },
            { value: "original", label: rev.kind === "pdf" ? tx("원본 PDF") : isImage ? tx("원본 이미지") : tx("원본 파일") },
            ...(rev.kind === "pdf" ? [{ value: "regions" as const, label: tx("읽기 점검") }] : []),
            ...(hasCells ? [{ value: "cells" as const, label: tx("표 비교") }] : []),
          ]}
        />
        {pages && !isImage && (
          <span className="row" aria-label={tx("쪽 이동")}>
            <Button size="sm" disabled={page === 1} onClick={() => goPage((page ?? 1) - 1)}>
              {tx("이전 쪽")}
            </Button>
            <span>
              {tx("PDF 쪽 {0} / {1}", page, pages)} <span className="muted">{tx("(인쇄 쪽 —)")}</span>
            </span>
            <Button size="sm" disabled={page === pages} onClick={() => goPage((page ?? 1) + 1)}>
              {tx("다음 쪽")}
            </Button>
          </span>
        )}
      </div>

      {isImage && <Notice tone="warn">{tx("이미지에서 인식된 글자는 검증되지 않았어요. 픽셀 위치는 이미지 표시 방향 기준이며 인식 정확도를 보장하지 않아요.")}</Notice>}
      {rev.parse_status === "needs_ocr" && <Notice tone="warn">{tx("텍스트 층이 없는 쪽이 있어요 — 자료 화면에서 ‘OCR로 다시 읽기’를 실행하세요.")}</Notice>}

      {linkedRange && <Notice tone={linkedVisible ? undefined : "warn"}>{linkedVisible ? tx("연결된 근거 위치 {0}–{1}자", start, end) : tx("이 쪽에서 연결된 원문 범위를 확인할 수 없어요.")}</Notice>}
      {linkedVisible && cell && !cellHit && <Notice tone="warn">{tx("{0} 칸의 자리를 정하지 못해 연결된 범위까지만 표시해요.", cell)}</Notice>}
      {view === "regions" && rev.kind === "pdf" ? (
        ready && <RegionRecovery
          key={revId} pid={pid} doc={doc} revId={revId}
          failed={rev.parse_status === "error" ? rev.parse_error?.message ?? "" : null}
          onStarted={openRevision}
          onPage={(n) => { goPage(n); setView("original"); }}
          onCells={() => setView("cells")}
        />
      ) : view === "cells" && cells.data && hasCells ? (
        <CellComparison
          key={revId} pid={pid} doc={doc} data={cells.data} page={page} original={original}
          onSaved={openRevision}
        />
      ) : <div className="split">
        <section className="split__source card" aria-label={tx("원문")}>
          {view === "original" ? (
            original
          ) : blocks.isLoading ? (
            <Spinner />
          ) : (blocks.data?.blocks.length ?? 0) === 0 ? (
            <EmptyState title={tx("이 쪽에서 추출된 텍스트가 없어요")} body={tx("스캔된 쪽이면 OCR이 필요해요.")} />
          ) : (
            <div className="source-text">
              {blocks.data!.blocks.map((b) => (
                <SourceBlock key={b.locator.char_start} block={b} hl={linkedVisible ? cellHit ?? linkedRange : sel?.locator ?? null} onPick={(pos) => {
                  const hit = items.find((c) => c.locator.char_start <= pos && pos < c.locator.char_end);
                  if (hit) { setDismissedRange(rangeKey); setSelected(hit.id); }
                }} />
              ))}
            </div>
          )}
        </section>

        <section className="split__chunks" aria-label={tx("청크")}>
          {!snap ? (
            <Card>
              <EmptyState title={tx("아직 청크가 없어요")} body={tx("자료 화면에서 스냅샷을 만들면 청크 경계를 여기서 대조할 수 있어요.")} actions={<Link to={`/projects/${pid}/sources`}>{tx("스냅샷 만들러 가기")}</Link>} />
            </Card>
          ) : (
            <>
              <ol className="chunk-list" ref={listRef}>
                {items.map((c) => (
                  <li key={c.id} id={`chunk-${c.id}`}>
                    <button type="button" className={`chunk ${c.id === selected ? "is-selected" : ""}`} aria-pressed={c.id === selected} onClick={() => { setDismissedRange(rangeKey); setSelected(c.id); }}>
                      <span className="chunk__head">
                        <Badge>#{c.seq + 1}</Badge>
                        <span className="muted">
                          {c.page ? tx("{0}쪽 · ", c.page) : ""}
                          {tx("{0}–{1} · {2}자", c.locator.char_start, c.locator.char_end, c.text.length)}
                        </span>
                      </span>
                      <span className="chunk__text">{c.text}</span>
                    </button>
                  </li>
                ))}
              </ol>
              {sel && (
                <Card title={tx("청크 #{0} 위치", sel.seq + 1)}>
                  <dl className="kv">
                    <dt>{tx("문서·리비전")}</dt>
                    <dd className="mono">
                      {sel.locator.document_id} · {sel.locator.revision_id}
                    </dd>
                    <dt>{tx("쪽")}</dt>
                    <dd>{sel.locator.page ?? "—"}</dd>
                    <dt>{tx("글자 범위")}</dt>
                    <dd>
                      {sel.locator.char_start} – {sel.locator.char_end}
                    </dd>
                    <dt>{tx("내용 해시")}</dt>
                    <dd className="mono">{sel.content_hash.slice(0, 16)}…</dd>
                  </dl>
                  <p className="muted">{tx("청크 경계 조정·메타데이터 편집은 평가 gold 매핑과 함께 STEP 06에서 열려요.")}</p>
                </Card>
              )}
            </>
          )}
        </section>
      </div>}
    </div>
  );
}

/** 원문 블록. 선택 청크와 겹치는 부분을 근거 하이라이트로 표시하고, 클릭 위치의 청크를 고른다. */
function SourceBlock({ block, hl, onPick }: { block: Block; hl: { char_start: number; char_end: number } | null; onPick: (pos: number) => void }) {
  const { t } = useI18n();
  const s = block.locator.char_start;
  const e = block.locator.char_end;
  const a = hl ? Math.max(hl.char_start, s) : 0;
  const b = hl ? Math.min(hl.char_end, e) : 0;
  const overlap = hl !== null && a < b;
  // Server offsets count Unicode code points rather than UTF-16 code units.
  const points = Array.from(block.text);
  const slice = (from: number, to?: number) => points.slice(from, to).join("");
  const cls = `source-block source-block--${block.kind}`;
  const click = (ev: React.MouseEvent<HTMLParagraphElement>) => {
    const sel = window.getSelection();
    if (!sel?.anchorNode || !ev.currentTarget.contains(sel.anchorNode)) { onPick(s); return; }
    const range = document.createRange();
    range.setStart(ev.currentTarget, 0);
    range.setEnd(sel.anchorNode, sel.anchorOffset);
    onPick(s + Math.min(points.length, Array.from(range.toString()).length));
  };
  return (
    <p className={cls} onClick={click} data-start={s}>
      {overlap ? (
        <>
          {slice(0, a - s)}
          <mark className="evidence">{slice(a - s, b - s)}</mark>
          {slice(b - s)}
        </>
      ) : (
        block.text
      )}
      {Array.isArray(block.meta.bbox) && <span className="muted"> · {t("review.position", { box: block.meta.bbox.map((v: number) => Math.round(v)).join(", ") })}</span>}
      {block.meta.source === "native-tesseract" && Array.isArray(block.meta.bbox_px) && <span className="muted">{" "}{tx("· 픽셀 범위 {0}", block.meta.bbox_px.join(", "))}</span>}
    </p>
  );
}
