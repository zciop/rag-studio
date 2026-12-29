import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CounterfactualCard, fieldLabel } from "./CounterfactualCard";
import { setTxLang } from "../../i18n/tx";
import type { CounterfactualConfounders, CounterfactualReport, ExperimentCandidate } from "../../api/client";

const cand = (id: string, label: string, extra: Partial<ExperimentCandidate> = {}): ExperimentCandidate => ({
  id, label, version_id: `v_${id}`, version_seq: label === "A" ? 1 : 2, evaluation_id: `ev_${id}`, job_id: `j_${id}`, status: "succeeded", error: null,
  executed: 4, total: 4, metrics: {}, latency_ms: { p50: 10, p95: 20 }, failures: 0, runs: 1, ...extra,
});
const CANDS = [cand("c1", "A"), cand("c2", "B")];

const field = (name: string, status: "same" | "differs" | "unknown", confounder = false, baseline: unknown = 1, candidate: unknown = 1) =>
  ({ field: name, role: "fixed" as const, status, baseline, candidate, confounder });

const conf = (extra: Partial<CounterfactualConfounders> = {}): CounterfactualConfounders => ({
  fields: [field("config_hash", "differs", false, "aaa", "bbb"), field("snapshot_id", "same"), field("seed", "differs", true, 7, 8), field("judge", "unknown", false, null, null)],
  intervention: { config_same: false, spec_changes: [{ kind: "param_changed", node: "bm25", path: "params.k", a: 5, b: 10 }], variables: ["bm25.params.k"] },
  confounders: ["seed"],
  unknown: ["judge"],
  ...extra,
});

const arm = (id: string, label: string) => ({ candidate_id: id, label, version_id: `v_${id}`, evaluation_id: `ev_${id}`, config_hash: id, rerun_of: null });

function report(extra: Partial<CounterfactualReport> = {}): CounterfactualReport {
  return {
    schema_version: "counterfactual.v1",
    experiment_id: "x",
    metric: "ndcg",
    baseline: arm("c1", "A"),
    candidate: arm("c2", "B"),
    paired: {
      n: 10,
      transitions: { pass_pass: 4, pass_fail: 1, fail_pass: 3, fail_fail: 2 },
      flipped: 4,
      pass_rate: { baseline: 0.5, candidate: 0.7, delta: 0.2 },
      metric: { name: "ndcg", n: 10, baseline: 0.5, candidate: 0.6, delta: 0.1, changed_cases: 4, ci95: [-0.02, 0.21], p_value: 0.12, significant: false, small_sample: true, seed: 1 },
      cases: [],
    },
    negative_control: { run: false, status: "missing", arm: null },
    confounders: conf(),
    verdict: {
      controlled: false,
      evidence: false,
      adoptable: false,
      reasons: [
        "음성 대조군을 돌리지 않았어요 — 기준 A를 다시 실행해 대조군을 만드세요",
        "개입 말고도 달라진 조건이 있어요: seed",
        "기록이 없어 같은지 알 수 없는 조건이 있어요: judge",
        "개입 전후 차이를 확인하지 못했어요(95% 구간이 0을 포함하거나 채점 문항 없음)",
      ],
      warnings: ["표본이 작아요(채점 문항 30개 미만)"],
      note: "구성 적용은 기존 적용 기준(adoption)으로만 판단해요. 같은 평가셋 안의 비교라 독립 자료 검증은 아니에요",
    },
    ...extra,
  };
}

function respond(status: number, body: object) {
  const fetcher = vi.fn((url: RequestInfo | URL) => {
    void url;
    return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
  });
  vi.stubGlobal("fetch", fetcher);
  return fetcher;
}

function show(candidates: ExperimentCandidate[] = CANDS) {
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><CounterfactualCard pid="p" xid="x" candidates={candidates} /></QueryClientProvider>);
}

afterEach(() => {
  vi.unstubAllGlobals();
  act(() => setTxLang("ko"));
});

describe("CounterfactualCard", () => {
  it("누르기 전에는 부르지 않고, 누르면 2×2 전이 수와 지표 차이를 보인다", async () => {
    const fetcher = respond(200, { data: report() });
    const view = show();
    expect(fetcher).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "보고 보기" }));
    expect(await screen.findByText("A → B · 같은 질문 10개")).toBeInTheDocument();
    expect(String(fetcher.mock.calls[0]?.[0])).toContain("/projects/p/experiments/x/counterfactual");
    expect(String(fetcher.mock.calls[0]?.[0])).not.toContain("candidate=");
    const cell = (key: string) => view.container.querySelector(`td[data-transition="${key}"]`)!.textContent;
    expect(cell("pass_pass")).toBe("4 통과→통과");
    expect(cell("pass_fail")).toBe("1 통과→실패");
    expect(cell("fail_pass")).toBe("3 실패→통과");
    expect(cell("fail_fail")).toBe("2 실패→실패");
    expect(view.container.textContent).toContain("바뀐 문항 4개 · 통과율 50% → 70%");
    expect(view.container.textContent).toContain("nDCG: 0.5000 → 0.6000 · 차이 +0.1000 (95% 구간 -0.0200 ~ +0.2100) · p=0.120 · 채점 10문항");
    expect(screen.getByText("채점 문항이 10개라 표본이 작아요", { exact: false })).toBeInTheDocument();
    expect(view.container.textContent).toContain("바꾼 것(개입): bm25.params.k");
  });

  it("근거가 아니면 '아직 근거로 쓸 수 없어요'와 이유를, 대조군이 없으면 '없음'을 보인다", async () => {
    respond(200, { data: report() });
    const view = show();
    fireEvent.click(screen.getByRole("button", { name: "보고 보기" }));
    expect(await screen.findByText("아직 근거로 쓸 수 없어요")).toBeInTheDocument();
    expect(screen.getByText("근거로 쓰지 않아요")).toBeInTheDocument();
    expect(screen.getByText("음성 대조군을 돌리지 않았어요 — 기준 A를 다시 실행해 대조군을 만드세요")).toBeInTheDocument();
    const control = view.container.querySelector('section[data-control="missing"]')!;
    expect(control.textContent).toContain("없음");
    expect(control.textContent).toContain("아무것도 바꾸지 않은 다시 실행이 없어요");
    // 교란 변수는 confounder로 표시된 것과 기록 없는 것만 보인다. 같은 조건·개입 변수는 목록에 없다.
    const items = [...view.container.querySelectorAll("ul.stack li")].map((li) => li.textContent);
    expect(items).toHaveLength(2);
    expect(items[0]).toContain("seed");
    expect(items[0]).toContain("기준 7 · 후보 8");
    expect(items[1]).toContain("판정기");
    expect(items[1]).toContain("기록 없음");
    expect(view.container.textContent).toContain("적용 기준만 정해요");
    expect(view.container.textContent).not.toContain("통제된 비교에서 차이가 확인됐어요");
  });

  it("대조군이 통과하고 교란이 없으면 통제된 비교라고 말하되, 독립 검증이 아니라고 덧붙인다", async () => {
    const clean = conf({ fields: [field("config_hash", "differs", false, "a", "b"), field("seed", "same")], confounders: [], unknown: [] });
    respond(200, { data: report({
      negative_control: { run: true, status: "passed", arm: { ...arm("c3", "A"), kind: "rerun" }, flipped: 0, changed_cases: 0, metric_delta: 0 },
      confounders: clean,
      verdict: { controlled: true, evidence: true, adoptable: true, reasons: [], warnings: [], note: "" },
    }) });
    const view = show();
    fireEvent.click(screen.getByRole("button", { name: "보고 보기" }));
    expect(await screen.findByText("통제된 비교에서 차이가 확인됐어요")).toBeInTheDocument();
    expect(screen.getByText("같은 평가셋 안의 비교라 독립 자료로 검증한 것은 아니에요.")).toBeInTheDocument();
    expect(view.container.querySelector('section[data-control="passed"]')!.textContent).toContain("실행함·통과");
    expect(view.container.textContent).toContain("확인한 조건 2개 중 개입 말고 달라진 조건은 없어요.");
    expect(view.container.textContent).not.toContain("아직 근거로 쓸 수 없어요");
  });

  it("후보를 고르면 candidate로 보낸다", async () => {
    const fetcher = respond(200, { data: report() });
    show([...CANDS, cand("c4", "C")]);
    fireEvent.change(screen.getByLabelText("비교할 후보"), { target: { value: "c4" } });
    fireEvent.click(screen.getByRole("button", { name: "보고 보기" }));
    await screen.findByText("A → B · 같은 질문 10개");
    expect(String(fetcher.mock.calls.at(-1)?.[0])).toContain("counterfactual?candidate=c4");
  });

  it("409 오류는 할 일로 바꿔 보이고, 짝을 지을 수 없으면 이유를 함께 보인다", async () => {
    respond(409, { error: { code: "NO_INTERVENTION_ARM", message: "기준과 구성이 다른 후보가 없어요 — 바꾼 구성을 후보로 넣으세요", retryable: false, request_id: "r" } });
    const first = show();
    fireEvent.click(screen.getByRole("button", { name: "보고 보기" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("기준과 구성이 다른 후보를 먼저 넣어 주세요.");
    first.unmount();
    vi.unstubAllGlobals();
    respond(409, { error: { code: "COUNTERFACTUAL_UNPAIRED", message: "같은 질문·같은 스냅샷으로 잰 평가끼리만 반사실 비교를 해요: 스냅샷이 달라요", retryable: false, request_id: "r", details: { reasons: ["스냅샷이 달라요"] } } });
    act(() => setTxLang("en"));
    const view = show();
    fireEvent.click(screen.getByRole("button", { name: "Show report" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Only candidates measured on the same questions and snapshot can be compared.");
    expect(alert).toHaveTextContent("The snapshots differ");
    expect(view.container.textContent).not.toMatch(/[가-힣]/);
  });

  it("끝난 후보가 2개 미만이면 빈 상태를 보이고 부르지 않는다", () => {
    const fetcher = respond(200, { data: report() });
    show([cand("c1", "A"), cand("c2", "B", { status: "running", executed: 1 })]);
    expect(screen.getByText("아직 비교할 후보가 없어요")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "보고 보기" })).toBeNull();
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("영어 화면에는 한국어가 남지 않는다(서버가 보낸 판정 이유 포함)", async () => {
    act(() => setTxLang("en"));
    respond(200, { data: report() });
    const view = show();
    fireEvent.click(screen.getByRole("button", { name: "Show report" }));
    expect(await screen.findByText("This can't be used as evidence yet")).toBeInTheDocument();
    expect(view.container.textContent).toContain("No negative control was run.");
    expect(view.container.textContent).toContain("Conditions other than the intervention changed: seed");
    expect(view.container.textContent).toContain("pass→fail");
    expect(view.container.textContent).not.toMatch(/[가-힣]/);
  });

  it("서버가 기록하는 모든 조건에 두 언어 이름이 있다", () => {
    const named = ["config_hash", "snapshot_id", "index_id", "dataset_id", "dataset_version", "split", "case_set", "case_input_sha256", "conversation", "mode", "metrics", "metric_def_version",
      "answer_rules_version", "judge", "limits", "execution_cache", "external", "models", "prompt_sha256", "code_sha256", "code_mixed", "environment_sha256", "source_revisions"];
    expect(named.map(fieldLabel).every((x) => /[가-힣]/.test(x))).toBe(true);
    act(() => setTxLang("en"));
    const en = named.map(fieldLabel);
    expect(en.every((x) => !/[가-힣]/.test(x))).toBe(true);
    expect(new Set(en).size).toBe(named.length);
    expect(fieldLabel("k")).toBe("k");
  });
});
