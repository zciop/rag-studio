// ST02 앱 설정 · AI 모델·API (제공자 연결·연결 테스트·단가표). 키 값은 저장하지 않고 환경 변수 이름만.
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, errorMessage, type PriceItem, type Project, type ProviderItem } from "../api/client";
import { Badge, Button, Card, Checkbox, Notice, SelectField, Spinner, TextField } from "../components/ui";
import { useToast } from "../components/Toast";

const KIND_LABEL = { ollama: "Ollama (로컬·무료)", openai_compat: "OpenAI 호환 (유료)", anthropic: "Anthropic (유료)" } as const;

// Phase 2 슬롯: Nebius Token Factory 직결 프리셋(제3자 라우터 없음). 기본 꺼짐 — 저장 후 표에서 켜고, 키는 환경 변수에만 둔다.
const PROVIDER_PRESETS: { id: string; label: string; item: ProviderItem }[] = [
  {
    id: "nebius",
    label: "Nebius Token Factory (OpenAI 호환·유료)",
    item: {
      id: "nebius",
      kind: "openai_compat",
      base_url: "https://api.tokenfactory.nebius.com/v1",
      api_key_env: "NEBIUS_API_KEY",
      enabled: false,
    },
  },
];

export function ModelsSettings() {
  const qc = useQueryClient();
  const toast = useToast();
  const providers = useQuery({ queryKey: ["settings", "providers"], queryFn: () => api.get<{ items: ProviderItem[] }>("/settings/providers") });
  const pricing = useQuery({ queryKey: ["settings", "pricing"], queryFn: () => api.get<{ items: PriceItem[] }>("/settings/pricing") });
  const projects = useQuery({ queryKey: ["projects", "updated"], queryFn: () => api.get<Project[]>("/projects?sort=updated") });
  const [testProject, setTestProject] = useState("");
  const [paidConfirmed, setPaidConfirmed] = useState(false);
  const save = useMutation({
    mutationFn: ({ section, items }: { section: "providers" | "pricing"; items: unknown[] }) => api.patch(`/settings/${section}`, { items }),
    onSuccess: (_, v) => {
      qc.invalidateQueries({ queryKey: ["settings", v.section] });
      toast({ tone: "ok", message: "저장했어요." });
    },
    onError: (e) => toast({ tone: "err", message: errorMessage(e) }),
  });

  const [draft, setDraft] = useState<ProviderItem>({ id: "", kind: "openai_compat", base_url: "https://", api_key_env: "", enabled: true });
  const [price, setPrice] = useState({ provider_kind: "openai_compat" as PriceItem["provider_kind"], model: "", input_per_1k: "", output_per_1k: "" });
  const [testModel, setTestModel] = useState<Record<string, string>>({});
  const [testResult, setTestResult] = useState<Record<string, string>>({});

  const test = useMutation({
    mutationFn: ({ id, confirm }: { id: string; confirm: boolean }) => api.post<{ ok: boolean; message: string; code?: string }>(`/providers/${id}:test`, { model: testModel[id] ?? "", confirm, project_id: confirm ? testProject : undefined }),
    onSuccess: (r, v) => setTestResult((x) => ({ ...x, [v.id]: r.ok ? "연결됐어요" : `${r.message} (${r.code})` })),
    onError: (e, v) => setTestResult((x) => ({ ...x, [v.id]: e instanceof ApiError ? e.body.message : errorMessage(e) })),
  });

  if (providers.isError || pricing.isError) return <Notice tone="err">{errorMessage(providers.error ?? pricing.error)} <Button size="sm" onClick={() => { void providers.refetch(); void pricing.refetch(); }}>다시 시도</Button></Notice>;
  if (!providers.data || !pricing.data) return <Spinner />;
  const items = providers.data.items;
  const prices = pricing.data.items;

  return (
    <>
      <Card title="제공자">
        <p className="muted">키 값은 저장하지 않아요. 키가 든 환경 변수 이름만 적고, 실제 키는 이 PC의 환경 변수에 넣으세요.</p>
        {items.some((p) => p.kind !== "ollama") && (
          <>
            <SelectField id="provider-test-project" label="유료 테스트 비용을 기록할 프로젝트" value={testProject}
              onChange={(e) => { setTestProject(e.target.value); setPaidConfirmed(false); }}
              options={[{ value: "", label: "프로젝트 선택" }, ...(projects.data ?? []).map((p) => ({ value: p.id, label: p.name }))]} />
            {projects.isError && <Notice tone="err">{errorMessage(projects.error)}</Notice>}
            <Checkbox id="provider-test-confirm" label="유료 테스트 1회에 입력·출력 비용이 발생할 수 있음을 확인했어요"
              checked={paidConfirmed} onChange={(e) => setPaidConfirmed(e.target.checked)} />
          </>
        )}
        <table className="table">
          <thead>
            <tr>
              <th>ID</th>
              <th>종류</th>
              <th>주소</th>
              <th>키 위치</th>
              <th>상태</th>
              <th>연결 테스트</th>
            </tr>
          </thead>
          <tbody>
            {items.map((p) => (
              <tr key={p.id}>
                <td className="mono">{p.id}</td>
                <td>
                  {KIND_LABEL[p.kind]} {p.kind !== "ollama" && <Badge tone="warn">유료</Badge>}
                </td>
                <td className="mono">{p.base_url}</td>
                <td className="mono">{p.api_key_env ?? "—"}</td>
                <td>
                  <Checkbox
                    id={`pv-enabled-${p.id}`}
                    label={p.enabled ? "켜짐" : "꺼짐"}
                    checked={p.enabled}
                    onChange={(e) => save.mutate({ section: "providers", items: items.map((x) => (x.id === p.id ? { ...x, enabled: e.target.checked } : x)) })}
                  />
                </td>
                <td>
                  <div className="row">
                    <input className="input" aria-label={`${p.id} 테스트 모델`} placeholder="모델 이름" value={testModel[p.id] ?? ""} onChange={(e) => { setTestModel((x) => ({ ...x, [p.id]: e.target.value })); setPaidConfirmed(false); }} />
                    <Button size="sm" disabled={!p.enabled || !testModel[p.id] || test.isPending || (p.kind !== "ollama" && (!testProject || !paidConfirmed))} onClick={() => { test.mutate({ id: p.id, confirm: p.kind !== "ollama" && paidConfirmed }); setPaidConfirmed(false); }}>
                      테스트
                    </Button>
                  </div>
                  {testResult[p.id] && (
                    <p className="field__hint" role="status">
                      {testResult[p.id]}
                    </p>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <h3 className="section-title">제공자 추가</h3>
        <div className="row">
          {PROVIDER_PRESETS.map((preset) => (
            <Button key={preset.id} size="sm" onClick={() => setDraft({ ...preset.item })}>{preset.label} 프리셋</Button>
          ))}
          <span className="muted">프리셋은 기본 꺼짐이에요 — 저장한 뒤 표에서 켜고, 유료 호출 전에는 단가와 외부 전송 설정을 확인하세요.</span>
        </div>
        <div className="grid-3">
          <TextField id="pv-id" label="ID" value={draft.id} onChange={(e) => setDraft({ ...draft, id: e.target.value })} hint="영문 소문자, 예: openai" />
          <SelectField id="pv-kind" label="종류" value={draft.kind} onChange={(e) => setDraft({ ...draft, kind: e.target.value as ProviderItem["kind"] })} options={Object.entries(KIND_LABEL).map(([value, label]) => ({ value, label }))} />
          <TextField id="pv-url" label="주소" value={draft.base_url} onChange={(e) => setDraft({ ...draft, base_url: e.target.value })} />
          <TextField id="pv-env" label="키 환경 변수 이름" value={draft.api_key_env ?? ""} onChange={(e) => setDraft({ ...draft, api_key_env: e.target.value })} hint="예: OPENAI_API_KEY — 키 값 자체를 넣지 마세요" />
        </div>
        <Checkbox id="pv-enabled" label="지금 켜기 (기본은 꺼짐 — 켜기 전까지 호출하지 않아요)" checked={draft.enabled} onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} />
        <Button
          variant="primary"
          disabled={!draft.id || save.isPending}
          onClick={() => save.mutate({ section: "providers", items: [...items, { ...draft, api_key_env: draft.api_key_env || null }] })}
        >
          추가
        </Button>
      </Card>

      <Card title="단가표">
        <p className="muted">유료 호출 전 예상 비용을 계산하는 데 써요. 단가가 없으면 비용을 추정할 수 없어 호출하지 않아요. 단가를 확인한 날짜가 함께 기록돼요.</p>
        {prices.length === 0 ? (
          <Notice>아직 단가가 없어요 — 유료 제공자는 단가를 넣어야 쓸 수 있어요.</Notice>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>종류</th>
                <th>모델</th>
                <th>입력 1K</th>
                <th>출력 1K</th>
                <th>확인한 날</th>
              </tr>
            </thead>
            <tbody>
              {prices.map((x) => (
                <tr key={`${x.provider_kind}-${x.model}`}>
                  <td>{x.provider_kind}</td>
                  <td className="mono">{x.model}</td>
                  <td>{x.input_per_1k}원</td>
                  <td>{x.output_per_1k}원</td>
                  <td>{x.updated_at}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <div className="grid-3">
          <SelectField id="pr-kind" label="종류" value={price.provider_kind} onChange={(e) => setPrice({ ...price, provider_kind: e.target.value as PriceItem["provider_kind"] })} options={[{ value: "openai_compat", label: "OpenAI 호환" }, { value: "anthropic", label: "Anthropic" }]} />
          <TextField id="pr-model" label="모델" value={price.model} onChange={(e) => setPrice({ ...price, model: e.target.value })} />
          <TextField id="pr-in" label="입력 1,000토큰당(원)" inputMode="decimal" value={price.input_per_1k} onChange={(e) => setPrice({ ...price, input_per_1k: e.target.value })} />
          <TextField id="pr-out" label="출력 1,000토큰당(원)" inputMode="decimal" value={price.output_per_1k} onChange={(e) => setPrice({ ...price, output_per_1k: e.target.value })} />
        </div>
        <Button
          variant="primary"
          disabled={!price.model || price.input_per_1k === "" || price.output_per_1k === "" || save.isPending}
          onClick={() =>
            save.mutate({
              section: "pricing",
              items: [...prices, { provider_kind: price.provider_kind, model: price.model, input_per_1k: Number(price.input_per_1k), output_per_1k: Number(price.output_per_1k), updated_at: new Date().toISOString().slice(0, 10) }],
            })
          }
        >
          단가 추가
        </Button>
      </Card>
    </>
  );
}
