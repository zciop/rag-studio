import { useEffect, useRef, useState } from "react";
import { advanceUntilStopped, type ChunkProgress } from "./remoteChunks";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage } from "../api/client";
import { sx, tx, useLang } from "../i18n/tx";
import { LoadProblems } from "../components/LoadProblems";

interface Usage { metric: string; used: number | null; limit: number | null; unit: string; source: string; warning: string }
interface Deploy { mode: string; url: string | null; protection_verified: boolean | null; backup: unknown; jobs_backend: string }
interface Session { id: string; device: string; expires_at: string; current: boolean }
interface AuthEvent { kind: string; created_at: string }
export function DeploySettings() {
  useLang();
  const qc = useQueryClient();
  const [file, setFile] = useState<File | null>(null);
  const [finishTicket, setFinishTicket] = useState<string | null>(() => sessionStorage.getItem("rs-finish-ticket"));
  const rememberTicket = (ticket: string | null) => { setFinishTicket(ticket); if (ticket) sessionStorage.setItem("rs-finish-ticket", ticket); else sessionStorage.removeItem("rs-finish-ticket"); };
  const upload = useMutation({ mutationFn: async () => {
    if (finishTicket) return api.post(`/remote/import/${finishTicket}:finish`);
    if (!file || file.size > 32 * 1024 * 1024) throw new Error(tx("32 MiB 이하 .rsproj 파일을 선택하세요."));
    const hash = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", await file.arrayBuffer()))).map((v) => v.toString(16).padStart(2, "0")).join("");
    const slot = await api.post<{ ticket: string; grant: string }>("/remote/import/slot", { size: file.size, sha256: hash });
    const signed = await fetch("/api/blob-sign", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ grant: slot.grant }) });
    if (!signed.ok) throw new Error(tx("업로드 서명을 발급하지 못했어요."));
    const { presignedUrl } = await signed.json();
    const sent = await fetch(presignedUrl, { method: "PUT", headers: { "Content-Type": "application/octet-stream" }, body: file });
    if (!sent.ok) throw new Error(tx("Private Blob 업로드에 실패했어요."));
    rememberTicket(slot.ticket);
    return api.post(`/remote/import/${slot.ticket}:finish`);
  }, onSuccess: () => { rememberTicket(null); setFile(null); void qc.invalidateQueries({ queryKey: ["projects"] }); } });
  const deploy = useQuery({ queryKey: ["deploy"], queryFn: () => api.get<Deploy>("/settings/deploy") });
  const remote = deploy.data?.mode === "vercel";
  const usage = useQuery({ queryKey: ["platform-usage"], queryFn: () => api.get<Usage[]>("/usage/platform"), enabled: remote });
  const sessions = useQuery({ queryKey: ["owner-sessions"], queryFn: () => api.get<Session[]>("/auth/sessions"), enabled: remote });
  const events = useQuery({ queryKey: ["owner-events"], queryFn: () => api.get<AuthEvent[]>("/auth/events"), enabled: remote });
  const revoke = useMutation({ mutationFn: (id: string) => api.del(`/auth/sessions/${id}`), onSuccess: () => qc.invalidateQueries({ queryKey: ["owner-sessions"] }) });
  const logout = useMutation({ mutationFn: () => api.post("/auth/logout"), onSuccess: () => { qc.clear(); window.location.reload(); } });
  const pending = useQuery({ queryKey: ["remote-pending"], queryFn: () => api.get<string[]>("/remote/jobs/pending"), enabled: remote, refetchInterval: 10000 });
  const stop = useRef(false);
  const [progress, setProgress] = useState<ChunkProgress | null>(null);
  useEffect(() => () => { stop.current = true; }, []);
  const advance = useMutation({ mutationFn: async (id: string) => {
    stop.current = false; setProgress(null);
    return advanceUntilStopped(() => api.post<ChunkProgress>(`/remote/jobs/${id}:advance`), () => stop.current, setProgress);
  }, onSettled: () => { void qc.invalidateQueries({ queryKey: ["remote-pending"] }); void qc.invalidateQueries({ queryKey: ["jobs"] }); void qc.invalidateQueries({ queryKey: ["evaluations"] }); } });
  if (deploy.isPending) return <p>{tx("배포 상태 확인 중…")}</p>;
  if (deploy.isError) return <p role="alert">{errorMessage(deploy.error)}</p>;
  if (!remote) return <section><h2>{tx("배포 안 함 · 로컬 실행")}</h2><p>{tx("현재 이 PC에서 실행 중이에요. 원격 계정 연결은 소유자가 직접 진행해야 해요.")}</p><a href="https://vercel.com/docs/deployment-protection" target="_blank" rel="noreferrer">{tx("Vercel 배포 보호 안내")}</a></section>;
  return <section><h2>{tx("배포·접근")}</h2>
      <LoadProblems queries={[sessions, events]} />
    <p>{deploy.data?.url ?? tx("배포 URL 미확인")}</p>
    <h3>{tx("배포 보호 확인")}</h3><p>{tx("All Deployments 보호 및 익명 접근 차단을 Vercel 콘솔과 curl로 확인해야 해요. 앱이 자동 인증하지 않아요.")}</p>
    <h3>{tx("사용량·한도")}</h3><div className="table-scroll" tabIndex={0}><table><thead><tr><th>{tx("항목")}</th><th>{tx("측정")}</th><th>{tx("한도")}</th><th>{tx("상태")}</th></tr></thead><tbody>{usage.data?.map((u) => <tr key={u.metric}><td>{u.metric}</td><td>{u.used ?? "—"} {u.unit} · {u.source}</td><td>{u.limit ?? "—"}</td><td>{sx(u.warning)}</td></tr>)}</tbody></table></div>
    {usage.isError && <p role="alert">{errorMessage(usage.error)}</p>}
    <h3>{tx("백업")}</h3><pre tabIndex={0}>{JSON.stringify(deploy.data?.backup ?? tx("미확인"), null, 2)}</pre>
    <h3>{tx("로컬 프로젝트 가져오기")}</h3><p>{tx("32 MiB 이하 .rsproj 파일을 Private Blob에 직접 올리고 해시를 확인해요.")}</p><input aria-label={tx("프로젝트 파일")} type="file" accept=".rsproj" disabled={!!finishTicket || upload.isPending} onChange={(e) => setFile(e.target.files?.[0] ?? null)} /><button disabled={(!file && !finishTicket) || upload.isPending} onClick={() => upload.mutate()}>{finishTicket ? tx("가져오기 완료 확인") : tx("가져오기")}</button>{finishTicket && !upload.isPending && <p>{tx("이미 업로드한 파일의 가져오기 결과만 다시 확인해요. 새 업로드 전 프로젝트 목록을 확인하세요.")}{" "}<button onClick={() => { rememberTicket(null); setFile(null); upload.reset(); }}>{tx("확인 중단")}</button></p>}{upload.isSuccess && <p>{tx("가져오기 완료")}</p>}{upload.isError && <p role="alert">{upload.error instanceof Error ? upload.error.message : tx("가져오기 실패")}</p>}
    <h3>{tx("원격 작업")}</h3><p>{tx("검색 평가만 문항별로 체크포인트를 저장해요. 시작하면 이 탭이 다음 조각을 순서대로 호출해요. 탭을 닫거나 일시 정지하면 현재 조각 이후 멈추고, 다시 열어 이어갈 수 있어요. 클라우드 큐는 미검증이에요.")}</p>
    {pending.data?.map((id) => <p key={id}>{id} <button disabled={advance.isPending} onClick={() => advance.mutate(id)}>{tx("실행·이어가기")}</button></p>)}
    {advance.isPending && <button onClick={() => { stop.current = true; }}>{tx("다음 문항부터 일시 정지")}</button>}
    {progress && <p role="status">{progress.job_id} · {progress.done ?? "—"} / {progress.total ?? "—"} · {progress.status}</p>}
    {(pending.isError || advance.isError) && <p role="alert">{errorMessage(pending.error ?? advance.error)}</p>}
    <h3>{tx("접근 세션")}</h3><button disabled={logout.isPending} onClick={() => logout.mutate()}>{tx("로그아웃")}</button>
    {sessions.data?.map((s) => <p key={s.id}>{tx("{0} · 만료 {1}", s.device, s.expires_at)} {s.current ? tx("· 현재 기기") : <button disabled={revoke.isPending} onClick={() => revoke.mutate(s.id)}>{tx("세션 해제")}</button>}</p>)}
    {revoke.isError && <p role="alert">{errorMessage(revoke.error)}</p>}
    <h3>{tx("최근 인증 이력")}</h3><ul>{events.data?.map((e, i) => <li key={i}>{e.kind} · {e.created_at}</li>)}</ul>
  </section>;
}
