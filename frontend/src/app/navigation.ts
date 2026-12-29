// 프로젝트 내비게이션 정의. 사이드바(AppShell)와 명령 팔레트(CommandPalette)가 같은 라벨 키를 쓴다.
export interface ProjectNavItem {
  path: string;
  labelKey: string;
  /** 아직 구현되지 않은 화면: 비활성 + 제공 STEP 표시(가짜 화면을 만들지 않는다) */
  step?: string;
}

export interface ProjectNavGroup {
  groupKey: string;
  items: ProjectNavItem[];
}

export const PROJECT_NAV: ProjectNavGroup[] = [
  {
    groupKey: "nav.work",
    items: [
      { path: "", labelKey: "nav.home" },
      { path: "purpose", labelKey: "nav.purpose" },
      { path: "tools", labelKey: "nav.tools" },
      { path: "contract", labelKey: "nav.contract" },
      { path: "sources", labelKey: "nav.sources" },
      { path: "feeds", labelKey: "nav.feeds" },
      { path: "builder", labelKey: "nav.builder" },
      { path: "playground", labelKey: "nav.playground" },
    ],
  },
  {
    groupKey: "nav.quality",
    items: [
      { path: "datasets", labelKey: "nav.datasets" },
      { path: "evaluations", labelKey: "nav.evaluations" },
      { path: "experiments", labelKey: "nav.experiments" },
      { path: "research", labelKey: "nav.research" },
      { path: "optimize", labelKey: "nav.optimize" },
      { path: "connections", labelKey: "nav.connections" },
      { path: "acceptance", labelKey: "nav.acceptance" },
    ],
  },
  {
    groupKey: "nav.operations",
    items: [
      { path: "jobs", labelKey: "nav.jobs" },
      { path: "export", labelKey: "nav.export" },
      { path: "settings", labelKey: "nav.projectSettings" },
    ],
  },
];
