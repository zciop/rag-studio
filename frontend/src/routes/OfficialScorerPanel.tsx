import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage } from "../api/client";
import { Button, Card, Notice, SelectField, TextField } from "../components/ui";
import { tx, useLang } from "../i18n/tx";

type Domain = { id: number; name: string; qrels: string; run: string; corpusIds: string };
type Score = { id: string; subtrack: string; split: string; release: string; engine: string; engine_version: string; macro: number; scoring_policy?: string; domains: { domain: string; topics: number; ndcg_at_10: number; topics_with_results?: number; warnings?: Record<string, number> }[] };

export function OfficialScorerPanel({ pid }: { pid: string }) {
  useLang();
  const qc = useQueryClient();
  const path = `/projects/${pid}/official-scores`;
  const history = useQuery({ queryKey: ["official-scores", pid], queryFn: () => api.get<Score[]>(path) });
  const [release, setRelease] = useState("");
  const [subtrack, setSubtrack] = useState("1a");
  const [split, setSplit] = useState("dev");
  const [domains, setDomains] = useState<Domain[]>([{ id: 0, name: "", qrels: "", run: "", corpusIds: "" }]);
  const [releaseMode, setReleaseMode] = useState(false);
  const nextId = useRef(1);
  const [selected, setSelected] = useState("");
  const [fileError, setFileError] = useState("");
  const [loadingFiles, setLoadingFiles] = useState(0);
  const mutation = useMutation({
    mutationFn: () => api.post<Score>(path, { benchmark: "reteco", subtrack, split, release, domains: domains.map(({ name, qrels, run, corpusIds }) => ({ name, qrels, run, ...(releaseMode ? { corpus_ids: corpusIds } : {}) })) }),
    onSuccess: (r) => { setSelected(r.id); void qc.invalidateQueries({ queryKey: ["official-scores", pid] }); },
  });
  const result = history.data?.find((r) => r.id === selected) ?? history.data?.[0];
  const update = (id: number, key: "name" | "qrels" | "run" | "corpusIds", value: string) => setDomains((old) => old.map((d) => d.id === id ? { ...d, [key]: value } : d));
  const loadFile = async (id: number, key: "qrels" | "run" | "corpusIds", file?: File) => {
    if (!file) return;
    setFileError("");
    update(id, key, "");
    setLoadingFiles((n) => n + 1);
    try {
      if (file.size > (key === "corpusIds" ? 20_000_000 : 1_000_000)) throw new Error(tx("파일 크기 제한을 넘었어요."));
      const raw = await file.text();
      if (key !== "corpusIds") {
        update(id, key, raw);
        return;
      }
      const idKey = subtrack.startsWith("1") ? "id" : "doc_id";
      const ids = new Set<string>();
      for (const [i, line] of raw.split(/\r?\n/).entries()) {
        if (!line.trim()) continue;
        const record: unknown = JSON.parse(line);
        const value = record && typeof record === "object" ? (record as Record<string, unknown>)[idKey] : undefined;
        if (typeof value !== "string" || !value || /\s/.test(value)) throw new Error(tx("{0}행의 {1}를 확인하세요.", i + 1, idKey));
        ids.add(value);
      }
      const compact = [...ids].join("\n");
      if (!compact || new TextEncoder().encode(compact).length > 1_000_000) throw new Error(tx("문서 ID가 비어 있거나 1MB를 넘었어요."));
      update(id, key, compact);
    } catch (e) {
      setFileError(e instanceof Error ? e.message : tx("원본 파일을 읽지 못했어요."));
    } finally {
      setLoadingFiles((n) => n - 1);
    }
  };
  return (
    <Card title={tx("대회 공식 지표 · RETECO")}>
      <Notice tone="neutral">{tx("공식 지표 nDCG@10의 로컬 계산이에요. 주최 측 검증 점수나 제출 결과가 아니며, 일반 RAG 지표와 비교하지 않아요. 원본 topic/document ID가 필요해요. train/dev만 지원하고 외부 전송은 없어요.")}</Notice>
      <div className="grid-cols-2">
        <TextField id="score-release" label={tx("데이터 릴리스")} value={release} onChange={(e) => setRelease(e.target.value)} placeholder="v1.1" />
        <SelectField id="score-subtrack" disabled={loadingFiles > 0} label={tx("서브트랙")} value={subtrack} onChange={(e) => { setSubtrack(e.target.value); setDomains((old) => old.map((d) => ({ ...d, corpusIds: "" }))); }} options={["1a", "1b", "2a", "2c"].map((v) => ({ value: v, label: v }))} />
        <SelectField id="score-split" label={tx("데이터 분할")} value={split} onChange={(e) => setSplit(e.target.value)} options={["dev", "train"].map((v) => ({ value: v, label: v }))} />
      </div>
      <SelectField id="score-policy" label={tx("채점 정책")} value={releaseMode ? "release" : "strict"} onChange={(e) => setReleaseMode(e.target.value === "release")} options={[{ value: "strict", label: tx("엄격한 입력 검증 (기존)") }, { value: "release", label: tx("RETECO 릴리스 처리 규칙") }]} />
      {releaseMode && <Notice tone="neutral">{tx("모든 입력 도메인의 전체 corpus 문서 ID가 필요해요. 누락 topic은 0점, 알 수 없는 문서는 제외해요. 빈 run도 허용하지만 입력하지 않은 도메인은 계산할 수 없어요. 전체 릴리스 포함 여부는 자동 검증하지 않아요.")}</Notice>}
      {fileError && <Notice tone="err">{fileError}</Notice>}
      {domains.map((d, i) => <div key={d.id}>
        <TextField id={`score-domain-${d.id}`} label={tx("도메인 {0}", i + 1)} value={d.name} onChange={(e) => update(d.id, "name", e.target.value)} />
        <div className="grid-cols-2">
          <div className="field"><label htmlFor={`score-qrels-${d.id}`}>qrels {i + 1} (qid 0 docid rel)</label><textarea id={`score-qrels-${d.id}`} className="input" rows={4} value={d.qrels} onChange={(e) => update(d.id, "qrels", e.target.value)} /></div>
          <div className="field"><label htmlFor={`score-run-${d.id}`}>TREC run {i + 1} (qid Q0 docid rank score tag)</label><textarea id={`score-run-${d.id}`} className="input" rows={4} value={d.run} onChange={(e) => update(d.id, "run", e.target.value)} /></div>
        </div>
        <div className="grid-cols-2">
          <div className="field"><label htmlFor={`score-qrels-file-${d.id}`}>{tx("qrels 파일 {0}", i + 1)}</label><input id={`score-qrels-file-${d.id}`} className="input" type="file" accept=".txt,.qrels" disabled={loadingFiles > 0} onChange={(e) => { void loadFile(d.id, "qrels", e.target.files?.[0]); e.target.value = ""; }} /></div>
          <div className="field"><label htmlFor={`score-run-file-${d.id}`}>{tx("TREC run 파일 {0}", i + 1)}</label><input id={`score-run-file-${d.id}`} className="input" type="file" accept=".txt,.trec,.run" disabled={loadingFiles > 0} onChange={(e) => { void loadFile(d.id, "run", e.target.files?.[0]); e.target.value = ""; }} /></div>
        </div>
        {releaseMode && <div className="field"><label htmlFor={`score-corpus-file-${d.id}`}>{tx("documents.jsonl 파일 {0} (20MB 이하)", i + 1)}</label><input id={`score-corpus-file-${d.id}`} className="input" type="file" accept=".jsonl" disabled={loadingFiles > 0} onChange={(e) => { void loadFile(d.id, "corpusIds", e.target.files?.[0]); e.target.value = ""; }} /></div>}
        {releaseMode && <div className="field"><label htmlFor={`score-corpus-${d.id}`}>{tx("전체 corpus 문서 ID {0} (한 줄에 하나)", i + 1)}</label><textarea id={`score-corpus-${d.id}`} className="input" rows={4} value={d.corpusIds} onChange={(e) => update(d.id, "corpusIds", e.target.value)} /></div>}
        {i > 0 && <Button onClick={() => setDomains((old) => old.filter((x) => x.id !== d.id))}>{tx("도메인 {0} 제거", i + 1)}</Button>}
      </div>)}
      <div className="row wrap">
        <Button disabled={domains.length >= 20} onClick={() => { const id = nextId.current++; setDomains((old) => [...old, { id, name: "", qrels: "", run: "", corpusIds: "" }]); }}>{tx("도메인 추가")}</Button>
        <Button variant="primary" disabled={mutation.isPending || loadingFiles > 0 || !release.trim() || domains.some((d) => !d.name.trim() || !d.qrels.trim() || (releaseMode ? !d.corpusIds.trim() : !d.run.trim()))} onClick={() => mutation.mutate()}>{tx("로컬 공식 지표 계산")}</Button>
      </div>
      {mutation.isError && <Notice tone="err">{errorMessage(mutation.error)}</Notice>}
      {history.isError && <Notice tone="err">{errorMessage(history.error)}</Notice>}
      {result && <>
        <SelectField id="score-history" label={tx("채점 이력")} value={result.id} onChange={(e) => setSelected(e.target.value)} options={(history.data ?? []).map((r) => ({ value: r.id, label: `${r.release} · ${r.subtrack} · ${r.split} · ${r.id}` }))} />
        <p><strong>{tx("입력 도메인 macro nDCG@10: {0}", result.macro.toFixed(4))}</strong> · {result.engine} {result.engine_version}</p>
        {result.scoring_policy === "reteco_release_input" && <Notice tone="neutral">{tx("릴리스 처리 규칙 · 사용자 입력 도메인 범위만 계산했어요.")}</Notice>}
        <div className="table-scroll" tabIndex={0}><table className="table"><thead><tr><th>{tx("도메인")}</th><th>{tx("topic 수")}</th><th>nDCG@10</th></tr></thead><tbody>{result.domains.map((d) => <tr key={d.domain}><td>{d.domain}</td><td>{d.topics}</td><td>{d.ndcg_at_10.toFixed(4)}</td></tr>)}</tbody></table></div>
        {result.domains.some((d) => d.warnings && Object.values(d.warnings).some((n) => n > 0)) && <div>{result.domains.map((d) => d.warnings && <p key={d.domain}>{d.domain}: {Object.entries(d.warnings).filter(([, n]) => n > 0).map(([k, n]) => `${k} ${n}`).join(" · ")}</p>)}</div>}
      </>}
    </Card>
  );
}
