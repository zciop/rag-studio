// P11 평가 질문 검수 · 원문에서 근거 선택. 근거는 청크가 아니라 원문 범위(locator)로 저장한다(절대 규칙 4).
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api,
  errorMessage,
  type Block,
  type DatasetInfo,
  type EvalCaseItem,
  type GoldMapping,
  type Locator,
  type SnapshotInfo,
  type SourceDoc,
} from "../api/client";
import { useToast } from "../components/Toast";
import { Badge, Button, Card, Notice, Segmented, SelectField, Spinner, TextField } from "../components/ui";
import { LoadProblems } from "../components/LoadProblems";
import { QTYPE_LABEL, reviewBadge } from "./DatasetsPage";
import { tx, useLang } from "../i18n/tx";

interface Pending {
  start: number;
  end: number;
}

const SENT_END = /[.!?。\n]/;

/** 일치 위치를 문장 경계까지 넓힌다(앞뒤 공백 제외). */
export function sentenceAround(text: string, at: number, len: number): Pending {
  let s = at;
  while (s > 0 && !SENT_END.test(text[s - 1])) s--;
  let e = at + len;
  while (e < text.length && !SENT_END.test(text[e - 1] ?? "")) e++;
  while (s < e && /\s/.test(text[s])) s++;
  while (e > s && /\s/.test(text[e - 1])) e--;
  return { start: s, end: e };
}

export function CaseReviewPage() {
  const { cid = "" } = useParams();
  return <CaseReview key={cid} />;
}

function CaseReview() {
  useLang();
  const { pid = "", did = "", cid = "" } = useParams();
  const nav = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();

  const ds = useQuery({ queryKey: ["dataset", pid, did], queryFn: () => api.get<DatasetInfo>(`/projects/${pid}/datasets/${did}`) });
  const cases = useQuery({ queryKey: ["cases", pid, did], queryFn: () => api.get<EvalCaseItem[]>(`/projects/${pid}/datasets/${did}/cases`) });
  const kase = useQuery({ queryKey: ["case", pid, cid], queryFn: () => api.get<EvalCaseItem>(`/projects/${pid}/cases/${cid}`) });
  const sources = useQuery({ queryKey: ["sources", pid], queryFn: () => api.get<SourceDoc[]>(`/projects/${pid}/sources`) });
  const snapshots = useQuery({ queryKey: ["snapshots", pid], queryFn: () => api.get<SnapshotInfo[]>(`/projects/${pid}/snapshots`) });
  const snap = snapshots.data?.[0];
  const mapping = useQuery({
    queryKey: ["mapping", pid, cid, snap?.id, kase.data?.gold_locators.length],
    enabled: !!snap && !!kase.data,
    queryFn: () => api.get<GoldMapping[]>(`/projects/${pid}/cases/${cid}/mapping?snapshot_id=${snap!.id}`),
  });

  const c = kase.data;
  const [question, setQuestion] = useState<string | null>(null);
  const [qtype, setQtype] = useState<string | null>(null);
  const [answerable, setAnswerable] = useState<boolean | null>(null);
  const [reference, setReference] = useState<string | null>(null);
  const [answerOnly, setAnswerOnly] = useState<boolean | null>(null);
  const [excludeOpen, setExcludeOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [docId, setDocId] = useState<string | null>(null);
  const [pending, setPending] = useState<Pending | null>(null);
  const [q, setQ] = useState("");
  const viewerRef = useRef<HTMLDivElement>(null);

  const docs = (sources.data ?? []).filter((d) => d.current_revision && d.status === "parsed");
  const doc = docs.find((d) => d.id === (docId ?? c?.gold_locators[0]?.document_id)) ?? docs[0];
  const revId = doc?.current_revision?.id ?? "";
  const text = useQuery({
    queryKey: ["fulltext", pid, doc?.id, revId],
    enabled: !!doc && !!revId,
    queryFn: () => api.get<{ text: string }>(`/projects/${pid}/sources/${doc!.id}/revisions/${revId}/text`),
  });
  const blocks = useQuery({
    queryKey: ["blocks", pid, doc?.id, revId, null],
    enabled: !!doc && !!revId,
    queryFn: () => api.get<{ blocks: Block[] }>(`/projects/${pid}/sources/${doc!.id}/revisions/${revId}/blocks`),
  });
  const body = text.data?.text ?? "";

  const frozen = !!ds.data?.frozen;
  const ans = answerable ?? c?.answerable ?? true;
  const golds = c?.gold_locators ?? [];
  const order = cases.data ?? [];
  const idx = order.findIndex((x) => x.id === cid);
  const nextDraft = [...order.slice(idx + 1), ...order.slice(0, Math.max(idx, 0))].find((x) => x.review_status === "draft");
  const docName = (id: string) => sources.data?.find((d) => d.id === id)?.name ?? id;

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["case", pid, cid] });
    qc.invalidateQueries({ queryKey: ["cases", pid, did] });
    qc.invalidateQueries({ queryKey: ["datasets", pid] });
    qc.invalidateQueries({ queryKey: ["mapping", pid, cid] }); // 근거가 바뀌면 청크 매핑도 다시 계산(키 변화에만 기대지 않는다)
  };
  const onErr = (e: unknown) => toast({ tone: "err", message: errorMessage(e) });
  const goNext = (to?: EvalCaseItem) => nav(to ? `/projects/${pid}/datasets/${did}/cases/${to.id}` : `/projects/${pid}/datasets?ds=${did}`);

  const addGold = useMutation({
    mutationFn: (p: Pending) => {
      const page = blocks.data?.blocks.find((b) => b.locator.char_start <= p.start && p.start < b.locator.char_end)?.page ?? null;
      const loc: Locator = { document_id: doc!.id, revision_id: revId, page, char_start: p.start, char_end: p.end };
      return api.post<EvalCaseItem>(`/projects/${pid}/cases/${cid}/gold-locators`, loc);
    },
    onSuccess: () => {
      setPending(null);
      window.getSelection()?.removeAllRanges();
      refresh();
    },
    onError: onErr,
  });
  const removeGold = useMutation({
    mutationFn: (i: number) => api.del<EvalCaseItem>(`/projects/${pid}/cases/${cid}/gold-locators/${i}`),
    onSuccess: refresh,
    onError: onErr,
  });
  const fields = () => ({
    question: (question ?? c?.question ?? "").trim(),
    qtype: qtype ?? c?.qtype ?? null,
    answerable: ans,
    answer_only: answerOnly ?? c?.answer_only ?? false,
    reference_answer: (reference ?? c?.reference_answer ?? "") || null,
  });
  const save = useMutation({
    mutationFn: (extra: Record<string, unknown>) => api.patch<EvalCaseItem>(`/projects/${pid}/cases/${cid}`, { ...fields(), ...extra }),
    onSuccess: (_r, extra) => {
      refresh();
      if (extra.review_status) {
        toast({ tone: "ok", message: extra.review_status === "excluded" ? tx("제외했어요") : tx("검수를 마쳤어요") });
        goNext(nextDraft);
      } else {
        toast({ tone: "ok", message: tx("저장했어요") });
      }
    },
    onError: onErr,
  });

  // 원문 드래그 → 근거 후보(span의 data-start 기준으로 원문 글자 위치 계산)
  const onMouseUp = () => {
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || !viewerRef.current) return;
    const pos = (node: Node | null, off: number) => {
      const el = (node?.nodeType === Node.TEXT_NODE ? node.parentElement : (node as HTMLElement | null))?.closest<HTMLElement>("[data-start]");
      if (!el || !viewerRef.current!.contains(el)) return null;
      return Number(el.dataset.start) + (node?.nodeType === Node.TEXT_NODE ? off : 0);
    };
    const a = pos(sel.anchorNode, sel.anchorOffset);
    const b = pos(sel.focusNode, sel.focusOffset);
    if (a === null || b === null || a === b) return;
    let s = Math.min(a, b);
    let e = Math.max(a, b);
    while (s < e && /\s/.test(body[s])) s++;
    while (e > s && /\s/.test(body[e - 1])) e--;
    if (e > s) setPending({ start: s, end: e });
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && !frozen && !excludeOpen && !save.isPending && !addGold.isPending && !removeGold.isPending) {
        e.preventDefault();
        save.mutate({ review_status: "reviewed" });
        return;
      }
      if (e.key === "Enter" && pending && !frozen && ans && tag !== "TEXTAREA" && tag !== "INPUT" && tag !== "BUTTON") {
        e.preventDefault();
        addGold.mutate(pending);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [pending, frozen, ans, addGold, save, excludeOpen, removeGold.isPending]);

  const matches = (() => {
    const needle = q.trim().toLowerCase();
    if (needle.length < 2) return [];
    const hay = body.toLowerCase();
    const out: number[] = [];
    for (let i = hay.indexOf(needle); i >= 0 && out.length < 20; i = hay.indexOf(needle, i + needle.length)) out.push(i);
    return out.map((i) => sentenceAround(body, i, needle.length));
  })();

  // 같은 리비전의 근거를 표시하기 위한 구간 나누기
  const segments = (() => {
    const marks = golds.filter((g) => g.revision_id === revId).map((g) => [g.char_start, g.char_end] as const);
    if (pending) marks.push([pending.start, pending.end]);
    const cuts = new Set<number>([0, body.length]);
    marks.forEach(([s, e]) => {
      cuts.add(Math.max(0, Math.min(s, body.length)));
      cuts.add(Math.max(0, Math.min(e, body.length)));
    });
    const pts = [...cuts].sort((x, y) => x - y);
    return pts.slice(0, -1).map((s, i) => {
      const e = pts[i + 1];
      const gold = golds.some((g) => g.revision_id === revId && g.char_start <= s && e <= g.char_end);
      const pend = !!pending && pending.start <= s && e <= pending.end;
      return { s, e, gold, pend };
    });
  })();

  if (kase.isLoading || ds.isLoading) return <div className="page"><Spinner /></div>;
  if (kase.isError || !c) return <div className="page"><Notice tone="err">{errorMessage(kase.error)}</Notice></div>;
  const badge = reviewBadge(c);
  const excerpt = (g: Locator) =>
    g.revision_id === revId && body ? `“${body.slice(g.char_start, Math.min(g.char_end, g.char_start + 40))}${g.char_end - g.char_start > 40 ? "…" : ""}”` : tx("글자 {0}–{1}", g.char_start, g.char_end);

  return (
    <div className="page page--wide">
      <header className="page__head">
        <div>
          <p className="muted">
            <Link to={`/projects/${pid}/datasets?ds=${did}`}>{tx("평가셋")}</Link>{" "}{tx("/ 질문 검수")}
          </p>
          <h1 className="page__title">{tx("질문 검수")}</h1>
        </div>
      </header>
      <LoadProblems queries={[ds, cases, sources, snapshots, mapping, text, blocks]} />
      <div className="case-review">
        <Card
          title={
            <span className="row">
              <span className="mono">Q-{String(c.seq).padStart(3, "0")}</span>{" "}{tx("질문 편집")}{" "}<Badge tone={badge.tone}>{badge.label}</Badge>
            </span>
          }
          actions={
            <span className="row" aria-label={tx("질문 이동")}>
              <Button size="sm" variant="ghost" aria-label={tx("이전 질문")} disabled={idx <= 0} onClick={() => goNext(order[idx - 1])}>
                ◀
              </Button>
              <span>
                {idx + 1} / {order.length}
              </span>
              <Button size="sm" variant="ghost" aria-label={tx("다음 질문")} disabled={idx < 0 || idx >= order.length - 1} onClick={() => goNext(order[idx + 1])}>
                ▶
              </Button>
            </span>
          }
        >
          <p className="field__hint">{tx("검수 완료 {0} / {1} · Ctrl+Enter로 검수 완료 및 다음", order.filter(x=>x.review_status==="reviewed").length, order.length)}</p>
          {frozen && <Notice tone="neutral">{tx("잠긴 버전이라 고칠 수 없어요. 평가셋에서 다음 버전을 고르세요.")}</Notice>}
          <fieldset disabled={frozen}>
            <div className="field">
              <label className="field__label" htmlFor="case-q">
                {tx("질문")}
              </label>
              <textarea id="case-q" className="input textarea" rows={3} value={question ?? c.question} readOnly={frozen || ds.data?.split_policy === "official"} onChange={(e) => setQuestion(e.target.value)} />
            </div>
            <div className="grid-cols-2">
              <SelectField
                id="case-type"
                label={tx("유형")}
                value={qtype ?? c.qtype ?? ""}
                onChange={(e) => setQtype(e.target.value || null)}
                options={[{ value: "", label: tx("미지정") }, ...Object.entries(QTYPE_LABEL).map(([value, label]) => ({ value, label }))]}
              />
              <div className="field">
                <span className="field__label">split</span>
                <p className="case-review__split">{c.split ?? tx("검수 후 ‘split 나누기’에서 정해져요")}</p>
              </div>
            </div>
            <div className="field">
              <span className="field__label">{tx("답변 가능 여부")}</span>
              <Segmented<"yes" | "no">
                label={tx("답변 가능 여부")}
                value={ans ? "yes" : "no"}
                onChange={(v) => setAnswerable(v === "yes")}
                options={[
                  { value: "yes", label: tx("답할 수 있음") },
                  { value: "no", label: tx("자료에 없음") },
                ]}
              />
              <p className="field__hint">{tx("‘자료에 없음’이면 답변 보류가 정답이에요. 이때 근거는 비워 둬요(저장하면 지워져요).")}</p>
            </div>

            <div className="field">
              <span className="field__label">{tx("정답 근거 · 오른쪽 원문에서 드래그하거나 찾아서 추가")}</span>
              {golds.length === 0 ? (
                <p className="muted">{ans ? tx("아직 근거가 없어요. 답변 가능 문항은 근거가 있어야 검수를 마칠 수 있어요.") : tx("‘자료에 없음’ 문항은 근거가 없어요.")}</p>
              ) : (
                <ol className="gold-list">
                  {golds.map((g, i) => {
                    const m = mapping.data?.[i];
                    return (
                      <li key={`${g.revision_id}:${g.char_start}:${g.char_end}`} className="gold-list__item">
                        <span className="gold-list__num">{i + 1}</span>
                        <span>
                          <button type="button" className="link" disabled={!docs.some(d=>d.id===g.document_id && d.current_revision?.id===g.revision_id)} onClick={()=>{setDocId(g.document_id);setPending(null);setQ("");}}>{docName(g.document_id)}</button>
                          {g.page ? tx(" · {0}쪽", g.page) : ""} · {excerpt(g)}
                          <span className="muted">
                            {" "}
                            {m ? (m.status === "ok" ? tx("· 현재 스냅샷 청크 {0}", m.chunks.map((x) => `#${x.seq}`).join(", ") || tx("없음")) : tx("· 근거 재매핑 필요")) : ""}
                          </span>
                        </span>
                        <Button size="sm" variant="ghost" aria-label={tx("근거 {0} 삭제", i + 1)} onClick={() => removeGold.mutate(i)}>
                          ×
                        </Button>
                      </li>
                    );
                  })}
                </ol>
              )}
              {pending && ans && (
                <div className="gold-pending" role="status">
                  {tx("선택 중: “{0}", body.slice(pending.start, Math.min(pending.end, pending.start + 50)))}
                  {pending.end - pending.start > 50 ? "…" : ""}{tx("” — Enter로 근거 {0} 추가", golds.length + 1)}
                  <Button size="sm" onClick={() => addGold.mutate(pending)} disabled={addGold.isPending}>
                    {tx("근거 추가")}
                  </Button>
                </div>
              )}
            </div>

            <div className="field">
              <label className="field__label" htmlFor="case-ref">
                {tx("참고 답변 (선택)")}
              </label>
              <textarea id="case-ref" className="input textarea" rows={3} value={reference ?? c.reference_answer ?? ""} onChange={(e) => setReference(e.target.value)} />
              <label className="checkbox"><input type="checkbox" checked={answerOnly ?? c.answer_only ?? false} disabled={frozen || !ans} onChange={(e) => setAnswerOnly(e.target.checked)} />{tx("정답 문자열만 검수 (검색 근거 지표는 제외)")}</label>
              {c.external_id && <p className="field__hint">{tx("원본 ID {0} · {1}", c.external_id, c.source_split ?? tx("미지정"))}</p>}
              <p className="field__hint">{tx("답변 정확도 평가에 쓰여요. 검색 지표만 볼 때는 비워도 돼요.")}</p>
            </div>

            {excludeOpen && (
              <div className="row">
                <TextField id="exclude-reason" label={tx("제외 사유")} value={reason} onChange={(e) => setReason(e.target.value)} />
                <Button variant="danger" disabled={!reason.trim() || save.isPending} onClick={() => save.mutate({ review_status: "excluded", exclude_reason: reason.trim() })}>
                  {tx("제외 확정")}
                </Button>
              </div>
            )}
            <div className="row case-review__actions">
              <Button onClick={() => setExcludeOpen((v) => !v)}>{tx("제외")}</Button>
              <Button onClick={() => goNext(nextDraft)}>{tx("건너뛰기")}</Button>
              <Button onClick={() => save.mutate({})} disabled={save.isPending}>
                {tx("저장")}
              </Button>
              <Button variant="primary" onClick={() => save.mutate({ review_status: "reviewed" })} disabled={save.isPending}>
                {tx("검수 완료 · 다음")}
              </Button>
            </div>
          </fieldset>
        </Card>

        <Card
          title={tx("원문")}
          actions={
            <SelectField
              id="src-doc"
              label={tx("문서")}
              value={doc?.id ?? ""}
              onChange={(e) => {
                setDocId(e.target.value);
                setPending(null);
              }}
              options={docs.map((d) => ({ value: d.id, label: d.name }))}
            />
          }
        >
          {docs.length === 0 ? (
            <Notice tone="warn">{tx("처리된 자료가 없어요. 자료 화면에서 문서를 올리세요.")}</Notice>
          ) : (
            <>
              <TextField
                id="src-search"
                label={tx("원문에서 찾기")}
                value={q}
                onChange={(e) => setQ(e.target.value)}
                hint={q.trim().length >= 2 ? tx("일치 {0}곳", matches.length) : tx("두 글자 이상 입력하면 일치하는 문장을 근거로 바로 추가할 수 있어요")}
              />
              {matches.length > 0 && (
                <ul className="match-list">
                  {matches.map((m) => (
                    <li key={m.start}>
                      <span>{body.slice(m.start, m.end)}</span>
                      <Button size="sm" disabled={frozen || !ans || addGold.isPending} onClick={() => addGold.mutate(m)}>
                        {tx("이 문장을 근거로 추가")}
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
              {text.isLoading ? (
                <Spinner />
              ) : (
                <div ref={viewerRef} className="src-viewer" onMouseUp={onMouseUp} aria-label={tx("원문 본문")}>
                  {segments.map((g) => (
                    <span key={g.s} data-start={g.s} className={g.pend ? "src-viewer__pending" : g.gold ? "src-viewer__gold" : undefined}>
                      {body.slice(g.s, g.e)}
                    </span>
                  ))}
                </div>
              )}
            </>
          )}
        </Card>
      </div>
    </div>
  );
}
