// 앱 설정: ST01 일반 · ST06 비용·사용량 · ST09 보안·개인정보 (나머지 영역은 해당 STEP에서)
import { useState } from "react";
import { NavLink, Navigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient, type UseMutationResult } from "@tanstack/react-query";
import { api, errorMessage, type BudgetSettings, type GeneralSettings, type SecuritySettings, type Usage } from "../api/client";
import { Badge, Button, Card, Checkbox, Notice, SelectField, Spinner, TextField } from "../components/ui";
import { useToast } from "../components/Toast";
import { CapabilitiesSettings } from "./CapabilitiesSettings";
import { DeploySettings } from "./DeploySettings";
import { ModelsSettings } from "./ModelsSettings";
import { OperationsSettings } from "./OperationsSettings";
import { DefaultTemplatePanel } from "./TemplatesPage";

const SECTIONS: { key: string; label: string; step?: string }[] = [
  { key: "general", label: "일반" },
  { key: "models", label: "AI 모델·API" },
  { key: "library", label: "모델 라이브러리" },
  { key: "capabilities", label: "기술·모델 목록" },
  { key: "database", label: "데이터베이스" },
  { key: "compute", label: "컴퓨팅 자원" },
  { key: "budget", label: "비용·사용량" },
  { key: "pipeline", label: "기본 파이프라인" },
  { key: "storage", label: "저장소·백업" },
  { key: "security", label: "보안·개인정보" },
  { key: "system", label: "시스템 정보" },
  { key: "deploy", label: "배포·접근" },
];

export function AppSettings() {
  const { section = "" } = useParams();
  if (!section) return <Navigate to="/settings/general" replace />;
  return (
    <div className="page">
      <header className="page__head">
        <div>
          <h1 className="page__title">앱 설정</h1>
          <p className="page__sub">이 PC 전체에 적용돼요. 프로젝트별 선택은 각 프로젝트 설정에서 바꿔요.</p>
        </div>
      </header>
      <div className="settings">
        <nav className="settings__nav" aria-label="설정 영역">
          {SECTIONS.map((s) =>
            s.step ? (
              <span key={s.key} className="nav__item nav__item--disabled" aria-disabled="true" title={`${s.step}에서 제공해요`}>
                {s.label}
                <span className="nav__step">{s.step}</span>
              </span>
            ) : (
              <NavLink key={s.key} to={`/settings/${s.key}`} className={({ isActive }) => `nav__item ${isActive ? "is-active" : ""}`}>
                {s.label}
              </NavLink>
            ),
          )}
        </nav>
        <div className="settings__panel">
          {section === "general" && <General />}
          {section === "deploy" && <DeploySettings />}
          {section === "budget" && <Budget />}
          {section === "security" && <Security />}
          {section === "models" && <ModelsSettings />}
          {section === "capabilities" && <CapabilitiesSettings />}
          {section === "pipeline" && <DefaultTemplatePanel />}
          {["library", "database", "compute", "storage", "system"].includes(section) && <OperationsSettings key={section} section={section} />}
          {!["general", "budget", "security", "models", "library", "database", "compute", "storage", "system", "pipeline", "deploy", "capabilities"].includes(section) && <Notice>이 설정 영역은 아직 제공하지 않아요.</Notice>}
        </div>
      </div>
    </div>
  );
}

type SectionMutation<T> = UseMutationResult<T, Error, Partial<T>>;

function useSection<T>(key: string) {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["settings", key], queryFn: () => api.get<T>(`/settings/${key}`) });
  const m = useMutation({
    mutationFn: (patch: Partial<T>) => api.patch<T>(`/settings/${key}`, patch),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["settings", key] });
      toast({ tone: "ok", message: "설정을 저장했어요." });
    },
  });
  return { q, m };
}

function General() {
  const { q, m } = useSection<GeneralSettings>("general");
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)} <Button size="sm" onClick={() => void q.refetch()}>다시 시도</Button></Notice>;
  if (!q.data) return <Spinner />;
  return <GeneralForm key={JSON.stringify(q.data)} initial={q.data} m={m} />;
}

function GeneralForm({ initial, m }: { initial: GeneralSettings; m: SectionMutation<GeneralSettings> }) {
  const [v, setV] = useState<GeneralSettings>(initial);
  return (
    <Card title="일반">
      <SelectField id="g-lang" label="화면 언어" value={v.ui_language} onChange={(e) => setV({ ...v, ui_language: e.target.value as GeneralSettings["ui_language"] })}
        options={[{ value: "ko", label: "한국어" }, { value: "en", label: "English (준비 중)" }]} />
      <SelectField id="g-theme" label="테마" value={v.theme} onChange={(e) => setV({ ...v, theme: e.target.value as GeneralSettings["theme"] })}
        hint="저장하면 전체 작업 화면에 적용돼요. 시스템 따름은 OS의 설정을 반영해요."
        options={[{ value: "light", label: "라이트" }, { value: "dark", label: "다크" }, { value: "system", label: "시스템 따름" }]} />
      <SelectField id="g-terms" label="용어 표시" value={v.term_order} onChange={(e) => setV({ ...v, term_order: e.target.value as GeneralSettings["term_order"] })}
        options={[{ value: "plain_first", label: "쉬운 말 먼저 (기술 용어 병기)" }, { value: "term_first", label: "기술 용어 먼저" }]} />
      <SelectField id="g-deflang" label="새 프로젝트 기본 언어" value={v.default_project_language} onChange={(e) => setV({ ...v, default_project_language: e.target.value as GeneralSettings["default_project_language"] })}
        options={[{ value: "ko", label: "한국어" }, { value: "en", label: "영어" }, { value: "mixed", label: "한국어·영어 섞임" }]} />
      <SelectField id="g-start" label="시작 화면" value={v.start_page} onChange={(e) => setV({ ...v, start_page: e.target.value as GeneralSettings["start_page"] })}
        options={[{ value: "continue", label: "이어서 작업" }, { value: "projects", label: "모든 프로젝트" }]} />
      {m.isError && <Notice tone="err">{errorMessage(m.error)}</Notice>}
      <Button variant="primary" onClick={() => m.mutate(v)} disabled={m.isPending}>
        저장
      </Button>
    </Card>
  );
}

function Budget() {
  const { q, m } = useSection<BudgetSettings>("budget");
  const usage = useQuery({ queryKey: ["usage"], queryFn: () => api.get<Usage>("/usage") });
  const [edit, setLimit] = useState<string | null>(null);
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)} <Button size="sm" onClick={() => void q.refetch()}>다시 시도</Button></Notice>;
  if (!q.data) return <Spinner />;
  const limit = edit ?? String(q.data.app_limit);
  const n = Number(limit);
  const err = Number.isNaN(n) || n < 0 ? "0 이상의 숫자를 입력하세요" : null;
  const u = usage.data;
  return (
    <>
      <Card title={`이번 달 사용액 (${u?.month ?? "—"})`} actions={<Badge tone="warn">추정</Badge>}>
        <p className="stat">{u ? `${u.total_cost_est.toLocaleString("ko-KR")}원` : "—"}</p>
        <p className="muted">
          유료 호출 {u?.calls ?? "—"}회 · 단가 미상 {u?.unpriced_calls ?? "—"}회 · 앱 한도 {q.data.app_limit.toLocaleString("ko-KR")}원
        </p>
        {u && (
          <p className="muted">미정산 예약 {u.reserved_cost_est.toLocaleString("ko-KR")}원(추정) · 비용 미확인 예약 {u.unknown_reservations}건</p>
        )}
        {u && (u.unknown_reservations > 0 || u.unpriced_calls > 0) && (
          <Notice tone="warn">비용이 확인되지 않은 호출이 있어 추가 유료 호출을 차단해요. 제공자 실제 사용량 확인이 필요해요. 무료 검색·답변은 계속 사용할 수 있어요.</Notice>
        )}
        {u && u.by_project.length > 0 && (
          <table className="table">
            <thead>
              <tr>
                <th>프로젝트</th>
                <th>호출</th>
                <th>추정 비용</th>
              </tr>
            </thead>
            <tbody>
              {u.by_project.map((p) => (
                <tr key={p.project_id}>
                  <td>{p.name}</td>
                  <td>{p.calls}</td>
                  <td>{p.cost_est.toLocaleString("ko-KR")}원</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
      <Card title="앱 전체 한도">
        <TextField id="b-limit" label="월 한도(원)" inputMode="numeric" value={limit} onChange={(e) => setLimit(e.target.value)} error={err}
          hint="0원이면 유료 API를 한 번도 부르지 않아요. 프로젝트 한도는 이 값을 넘을 수 없어요." />
        <p className="muted">한도 도달 시: 부분 결과를 저장하고 멈춰요.</p>
        {m.isError && <Notice tone="err">{errorMessage(m.error)}</Notice>}
        <Button variant="primary" disabled={!!err || m.isPending} onClick={() => m.mutate({ app_limit: n })}>
          저장
        </Button>
      </Card>
    </>
  );
}

function Security() {
  const { q, m } = useSection<SecuritySettings>("security");
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)} <Button size="sm" onClick={() => void q.refetch()}>다시 시도</Button></Notice>;
  if (!q.data) return <Spinner />;
  return <SecurityForm key={JSON.stringify(q.data)} initial={q.data} m={m} />;
}

function SecurityForm({ initial, m }: { initial: SecuritySettings; m: SectionMutation<SecuritySettings> }) {
  const [v, setV] = useState<SecuritySettings>(initial);
  const [hosts, setHosts] = useState(initial.url_allowlist.join(String.fromCharCode(10)));
  const [folders, setFolders] = useState(initial.folder_roots.join("\n"));
  return (
    <Card title="보안·개인정보">
      <dl className="kv">
        <dt>접속 주소</dt>
        <dd>
          {v.bind} {v.mode === "local" && <Badge tone="ok">이 PC만</Badge>} <span className="muted">— 로컬 모드에서는 바꿀 수 없어요</span>
        </dd>
      </dl>
      <SelectField id="s-transfer" label="외부 전송" value={v.external_transfer} onChange={(e) => setV({ ...v, external_transfer: e.target.value as SecuritySettings["external_transfer"] })}
        options={[{ value: "block", label: "차단 (기본)" }, { value: "ask", label: "실행할 때마다 묻기" }]} />
      <SelectField id="s-log" label="로그 범위" value={v.log_scope} onChange={(e) => setV({ ...v, log_scope: e.target.value as SecuritySettings["log_scope"] })}
        hint="비밀값은 어떤 설정에서도 로그에 남기지 않아요."
        options={[{ value: "codes_only", label: "오류 코드·단계·시간만 (기본)" }, { value: "with_inputs", label: "입력 요약 포함" }]} />
      <div className="field">
        <label className="field__label" htmlFor="s-hosts">
          외부 RAG 연결 허용 host (한 줄에 하나)
        </label>
        <textarea id="s-hosts" className="input" rows={4} value={hosts} onChange={(e) => setHosts(e.target.value)} />
        <p className="field__hint">스킴·경로 없이 api.example.com 형태. 사설·로컬 주소는 넣을 수 없어요. 외부 자료의 웹 주소도 여기에 있는 것만 읽어요.</p>
      </div>
      <div className="field">
        <label className="field__label" htmlFor="s-folders">외부 자료로 읽을 수 있는 폴더 (한 줄에 하나)</label>
        <textarea id="s-folders" className="input" rows={3} value={folders} aria-describedby="s-folders-hint" onChange={(e) => setFolders(e.target.value)} />
        <p id="s-folders-hint" className="field__hint">전체 경로로 적으세요. 이 폴더 밖의 파일은 바로가기로 연결돼 있어도 읽지 않아요.</p>
      </div>
      <SelectField id="s-programs" label="내 PC의 외부 RAG 프로그램" value={v.local_programs} onChange={(e) => setV({ ...v, local_programs: e.target.value as SecuritySettings["local_programs"] })}
        hint="허용하면 연결에 적은 명령을 이 PC에서 내 권한으로 실행해요. 직접 만들었거나 믿을 수 있는 프로그램만 연결하세요."
        options={[{ value: "block", label: "실행 안 함 (기본)" }, { value: "ask", label: "실행할 때마다 묻기" }]} />
      <Checkbox id="s-stats" label="익명 사용 통계 보내기" checked={v.usage_stats} onChange={(e) => setV({ ...v, usage_stats: e.target.checked })} />
      {m.isError && <Notice tone="err">{errorMessage(m.error)}</Notice>}
      <Button
        variant="primary"
        disabled={m.isPending}
        onClick={() =>
          m.mutate({
            external_transfer: v.external_transfer,
            log_scope: v.log_scope,
            usage_stats: v.usage_stats,
            url_allowlist: hosts.split("\n").map((h) => h.trim()).filter(Boolean),
            folder_roots: folders.split("\n").map((f) => f.trim()).filter(Boolean),
            local_programs: v.local_programs,
          })
        }
      >
        저장
      </Button>
    </Card>
  );
}
