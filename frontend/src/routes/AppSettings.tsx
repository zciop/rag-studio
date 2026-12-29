// 앱 설정: ST01 일반 · ST06 비용·사용량 · ST09 보안·개인정보 (나머지 영역은 해당 STEP에서)
import { useState } from "react";
import { NavLink, Navigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient, type UseMutationResult } from "@tanstack/react-query";
import { api, errorMessage, type BudgetSettings, type GeneralSettings, type SecuritySettings, type UnresolvedCall, type Usage } from "../api/client";
import { Badge, Button, Card, Checkbox, Notice, SelectField, Spinner, TextField } from "../components/ui";
import { LoadProblems } from "../components/LoadProblems";
import { UnsavedGuard } from "../components/UnsavedGuard";
import { useToast } from "../components/Toast";
import { CapabilitiesSettings } from "./CapabilitiesSettings";
import { DeploySettings } from "./DeploySettings";
import { ModelsSettings } from "./ModelsSettings";
import { OperationsSettings } from "./OperationsSettings";
import { DefaultTemplatePanel } from "./TemplatesPage";
import { useUsd } from "../components/useUsd";
import { useI18n, type Lang } from "../i18n";
import { localeTag, tx, useLang } from "../i18n/tx";

const SECTIONS: { key: string; label: string; step?: string }[] = [
  { key: "general", get label() { return tx("일반"); } },
  { key: "models", get label() { return tx("AI 모델·API"); } },
  { key: "library", get label() { return tx("모델 라이브러리"); } },
  { key: "capabilities", get label() { return tx("기술·모델 목록"); } },
  { key: "database", get label() { return tx("데이터베이스"); } },
  { key: "compute", get label() { return tx("컴퓨팅 자원"); } },
  { key: "budget", get label() { return tx("비용·사용량"); } },
  { key: "pipeline", get label() { return tx("기본 파이프라인"); } },
  { key: "storage", get label() { return tx("저장소·백업"); } },
  { key: "security", get label() { return tx("보안·개인정보"); } },
  { key: "system", get label() { return tx("시스템 정보"); } },
  { key: "deploy", get label() { return tx("배포·접근"); } },
];

export function AppSettings() {
  useLang();
  const { section = "" } = useParams();
  if (!section) return <Navigate to="/settings/general" replace />;
  return (
    <div className="page">
      <header className="page__head">
        <div>
          <h1 className="page__title">{tx("앱 설정")}</h1>
          <p className="page__sub">{tx("이 PC 전체에 적용돼요. 프로젝트별 선택은 각 프로젝트 설정에서 바꿔요.")}</p>
        </div>
      </header>
      <div className="settings">
        <nav className="settings__nav" aria-label={tx("설정 영역")}>
          {SECTIONS.map((s) =>
            s.step ? (
              <span key={s.key} className="nav__item nav__item--disabled" aria-disabled="true" title={tx("{0}에서 제공해요", s.step)}>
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
          {!["general", "budget", "security", "models", "library", "database", "compute", "storage", "system", "pipeline", "deploy", "capabilities"].includes(section) && <Notice>{tx("이 설정 영역은 아직 제공하지 않아요.")}</Notice>}
        </div>
      </div>
    </div>
  );
}

type SectionMutation<T> = UseMutationResult<T, Error, Partial<T>>;

function useSection<T>(key: string) {
  useLang();
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["settings", key], queryFn: () => api.get<T>(`/settings/${key}`) });
  const m = useMutation({
    mutationFn: (patch: Partial<T>) => api.patch<T>(`/settings/${key}`, patch),
    onSuccess: (saved) => {
      // 저장한 값을 바로 반영해 다시 불러오기 전에 나가도 '저장하지 않은 변경'으로 묻지 않는다(보안 영역의 읽기 전용 칸은 남긴다).
      qc.setQueryData<T>(["settings", key], (old) => (old ? { ...old, ...saved } : saved));
      qc.invalidateQueries({ queryKey: ["settings", key] });
      toast({ tone: "ok", message: tx("설정을 저장했어요.") });
    },
  });
  return { q, m };
}

function General() {
  useLang();
  const { q, m } = useSection<GeneralSettings>("general");
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)} <Button size="sm" onClick={() => void q.refetch()}>{tx("다시 시도")}</Button></Notice>;
  if (!q.data) return <Spinner />;
  return <GeneralForm key={JSON.stringify(q.data)} initial={q.data} m={m} />;
}

function GeneralForm({ initial, m }: { initial: GeneralSettings; m: SectionMutation<GeneralSettings> }) {
  const { lang, setLang } = useI18n();
  const [v, setV] = useState<GeneralSettings>(initial);
  return (
    <Card title={tx("일반")}>
      <UnsavedGuard dirty={(["theme", "term_order", "default_project_language", "start_page"] as const).some((k) => v[k] !== initial[k])} />
      <SelectField id="g-lang" label={tx("화면 언어")} value={lang} onChange={(e) => setLang(e.target.value as Lang)}
        hint={tx("고르면 바로 바뀌어요. 자료와 답변의 언어는 바뀌지 않아요.")}
        options={[{ value: "ko", label: tx("한국어") }, { value: "en", label: "English" }]} />
      <SelectField id="g-theme" label={tx("테마")} value={v.theme} onChange={(e) => setV({ ...v, theme: e.target.value as GeneralSettings["theme"] })}
        hint={tx("저장하면 전체 작업 화면에 적용돼요. 시스템 따름은 OS의 설정을 반영해요.")}
        options={[{ value: "light", label: tx("라이트") }, { value: "dark", label: tx("다크") }, { value: "system", label: tx("시스템 따름") }]} />
      <SelectField id="g-terms" label={tx("용어 표시")} value={v.term_order} onChange={(e) => setV({ ...v, term_order: e.target.value as GeneralSettings["term_order"] })}
        options={[{ value: "plain_first", label: tx("쉬운 말 먼저 (기술 용어 병기)") }, { value: "term_first", label: tx("기술 용어 먼저") }]} />
      <SelectField id="g-deflang" label={tx("새 프로젝트 기본 언어")} value={v.default_project_language} onChange={(e) => setV({ ...v, default_project_language: e.target.value as GeneralSettings["default_project_language"] })}
        options={[{ value: "ko", label: tx("한국어") }, { value: "en", label: tx("영어") }, { value: "mixed", label: tx("한국어·영어 섞임") }]} />
      <SelectField id="g-start" label={tx("시작 화면")} value={v.start_page} onChange={(e) => setV({ ...v, start_page: e.target.value as GeneralSettings["start_page"] })}
        options={[{ value: "continue", label: tx("이어서 작업") }, { value: "projects", label: tx("모든 프로젝트") }]} />
      {m.isError && <Notice tone="err">{errorMessage(m.error)}</Notice>}
      <Button variant="primary" onClick={() => m.mutate({ ...v, ui_language: lang })} disabled={m.isPending}>
        {tx("저장")}
      </Button>
    </Card>
  );
}

function Budget() {
  useLang();
  const { q, m } = useSection<BudgetSettings>("budget");
  const usage = useQuery({ queryKey: ["usage"], queryFn: () => api.get<Usage>("/usage") });
  const usd = useUsd();
  const [edit, setLimit] = useState<string | null>(null);
  const [rateEdit, setRate] = useState<string | null>(null);
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)} <Button size="sm" onClick={() => void q.refetch()}>{tx("다시 시도")}</Button></Notice>;
  if (!q.data) return <Spinner />;
  const limit = edit ?? String(q.data.app_limit);
  const n = Number(limit);
  const err = Number.isNaN(n) || n < 0 ? tx("0 이상의 숫자를 입력하세요") : null;
  const rate = rateEdit ?? (q.data.krw_per_usd ? String(q.data.krw_per_usd) : "");
  const rateErr = Number.isNaN(Number(rate)) || Number(rate) < 0 ? tx("0 이상의 숫자를 입력하세요") : null;
  const u = usage.data;
  const dirty = limit !== String(q.data.app_limit) || Number(rate) !== (q.data.krw_per_usd ?? 0);
  return (
    <>
      <UnsavedGuard dirty={dirty} />
      <LoadProblems queries={[usage]} />
      <Card title={tx("이번 달 사용액 ({0})", u?.month ?? "—")} actions={<Badge tone="warn">{tx("추정")}</Badge>}>
        <p className="stat">{u ? tx("{0}원", u.total_cost_est.toLocaleString("ko-KR")) + usd(u.total_cost_est) : "—"}</p>
        <p className="muted">
          {tx("유료 호출 {0}회 · 단가 미상 {1}회 · 앱 한도 {2}원", u?.calls ?? "—", u?.unpriced_calls ?? "—", q.data.app_limit.toLocaleString("ko-KR"))}
        </p>
        {u && (
          <p className="muted">{tx("미정산 예약 {0}원(추정) · 비용 미확인 예약 {1}건", u.reserved_cost_est.toLocaleString("ko-KR"), u.unknown_reservations)}</p>
        )}
        {u && (u.unknown_reservations > 0 || u.unpriced_calls > 0) && (
          <Notice tone="warn">{tx("비용이 확인되지 않은 호출이 있어 추가 유료 호출을 차단해요. 제공자 실제 사용량 확인이 필요해요. 무료 검색·답변은 계속 사용할 수 있어요.")}</Notice>
        )}
        {u && (u.unknown_reservations > 0 || u.unpriced_calls > 0) && <UnresolvedCalls />}
        {u && u.by_project.length > 0 && (
          <div className="table-scroll" tabIndex={0}><table className="table">
            <thead>
              <tr>
                <th>{tx("프로젝트")}</th>
                <th>{tx("호출")}</th>
                <th>{tx("추정 비용")}</th>
              </tr>
            </thead>
            <tbody>
              {u.by_project.map((p) => (
                <tr key={p.project_id}>
                  <td>{p.name}</td>
                  <td>{p.calls}</td>
                  <td>{tx("{0}원", p.cost_est.toLocaleString("ko-KR"))}</td>
                </tr>
              ))}
            </tbody>
          </table></div>
        )}
      </Card>
      <Card title={tx("앱 전체 한도")}>
        <TextField id="b-limit" label={tx("월 한도(원)")} inputMode="numeric" value={limit} onChange={(e) => setLimit(e.target.value)} error={err}
          hint={tx("0원이면 유료 API를 한 번도 부르지 않아요. 프로젝트 한도는 이 값을 넘을 수 없어요.")} />
        <p className="muted">{tx("한도 도달 시: 부분 결과를 저장하고 멈춰요.")}</p>
        {m.isError && <Notice tone="err">{errorMessage(m.error)}</Notice>}
        <TextField id="b-rate" label={tx("환율(1달러당 원)")} inputMode="decimal" value={rate} onChange={(e) => setRate(e.target.value)} error={rateErr}
          hint={tx("적으면 원화 옆에 달러를 함께 보여 줘요. 비우면 원화만 보여 줘요. 계산과 한도는 원화로 해요.")} />
        <Button variant="primary" disabled={!!err || !!rateErr || m.isPending} onClick={() => m.mutate({ app_limit: n, krw_per_usd: Number(rate) })}>
          {tx("저장")}
        </Button>
      </Card>
    </>
  );
}

/** 금액을 모르는 유료 호출을 정리한다. 제공자 화면에서 확인한 금액을 적으면 유료 호출을 다시 쓸 수 있다. */
export function UnresolvedCalls() {
  useLang();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["usage-unresolved"], queryFn: () => api.get<UnresolvedCall[]>("/usage/unresolved") });
  const [cost, setCost] = useState<Record<string, string>>({});
  const m = useMutation({
    mutationFn: ({ id, amount }: { id: string; amount: number }) => api.post<UnresolvedCall[]>(`/usage/unresolved/${id}:resolve`, { cost: amount, confirmed: true }),
    onSuccess: (left) => {
      qc.setQueryData(["usage-unresolved"], left);
      void qc.invalidateQueries({ queryKey: ["usage"] });
    },
  });
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)}</Notice>;
  if (!q.data || q.data.length === 0) return null;
  return (
    <section aria-label={tx("금액 확인이 필요한 호출")}>
      <h3 className="section-title">{tx("금액 확인이 필요한 호출")}</h3>
      <p className="muted">{tx("제공자 사용량 화면에서 실제로 청구됐는지 확인한 뒤 금액을 적어 주세요. 청구되지 않았으면 0을 적으면 돼요.")}</p>
      <div className="table-scroll" tabIndex={0}><table className="table">
        <thead>
          <tr>
            <th>{tx("시각")}</th>
            <th>{tx("모델")}</th>
            <th>{tx("사유")}</th>
            <th>{tx("최대 예상")}</th>
            <th>{tx("실제 청구(원)")}</th>
          </tr>
        </thead>
        <tbody>
          {q.data.map((x) => {
            const raw = cost[x.id] ?? "";
            const amount = Number(raw);
            const ready = raw.trim() !== "" && Number.isFinite(amount) && amount >= 0;
            return (
              <tr key={x.id}>
                <td>{new Date(x.created_at).toLocaleString(localeTag())}</td>
                <td className="mono">{x.model}{x.request_id ? ` · ${x.request_id}` : ""}</td>
                <td className="mono">{x.error ?? "—"}</td>
                <td>{x.estimate === null ? "—" : tx("{0}원", x.estimate.toLocaleString(localeTag()))}</td>
                <td>
                  <div className="row">
                    <input className="input" inputMode="decimal" aria-label={tx("{0} 실제 청구 금액", x.model)} value={raw} onChange={(e) => setCost((c) => ({ ...c, [x.id]: e.target.value }))} />
                    <Button size="sm" disabled={!ready || m.isPending} onClick={() => m.mutate({ id: x.id, amount })}>{tx("정리하기")}</Button>
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table></div>
      {m.isError && <Notice tone="err">{errorMessage(m.error)}</Notice>}
    </section>
  );
}

function Security() {
  useLang();
  const { q, m } = useSection<SecuritySettings>("security");
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)} <Button size="sm" onClick={() => void q.refetch()}>{tx("다시 시도")}</Button></Notice>;
  if (!q.data) return <Spinner />;
  return <SecurityForm key={JSON.stringify(q.data)} initial={q.data} m={m} />;
}

function SecurityForm({ initial, m }: { initial: SecuritySettings; m: SectionMutation<SecuritySettings> }) {
  useLang();
  const [v, setV] = useState<SecuritySettings>(initial);
  const [hosts, setHosts] = useState(initial.url_allowlist.join(String.fromCharCode(10)));
  const [folders, setFolders] = useState(initial.folder_roots.join("\n"));
  const lines = (text: string) => text.split("\n").map((x) => x.trim()).filter(Boolean);
  const dirty = (["external_transfer", "log_scope", "usage_stats", "local_programs"] as const).some((k) => v[k] !== initial[k])
    || lines(hosts).join("\n") !== initial.url_allowlist.join("\n") || lines(folders).join("\n") !== initial.folder_roots.join("\n");
  return (
    <Card title={tx("보안·개인정보")}>
      <UnsavedGuard dirty={dirty} />
      <dl className="kv">
        <dt>{tx("접속 주소")}</dt>
        <dd>
          {v.bind} {v.mode === "local" && <Badge tone="ok">{tx("이 PC만")}</Badge>} <span className="muted">{tx("— 로컬 모드에서는 바꿀 수 없어요")}</span>
        </dd>
      </dl>
      <SelectField id="s-transfer" label={tx("외부 전송")} value={v.external_transfer} onChange={(e) => setV({ ...v, external_transfer: e.target.value as SecuritySettings["external_transfer"] })}
        options={[{ value: "block", label: tx("차단 (기본)") }, { value: "ask", label: tx("실행할 때마다 묻기") }]} />
      <SelectField id="s-log" label={tx("로그 범위")} value={v.log_scope} onChange={(e) => setV({ ...v, log_scope: e.target.value as SecuritySettings["log_scope"] })}
        hint={tx("비밀값은 어떤 설정에서도 로그에 남기지 않아요.")}
        options={[{ value: "codes_only", label: tx("오류 코드·단계·시간만 (기본)") }, { value: "with_inputs", label: tx("입력 요약 포함") }]} />
      <div className="field">
        <label className="field__label" htmlFor="s-hosts">
          {tx("외부 RAG 연결 허용 host (한 줄에 하나)")}
        </label>
        <textarea id="s-hosts" className="input" rows={4} value={hosts} onChange={(e) => setHosts(e.target.value)} />
        <p className="field__hint">{tx("스킴·경로 없이 api.example.com 형태. 사설·로컬 주소는 넣을 수 없어요. 외부 자료의 웹 주소도 여기에 있는 것만 읽어요.")}</p>
      </div>
      <div className="field">
        <label className="field__label" htmlFor="s-folders">{tx("외부 자료로 읽을 수 있는 폴더 (한 줄에 하나)")}</label>
        <textarea id="s-folders" className="input" rows={3} value={folders} aria-describedby="s-folders-hint" onChange={(e) => setFolders(e.target.value)} />
        <p id="s-folders-hint" className="field__hint">{tx("전체 경로로 적어 주세요. 이 폴더 밖의 파일은 바로가기로 연결돼 있어도 읽지 않아요.")}</p>
      </div>
      <SelectField id="s-programs" label={tx("내 PC의 외부 RAG 프로그램")} value={v.local_programs} onChange={(e) => setV({ ...v, local_programs: e.target.value as SecuritySettings["local_programs"] })}
        hint={tx("허용하면 연결에 적은 명령을 이 PC에서 내 권한으로 실행해요. 직접 만들었거나 믿을 수 있는 프로그램만 연결해 주세요.")}
        options={[{ value: "block", label: tx("실행 안 함 (기본)") }, { value: "ask", label: tx("실행할 때마다 묻기") }]} />
      <Checkbox id="s-stats" label={tx("익명 사용 통계 보내기")} checked={v.usage_stats} onChange={(e) => setV({ ...v, usage_stats: e.target.checked })} />
      {m.isError && <Notice tone="err">{errorMessage(m.error)}</Notice>}
      <Button
        variant="primary"
        disabled={m.isPending}
        onClick={() =>
          m.mutate({
            external_transfer: v.external_transfer,
            log_scope: v.log_scope,
            usage_stats: v.usage_stats,
            url_allowlist: lines(hosts),
            folder_roots: lines(folders),
            local_programs: v.local_programs,
          })
        }
      >
        {tx("저장")}
      </Button>
    </Card>
  );
}
