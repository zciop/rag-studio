// P07 Playground · P08 실행 추적 드로어 · P09 비교 모드
import { useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useMutation, useQuery } from "@tanstack/react-query";
import * as Dialog from "@radix-ui/react-dialog";
import { api, ApiError, errorMessage, type CompareResult, type Locator, type QueryResult, type QuoteVerification, type RouteNeed, type RunCitation, type RunRecord } from "../api/client";
import { Badge, Button, Card, Checkbox, EmptyState, Notice, Segmented, SelectField, Spinner } from "../components/ui";
import { EvidenceDnaReceipt, HumanReviewBadge, QuoteBadge, StageTimeline } from "../features/evidence/EvidenceReceipt";
import { ExcludedEvidence, HeldReason, UsedCells, type ExcludedNumber, type TableAnswer } from "../features/evidence/AnswerEvidence";
import { EvidenceChain } from "../features/evidence/EvidenceChain";
import { HeldCells } from "../features/evidence/HeldCells";
import { sourceHref } from "../features/evidence/sourceLink";
import { numberGuard } from "../features/evidence/numberGuard";
import { routeReason, RouteWhy } from "../features/routing/RouteCard";
import { TransferDialog } from "../features/transfer/TransferDialog";
import { neededApproval, type TransferPreview } from "../features/transfer/types";
import { VisualSearchPanel } from "./VisualSearchPanel";
import { Modal } from "../components/Modal";
import type { VersionInfo } from "../features/builder/types";
import { useI18n } from "../i18n";
import { errorText, sx, tx } from "../i18n/tx";
import { useUsd } from "../components/useUsd";

const ANSWER_STATUS: Record<string, { tone: "ok" | "warn" | "err" | "neutral"; key: string }> = {
  answered: { tone: "ok", key: "playground.status.answered" },
  abstained: { tone: "warn", key: "playground.status.abstained" },
  error: { tone: "err", key: "playground.status.error" },
};

type QueryInput = { question: string; mode: "retrieve" | "answer"; version_id?: string; history: string[]; use_reviewed_graph?: boolean };
/** input이 null이면 두 구성을 비교하는 실행이다. */
type CostAsk = { message: string; estimate?: number; remaining?: number; input: QueryInput | null };

export function PlaygroundPage() {
  const { pid = "" } = useParams();
  return <ProjectPlayground key={pid} pid={pid} />;
}

function ProjectPlayground({ pid }: { pid: string }) {
  const { t, lang } = useI18n();
  const locale = lang === "ko" ? "ko-KR" : "en-US";
  const [question, setQuestion] = useState("");
  const [history, setHistory] = useState<string[]>([]);
  const [useHistory, setUseHistory] = useState(false);
  const [retrieveOnly, setRetrieveOnly] = useState(false);
  const [reviewedGraph, setReviewedGraph] = useState(false);
  const [mode, setMode] = useState<"single" | "compare">("single");
  const [versionId, setVersionId] = useState("");
  const [compareIds, setCompareIds] = useState<[string, string]>(["", ""]);
  const [result, setResult] = useState<QueryResult | null>(null);
  const [compare, setCompare] = useState<CompareResult | null>(null);
  // 원문이나 실패 분석에서 돌아오면 저장된 실행을 다시 연다. 모델을 다시 부르지 않는다.
  const [params, setParams] = useSearchParams();
  const runParam = params.get("run");
  const [selectedCite, setSelectedCite] = useState<string | null>(null);
  const [trace, setTrace] = useState<QueryResult | null>(null);
  const [costAsk, setCostAsk] = useState<CostAsk | null>(null);
  const [transferAsk, setTransferAsk] = useState<{ transfer: TransferPreview; input: QueryInput } | null>(null);
  const [failure, setFailure] = useState<ApiError | null>(null);

  const submitting = useRef(false);
  const usd = useUsd();
  const versions = useQuery({ queryKey: ["versions", pid], queryFn: () => api.get<VersionInfo[]>(`/projects/${pid}/pipelines/default/versions`) });
  const run = useMutation({
    mutationFn: ({ input, confirm, transferId }: { input: QueryInput; confirm: boolean; transferId?: string }) =>
      api.post<QueryResult>(`/projects/${pid}/query`, { ...input, confirm_cost: confirm, transfer_id: transferId }),
    onMutate: () => {
      setFailure(null);
      setResult(null);
      setParams({}, { replace: true });
      setSelectedCite(null);
      setTrace(null);
      setCostAsk(null);
    },
    onSuccess: (r) => {
      setResult(r);
      setParams({ run: r.run.run_id }, { replace: true });
      setHistory((old) => [...old, r.run.question].slice(-5));
      setCostAsk(null);
    },
    onSettled: () => { submitting.current = false; },
    onError: (e, variables) => {
      const transfer = neededApproval(e);
      if (transfer) setTransferAsk({ transfer, input: variables.input });
      else if (e instanceof ApiError && e.body.code === "COST_CONFIRM_REQUIRED") {
        const d = (e.body.details ?? {}) as { estimate?: number; remaining?: number };
        setCostAsk({ message: errorText(e.body), estimate: d.estimate, remaining: d.remaining, input: variables.input });
      } else if (e instanceof ApiError) setFailure(e);
      else setFailure(new ApiError(0, { code: "NETWORK", message: errorMessage(e), retryable: true, request_id: "-" }));
    },
  });
  const saved = useQuery({
    queryKey: ["run", pid, runParam],
    enabled: !!runParam && result?.run.run_id !== runParam && !run.isPending,
    queryFn: () => api.get<QueryResult>(`/projects/${pid}/traces/${runParam}`),
  });
  const reopened = !!runParam && result?.run.run_id !== runParam;
  const shown = reopened ? saved.data ?? null : result;
  const cmp = useMutation({
    mutationFn: (confirm: boolean) => api.post<CompareResult>(`/projects/${pid}/query:compare`, { confirm_cost: confirm, question, version_ids: compareIds, mode: retrieveOnly ? "retrieve" : "answer", history: useHistory ? history : [] }),
    onMutate: () => { setFailure(null); setCompare(null); setTrace(null); },
    onSettled: () => { submitting.current = false; },
    onSuccess: (r) => { setCompare(r); setCostAsk(null); },
    onError: (e) => {
      if (e instanceof ApiError && e.body.code === "COST_CONFIRM_REQUIRED") {
        const d = (e.body.details ?? {}) as { estimate?: number; remaining?: number };
        setCostAsk({ message: errorText(e.body), estimate: d.estimate, remaining: d.remaining, input: null });
        return;
      }
      setFailure(e instanceof ApiError ? e : new ApiError(0, { code: "NETWORK", message: errorMessage(e), retryable: true, request_id: "-" }));
    },
  });

  // 인사말과 순수 계산은 자료를 찾지 않는다. 판단하지 못하면 늘 자료에서 찾는다.
  const need = useMutation({
    mutationFn: (input: QueryInput) => api.post<{ rag: RouteNeed }>(`/projects/${pid}/routing:need`, { question: input.question }),
    onSuccess: (r, input) => { if (r.rag.needed) run.mutate({ input, confirm: false }); else submitting.current = false; },
    onError: (_, input) => run.mutate({ input, confirm: false }),
  });
  const skipped = need.data && !need.data.rag.needed && !run.isPending && need.variables ? { rag: need.data.rag, input: need.variables } : null;
  const versionOptions = [{ value: "", label: t("playground.versionDefault") }, ...(versions.data ?? []).map((v) => ({ value: v.id, label: `v${v.seq}${v.active ? t("playground.versionActiveSuffix") : ""}` }))];
  const submit = () => {
    if (submitting.current || !question.trim() || run.isPending || cmp.isPending || versions.isError || costAsk) return;
    submitting.current = true;
    if (mode === "compare") cmp.mutate(false);
    else {
      const input: QueryInput = { question, mode: retrieveOnly ? "retrieve" : "answer", version_id: versionId || undefined, history: useHistory ? [...history] : [], use_reviewed_graph: reviewedGraph };
      need.reset();
      if (retrieveOnly) run.mutate({ input, confirm: false });
      else { setResult(null); setFailure(null); setParams({}, { replace: true }); need.mutate(input); }
    }
  };

  return (
    <div className="page page--wide">
      {transferAsk && <TransferDialog transfer={transferAsk.transfer} onCancelled={() => setTransferAsk(null)}
        onApproved={(transferId) => { const { input } = transferAsk; setTransferAsk(null); run.mutate({ input, confirm: false, transferId }); }}
        onLocal={() => { const { input } = transferAsk; setTransferAsk(null); run.mutate({ input: { ...input, mode: "retrieve" }, confirm: false }); }} />}
      <header className="page__head">
        <div>
          <h1 className="page__title">{t("playground.title")}</h1>
          <p className="page__sub">{t("playground.sub")}</p>
        </div>
        <Segmented<"single" | "compare">
          label={t("playground.view.label")}
          value={mode}
          onChange={setMode}
          options={[
            { value: "single", label: t("playground.view.single") },
            { value: "compare", label: t("playground.view.compare") },
          ]}
        />
      </header>

      {versions.isError && <Notice tone="err">{errorMessage(versions.error)} <Button size="sm" onClick={() => void versions.refetch()}>{t("playground.versionsRetry")}</Button></Notice>}
      <Card>
        <form
          className="row console"
          onSubmit={(e) => {
            e.preventDefault();
            submit();
          }}
        >
          <input className="input console__q" aria-label={t("playground.question.aria")} placeholder={t("playground.question.placeholder")} value={question} onChange={(e) => setQuestion(e.target.value)} />
          <Button type="submit" variant="primary" disabled={!question.trim() || need.isPending || run.isPending || cmp.isPending || versions.isError || !!costAsk}>
            {run.isPending || cmp.isPending ? t("playground.running") : t("playground.run")}
          </Button>
        </form>
        <div className="row wrap control-bar" aria-label={t("playground.optionsAria")}>
          {mode === "single" ? (
            <SelectField id="pg-version" label={t("playground.versionLabel")} value={versionId} onChange={(e) => setVersionId(e.target.value)} options={versionOptions} />
          ) : (
            <>
              <SelectField id="pg-a" label="A" value={compareIds[0]} onChange={(e) => setCompareIds([e.target.value, compareIds[1]])} options={[{ value: "", label: t("playground.versionSelect") }, ...versionOptions.slice(1)]} />
              <SelectField id="pg-b" label="B" value={compareIds[1]} onChange={(e) => setCompareIds([compareIds[0], e.target.value])} options={[{ value: "", label: t("playground.versionSelect") }, ...versionOptions.slice(1)]} />
            </>
          )}
          <Checkbox id="pg-history" label={t("playground.history.use")} checked={useHistory} disabled={run.isPending || cmp.isPending || !!costAsk} onChange={(e) => setUseHistory(e.target.checked)} />
          <Button size="sm" disabled={!history.length || run.isPending || cmp.isPending || !!costAsk} onClick={() => setHistory([])}>{t("playground.history.clear")}</Button>
          {mode === "single" && <Checkbox id="pg-reviewed-graph" label={t("playground.reviewedGraph")} checked={reviewedGraph} disabled={run.isPending || !!costAsk} onChange={(e) => setReviewedGraph(e.target.checked)} />}
          <Checkbox id="pg-retrieve" label={t("playground.retrieveOnly")} checked={retrieveOnly} onChange={(e) => setRetrieveOnly(e.target.checked)} />
        </div>
        {useHistory && <p className="muted">{t("playground.history.hint", { count: history.length })}</p>}
      </Card>

      {(run.isPending || cmp.isPending || need.isPending) && <p role="status">{t("playground.status.running")}</p>}
      {failure && <FailureNotice e={failure} pid={pid} />}

      {mode === "single" && reopened && saved.isLoading && <Spinner />}
      {mode === "single" && reopened && saved.isError && <Notice tone="err">{errorMessage(saved.error)}</Notice>}
      {mode === "single" && reopened && saved.data && <Notice>{tx("저장된 실행을 다시 열었어요. 모델을 다시 부르지 않았어요.")}</Notice>}
      {mode === "single" && skipped && !failure && (
        <Card title={tx("자료를 찾지 않고 답했어요")}>
          <div aria-live="polite">
            {skipped.rag.result !== null && <p><strong>{skipped.input.question.trim()} → {skipped.rag.result}</strong></p>}
            <p>{skipped.rag.reasons.map(routeReason).join(" ")}</p>
          </div>
          <Button onClick={() => { if (submitting.current) return; submitting.current = true; run.mutate({ input: skipped.input, confirm: false }); need.reset(); }}>{tx("그래도 자료에서 찾기")}</Button>
        </Card>
      )}
      {mode === "single" && shown && (
        <div className="grid-2">
          <AnswerCard pid={pid} r={shown} selected={selectedCite} onCite={setSelectedCite} onTrace={() => setTrace(shown)} />
          <EvidencePanel r={shown} selected={selectedCite} pid={pid} />
        </div>
      )}
      {mode === "single" && shown && <RouteWhy key={shown.run.run_id} pid={pid} question={shown.run.question} runId={shown.run.run_id} snapshotId={shown.snapshot_id} />}
      {mode === "single" && !shown && !skipped && !reopened && !failure && !run.isPending && !need.isPending && !costAsk && (
        <Card>
          <EmptyState title={t("playground.empty.title")} body={t("playground.empty.body")} />
        </Card>
      )}

      {mode === "compare" && compare && (
        <>
          {compare.warning && <Notice tone="warn">{sx(compare.warning)}</Notice>}
          <p className="muted">
            {t("playground.compare.fixed", { same: compare.same_snapshot ? t("playground.compare.sameSnapshot") : t("playground.compare.diffSnapshot"), group: compare.group_id })}
          </p>
          <div className="grid-cols-2">
            {compare.results.map((res, i) => (
              <div key={i}>
                <h2 className="section-title">{i === 0 ? "A" : "B"}</h2>
                {res.ok ? (
                  <AnswerCard pid={pid} r={res} selected={null} onCite={() => {}} onTrace={() => setTrace(res)} />
                ) : (
                  <Notice tone="err">
                    {errorText(res.error)} ({res.error.code})
                  </Notice>
                )}
              </div>
            ))}
          </div>
        </>
      )}

      <VisualSearchPanel key={pid} pid={pid} />
      <TraceDrawer r={trace} onClose={() => setTrace(null)} />
      <Modal
        open={!!costAsk}
        onOpenChange={(o) => !o && setCostAsk(null)}
        title={t("playground.cost.title")}
        description={costAsk?.message}
        footer={
          <>
            <Button variant="ghost" onClick={() => setCostAsk(null)}>
              {t("playground.cost.cancel")}
            </Button>
            <Button onClick={() => { setCostAsk(null); setRetrieveOnly(true); }}>{t("playground.cost.switchRetrieve")}</Button>
            <Button variant="primary" disabled={run.isPending || cmp.isPending || !costAsk} onClick={() => { if (!costAsk || submitting.current) return; submitting.current = true; if (costAsk.input) run.mutate({ input: costAsk.input, confirm: true }); else cmp.mutate(true); }}>
              {t("playground.cost.confirm", { cost: costAsk?.estimate?.toLocaleString(locale) ?? "—" })}{usd(costAsk?.estimate)}
            </Button>
          </>
        }
      >
        <p className="muted">{t("playground.cost.hint", { remaining: costAsk?.remaining?.toLocaleString(locale) ?? "—" })}</p>
      </Modal>
    </div>
  );
}

function FailureNotice({ e, pid }: { e: ApiError; pid: string }) {
  const { t } = useI18n();
  const code = e.body.code;
  const next =
    code === "INDEX_REQUIRED" ? <Link to={`/projects/${pid}/builder`}>{t("playground.failure.buildIndex")}</Link> :
    code === "BUDGET_ZERO" || code === "BUDGET_EXCEEDED" ? <Link to="/settings/budget">{t("playground.failure.budget")}</Link> :
    code === "EXTERNAL_BLOCKED" ? <Link to="/settings/security">{t("playground.failure.external")}</Link> :
    code === "PRICE_UNKNOWN" ? <Link to="/settings/models">{t("playground.failure.price")}</Link> : null;
  return (
    <Notice tone="err">
      {errorText(e.body)} <span className="mono">({code})</span> {next}
    </Notice>
  );
}

function AnswerCard({ pid, r, selected, onCite, onTrace }: { pid: string; r: QueryResult; selected: string | null; onCite: (id: string) => void; onTrace: () => void }) {
  const { t, lang } = useI18n();
  const locale = lang === "ko" ? "ko-KR" : "en-US";
  const run: RunRecord = r.run;
  const st = run.answer_status ? ANSWER_STATUS[run.answer_status] : null;
  const guard = numberGuard(r.generation);
  const [chain, setChain] = useState(false);
  const toCell = (loc: Locator, cell?: string | null) => sourceHref(pid, loc, { run: run.run_id, cell });
  const table = r.generation?.table as TableAnswer | undefined;
  const excluded = Array.isArray(r.generation?.excluded_numbers) ? r.generation.excluded_numbers as ExcludedNumber[] : [];
  const costText = run.cost === null
    ? t("playground.meta.zeroCost")
    : t("playground.meta.cost", { cost: run.cost.toLocaleString(locale), estimate: run.cost_is_estimate ? t("playground.meta.estimate") : "" });
  return (
    <Card
      title={t("playground.answer.title")}
      actions={
        <>
          {st ? <Badge tone={st.tone}>{t(st.key)}</Badge> : <Badge>{t("playground.status.retrieveOnly")}</Badge>}
          <Button size="sm" onClick={onTrace}>
            {t("playground.answer.trace")}
          </Button>
        </>
      }
    >
      <p className="muted">{run.question}</p>
      {r.notes.filter((n) => n.kind === "reviewed_graph").map((n, i) => <Notice key={`graph-${i}`} tone="warn">{t("playground.answer.graphFusion", { count: Number(n.matched ?? 0) })}</Notice>)}
      {r.notes.filter((n) => n.kind === "temporal").map((n, i) => {
        const overlaps = Array.isArray(n.potential_conflicts) ? n.potential_conflicts as { subject: string; revisions: string[]; overlap_from: string; overlap_to: string }[] : [];
        const numbers = Array.isArray(n.numeric_conflicts) ? n.numeric_conflicts as { fact: string; unit: string; values: number[]; revisions: string[] }[] : [];
        return <div key={i}>
          {typeof n.warning === "string" && <Notice tone="warn">{sx(n.warning)}</Notice>}
          {n.conflict_check_skipped === true && <Notice tone="warn">{t("playground.temporal.skipped")}</Notice>}
          {n.conflict_output_truncated === true && <Notice tone="warn">{t("playground.temporal.truncated")}</Notice>}
          {overlaps.length > 0 && <Notice tone="warn">
            <strong>{t("playground.temporal.overlapTitle")}</strong>
            <p>{t("playground.temporal.overlapBody")}</p>
            <ul>{overlaps.map((o, j) => <li key={j}>{t("playground.temporal.overlapItem", { subject: o.subject, from: o.overlap_from, to: o.overlap_to, revisions: o.revisions.join(" / ") })}</li>)}</ul>
          </Notice>}
          {numbers.length > 0 && <Notice tone="warn">
            <strong>{t("playground.temporal.numericTitle")}</strong>
            <p>{t("playground.temporal.numericBody")}</p>
            <ul>{numbers.map((o, j) => <li key={j}>{t("playground.temporal.numericItem", { fact: o.fact, first: o.values[0], second: o.values[1], unit: o.unit, revisions: o.revisions.join(" / ") })}</li>)}</ul>
          </Notice>}
        </div>;
      })}
      {r.notes.filter((n) => n.kind === "evidence_graph").map((n, i) => <GraphPaths key={i} note={n} pid={pid} />)}
      {r.notes.filter((n) => ["context", "temporal", "reasoning_steps"].includes(String(n.kind)) || n.experimental === true).map((n, i) => {
        const detailLabel = n.kind === "context" ? t("playground.details.context") : n.kind === "temporal" ? t("playground.details.temporal") : n.kind === "evidence_graph" ? t("playground.details.evidenceGraph") : t("playground.details.extra");
        return <details key={i}><summary>{detailLabel}{t("playground.details.experimentalSuffix")}</summary><pre className="mono" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{JSON.stringify(n, null, 2)}</pre></details>;
      })}
      {run.answer && <p className="answer">{run.answer}</p>}
      {run.answer_status === "abstained" && (guard ? <HeldCells guard={guard} href={toCell} compare={(loc, cell) => sourceHref(pid, loc, { run: run.run_id, cell, view: "cells" })} /> : <p>{t("playground.answer.abstained")}</p>)}
      {run.answer_status === "abstained" && <HeldReason why={r.evidence_dna?.abstain_reason} need={guard ? "cells" : r.generation?.uncomputed ? "values" : "source"} />}
      {table && <UsedCells table={table} href={toCell} />}
      <ExcludedEvidence items={excluded} answer={run.answer} href={toCell} />
      {run.answer_status === "error" && run.error && (
        <Notice tone="err">
          {errorText(run.error)} <span className="mono">({run.error.code})</span>
        </Notice>
      )}
      {tableOthers(r.generation).length > 0 && (
        <Notice tone="warn">
          {tx("다른 문서에도 같은 정도로 맞는 표가 있어요: {0}. 질문에 회사나 문서 이름을 넣어 보세요.", tableOthers(r.generation).join(", "))}
        </Notice>
      )}
      {run.citations.length > 0 && (
        <CitationCards
          citations={run.citations}
          check={r.quote_verification}
          selected={selected}
          onCite={onCite}
        />
      )}
      {r.stage_timings && r.stage_timings.length > 0 && (
        <div className="dna-block">
          <h3 className="dna-block__title">{tx("5단계 실측 시간")}</h3>
          <StageTimeline timings={r.stage_timings} />
        </div>
      )}
      {r.evidence_dna && (
        <div className="dna-block">
          <h3 className="dna-block__title">
            {tx("Evidence DNA 영수증")}
            <HumanReviewBadge dna={r.evidence_dna} />
          </h3>
          <EvidenceDnaReceipt dna={r.evidence_dna} />
        </div>
      )}
      <details onToggle={(e) => setChain(e.currentTarget.open)}>
        <summary>{tx("원본부터 답까지 근거 보기")}</summary>
        {chain && <EvidenceChain pid={pid} runId={run.run_id} />}
      </details>
      <p className="muted mono">
        {run.run_id} · {run.target} · {run.latency_ms?.toFixed(0) ?? "—"} ms · {t("playground.meta.costLabel", { cost: costText })}
      </p>
    </Card>
  );
}

/** 인용 카드: QUOTE VERIFIED 배지와 원문 일치 위치를 함께 보여 준다. */
/** 표 계산 답일 때, 같은 정도로 맞는 표가 있던 다른 문서 이름. */
function tableOthers(generation: Record<string, unknown> | undefined): string[] {
  const table = generation?.table as { other_documents?: string[] } | undefined;
  return table?.other_documents ?? [];
}

function CitationCards({ citations, check, selected, onCite }: {
  citations: RunCitation[];
  check?: QuoteVerification;
  selected: string | null;
  onCite: (chunkId: string) => void;
}) {
  const { t } = useI18n();
  return (
    <div className="quote-list" aria-label={t("playground.citations.aria")}>
      {citations.map((c, i) => {
        const q = check?.citations.find((x) => x.citation_id === c.id) ?? check?.citations[i];
        return (
          <div key={c.id} className={`quote-card ${selected === c.chunk_id ? "is-selected" : ""}`}>
            <div className="quote-card__head">
              <button type="button" className={`cite ${selected === c.chunk_id ? "is-selected" : ""}`} onClick={() => onCite(c.chunk_id)}>
                [{c.evidence_no ?? i + 1}] {c.locator.page ? t("playground.citation.page", { page: c.locator.page }) : t("playground.citation.source")}
              </button>
              <QuoteBadge verified={q?.quote_verified ?? null} state={check?.quote_state} machineRead={q?.machine_read} />
            </div>
            {q?.quote && <p className="quote-card__text">{q.quote}</p>}
            {q?.match_span && (
              <p className="quote-card__span mono">
                {tx("원문 {0}–{1}자 일치", q.match_span.start, q.match_span.end)}
                {q.match_span.page ? ` · ${t("playground.citation.page", { page: q.match_span.page })}` : ""}
              </p>
            )}
          </div>
        );
      })}
    </div>
  );
}

type GraphLocator = { document_id: string; revision_id: string; page?: number | null; char_start: number; char_end: number };
type GraphEdge = { source: string; target: string; text: string; relation: string; source_locator?: GraphLocator; target_locator?: GraphLocator };
type GraphPath = { target: string; edges: GraphEdge[] };

function GraphSourceLink({ pid, loc, label }: { pid: string; loc?: GraphLocator; label: string }) {
  const { t } = useI18n();
  if (!loc) return <span className="muted">{t("playground.graph.unknownLocation")}</span>;
  const href = `/projects/${pid}/sources/${loc.document_id}/review?rev=${encodeURIComponent(loc.revision_id)}${loc.page ? `&page=${loc.page}` : ""}&start=${loc.char_start}&end=${loc.char_end}`;
  const where = loc.page ? t("playground.graph.pagePrefix", { page: loc.page }) : "";
  return <Link to={href}>{t("playground.graph.locLink", { label, where, start: loc.char_start, end: loc.char_end })}</Link>;
}

function GraphPaths({ note, pid }: { note: Record<string, unknown>; pid: string }) {
  const { t } = useI18n();
  const paths = Array.isArray(note.paths) ? note.paths as GraphPath[] : [];
  return <div className="stack" aria-label={t("playground.graph.pathsAria")}>
    <Notice><strong>{t("playground.graph.noticeTitle")}</strong><p>{t("playground.graph.noticeBody", { count: paths.length })}</p></Notice>
    {note.index_mode === "persisted" && <p className="muted">{t("playground.graph.persisted", { count: String(note.edge_count ?? 0) })}</p>}
    {paths.map((path, i) => <div key={i} className="stack">
      <strong>{t("playground.graph.path", { index: i + 1, steps: path.edges.length })}</strong>
      <ol>{path.edges.map((edge, j) => <li key={j}>
        <p><strong>{edge.text}</strong> · {edge.relation === "explicit_reference" ? t("playground.graph.explicitReference") : t("playground.graph.titleMention")}</p>
        <div className="row wrap"><GraphSourceLink pid={pid} loc={edge.source_locator} label={t("playground.graph.sourceSentence")} /><GraphSourceLink pid={pid} loc={edge.target_locator} label={t("playground.graph.targetDocument")} /></div>
      </li>)}</ol>
    </div>)}
  </div>;
}

/** 답을 뒷받침하는 원문 위치. 이전 기록은 대표 위치 하나뿐이다. */
function sourceSpans(c: RunCitation): Locator[] {
  return c.support?.length ? c.support : [c.locator];
}

function EvidencePanel({ r, selected, pid }: { r: QueryResult; selected: string | null; pid: string }) {
  const { t } = useI18n();
  const last = r.run.stages.at(-1);
  const cited = new Set(r.run.citations.map((c) => c.chunk_id));
  return (
    <Card title={r.mode === "retrieve" ? t("playground.evidence.retrievalTitle") : t("playground.evidence.evidenceTitle")}>
      <ol className="result-list" aria-label={t("playground.evidence.aria")}>
        {(last?.candidates ?? []).map((c) => {
          const cite = r.run.citations.find((x) => x.chunk_id === c.chunk_id);
          return (
            <li key={c.chunk_id} className={selected === c.chunk_id ? "is-selected" : ""}>
              <span className="row">
                <Badge>#{c.rank}</Badge>
                {cited.has(c.chunk_id) && <Badge tone="ok">{t("playground.evidence.cited")}</Badge>}
                {cite && sourceSpans(cite).map((loc, i, all) => (
                  <Link key={`${loc.revision_id}:${loc.char_start}`} to={sourceHref(pid, loc, { run: r.run.run_id })}>
                    {all.length > 1 ? t("playground.evidence.viewSourceN", { index: i + 1 }) : t("playground.evidence.viewSource")}
                  </Link>
                ))}
              </span>
              <p className={`result-text ${selected === c.chunk_id ? "evidence" : ""}`}>{r.evidence_context?.[c.chunk_id] ?? r.texts[c.chunk_id] ?? "—"}</p>
            </li>
          );
        })}
      </ol>
    </Card>
  );
}

function TraceDrawer({ r, onClose }: { r: QueryResult | null; onClose: () => void }) {
  const { t } = useI18n();
  const [json, setJson] = useState(false);
  return (
    <Dialog.Root open={!!r} onOpenChange={(o) => !o && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="modal__overlay" />
        <Dialog.Content className="drawer" aria-describedby={undefined}>
          <Dialog.Title className="modal__title">{t("playground.trace.title")}</Dialog.Title>
          {r && (
            <>
              <dl className="kv">
                <dt>{t("playground.trace.run")}</dt>
                <dd className="mono">{r.run.run_id}</dd>
                <dt>{t("playground.trace.version")}</dt>
                <dd className="mono">{r.run.target}</dd>
                <dt>{t("playground.trace.configHash")}</dt>
                <dd className="mono">{r.run.config_hash.slice(0, 16)}…</dd>
                <dt>{t("playground.trace.snapshotIndex")}</dt>
                <dd className="mono">
                  {r.snapshot_id} · {r.index_id}
                </dd>
              </dl>
              <Segmented<"stages" | "json"> label={t("playground.trace.viewLabel")} value={json ? "json" : "stages"} onChange={(v) => setJson(v === "json")} options={[{ value: "stages", label: t("playground.trace.stages") }, { value: "json", label: t("playground.trace.rawJson") }]} />
              {r.stage_timings && r.stage_timings.length > 0 && (
                <div className="dna-block">
                  <h3 className="dna-block__title">{tx("5단계 실측 시간")}</h3>
                  <StageTimeline timings={r.stage_timings} />
                </div>
              )}
              {json ? (
                <pre className="json" tabIndex={0}>{JSON.stringify(r.run, null, 1)}</pre>
              ) : (
                <ol className="stage-list" aria-label={t("playground.trace.stagesAria")}>
                  {r.run.stages.map((st) => (
                    <li key={st.name} className="stage">
                      <div className="row">
                        <strong>{st.name}</strong>
                        <span className="muted">
                          {t("playground.trace.candidatesMeta", { count: st.candidates.length, latency: st.latency_ms.toFixed(1) })}
                        </span>
                      </div>
                      <div className="table-scroll" tabIndex={0}><table className="table">
                        <thead>
                          <tr>
                            <th>{t("playground.trace.rank")}</th>
                            <th>{t("playground.trace.score")}</th>
                            <th>{t("playground.trace.chunk")}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {st.candidates.slice(0, 10).map((c) => (
                            <tr key={c.chunk_id}>
                              <td>{c.rank}</td>
                              <td className="mono">
                                {c.score_type} {c.score.toFixed(4)}
                              </td>
                              <td className="muted">{(r.texts[c.chunk_id] ?? c.chunk_id).slice(0, 60)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table></div>
                    </li>
                  ))}
                </ol>
              )}
              <div className="modal__footer">
                <Dialog.Close asChild>
                  <Button>{t("playground.trace.close")}</Button>
                </Dialog.Close>
              </div>
            </>
          )}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
