// G01 모든 프로젝트 · 이어서 작업 / G01-E 첫 실행 · 빈 상태
import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type Health, type Overview, type Project, type ProjectMode, type SystemInfo } from "../api/client";
import { Badge, Button, Card, EmptyState, Notice, Segmented, Spinner } from "../components/ui";
import { LoadProblems } from "../components/LoadProblems";
import { Menu } from "../components/Menu";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { TrashProjects } from "../features/transfer/TrashProjects";
import { NewProjectModal } from "./NewProjectModal";
import { sx } from "../i18n/tx";

const MODE_KEY: Record<ProjectMode, string> = { build: "mode.build", evaluate: "mode.evaluate", template: "mode.template" };

function formatDate(iso: string, lang: string) {
  return new Date(iso).toLocaleString(lang === "ko" ? "ko-KR" : "en-US", { dateStyle: "medium", timeStyle: "short" });
}

export function ProjectsPage() {
  const nav = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const { lang, t } = useI18n();
  const [modal, setModal] = useState<ProjectMode | null>(null);
  const [q, setQ] = useState("");
  const [sort, setSort] = useState<"updated" | "name">("updated");

  const projects = useQuery({ queryKey: ["projects", sort], queryFn: () => api.get<Project[]>(`/projects?sort=${sort}`) });
  const archived = useQuery({
    queryKey: ["projects", "archived"],
    queryFn: async () => (await api.get<Project[]>("/projects?include_archived=true")).filter((p) => p.status === "archived"),
  });
  const health = useQuery({ queryKey: ["health"], queryFn: () => api.get<Health>("/health"), retry: false });
  const info = useQuery({ queryKey: ["system-info"], queryFn: () => api.get<SystemInfo>("/system/info"), retry: false });

  const recent = (projects.data ?? []).slice(0, 5);
  const overviews = useQueries({
    queries: recent.map((p) => ({ queryKey: ["overview", p.id], queryFn: () => api.get<Overview>(`/projects/${p.id}/overview`) })),
  });

  const filtered = useMemo(() => {
    const term = q.trim().toLowerCase();
    return (projects.data ?? []).filter((p) => !term || p.name.toLowerCase().includes(term) || p.id.includes(term));
  }, [projects.data, q]);

  const refresh = () => qc.invalidateQueries({ queryKey: ["projects"] });
  const sample = useMutation({
    // 영어 UI에서는 영문 샘플 규정이 함께 든 샘플 프로젝트를 만든다(기본 ko는 기존 6개 그대로).
    mutationFn: () => api.post<Project>(lang === "en" ? "/projects:sample?lang=en" : "/projects:sample"),
    onSuccess: (p) => {
      refresh();
      nav(`/projects/${p.id}`);
    },
    onError: (e) => toast({ tone: "err", message: errorMessage(e) }),
  });
  const action = useMutation({
    mutationFn: ({ id, op }: { id: string; op: "archive" | "unarchive" | "duplicate" }) => api.post<Project>(`/projects/${id}:${op}`),
    onSuccess: (p, v) => {
      refresh();
      if (v.op === "archive")
        toast({ tone: "neutral", message: t("home.toastArchived", { name: p.name }), action: { label: t("home.toastArchivedUndo"), onClick: () => action.mutate({ id: p.id, op: "unarchive" }) } });
      if (v.op === "duplicate") toast({ tone: "ok", message: t("home.toastDuplicated", { name: p.name }) });
    },
    onError: (e) => toast({ tone: "err", message: errorMessage(e) }),
  });

  const engineDown = health.isError;

  if (projects.isLoading) return <Spinner />;
  if (projects.isError) return <Notice tone="err">{errorMessage(projects.error)}</Notice>;

  const empty = (projects.data ?? []).length === 0;

  return (
    <div className="page">
      <header className="page__head">
        <div>
          <h1 className="page__title">{empty ? t("home.emptyTitle") : t("home.title")}</h1>
          <p className="page__sub">{empty ? t("home.emptySub") : t("home.sub")}</p>
        </div>
        {!empty && (
          <Button variant="primary" onClick={() => setModal("build")}>
            {t("home.newProject")}
          </Button>
        )}
      </header>
      <LoadProblems queries={[archived, info]} />

      <div className="row"><Link className="btn btn--secondary" to="/settings/storage">{t("home.importProject")}</Link></div>

      {engineDown && (
        <Notice tone="err">{t("home.engineDown")}</Notice>
      )}

      <Walkthrough
        pending={sample.isPending}
        disabled={engineDown || sample.isPending}
        onStart={() => sample.mutate()}
      />

      {empty ? (
        <>
          <div className="grid-3">
            <StartCard title={t("home.startSources.title")} body={t("home.startSources.body")} cta={t("home.startSources.cta")} disabled={engineDown} onClick={() => setModal("build")} />
            <StartCard title={t("home.startEvaluate.title")} body={t("home.startEvaluate.body")} cta={t("home.startEvaluate.cta")} disabled={engineDown} onClick={() => setModal("evaluate")} />
            <StartCard
              title={t("home.startSample.title")}
              body={t("home.startSample.body")}
              cta={sample.isPending ? t("home.startSample.pending") : t("home.startSample.cta")}
              disabled={engineDown || sample.isPending}
              onClick={() => sample.mutate()}
            />
          </div>
          <EnvLine health={health.data} info={info.data} />
        </>
      ) : (
        <>
          <Card title={t("home.resumeTitle")}>
            {recent.map((p, i) => {
              const ov = overviews[i]?.data;
              return (
                <div className="continue-row" key={p.id}>
                  <div>
                    <Link to={`/projects/${p.id}`}>{p.name}</Link>
                    <div className="row muted">
                      {p.modes.map((m) => (
                        <Badge key={m}>{t(MODE_KEY[m])}</Badge>
                      ))}
                      <span>{formatDate(p.updated_at, lang)}</span>
                    </div>
                  </div>
                  <div className="muted">{ov ? sx(ov.next_action.reason) : t("home.nextPending")}</div>
                  {ov && (
                    <Button size="sm" onClick={() => nav(ov.next_action.href)}>
                      {sx(ov.next_action.label)}
                    </Button>
                  )}
                </div>
              );
            })}
          </Card>

          <div className="grid-3" aria-label={t("home.newStartAria")}>
            <StartCard title={t("home.newBuild.title")} body={t("home.newBuild.body")} cta={t("home.newBuild.cta")} onClick={() => setModal("build")} />
            <StartCard title={t("home.newEval.title")} body={t("home.newEval.body")} cta={t("home.newEval.cta")} onClick={() => setModal("evaluate")} />
            <StartCard title={t("home.newTemplate.title")} body={t("home.newTemplate.body")} cta={t("home.newTemplate.cta")} onClick={() => setModal("template")} />
          </div>

          <Card
            title={t("home.allProjectsTitle")}
            actions={
              <>
                <input
                  className="input"
                  type="search"
                  aria-label={t("home.searchLabel")}
                  placeholder={t("home.searchPlaceholder")}
                  value={q}
                  onChange={(e) => setQ(e.target.value)}
                />
                <Segmented label={t("home.sortLabel")} value={sort} onChange={setSort} options={[{ value: "updated", label: t("home.sortUpdated") }, { value: "name", label: t("home.sortName") }]} />
              </>
            }
          >
            {filtered.length === 0 ? (
              <EmptyState title={t("home.searchEmptyTitle")} body={t("home.searchEmptyBody")} />
            ) : (
              <div className="table-scroll" tabIndex={0}><table className="table">
                <thead>
                  <tr>
                    <th>{t("home.colName")}</th>
                    <th>{t("home.colId")}</th>
                    <th>{t("home.colMode")}</th>
                    <th>{t("home.colUpdated")}</th>
                    <th className="table__actions">
                      <span className="sr-only">{t("home.rowMenu")}</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {filtered.map((p) => (
                    <tr key={p.id} onDoubleClick={() => nav(`/projects/${p.id}`)}>
                      <td>
                        <Link to={`/projects/${p.id}`}>{p.name}</Link> {p.is_sample && <Badge tone="warn">{t("home.sampleBadge")}</Badge>}
                      </td>
                      <td className="muted">{p.id}</td>
                      <td>{p.modes.map((m) => t(MODE_KEY[m])).join(" · ")}</td>
                      <td className="muted">{formatDate(p.updated_at, lang)}</td>
                      <td className="table__actions">
                        <Menu
                          label={t("home.rowMenuAria", { name: p.name })}
                          items={[
                            { label: t("home.actionOpen"), onSelect: () => nav(`/projects/${p.id}`) },
                            { label: t("home.actionDuplicate"), onSelect: () => action.mutate({ id: p.id, op: "duplicate" }) },
                            { label: t("home.actionArchive"), onSelect: () => action.mutate({ id: p.id, op: "archive" }) },
                          ]}
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
            )}
            {(archived.data?.length ?? 0) > 0 && (
              <details className="muted">
                <summary>{t("home.archivedSummary", { count: archived.data?.length ?? 0 })}</summary>
                <ul>
                  {archived.data?.map((p) => (
                    <li key={p.id} className="row">
                      {p.name}
                      <Button size="sm" variant="ghost" onClick={() => action.mutate({ id: p.id, op: "unarchive" })}>
                        {t("home.unarchive")}
                      </Button>
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </Card>
          <EnvLine health={health.data} info={info.data} />
        </>
      )}

      <TrashProjects />
      <NewProjectModal mode={modal} onClose={() => setModal(null)} />
    </div>
  );
}

/** 1분 체험 배너: API 키 없이 앱 번들 샘플 자료로 자료 → 검색 비교 → 내보내기·MCP 흐름을 안내한다. */
function Walkthrough({ pending, disabled, onStart }: { pending: boolean; disabled?: boolean; onStart: () => void }) {
  const { t } = useI18n();
  const steps = [
    { title: t("walkthrough.step1.title"), body: t("walkthrough.step1.body") },
    { title: t("walkthrough.step2.title"), body: t("walkthrough.step2.body") },
    { title: t("walkthrough.step3.title"), body: t("walkthrough.step3.body") },
  ];
  return (
    <section className="walkthrough" aria-labelledby="walkthrough-title">
      <div>
        <p className="walkthrough__eyebrow">{t("walkthrough.eyebrow")}</p>
        <h2 id="walkthrough-title" className="walkthrough__title">{t("walkthrough.title")}</h2>
        <p className="walkthrough__body">{t("walkthrough.body")}</p>
        <p className="walkthrough__hint">{t("walkthrough.hint")}</p>
      </div>
      <div className="walkthrough__action">
        <Button variant="primary" onClick={onStart} disabled={disabled}>
          {pending ? t("walkthrough.ctaPending") : t("walkthrough.cta")}
        </Button>
      </div>
      <ol className="walkthrough__steps">
        {steps.map((s) => (
          <li key={s.title}>
            <p className="walkthrough__step-title">{s.title}</p>
            <p className="walkthrough__step-body">{s.body}</p>
          </li>
        ))}
      </ol>
    </section>
  );
}

function StartCard({ title, body, cta, onClick, disabled }: { title: string; body: string; cta: string; onClick: () => void; disabled?: boolean }) {
  return (
    <Card>
      <h2 className="card__title">{title}</h2>
      <p className="muted">{body}</p>
      <Button variant="secondary" onClick={onClick} disabled={disabled}>
        {cta}
      </Button>
    </Card>
  );
}

function EnvLine({ health, info }: { health?: Health; info?: SystemInfo }) {
  const { t } = useI18n();
  return (
    <p className="muted" aria-label={t("env.aria")}>
      {t("env.prefix")} {health ? t("env.connected") : t("env.checking")} ·{" "}
      {info ? `${info.mode === "local" ? t("env.modeLocal") : t("env.modeVercel")} · ${t("env.db", { db: info.db_dialect })} · ${t("env.version", { version: info.app_version })}` : "—"} · {t("env.paidBlocked")} ·{" "}
      <Link to="/settings">{t("env.appSettings")}</Link>
    </p>
  );
}
