import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, errorMessage } from "../api/client";
import { tx, useLang } from "../i18n/tx";
import { LoadProblems } from "../components/LoadProblems";

type Snapshot = { id: string; seq: number };
type Chunk = { id: string; text: string };
type Edge = { id: string; status: string; subject: string; relation: string; object: string; quote: string; chunk_id: string; char_start: number; char_end: number };
type Graph = { status: string; edges: Edge[]; sampled_chunks?: number };

export function SemanticGraphPanel({ pid }: { pid: string }) {
  useLang();
  const [sid, setSid] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [confirm, setConfirm] = useState(false);
  const [term, setTerm] = useState("");
  const [append,setAppend]=useState(true);
  const [extractionMode,setExtractionMode]=useState("verbatim");
  const [offset,setOffset]=useState(0);
  const snapshots = useQuery({ queryKey: ["semantic-snapshots", pid], queryFn: () => api.get<Snapshot[]>(`/projects/${pid}/snapshots`) });
  const chunks = useQuery({ queryKey: ["semantic-chunks", pid, sid, offset], enabled: !!sid, queryFn: () => api.get<{ items: Chunk[] }>(`/projects/${pid}/chunks?snapshot_id=${encodeURIComponent(sid)}&limit=50&offset=${offset}`) });
  const path = `/projects/${pid}/snapshots/${sid}/semantic-graph`;
  const graph = useQuery({ queryKey: ["semantic-graph", pid, sid, term], enabled: !!sid, queryFn: () => api.get<Graph>(path + (term.trim() ? `?query=${encodeURIComponent(term)}` : "")) });
  const build = useMutation({ mutationFn: () => api.post<Graph>(path, { chunk_ids: selected, confirm_local: confirm, append, extraction_mode: extractionMode }), onSuccess: () => { setSelected([]);void graph.refetch(); } });
  const review=useMutation({mutationFn:({id,decision}:{id:string;decision:string})=>api.post<Graph>(path+":review",{edge_id:id,decision,confirmed:true}),onSuccess:()=>void graph.refetch()});
  const busy=build.isPending||review.isPending;
  return <details className="card"><summary>{tx("의미 관계 그래프 (실험)")}</summary>
      <LoadProblems queries={[snapshots, chunks]} />
    <p>{tx("로컬 qwen2.5:3b로 관계 초안을 만들어요. 인용문이 일치해도 관계의 진실성이 검증된 것은 아니에요.")}</p>
    <label>{tx("스냅샷")}{" "}<select disabled={busy} value={sid} onChange={e => { setSid(e.target.value); setSelected([]); setOffset(0);setTerm(""); build.reset(); }}>
      <option value="">{tx("선택")}</option>{snapshots.data?.map(s => <option key={s.id} value={s.id}>{tx("스냅샷 {0}", s.seq)}</option>)}
    </select></label>
    <p>{tx("한 번에 최대 8개 선택 · 그래프에 최대 128개 청크 누적 · 현재 선택 {0}개", selected.length)}</p>
    <div className="row"><button type="button" disabled={busy||offset===0} onClick={()=>setOffset(v=>Math.max(0,v-50))}>{tx("이전 청크")}</button><button type="button" disabled={busy||(chunks.data?.items.length??0)<50} onClick={()=>setOffset(v=>v+50)}>{tx("다음 청크")}</button></div>
    <div>{chunks.data?.items.map(c => <label key={c.id} style={{ display: "block" }}>
      <input type="checkbox" disabled={busy || (!selected.includes(c.id) && selected.length >= 8)} checked={selected.includes(c.id)} onChange={e => setSelected(old => e.target.checked ? [...old, c.id] : old.filter(x => x !== c.id))} /> {c.text.slice(0, 120)}
    </label>)}</div>
    <label><input type="checkbox" checked={confirm} onChange={e => setConfirm(e.target.checked)} />{" "}{tx("로컬 실행 동의")}</label>
    <label>{tx("관계 추출 방식")}{" "}<select value={extractionMode} disabled={busy} onChange={e=>setExtractionMode(e.target.value)}><option value="verbatim">{tx("기존 인용문 추출")}</option><option value="sentence_index">{tx("원문 문장 번호 선택 (실험)")}</option></select></label>
    <label><input type="checkbox" checked={append} disabled={busy} onChange={e=>setAppend(e.target.checked)}/>{" "}{tx("기존 검토 관계 보존하고 누적 (끄면 교체)")}</label>
    <button type="button" disabled={!sid || !selected.length || !confirm || busy} onClick={() => build.mutate()}>{build.isPending ? tx("추출 중…") : tx("관계 초안 만들기")}</button>
    {build.isError && <p role="alert">{errorMessage(build.error)}</p>}
    {review.isError&&<p role="alert">{errorMessage(review.error)}</p>}
    {graph.isError && <p role="alert">{errorMessage(graph.error)}</p>}
    {graph.data?.status !== "not_built" && graph.data && <div aria-live="polite">
      <label>{tx("개체명으로 관계 검색")}{" "}<input value={term} onChange={e => setTerm(e.target.value)} /></label>
      <p>{tx("관계 {0}개 · 검토 승인 {1}개. 승인한 관계만 Playground 검색에 사용돼요.", graph.data.edges.length, graph.data.edges.filter(e=>e.status==="reviewed").length)}</p>
      <ul>{graph.data.edges.map(e => <li key={e.id}><strong>{e.subject} → {e.relation} → {e.object}</strong><p>{e.quote}</p><small>{tx("청크 {0} · 문자 {1}–{2} · {3}", e.chunk_id, e.char_start, e.char_end, e.status)}</small><div className="row wrap"><button type="button" disabled={busy} onClick={()=>review.mutate({id:e.id,decision:"reviewed"})}>{tx("원문과 관계 일치 승인")}</button><button type="button" disabled={busy} onClick={()=>review.mutate({id:e.id,decision:"rejected"})}>{tx("관계 제외")}</button></div></li>)}</ul>
    </div>}
  </details>;
}
