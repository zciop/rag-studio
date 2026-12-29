import { useEffect, useState, type ReactNode } from "react";
import { NavLink, Outlet, useLocation, useParams } from "react-router-dom";
import { useIsFetching, useQuery } from "@tanstack/react-query";
import { api, type Project } from "../api/client";
import { I18nProvider, useI18n } from "../i18n";
import { LanguageSwitcher } from "../i18n/LanguageSwitcher";
import { tx } from "../i18n/tx";
import { OwnerGate } from "./OwnerGate";
import { CommandPalette } from "./CommandPalette";
import { ThemeSync } from "./ThemeSync";
import { ThemeToggle } from "./ThemeToggle";
import { Icon, type IconName } from "./icons";
import { PROJECT_NAV } from "./navigation";

const PROJECT_ICONS: Record<string, IconName> = {
  "nav.home": "home",
  "nav.purpose": "message",
  "nav.tools": "clipboardCheck",
  "nav.contract": "compass",
  "nav.sources": "fileText",
  "nav.feeds": "layers",
  "nav.builder": "workflow",
  "nav.playground": "message",
  "nav.datasets": "database",
  "nav.evaluations": "clipboardCheck",
  "nav.experiments": "flask",
  "nav.research": "spark",
  "nav.optimize": "sparkles",
  "nav.connections": "plug",
  "nav.jobs": "history",
  "nav.export": "download",
  "nav.projectSettings": "settings",
};

function Item({ to, label, icon, step, stepTitle, end }: { to: string; label: string; icon: IconName; step?: string; stepTitle?: string; end?: boolean }) {
  if (step) {
    return (
      <span className="nav__item nav__item--disabled" aria-disabled="true" title={stepTitle}>
        <Icon name={icon} />
        <span className="nav__label">{label}</span>
        <span className="nav__step">{step}</span>
      </span>
    );
  }
  return (
    <NavLink to={to} end={end} className={({ isActive }) => `nav__item ${isActive ? "is-active" : ""}`}>
      <Icon name={icon} />
      <span className="nav__label">{label}</span>
    </NavLink>
  );
}

export function AppShell({ children }: { children?: ReactNode }) {
  return (
    <I18nProvider>
      <OwnerGate>
        <DesktopShell>{children}</DesktopShell>
      </OwnerGate>
    </I18nProvider>
  );
}

type Crumb = { label: string; to?: string };

function useCrumbs(pid: string | undefined, projectName: string | undefined, t: (key: string) => string): Crumb[] {
  const { pathname } = useLocation();
  if (pid) {
    const base = `/projects/${pid}`;
    const rest = pathname.startsWith(base) ? pathname.slice(base.length).replace(/^\//, "") : "";
    const first = rest.split("/")[0] ?? "";
    const item = first ? PROJECT_NAV.flatMap((g) => g.items).find((it) => it.path === first) : undefined;
    const name = projectName ?? t("nav.projectFallback");
    if (!first) return [{ label: name }];
    return [{ label: name, to: base }, { label: item ? t(item.labelKey) : first === "auto" ? tx("자동 구성") : first }];
  }
  if (pathname.startsWith("/templates")) return [{ label: t("nav.templates") }];
  if (pathname.startsWith("/settings")) return [{ label: t("nav.appSettings") }];
  return [{ label: t("nav.allProjects") }];
}

function Topbar({ pid, projectName, navOpen, onToggleNav }: { pid?: string; projectName?: string; navOpen: boolean; onToggleNav: () => void }) {
  const { t } = useI18n();
  const crumbs = useCrumbs(pid, projectName, t);
  return (
    <header className="topbar">
      <div className="topbar__lead">
        <button
          type="button"
          className="icon-btn topbar__menu"
          aria-label={navOpen ? t("nav.closeMenu") : t("nav.openMenu")}
          aria-expanded={navOpen}
          aria-controls="app-sidebar"
          onClick={onToggleNav}
        >
          <Icon name={navOpen ? "x" : "menu"} size={18} />
        </button>
        <nav className="topbar__crumbs" aria-label={t("nav.breadcrumb")}>
          <NavLink to="/" className="topbar__brand" aria-label={t("nav.brandHome")}>
            RAG Studio
          </NavLink>
          {crumbs.map((crumb, i) => {
            const current = i === crumbs.length - 1;
            return (
              <span key={`${crumb.label}-${i}`} className="topbar__crumb-wrap">
                <Icon name="chevronRight" size={13} className="topbar__sep" />
                {crumb.to && !current ? (
                  <NavLink to={crumb.to} className="topbar__crumb">
                    {crumb.label}
                  </NavLink>
                ) : (
                  <span className={`topbar__crumb topbar__crumb--current ${crumb.to ? "topbar__crumb--project" : ""}`} aria-current={current ? "page" : undefined} title={crumb.label}>
                    {crumb.label}
                  </span>
                )}
              </span>
            );
          })}
        </nav>
      </div>
      <CommandPalette pid={pid} />
    </header>
  );
}

function DesktopShell({ children }: { children?: ReactNode }) {
  const { pid } = useParams();
  const { t } = useI18n();
  const [navOpen, setNavOpen] = useState(false);
  const initialFetches = useIsFetching({ predicate: (query) => query.state.status === "pending" });
  const project = useQuery({
    queryKey: ["project", pid],
    queryFn: () => api.get<Project>(`/projects/${pid}`),
    enabled: !!pid,
  });

  // 좁은 화면의 메뉴 드로어는 Escape를 누르면 닫는다. 다른 화면으로 옮길 때는 메뉴 안의 링크를 누르면 닫힌다.
  useEffect(() => {
    if (!navOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setNavOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [navOpen]);

  return (
    <div className="shell">
      <ThemeSync />
      <a className="skip-link" href="#main">{t("app.skipToContent")}</a>
      <div className={`shell__scrim ${navOpen ? "is-open" : ""}`} aria-hidden="true" onClick={() => setNavOpen(false)} />
      <aside
        id="app-sidebar"
        className={`shell__sidebar ${navOpen ? "is-open" : ""}`}
        aria-label={t("nav.ariaSidebar")}
        onClick={(e) => {
          if (navOpen && (e.target as HTMLElement).closest("a")) setNavOpen(false);
        }}
      >
        <div className="shell__head">
          <NavLink to="/" className="shell__brand" aria-label={t("nav.brandHome")}>
            <span className="brand-mark">
              <Icon name="spark" size={15} />
            </span>
            <span className="shell__brand-name">RAG Studio</span>
          </NavLink>
        </div>
        <div className="shell__controls">
          <LanguageSwitcher />
          <ThemeToggle />
        </div>
        <nav className="nav" aria-label={t("nav.ariaGlobal")}>
          <Item to="/" label={t("nav.allProjects")} icon="folder" end />
          <Item to={pid ? `/templates?project=${encodeURIComponent(pid)}` : "/templates"} label={t("nav.templates")} icon="template" />
          <Item to="/settings" label={t("nav.appSettings")} icon="settings" />
        </nav>
        {pid && (
          <nav className="nav nav--project" aria-label={t("nav.ariaProject")}>
            <p className="nav__project" title={project.data?.name}>
              <span className="nav__project-dot" aria-hidden="true" />
              <span className="nav__project-name">{project.data?.name ?? t("nav.projectFallback")}</span>
            </p>
            {PROJECT_NAV.map((g) => (
              <div key={g.groupKey} className="nav__group">
                <p className="nav__group-label">{t(g.groupKey)}</p>
                {g.items.map((it) => (
                  <Item
                    key={it.path}
                    to={`/projects/${pid}/${it.path}`}
                    label={t(it.labelKey)}
                    icon={PROJECT_ICONS[it.labelKey] ?? "box"}
                    step={it.step}
                    stepTitle={it.step ? t("nav.stepProvided", { step: it.step }) : undefined}
                    end={it.path === ""}
                  />
                ))}
              </div>
            ))}
          </nav>
        )}
      </aside>
      <div className="shell__content">
        <Topbar pid={pid} projectName={project.data?.name} navOpen={navOpen} onToggleNav={() => setNavOpen((v) => !v)} />
        <main className="shell__main" id="main" tabIndex={-1} aria-busy={initialFetches > 0}>
          {project.data?.is_sample && (
            <div className="sample-bar" role="note">
              {t("sample.banner")}
            </div>
          )}
          {children ?? <Outlet />}
        </main>
      </div>
    </div>
  );
}
