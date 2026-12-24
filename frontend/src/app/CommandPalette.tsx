// G04: 이동만 즉시 실행. 실행 명령은 작업 화면을 열고 기존 확인/실행 버튼을 그대로 사용한다.
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, errorMessage, type Project } from "../api/client";
import { Notice, Spinner } from "../components/ui";
import { Modal } from "../components/Modal";
import { useI18n } from "../i18n";
import { Icon } from "./icons";
import { PROJECT_NAV } from "./navigation";

type Command = { group: string; label: string; detail: string; to: string };
export function CommandPalette({ pid }: { pid?: string }) {
  const nav = useNavigate();
  const { t } = useI18n();
  const [open, setOpen] = useState(false), [q, setQ] = useState(""), [active, setActive] = useState(0);
  const projects = useQuery({ queryKey: ["projects", "palette"], queryFn: () => api.get<Project[]>("/projects"), enabled: open });
  const show = () => { setQ(""); setActive(0); setOpen(true); };
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        if (!open && document.querySelector('[role="dialog"]')) return;
        e.preventDefault();
        setOpen((v) => !v); setQ(""); setActive(0);
      }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [open]);
  const base = pid ? `/projects/${pid}` : "";
  const groupMove = t("palette.groupMove");
  const groupProject = t("palette.groupProject");
  const groupRun = t("palette.groupRun");
  const moveItems = PROJECT_NAV.flatMap((g) => g.items);
  const runItems: [string, string][] = [
    [t("palette.cmdBuildIndex"), "/builder"],
    [t("palette.cmdTestRun"), "/builder"],
    [t("palette.cmdAsk"), "/playground"],
    [t("palette.cmdEvaluate"), "/evaluations"],
    [t("palette.cmdOptimize"), "/optimize"],
    [t("palette.cmdReviewExport"), "/export"],
  ];
  const global: Command[] = [
    { group: groupMove, label: t("nav.allProjects"), detail: t("palette.detailProjects"), to: "/" },
    { group: groupMove, label: t("palette.cmdTemplates"), detail: t("palette.detailTemplates"), to: pid ? `/templates?project=${encodeURIComponent(pid)}` : "/templates" },
    { group: groupMove, label: t("nav.appSettings"), detail: t("palette.detailAppSettings"), to: "/settings/general" },
    ...(pid ? moveItems.map((it) => ({ group: groupMove, label: t(it.labelKey), detail: t("palette.detailCurrentProject"), to: base + (it.path ? `/${it.path}` : "") })) : []),
    ...(projects.data ?? []).map((p) => ({ group: groupProject, label: p.name, detail: p.id, to: `/projects/${p.id}` })),
    ...(pid ? runItems.map(([label, path]) => ({ group: groupRun, label, detail: t("palette.detailOpenOnly"), to: base + path })) : []),
  ];
  const term = q.trim().toLowerCase();
  const commands = global.filter((c) => (c.group + " " + c.label + " " + c.detail).toLowerCase().includes(term));
  const index = Math.min(active, Math.max(0, commands.length - 1));
  const execute = (c: Command) => { setOpen(false); nav(c.to); };
  return <><button type="button" className="command-trigger" onClick={show} aria-keyshortcuts="Control+K Meta+K"><Icon name="search" size={15} /><span className="command-trigger__label">{t("palette.trigger")}</span><kbd>{navigator.platform.toLowerCase().includes("mac") ? "⌘K" : "Ctrl+K"}</kbd></button>
    <Modal open={open} onOpenChange={setOpen} title={t("palette.title")} description={t("palette.desc")}>
      <input className="input command-search" aria-label={t("palette.searchLabel")} placeholder={t("palette.searchPlaceholder")} value={q} onChange={(e) => { setQ(e.target.value); setActive(0); }}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); setActive(Math.max(0, Math.min(commands.length - 1, index + (e.key === "ArrowDown" ? 1 : -1)))); }
          if (e.key === "Enter" && commands[index]) { e.preventDefault(); execute(commands[index]); }
        }} />
      {projects.isLoading && <Spinner />}{projects.isError && <Notice tone="warn">{errorMessage(projects.error)}</Notice>}
      {commands.length === 0 && <p className="muted">{t("palette.empty")}</p>}
      <div className="command-results">{[groupMove, groupProject, groupRun].map((group) => {
        const entries = commands.filter((c) => c.group === group);
        return entries.length > 0 && <section key={group} aria-label={group}><h3 className="section-title">{group}</h3>{entries.map((c) => <button key={c.group + c.label + c.to} type="button" className={`command-item ${commands[index] === c ? "is-active" : ""}`} onClick={() => execute(c)}><strong>{c.label}</strong><span className="muted">{c.detail}</span></button>)}</section>;
      })}</div>
      <p className="muted">{t("palette.hint")}</p>
    </Modal></>;
}
