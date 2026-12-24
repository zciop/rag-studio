import type { ReactNode } from "react";
import { NavLink, Outlet, useParams } from "react-router-dom";
import { useIsFetching, useQuery } from "@tanstack/react-query";
import { api, type Project } from "../api/client";
import { I18nProvider, useI18n } from "../i18n";
import { LanguageSwitcher } from "../i18n/LanguageSwitcher";
import { OwnerGate } from "./OwnerGate";
import { CommandPalette } from "./CommandPalette";
import { ThemeSync } from "./ThemeSync";
import { PROJECT_NAV } from "./navigation";

function Item({ to, label, step, stepTitle, end }: { to: string; label: string; step?: string; stepTitle?: string; end?: boolean }) {
  if (step) {
    return (
      <span className="nav__item nav__item--disabled" aria-disabled="true" title={stepTitle}>
        {label}
        <span className="nav__step">{step}</span>
      </span>
    );
  }
  return (
    <NavLink to={to} end={end} className={({ isActive }) => `nav__item ${isActive ? "is-active" : ""}`}>
      {label}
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

function DesktopShell({ children }: { children?: ReactNode }) {
  const { pid } = useParams();
  const { t } = useI18n();
  const initialFetches = useIsFetching({ predicate: (query) => query.state.status === "pending" });
  const project = useQuery({
    queryKey: ["project", pid],
    queryFn: () => api.get<Project>(`/projects/${pid}`),
    enabled: !!pid,
  });

  return (
    <div className="shell">
      <ThemeSync />
      <a className="skip-link" href="#main">{t("app.skipToContent")}</a>
      <aside className="shell__sidebar" aria-label={t("nav.ariaSidebar")}>
        <div className="shell__head">
          <NavLink to="/" className="shell__brand">
            RAG Studio
          </NavLink>
          <LanguageSwitcher />
        </div>
        <nav className="nav" aria-label={t("nav.ariaGlobal")}>
          <Item to="/" label={t("nav.allProjects")} end />
          <Item to={pid ? `/templates?project=${encodeURIComponent(pid)}` : "/templates"} label={t("nav.templates")} />
          <Item to="/settings" label={t("nav.appSettings")} />
          <CommandPalette pid={pid} />
        </nav>
        {pid && (
          <nav className="nav nav--project" aria-label={t("nav.ariaProject")}>
            <p className="nav__project" title={project.data?.name}>
              {project.data?.name ?? t("nav.projectFallback")}
            </p>
            {PROJECT_NAV.map((g) => (
              <div key={g.groupKey} className="nav__group">
                <p className="nav__group-label">{t(g.groupKey)}</p>
                {g.items.map((it) => (
                  <Item
                    key={it.path}
                    to={`/projects/${pid}/${it.path}`}
                    label={t(it.labelKey)}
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
      <main className="shell__main" id="main" tabIndex={-1} aria-busy={initialFetches > 0}>
        {project.data?.is_sample && (
          <div className="sample-bar" role="note">
            {t("sample.banner")}
          </div>
        )}
        {children ?? <Outlet />}
      </main>
    </div>
  );
}
