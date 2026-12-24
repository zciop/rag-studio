import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, errorMessage } from "../api/client";
import { useI18n } from "../i18n";
import { LoadProblems } from "../components/LoadProblems";

type Snapshot = { id: string; seq: number; documents: { id: string; name: string; revision_id: string }[] };
type Hit = { document_id: string; revision_id: string; name: string; page: number; similarity: number; visual_rank: number; text_rank: number | null; fusion_score: number | null };
type Result = { candidate_count: number; hits: Hit[]; model_sha256: string; strategy: string; text_matched_pages: number; embedding_cache: { enabled: boolean; hit: boolean } };
type Answer = { answer: string | null; status: string; model: string; evidence: { document_id: string; revision_id: string; page: number; source_sha256: string } };

export function VisualSearchPanel({ pid }: { pid: string }) {
  const { t } = useI18n();
  const [sid, setSid] = useState("");
  const [rid, setRid] = useState("");
  const [question, setQuestion] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [fuse, setFuse] = useState(false);
  const [cache, setCache] = useState(false);
  const [selected, setSelected] = useState<Hit | null>(null);
  const [answerConsent, setAnswerConsent] = useState(false);
  const snapshots = useQuery({ queryKey: ["visual-snapshots", pid], queryFn: () => api.get<Snapshot[]>(`/projects/${pid}/snapshots`) });
  const search = useMutation({ mutationFn: () => api.post<Result>(`/projects/${pid}/visual-search`, {
    snapshot_id: sid, revision_id: rid || null, question, confirm_local: confirm, include_text_search: fuse, use_embedding_cache: cache,
  }) });
  const answer = useMutation({ mutationFn: (hit: Hit) => api.post<Answer>(`/projects/${pid}/visual-search:answer`, {
    snapshot_id: sid, revision_id: hit.revision_id, page: hit.page, question, confirm_local: answerConsent,
  }) });
  const reset = () => { search.reset(); answer.reset(); setSelected(null); setAnswerConsent(false); };
  const busy = search.isPending || answer.isPending;
  const cacheState = !search.data?.embedding_cache.enabled
    ? t("playground.visual.cacheOff")
    : search.data.embedding_cache.hit
      ? t("playground.visual.cacheReused")
      : t("playground.visual.cacheRecomputed");
  return <details className="card"><summary>{t("playground.visual.summary")}</summary>
    <LoadProblems queries={[snapshots]} />
    <p>{t("playground.visual.body")}</p>
    <label>{t("playground.visual.snapshot")} <select disabled={busy} value={sid} onChange={(e) => { setSid(e.target.value); setRid(""); reset(); }}>
      <option value="">{t("playground.visual.select")}</option>{snapshots.data?.map((s) => <option key={s.id} value={s.id}>{t("playground.visual.snapshotOption", { seq: s.seq })}</option>)}
    </select></label>
    <label>{t("playground.visual.source")} <select disabled={busy} value={rid} onChange={(e) => { setRid(e.target.value); reset(); }}>
      <option value="">{t("playground.visual.all")}</option>{snapshots.data?.find((s) => s.id === sid)?.documents?.map((d) => <option key={d.revision_id} value={d.revision_id}>{d.name}</option>)}
    </select></label>
    <label>{t("playground.visual.question")} <input disabled={busy} value={question} maxLength={1000} onChange={(e) => { setQuestion(e.target.value); reset(); }} /></label>
    <label><input type="checkbox" checked={confirm} disabled={busy} onChange={(e) => setConfirm(e.target.checked)} /> {t("playground.visual.consentModel")}</label>
    <label><input type="checkbox" checked={fuse} disabled={busy} onChange={(e) => { setFuse(e.target.checked); reset(); }} /> {t("playground.visual.fuse")}</label>
    <label><input type="checkbox" checked={cache} disabled={busy} onChange={(e) => { setCache(e.target.checked); reset(); }} /> {t("playground.visual.cache")}</label>
    <button type="button" disabled={!sid || !question.trim() || !confirm || busy} onClick={() => { reset(); search.mutate(); }}>{search.isPending ? t("playground.visual.searching") : t("playground.visual.search")}</button>
    {search.isError && <p role="alert">{errorMessage(search.error)}</p>}
    {search.data && <div aria-live="polite"><p>{t("playground.visual.candidates", { count: search.data.candidate_count, hash: search.data.model_sha256.slice(0, 12) })}</p>
      <p>{t("playground.visual.cacheState", { state: cacheState })}</p>
      <p>{search.data.strategy === "page_rrf" ? t("playground.visual.strategyFused", { count: search.data.text_matched_pages }) : t("playground.visual.strategyVisual")}</p>
      <ol>{search.data.hits.map((h) => <li key={h.revision_id + ":" + h.page}>
        {t("playground.visual.hit", { name: h.name, page: h.page, similarity: h.similarity.toFixed(3), visualRank: h.visual_rank, textRank: h.text_rank ?? t("playground.visual.textRankNone") })}
        <button type="button" disabled={busy} onClick={() => { setSelected(h); setAnswerConsent(false); answer.reset(); }}>{t("playground.visual.askPage")}</button>
      </li>)}</ol></div>}
    {selected && <div className="stack"><p>{t("playground.visual.selected", { name: selected.name, page: selected.page })}</p>
      <label><input type="checkbox" disabled={busy} checked={answerConsent} onChange={(e) => setAnswerConsent(e.target.checked)} />{t("playground.visual.consentPage")}</label>
      <button type="button" disabled={busy || !answerConsent} onClick={() => answer.mutate(selected)}>{t("playground.visual.generateAnswer")}</button>
    </div>}
    {answer.isError && <p role="alert">{errorMessage(answer.error)}</p>}
    {answer.data && <div aria-live="polite"><p>{t("playground.visual.unverifiedAnswer", { model: answer.data.model })}</p><p>{answer.data.answer ?? t("playground.visual.noEvidence")}</p>
      <Link to={`/projects/${pid}/sources/${answer.data.evidence.document_id}/review?rev=${encodeURIComponent(answer.data.evidence.revision_id)}`}>{t("playground.visual.checkSource", { page: answer.data.evidence.page })}</Link>
      <p>{t("playground.visual.sourceHash", { hash: answer.data.evidence.source_sha256.slice(0, 16) })}</p></div>}
  </details>;
}
