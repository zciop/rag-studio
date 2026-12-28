// G02 새 프로젝트 (모달 2단계)
import { useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type BudgetSettings, type NameCheck, type Project, type ProjectLanguage, type ProjectMode } from "../api/client";
import { Button, Notice, SelectField, TextField } from "../components/ui";
import { Modal } from "../components/Modal";
import { tx, useLang, sx, templateText } from "../i18n/tx";

const CHOICES: { value: ProjectMode; title: string; body: string }[] = [
  { value: "build", get title() { return tx("자료 추가부터"); }, get body() { return tx("문서를 넣고 구성을 만들어요"); } },
  { value: "evaluate", get title() { return tx("외부 RAG 연결부터"); }, get body() { return tx("이미 만든 RAG를 평가해요"); } },
  { value: "template", get title() { return tx("템플릿부터"); }, get body() { return tx("저장한 구성으로 시작해요"); } },
];

/** 이름을 고민하지 않고 시작하게, 이미 쓰지 않는 이름을 제안한다. */
function suggestName(used: string[]): string {
  for (let n = 1; ; n += 1) {
    const name = tx("새 RAG {0}", n);
    if (!used.includes(name)) return name;
  }
}

function newKey() {
  return typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`;
}

export function NewProjectModal({ mode, onClose, templateId }: { mode: ProjectMode | null; onClose: () => void; templateId?: string }) {
  // 열 때마다 새로 마운트해 입력·멱등 키를 초기화한다(취소 시 아무것도 만들지 않음).
  return mode === null ? null : <NewProjectDialog initialMode={mode} onClose={onClose} templateId={templateId} />;
}

function NewProjectDialog({ initialMode, onClose, templateId }: { initialMode: ProjectMode; onClose: () => void; templateId?: string }) {
  useLang();
  const open = true;
  const nav = useNavigate();
  const qc = useQueryClient();
  const [step, setStep] = useState<1 | 2>(1);
  const [name, setName] = useState(() => suggestName(qc.getQueriesData<Project[]>({ queryKey: ["projects"] }).flatMap(([, list]) => list ?? []).map((p) => p.name)));
  const [start, setStart] = useState<ProjectMode>(initialMode);
  const [template, setTemplate] = useState(templateId ?? "");
  const templates = useQuery({ queryKey: ["templates"], queryFn: () => api.get<{ id: string; name: string; source: string }[]>("/templates"), enabled: start === "template" });
  const [language, setLanguage] = useState<ProjectLanguage>("ko");
  const [budget, setBudget] = useState("0");
  const [created, setCreated] = useState<Project | null>(null);
  const idem = useRef(newKey());
  const submitting = useRef(false);


  const appBudget = useQuery({ queryKey: ["settings", "budget"], queryFn: () => api.get<BudgetSettings>("/settings/budget"), enabled: open });
  const check = useQuery({
    queryKey: ["check-name", name],
    queryFn: () => api.get<NameCheck>(`/projects:check-name?name=${encodeURIComponent(name)}`),
    enabled: open && name.length > 0,
  });

  const budgetNum = Number(budget);
  const appLimit = appBudget.data?.app_limit ?? 0;
  const budgetError = (() => {
    if (budget.trim() === "" || Number.isNaN(budgetNum) || budgetNum < 0) return tx("0 이상의 숫자를 입력하세요");
    if (budgetNum > appLimit) return tx("앱 한도({0}원)보다 클 수 없어요", appLimit.toLocaleString("ko-KR"));
    return null;
  })();

  const nameError = name.length > 0 && check.data && !check.data.valid ? sx(check.data.message) : name.trim() === "" && name.length > 0 ? tx("이름을 입력하세요") : null;
  const canNext = name.trim().length > 0 && !!check.data?.valid && !!appBudget.data && !nameError && !budgetError && !check.isFetching && !check.isError && !appBudget.isError && (start !== "template" || !!template && !!templates.data?.some((t) => t.id === template));

  const create = useMutation({
    mutationFn: () =>
      api.post<Project>("/projects", { name, modes: [start], language, budget_limit: budgetNum, ...(start === "template" ? { template_id: template } : {}) }, { "Idempotency-Key": idem.current }),
    onError: () => { submitting.current = false; },
    onSuccess: (p) => {
      qc.invalidateQueries({ queryKey: ["projects"] });
      setCreated(p);
      if (start === "build") setStep(2);
      else {
        onClose();
        nav(`/projects/${p.id}`);
      }
    },
  });

  const submit = () => {
    if (step !== 1 || submitting.current || !canNext || create.isPending) return;
    submitting.current = true;
    create.mutate();
  };

  return (
    <Modal
      open={open}
      onOpenChange={(o) => { if (!o && !create.isPending) { onClose(); if (created) nav(`/projects/${created.id}`); } }}
      title={step === 1 ? tx("새 프로젝트 (1/2)") : tx("자료 추가 (2/2)")}
      description={step === 1 ? tx("이름과 시작 방식만 정하면 바로 시작해요. 나머지는 나중에 바꿀 수 있어요.") : undefined}
      footer={
        step === 1 ? (
          <>
            <Button variant="ghost" onClick={onClose} disabled={create.isPending}>
              {tx("취소")}
            </Button>
            <Button variant="primary" onClick={submit} disabled={!canNext || create.isPending}>
              {create.isPending ? tx("만드는 중…") : start === "build" ? tx("다음: 자료 추가") : tx("만들기")}
            </Button>
          </>
        ) : (
          <>
            <Button variant="ghost" onClick={(e) => { if (e.detail > 1) return; onClose(); if (created) nav(`/projects/${created.id}`); }}>
              {tx("나중에 추가")}
            </Button>
            <Button variant="primary" onClick={(e) => { if (e.detail > 1) return; if (created) { onClose(); nav(`/projects/${created.id}/sources`); } }}>{tx("자료 추가하기")}</Button>
          </>
        )
      }
    >
      {step === 1 ? (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            submit();
          }}
        >
          <TextField
            id="project-name"
            label={tx("이름")}
            autoFocus
            maxLength={200}
            value={name}
            onFocus={(e) => e.target.select()}
            hint={tx("자동으로 지은 이름이에요. 바꿔도 돼요.")}
            onChange={(e) => setName(e.target.value)}
            error={nameError}
            warning={!nameError && check.data?.duplicate ? sx(check.data.message) : null}
          />
          <fieldset className="field">
            <legend className="field__label">{tx("무엇부터 할까요?")}</legend>
            <div className="grid-3">
              {CHOICES.map((c) => (
                <button key={c.value} type="button" className="choice" aria-pressed={start === c.value} onClick={() => setStart(c.value)}>
                  <span className="choice__title">{c.title}</span>
                  <span className="choice__body">{c.body}</span>
                </button>
              ))}
            </div>
          </fieldset>
          {start === "template" && <><SelectField id="project-template" label={tx("시작 템플릿")} value={template} onChange={(e) => setTemplate(e.target.value)} options={[{ value: "", label: tx("템플릿 선택") }, ...(templates.data ?? []).map((t) => ({ value: t.id, label: templateText(t, t.name) }))]} hint={tx("구성만 복사하고 원문과 평가 결과는 가져오지 않아요.")} />{templates.isError && <Notice tone="err">{errorMessage(templates.error)}</Notice>}</>}
          <div className="grid-3">
            <SelectField
              id="project-language"
              label={tx("자료 언어")}
              value={language}
              onChange={(e) => setLanguage(e.target.value as ProjectLanguage)}
              options={[
                { value: "ko", label: tx("한국어") },
                { value: "en", label: tx("영어") },
                { value: "mixed", label: tx("한국어·영어 섞임") },
              ]}
            />
            <TextField
              id="project-budget"
              label={tx("비용 한도(원)")}
              inputMode="numeric"
              value={budget}
              onChange={(e) => setBudget(e.target.value)}
              error={budgetError}
              hint={tx("기본 0원 — 유료 API를 부르지 않아요")}
            />
          </div>
          {(check.isError || appBudget.isError) && <Notice tone="err">{errorMessage(check.error ?? appBudget.error)} <Button size="sm" onClick={() => { if (name) void check.refetch(); void appBudget.refetch(); }}>{tx("다시 시도")}</Button></Notice>}
          {create.isError && <Notice tone="err">{errorMessage(create.error)}</Notice>}
          <button type="submit" hidden aria-hidden="true" tabIndex={-1} />
        </form>
      ) : (
        <div className="drop" role="note">
          <p>
            {tx("‘{0}’을 만들었어요. 자료를 추가하면 파일을 읽고 검색에 사용할 수 있도록 처리해요.", created?.name)}
          </p>
          <p className="muted">{tx("‘자료 추가하기’로 자료 화면에 가거나 ‘나중에 추가’로 프로젝트 홈에서 이어서 작업하세요.")}</p>
        </div>
      )}
    </Modal>
  );
}
