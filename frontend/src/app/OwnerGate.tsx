import { useEffect, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type Project } from "../api/client";
import { useI18n } from "../i18n";
import { LanguageSwitcher } from "../i18n/LanguageSwitcher";

interface Auth { mode: "local" | "vercel"; authenticated: boolean; configured: boolean; read_only: boolean }
interface Entry { id?: string; job_id?: string; name?: string; status?: string; created_at?: string }
export function OwnerGate({ children }: { children: ReactNode }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const status = useQuery({ queryKey: ["owner-status"], queryFn: () => api.get<Auth>("/auth/status"), retry: false, refetchInterval: (q) => q.state.data?.mode === "vercel" ? 30000 : false });
  const [password, setPassword] = useState("");
  const [remember, setRemember] = useState(false);
  const login = useMutation({ mutationFn: () => api.post("/auth/session", { password, remember }), onSettled: () => setPassword(""), onSuccess: () => qc.invalidateQueries({ queryKey: ["owner-status"] }) });
  useEffect(() => {
    const expired = () => { qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "owner-status" }); void qc.invalidateQueries({ queryKey: ["owner-status"] }); };
    window.addEventListener("rs-auth-required", expired);
    return () => window.removeEventListener("rs-auth-required", expired);
  }, [qc]);
  if (status.isPending) return <main className="page owner-gate">{t("owner.checking")}</main>;
  if (status.isError) return <main className="page owner-gate"><p role="alert">{errorMessage(status.error)}</p><button className="btn btn--secondary" onClick={() => void status.refetch()}>{t("owner.retry")}</button></main>;
  if (status.data.mode === "local") return <>{children}</>;
  if (!status.data.authenticated) return <main className="page owner-gate"><div className="row"><LanguageSwitcher /></div><h1>{t("owner.title")}</h1><p>{t("owner.intro")}</p>
    {!status.data.configured ? <p role="alert">{t("owner.notConfigured")}</p> : <form onSubmit={(e) => { e.preventDefault(); login.mutate(); }}>
      <label>{t("owner.passwordLabel")} <input className="input" type="password" autoComplete="current-password" required maxLength={256} value={password} onChange={(e) => setPassword(e.target.value)} /></label>
      <p><label className="checkbox"><input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} /> {t("owner.remember")}</label></p>
      <button className="btn btn--primary" type="submit" disabled={!password || login.isPending}>{t("owner.submit")}</button>
      {login.isError && <p role="alert">{errorMessage(login.error)}</p>}
    </form>}</main>;
  if (status.data.read_only) return <MobileResults />;
  return <>{children}</>;
}
function MobileResults() {
  const { t } = useI18n();
  const qc = useQueryClient();
  const projects = useQuery({ queryKey: ["mobile-projects"], queryFn: () => api.get<Project[]>("/projects") });
  const [pid, setPid] = useState("");
  const evaluations = useQuery({ queryKey: ["mobile-evaluations", pid], queryFn: () => api.get<Entry[]>(`/projects/${pid}/evaluations`), enabled: !!pid });
  const jobs = useQuery({ queryKey: ["mobile-jobs", pid], queryFn: () => api.get<Entry[]>(`/projects/${pid}/jobs`), enabled: !!pid });
  const logout = useMutation({ mutationFn: () => api.post("/auth/logout"), onSuccess: () => { qc.clear(); void qc.invalidateQueries({ queryKey: ["owner-status"] }); window.location.reload(); } });
  const rows = (entries: Entry[] | undefined) => entries?.length ? <ul>{entries.map((e, i) => <li key={e.id ?? e.job_id ?? i}>{e.name ?? e.id ?? e.job_id} · {e.status ?? t("owner.record")} · {e.created_at ?? ""}</li>)}</ul> : <p>{t("owner.noRecords")}</p>;
  return <main className="page owner-gate"><div className="row"><LanguageSwitcher /></div><h1>RAG Studio</h1><p>{t("owner.mobileReadOnly")}</p>
    <button className="btn btn--secondary" onClick={() => logout.mutate()} disabled={logout.isPending}>{t("owner.logout")}</button>
    <p><label>{t("owner.project")} <select value={pid} onChange={(e) => setPid(e.target.value)}><option value="">{t("owner.select")}</option>{projects.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label></p>
    {projects.isError && <p role="alert">{errorMessage(projects.error)}</p>}
    {pid && <><h2>{t("owner.evaluationHistory")}</h2>{evaluations.isError ? <p role="alert">{errorMessage(evaluations.error)}</p> : rows(evaluations.data)}<h2>{t("owner.jobHistory")}</h2>{jobs.isError ? <p role="alert">{errorMessage(jobs.error)}</p> : rows(jobs.data)}</>}
  </main>;
}
