// P20 프로젝트 설정
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type BudgetSettings, type Project, type ProjectLanguage } from "../api/client";
import { Button, Card, Checkbox, Notice, SelectField, Spinner, TextField } from "../components/ui";
import { LoadProblems } from "../components/LoadProblems";
import { Modal } from "../components/Modal";
import { LEAVE, UnsavedGuard } from "../components/UnsavedGuard";
import { ProjectArchiveActions } from "./OperationsSettings";
import { useToast } from "../components/Toast";
import { tx, useLang } from "../i18n/tx";

export function ProjectSettings() {
  const { pid = "" } = useParams();
  const project = useQuery({ queryKey: ["project", pid], queryFn: () => api.get<Project>(`/projects/${pid}`) });
  if (project.isLoading) return <Spinner />;
  if (project.isError || !project.data) return <Notice tone="err">{errorMessage(project.error)}</Notice>;
  return <ProjectSettingsForm key={project.data.updated_at} pid={pid} initial={project.data} />;
}

function ProjectSettingsForm({ pid, initial }: { pid: string; initial: Project }) {
  useLang();
  const nav = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const appBudget = useQuery({ queryKey: ["settings", "budget"], queryFn: () => api.get<BudgetSettings>("/settings/budget") });

  const [name, setName] = useState(initial.name);
  const [language, setLanguage] = useState<ProjectLanguage>(initial.language);
  const [budget, setBudget] = useState(String(initial.budget_limit));
  const [modes, setModes] = useState<string[]>(initial.modes);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [confirmId, setConfirmId] = useState("");
  // 저장에 성공하면 바로 그 값을 기준으로 삼는다. 다시 불러오기 전에 나가도 '저장하지 않은 변경'으로 묻지 않는다.
  const [base, setBase] = useState(initial);

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["project", pid] });
    qc.invalidateQueries({ queryKey: ["projects"] });
    qc.invalidateQueries({ queryKey: ["overview", pid] });
  };
  const save = useMutation({
    mutationFn: () => api.patch<Project>(`/projects/${pid}`, { name, language, budget_limit: Number(budget), modes }),
    onSuccess: (p) => {
      setBase(p);
      invalidate();
      toast({ tone: "ok", message: tx("설정을 저장했어요 — 이 프로젝트에만 적용돼요.") });
    },
  });
  const archive = useMutation({
    mutationFn: () => api.post<Project>(`/projects/${pid}:archive`),
    onSuccess: (p) => {
      invalidate();
      toast({ tone: "neutral", message: tx("‘{0}’을 보관했어요.", p.name) });
      nav("/", { state: LEAVE });
    },
    onError: (e) => toast({ tone: "err", message: errorMessage(e) }),
  });
  const remove = useMutation({
    mutationFn: () => api.del<Project & { restorable_days: number }>(`/projects/${pid}?confirm=${encodeURIComponent(confirmId)}`),
    onSuccess: (p) => {
      invalidate();
      setConfirmOpen(false);
      toast({
        tone: "neutral",
        message: tx("‘{0}’을 휴지통으로 옮겼어요 — {1}일 안에 되돌릴 수 있어요.", p.name, p.restorable_days),
        action: { label: tx("되돌리기"), onClick: () => api.post(`/projects/${p.id}:restore`).then(invalidate) },
      });
      nav("/", { state: LEAVE });
    },
  });

  const appLimit = appBudget.data?.app_limit ?? 0;
  const budgetNum = Number(budget);
  const budgetError = Number.isNaN(budgetNum) || budgetNum < 0 ? tx("0 이상의 숫자를 입력하세요") : budgetNum > appLimit ? tx("앱 한도({0}원)보다 클 수 없어요", appLimit.toLocaleString("ko-KR")) : null;
  const toggleMode = (m: string) => setModes((xs) => (xs.includes(m) ? xs.filter((x) => x !== m) : [...xs, m]));

  const dirty = name !== base.name || language !== base.language || budget !== String(base.budget_limit) || [...modes].sort().join() !== [...base.modes].sort().join();

  return (
    <div className="page">
      <UnsavedGuard dirty={dirty} />
      <header className="page__head">
        <div>
          <h1 className="page__title">{tx("프로젝트 설정")}</h1>
          <p className="page__sub">{tx("이 프로젝트에만 적용돼요. 다른 프로젝트에는 전파되지 않아요.")}</p>
        </div>
      </header>
      <LoadProblems queries={[appBudget]} />

      <Card title={tx("일반")}>
        <TextField id="p-name" label={tx("이름")} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />
        <SelectField
          id="p-lang"
          label={tx("자료 언어")}
          value={language}
          onChange={(e) => setLanguage(e.target.value as ProjectLanguage)}
          options={[
            { value: "ko", label: tx("한국어") },
            { value: "en", label: tx("영어") },
            { value: "mixed", label: tx("한국어·영어 섞임") },
          ]}
        />
        <fieldset className="field">
          <legend className="field__label">{tx("방식")}</legend>
          <Checkbox id="m-build" label={tx("구축")} checked={modes.includes("build")} onChange={() => toggleMode("build")} />
          <Checkbox id="m-eval" label={tx("평가")} checked={modes.includes("evaluate")} onChange={() => toggleMode("evaluate")} />
        </fieldset>
      </Card>

      <Card title={tx("모델·비용")}>
        <TextField
          id="p-budget"
          label={tx("프로젝트 비용 한도(원)")}
          inputMode="numeric"
          value={budget}
          onChange={(e) => setBudget(e.target.value)}
          error={budgetError}
          hint={
            <>
              {tx("앱 한도 {0}원 이하 ·", appLimit.toLocaleString("ko-KR"))}{" "}<Link to="/settings/budget">{tx("앱 비용 설정")}</Link>
            </>
          }
        />
        <p className="muted">{tx("사용할 모델은 Builder에서 선택해요.")}{" "}<Link to="/settings/library">{tx("설치 모델·사용처 보기")}</Link></p>
      </Card>

      {save.isError && <Notice tone="err">{errorMessage(save.error)}</Notice>}
      <div className="row">
        <Button variant="primary" onClick={() => save.mutate()} disabled={!!budgetError || modes.length === 0 || !name.trim() || save.isPending}>
          {save.isPending ? tx("저장 중…") : tx("변경 저장")}
        </Button>
      </div>

      <ProjectArchiveActions pid={pid} />

      <Card title={tx("위험 구역")} className="danger-zone">
        <p className="muted">{tx("보관하면 목록에서 숨겨지고, 삭제하면 휴지통에서 30일 동안 되돌릴 수 있어요.")}</p>
        <div className="row">
          <Button onClick={() => archive.mutate()}>{tx("보관")}</Button>
          <Button variant="danger" onClick={() => { setConfirmId(""); setConfirmOpen(true); }}>
            {tx("삭제…")}
          </Button>
        </div>
      </Card>

      <Modal
        open={confirmOpen}
        onOpenChange={setConfirmOpen}
        title={tx("프로젝트를 휴지통으로 옮길까요?")}
        description={tx("원문·색인·평가 기록이 함께 옮겨져요. 30일 안에 되돌릴 수 있어요. 확인하려면 프로젝트 ID {0}를 입력하세요.", pid)}
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirmOpen(false)}>
              {tx("취소")}
            </Button>
            <Button variant="danger" disabled={confirmId !== pid || remove.isPending} onClick={() => remove.mutate()}>
              {tx("휴지통으로 옮기기")}
            </Button>
          </>
        }
      >
        <TextField id="confirm-id" label={tx("프로젝트 ID")} value={confirmId} onChange={(e) => setConfirmId(e.target.value)} autoComplete="off" />
        {remove.isError && <Notice tone="err">{errorMessage(remove.error)}</Notice>}
      </Modal>
    </div>
  );
}
