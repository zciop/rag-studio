// ST02 앱 설정 · AI 모델·API (제공자 연결·연결 테스트·단가표). 키 값은 저장하지 않고 환경 변수 이름만.
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type PriceItem, type Project, type ProviderItem } from "../api/client";
import { Badge, Button, Card, Checkbox, Notice, SelectField, Spinner, TextField } from "../components/ui";
import { useToast } from "../components/Toast";
import { tx, useLang, sx } from "../i18n/tx";

const KIND_LABEL = { get ollama() { return tx("Ollama (로컬·무료)"); }, get openai_compat() { return tx("OpenAI 호환 (유료)"); }, get anthropic() { return tx("Anthropic (유료)"); } } as const;

// Phase 2 슬롯: Nebius Token Factory 직결 프리셋(제3자 라우터 없음). 기본 꺼짐 — 저장 후 표에서 켜고, 키는 환경 변수에만 둔다.
const PROVIDER_PRESETS: { id: string; label: string; item: ProviderItem }[] = [
  {
    id: "nebius",
    get label() { return tx("Nebius Token Factory (OpenAI 호환·유료)"); },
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
  useLang();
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
      toast({ tone: "ok", message: tx("저장했어요.") });
    },
    onError: (e) => toast({ tone: "err", message: errorMessage(e) }),
  });

  const [draft, setDraft] = useState<ProviderItem>({ id: "", kind: "openai_compat", base_url: "https://", api_key_env: "", enabled: true });
  const [price, setPrice] = useState({ provider_kind: "openai_compat" as PriceItem["provider_kind"], model: "", input_per_1k: "", output_per_1k: "" });
  const [testModel, setTestModel] = useState<Record<string, string>>({});
  const [testResult, setTestResult] = useState<Record<string, string>>({});

  const test = useMutation({
    mutationFn: ({ id, confirm }: { id: string; confirm: boolean }) => api.post<{ ok: boolean; message: string; code?: string }>(`/providers/${id}:test`, { model: testModel[id] ?? "", confirm, project_id: confirm ? testProject : undefined }),
    onSuccess: (r, v) => setTestResult((x) => ({ ...x, [v.id]: r.ok ? tx("연결됐어요") : `${sx(r.message)} (${r.code})` })),
    onError: (e, v) => setTestResult((x) => ({ ...x, [v.id]: errorMessage(e) })),
  });

  const [models, setModels] = useState<Record<string, { ok: boolean; text: string }>>({});
  const listModels = useMutation({
    mutationFn: (id: string) => api.post<{ ok: boolean; message?: string; code?: string; models?: string[]; expected?: { id: string; found: boolean; similar: string[] }[] }>(`/providers/${id}:models`),
    onSuccess: (r, id) => {
      const wanted = (r.expected ?? []).map((x) => x.found ? tx("{0} 있음", x.id) : x.similar.length > 0 ? tx("{0} 없음 · 비슷한 이름 {1}", x.id, x.similar.join(", ")) : tx("{0} 없음", x.id));
      const text = r.ok ? [tx("모델 {0}개", r.models?.length ?? 0), ...wanted].join(" · ") : `${sx(r.message)} (${r.code})`;
      setModels((x) => ({ ...x, [id]: { ok: r.ok, text } }));
    },
    onError: (e, id) => setModels((x) => ({ ...x, [id]: { ok: false, text: errorMessage(e) } })),
  });

  if (providers.isError || pricing.isError) return <Notice tone="err">{errorMessage(providers.error ?? pricing.error)} <Button size="sm" onClick={() => { void providers.refetch(); void pricing.refetch(); }}>{tx("다시 시도")}</Button></Notice>;
  if (!providers.data || !pricing.data) return <Spinner />;
  const items = providers.data.items;
  const prices = pricing.data.items;

  return (
    <>
      <Card title={tx("제공자")}>
        <p className="muted">{tx("키 값은 저장하지 않아요. 키가 든 환경 변수 이름만 적고, 실제 키는 이 PC의 환경 변수에 넣으세요.")}</p>
        {items.some((p) => p.kind !== "ollama") && (
          <>
            <SelectField id="provider-test-project" label={tx("유료 테스트 비용을 기록할 프로젝트")} value={testProject}
              onChange={(e) => { setTestProject(e.target.value); setPaidConfirmed(false); }}
              options={[{ value: "", label: tx("프로젝트 선택") }, ...(projects.data ?? []).map((p) => ({ value: p.id, label: p.name }))]} />
            {projects.isError && <Notice tone="err">{errorMessage(projects.error)}</Notice>}
            <Checkbox id="provider-test-confirm" label={tx("유료 테스트 1회에 입력·출력 비용이 발생할 수 있음을 확인했어요")}
              checked={paidConfirmed} onChange={(e) => setPaidConfirmed(e.target.checked)} />
          </>
        )}
        <div className="table-scroll" tabIndex={0}><table className="table">
          <thead>
            <tr>
              <th>ID</th>
              <th>{tx("종류")}</th>
              <th>{tx("주소")}</th>
              <th>{tx("키 위치")}</th>
              <th>{tx("상태")}</th>
              <th>{tx("연결 테스트")}</th>
            </tr>
          </thead>
          <tbody>
            {items.map((p) => (
              <tr key={p.id}>
                <td className="mono">{p.id}</td>
                <td>
                  {KIND_LABEL[p.kind]} {p.kind !== "ollama" && <Badge tone="warn">{tx("유료")}</Badge>}
                </td>
                <td className="mono">{p.base_url}</td>
                <td className="mono">{p.api_key_env ?? "—"}</td>
                <td>
                  <Checkbox
                    id={`pv-enabled-${p.id}`}
                    label={p.enabled ? tx("켜짐") : tx("꺼짐")}
                    checked={p.enabled}
                    onChange={(e) => save.mutate({ section: "providers", items: items.map((x) => (x.id === p.id ? { ...x, enabled: e.target.checked } : x)) })}
                  />
                </td>
                <td>
                  <div className="row">
                    <input className="input" aria-label={tx("{0} 테스트 모델", p.id)} placeholder={tx("모델 이름")} value={testModel[p.id] ?? ""} onChange={(e) => { setTestModel((x) => ({ ...x, [p.id]: e.target.value })); setPaidConfirmed(false); }} />
                    <Button size="sm" disabled={!p.enabled || !testModel[p.id] || test.isPending || (p.kind !== "ollama" && (!testProject || !paidConfirmed))} onClick={() => { test.mutate({ id: p.id, confirm: p.kind !== "ollama" && paidConfirmed }); setPaidConfirmed(false); }}>
                      {tx("테스트")}
                    </Button>
                  </div>
                  {p.kind === "openai_compat" && (
                    <Button size="sm" disabled={!p.enabled || listModels.isPending} onClick={() => listModels.mutate(p.id)}>{tx("모델 확인 (무료)")}</Button>
                  )}
                  {models[p.id] && <p className="field__hint" role="status">{models[p.id].text}</p>}
                  {testResult[p.id] && (
                    <p className="field__hint" role="status">
                      {testResult[p.id]}
                    </p>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table></div>
        <h3 className="section-title">{tx("제공자 추가")}</h3>
        <div className="row">
          {PROVIDER_PRESETS.map((preset) => (
            <Button key={preset.id} size="sm" onClick={() => setDraft({ ...preset.item })}>{tx("{0} 프리셋", preset.label)}</Button>
          ))}
          <span className="muted">{tx("프리셋은 기본 꺼짐이에요 — 저장한 뒤 표에서 켜고, 유료 호출 전에는 단가와 외부 전송 설정을 확인하세요.")}</span>
        </div>
        <div className="grid-3">
          <TextField id="pv-id" label="ID" value={draft.id} onChange={(e) => setDraft({ ...draft, id: e.target.value })} hint={tx("영문 소문자, 예: openai")} />
          <SelectField id="pv-kind" label={tx("종류")} value={draft.kind} onChange={(e) => setDraft({ ...draft, kind: e.target.value as ProviderItem["kind"] })} options={Object.entries(KIND_LABEL).map(([value, label]) => ({ value, label }))} />
          <TextField id="pv-url" label={tx("주소")} value={draft.base_url} onChange={(e) => setDraft({ ...draft, base_url: e.target.value })} />
          <TextField id="pv-env" label={tx("키 환경 변수 이름")} value={draft.api_key_env ?? ""} onChange={(e) => setDraft({ ...draft, api_key_env: e.target.value })} hint={tx("예: OPENAI_API_KEY — 키 값 자체를 넣지 마세요")} />
        </div>
        <Checkbox id="pv-enabled" label={tx("지금 켜기 (기본은 꺼짐 — 켜기 전까지 호출하지 않아요)")} checked={draft.enabled} onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} />
        <Button
          variant="primary"
          disabled={!draft.id || save.isPending}
          onClick={() => save.mutate({ section: "providers", items: [...items, { ...draft, api_key_env: draft.api_key_env || null }] })}
        >
          {tx("추가")}
        </Button>
      </Card>

      <Card title={tx("단가표")}>
        <p className="muted">{tx("유료 호출 전 예상 비용을 계산하는 데 써요. 단가가 없으면 비용을 추정할 수 없어 호출하지 않아요. 단가를 확인한 날짜가 함께 기록돼요.")}</p>
        {prices.length === 0 ? (
          <Notice>{tx("아직 단가가 없어요 — 유료 제공자는 단가를 넣어야 쓸 수 있어요.")}</Notice>
        ) : (
          <div className="table-scroll" tabIndex={0}><table className="table">
            <thead>
              <tr>
                <th>{tx("종류")}</th>
                <th>{tx("모델")}</th>
                <th>{tx("입력 1K")}</th>
                <th>{tx("출력 1K")}</th>
                <th>{tx("확인한 날")}</th>
              </tr>
            </thead>
            <tbody>
              {prices.map((x) => (
                <tr key={`${x.provider_kind}-${x.model}`}>
                  <td>{x.provider_kind}</td>
                  <td className="mono">{x.model}</td>
                  <td>{tx("{0}원", x.input_per_1k)}</td>
                  <td>{tx("{0}원", x.output_per_1k)}</td>
                  <td>{x.updated_at}</td>
                </tr>
              ))}
            </tbody>
          </table></div>
        )}
        <div className="grid-3">
          <SelectField id="pr-kind" label={tx("종류")} value={price.provider_kind} onChange={(e) => setPrice({ ...price, provider_kind: e.target.value as PriceItem["provider_kind"] })} options={[{ value: "openai_compat", label: tx("OpenAI 호환") }, { value: "anthropic", label: "Anthropic" }]} />
          <TextField id="pr-model" label={tx("모델")} value={price.model} onChange={(e) => setPrice({ ...price, model: e.target.value })} />
          <TextField id="pr-in" label={tx("입력 1,000토큰당(원)")} inputMode="decimal" value={price.input_per_1k} onChange={(e) => setPrice({ ...price, input_per_1k: e.target.value })} />
          <TextField id="pr-out" label={tx("출력 1,000토큰당(원)")} inputMode="decimal" value={price.output_per_1k} onChange={(e) => setPrice({ ...price, output_per_1k: e.target.value })} />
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
          {tx("단가 추가")}
        </Button>
      </Card>
    </>
  );
}
