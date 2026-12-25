// 실패 4태그 진단(PR #20 경량판) → 원클릭 수정 프리셋 diff → 같은 질문셋 재실행 → Before/After 영수증.
// 모든 값은 백엔드 failure-diagnosis·failure-receipt 응답에서만 온다(가짜 수치 금지, 외부 호출 없음).
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type CaseResultInfo } from "../../api/client";
import { Badge, Button, Card, Notice, Spinner } from "../../components/ui";
import { sx, tx, useLang } from "../../i18n/tx";

export type FailureTag = "retrieval_miss" | "table_parse_broken" | "unsupported_trap" | "threshold_too_strict";

const TAG_ORDER: FailureTag[] = ["unsupported_trap", "table_parse_broken", "retrieval_miss", "threshold_too_strict"];

const TAG_TEXT: Record<FailureTag, () => string> = {
  unsupported_trap: () => tx("근거 부족·함정"),
  table_parse_broken: () => tx("표 깨짐"),
  retrieval_miss: () => tx("검색 누락"),
  threshold_too_strict: () => tx("문턱 과민"),
};

// 프리셋 라벨·설명은 runtime/failure_diagnose.py의 문구와 같다.
const PRESET_TEXT: Record<FailureTag, { label: () => string; description: () => string }> = {
  retrieval_miss: {
    label: () => tx("top_k 상향"),
    description: () =>
      tx("검색 후보 수(retrieve.k)와 근거 수(answer.evidence_k)를 늘려 top-k 밖으로 밀린 기대 근거를 회수합니다."),
  },
  table_parse_broken: {
    label: () => tx("VL 복구 대상 지정"),
    description: () =>
      tx("표 구조가 깨졌거나 신뢰도가 낮은 문항의 case_id를 표 복구(VL) 대상으로 지정해 표를 다시 읽습니다."),
  },
  unsupported_trap: {
    label: () => tx("Reader Gate 활성화"),
    description: () => tx("근거 없는 함정·무근거 질문에 답하지 않도록 독해 게이트(reader_gate.enabled)를 켭니다."),
  },
  threshold_too_strict: {
    label: () => tx("문턱 완화"),
    description: () =>
      tx("게이트가 닫혀 보류된 문항이 통과하도록 독해 게이트 문턱을 P2-01B 실측 한 단계 아래 값으로 낮춥니다."),
  },
};

type PresetChange = { path: string; from: unknown; from_known: boolean; to: unknown };
type ApplyBlocker = { code: string; path?: string };

type FixItem = {
  tag: FailureTag;
  label: string;
  count: number;
  case_ids: string[];
  preset: { id: string; tag: FailureTag; label: string; description: string; changes: PresetChange[] };
  applicable: boolean;
  apply_blockers: ApplyBlocker[];
  target_nodes: string[];
};

type DiagnosedCase = {
  case_id: string;
  failed: boolean;
  tag: FailureTag | null;
  label: string | null;
  reason: string;
  evidence: Record<string, unknown>;
};

type RerunInfo = {
  evaluation_id: string;
  job_id: string | null;
  tag: FailureTag | null;
  label: string | null;
  preset_label: string | null;
  changes: PresetChange[];
  applied_nodes: string[];
  version_id: string | null;
  version_seq: number | null;
  status: "running" | "completed";
  executed: number;
  total: number;
  ended_at: string | null;
};

type FailureDiagnosis = {
  schema_version: string;
  run_id: string;
  evaluation_id: string;
  total: number;
  passed: number;
  failed: number;
  counts: Record<FailureTag, number>;
  untagged_failures: number;
  cases: DiagnosedCase[];
  fix_plan: FixItem[];
  current_params: Record<string, unknown>;
  latest_rerun: RerunInfo | null;
};

type ReceiptTag = {
  label: string;
  before: number;
  after: number;
  delta: number;
  resolved: number;
  stayed: number;
  moved_out: number;
  moved_in: number;
  new: number;
};

type Receipt = {
  schema_version: string;
  same_question_set: boolean;
  total: number;
  before_run: string;
  after_run: string;
  improved: number;
  regressed: number;
  unchanged: number;
  net_delta: number;
  improved_case_ids: string[];
  regressed_case_ids: string[];
  before: { run_id: string; passed: number; failed: number };
  after: { run_id: string; passed: number; failed: number };
  tags: Record<FailureTag, ReceiptTag>;
  untagged_failures: { before: number; after: number; delta: number };
};

type FixReceipt = {
  schema_version: string;
  before_evaluation_id: string;
  after_evaluation_id: string;
  fix: { tag?: FailureTag; label?: string; preset_label?: string; changes?: PresetChange[] } | null;
  receipt: Receipt;
  before: { passed: number; failed: number; counts: Record<FailureTag, number>; untagged_failures: number };
  after: { passed: number; failed: number; counts: Record<FailureTag, number>; untagged_failures: number };
};

type RerunStarted = {
  evaluation_id: string;
  job_id: string;
  source_evaluation_id: string;
  tag: FailureTag;
  changes: PresetChange[];
  applied_nodes: string[];
  version_id: string;
  version_seq: number;
};

type EvalProgress = { id: string; executed: number; total: number; ended_at: string | null };

function fmtValue(v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (Array.isArray(v)) return v.length ? v.join(", ") : "[]";
  return String(v);
}

function signed(n: number): string {
  return n > 0 ? `+${n}` : String(n);
}

function blockerText(b: ApplyBlocker): string {
  if (b.code === "PRESET_NOT_WIRED") {
    return tx("{0} 경로는 파이프라인 버전 설정에 없어 자동 재실행으로 적용할 수 없어요 — 수동으로 바꾼 뒤 다시 평가하세요.", b.path ?? "");
  }
  if (b.code === "NODE_MISSING") {
    return tx("이 구성을 바꿀 노드가 없어 자동 재실행으로 적용할 수 없어요({0}).", b.path ?? "");
  }
  if (b.code === "VALUE_OUT_OF_RANGE") {
    return tx("제안 값이 허용 범위를 넘어 자동으로 적용할 수 없어요({0}).", b.path ?? "");
  }
  return tx("이 프리셋은 지금 자동으로 적용할 수 없어요({0}).", b.path ?? b.code);
}

export function FailureDiagnosePanel({
  pid,
  eid,
  cases,
}: {
  pid: string;
  eid: string;
  cases: CaseResultInfo[];
}) {
  useLang();
  const qc = useQueryClient();
  const base = `/projects/${pid}/evaluations`;
  const diagPath = `${base}/${eid}/failure-diagnosis`;
  const [tracked, setTracked] = useState<string | null>(null);

  const diag = useQuery({ queryKey: ["failure-diagnosis", pid, eid], queryFn: () => api.get<FailureDiagnosis>(diagPath) });
  const latest = diag.data?.latest_rerun ?? null;
  const afterId = tracked ?? latest?.evaluation_id ?? null;

  const watch = useQuery({
    queryKey: ["failure-rerun", pid, afterId],
    enabled: !!afterId,
    queryFn: () => api.get<EvalProgress>(`${base}/${afterId}`),
    refetchInterval: (q) => (q.state.data?.ended_at ? false : 1000),
  });
  const doneAt = watch.data?.ended_at ?? null;

  useEffect(() => {
    if (doneAt && afterId) void qc.invalidateQueries({ queryKey: ["failure-diagnosis", pid, eid] });
  }, [doneAt, afterId, pid, eid, qc]);

  const receipt = useQuery({
    queryKey: ["failure-receipt", pid, eid, afterId],
    enabled: !!afterId && !!doneAt,
    queryFn: () => api.get<FixReceipt>(`${base}/${eid}/failure-receipt?after=${encodeURIComponent(afterId ?? "")}`),
  });

  const run = useMutation({
    mutationFn: (tag: FailureTag) => api.post<RerunStarted>(`${base}/${eid}/failure-fix`, { tag, confirmed: true }),
    onSuccess: (res) => {
      setTracked(res.evaluation_id);
      void qc.invalidateQueries({ queryKey: ["failure-diagnosis", pid, eid] });
    },
  });

  const caseLookup = new Map(cases.map((c) => [c.case_id, c]));
  const running = run.isPending || (!!watch.data && !watch.data.ended_at);
  const activeTag = latest?.tag ?? run.data?.tag ?? null;
  const activeLabel = latest?.label ?? null;

  if (diag.isLoading) {
    return (
      <Card title={tx("실패 4태그 진단")}>
        <Spinner />
      </Card>
    );
  }
  if (diag.isError || !diag.data) {
    return (
      <Card title={tx("실패 4태그 진단")}>
        <Notice tone="warn">{errorMessage(diag.error)}</Notice>
      </Card>
    );
  }
  const d = diag.data;

  return (
    <Card
      title={tx("실패 4태그 진단")}
      actions={<Badge tone="neutral">{tx("외부 호출 없음")}</Badge>}
    >
      <p className="field__hint">
        {tx("평가에서 실패한 문항을 4가지 원인으로 결정론적으로 나누고, 원인별 수정안(diff)을 미리 보여 줘요. 승인하면 같은 질문셋으로 바로 다시 평가해 Before/After 영수증을 만들어요.")}
      </p>

      {d.total === 0 ? (
        <Notice tone="neutral">{tx("아직 진단할 문항 결과가 없어요.")}</Notice>
      ) : (
        <>
          <div className="failure-tags" role="group" aria-label={tx("실패 4태그 건수")}>
            {TAG_ORDER.map((tag) => {
              const count = d.counts[tag] ?? 0;
              return (
                <div key={tag} className={`failure-tag${count > 0 ? " failure-tag--has" : ""}`} data-tag={tag}>
                  <Badge tone={count > 0 ? "warn" : "neutral"}>{TAG_TEXT[tag]()}</Badge>
                  <strong className="failure-tag__count mono">{count}</strong>
                </div>
              );
            })}
          </div>
          <p className="failure-summary muted">
            {tx("통과 {0}건 · 실패 {1}건 · 4태그 밖 실패 {2}건", d.passed, d.failed, d.untagged_failures)}
          </p>

          {d.failed === 0 ? (
            <Notice tone="ok">{tx("실패한 문항이 없어 4태그가 모두 0건이에요.")}</Notice>
          ) : d.fix_plan.length === 0 ? (
            <Notice tone="neutral">{tx("실패 문항이 모두 4태그 밖이에요. 문항 화면에서 원인을 확인하세요.")}</Notice>
          ) : (
            <div className="failure-fixes">
              <h3 className="failure-fixes__title">{tx("원인별 수정 프리셋")}</h3>
              {d.fix_plan.map((item) => {
                const preset = PRESET_TEXT[item.tag];
                const isThis = activeTag === item.tag;
                return (
                  <section key={item.tag} className="failure-fix" aria-label={`${TAG_TEXT[item.tag]()} · ${preset.label()}`}>
                    <header className="failure-fix__head">
                      <div className="failure-fix__titles">
                        <Badge tone="warn">{TAG_TEXT[item.tag]()}</Badge>
                        <strong className="failure-fix__preset">{preset.label()}</strong>
                        <span className="muted">{tx("{0}건", item.count)}</span>
                      </div>
                      {item.applicable ? (
                        <Button
                          variant="primary"
                          size="sm"
                          disabled={running}
                          onClick={() => run.mutate(item.tag)}
                        >
                          {isThis && running ? tx("재실행 중…") : tx("같은 질문셋 재실행")}
                        </Button>
                      ) : (
                        <Badge tone="neutral">{tx("수동 적용 필요")}</Badge>
                      )}
                    </header>
                    <p className="failure-fix__desc">{preset.description()}</p>
                    <table className="table failure-diff">
                      <thead>
                        <tr>
                          <th>{tx("경로")}</th>
                          <th>{tx("현재")}</th>
                          <th>{tx("제안")}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {item.preset.changes.map((c) => (
                          <tr key={c.path}>
                            <td className="mono failure-diff__path">{c.path}</td>
                            <td className="mono">
                              {c.from_known ? fmtValue(c.from) : <span className="muted">{tx("현재 값 미상")}</span>}
                            </td>
                            <td className="mono failure-diff__to">{fmtValue(c.to)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                    {item.applicable && item.target_nodes.length > 0 && (
                      <p className="field__hint">
                        {tx("적용 대상 노드: {0}", item.target_nodes.join(", "))}
                      </p>
                    )}
                    {item.apply_blockers.map((b, i) => (
                      <Notice key={`${b.code}-${i}`} tone="warn">
                        {blockerText(b)}
                      </Notice>
                    ))}
                    <p className="failure-fix__cases">
                      <span className="muted">{tx("해당 문항")}: </span>
                      {item.case_ids.map((cid) => {
                        const found = caseLookup.get(cid);
                        return found ? (
                          <Link key={cid} to={`${base}/${eid}/cases/${found.id}`} className="mono">
                            Q-{String(found.seq).padStart(3, "0")}{" "}
                          </Link>
                        ) : (
                          <span key={cid} className="mono">
                            {cid}{" "}
                          </span>
                        );
                      })}
                    </p>
                  </section>
                );
              })}
            </div>
          )}

          {run.isError && <Notice tone="warn">{errorMessage(run.error)}</Notice>}
          {run.isPending && (
            <Notice tone="progress">{tx("승인한 수정안으로 같은 질문셋 재실행을 준비하고 있어요…")}</Notice>
          )}
          {!!afterId && watch.data && !watch.data.ended_at && (
            <Notice tone="progress">
              {activeTag ? `${TAG_TEXT[activeTag]()} · ` : ""}
              {tx("같은 질문셋 재실행 중 — {0} / {1}문항", watch.data.executed, watch.data.total)}
            </Notice>
          )}
          {watch.isError && <Notice tone="warn">{errorMessage(watch.error)}</Notice>}
          {!!afterId && doneAt && receipt.isLoading && <Spinner />}
          {!!afterId && doneAt && receipt.isError && <Notice tone="warn">{errorMessage(receipt.error)}</Notice>}
          {!!afterId && doneAt && receipt.data && (
            <ReceiptCard data={receipt.data} pid={pid} eid={eid} cases={cases} applyTag={activeTag} applyLabel={activeLabel} />
          )}
        </>
      )}
    </Card>
  );
}

function ReceiptCard({
  data,
  pid,
  eid,
  cases,
  applyTag,
  applyLabel,
}: {
  data: FixReceipt;
  pid: string;
  eid: string;
  cases: CaseResultInfo[];
  applyTag: FailureTag | null;
  applyLabel: string | null;
}) {
  const rec = data.receipt;
  const base = `/projects/${pid}/evaluations`;
  const fixTag = (data.fix?.tag ?? applyTag) as FailureTag | null;
  const fixLabel = fixTag ? TAG_TEXT[fixTag]() : applyLabel ? sx(applyLabel) : null;
  const presetLabel = fixTag ? PRESET_TEXT[fixTag].label() : data.fix?.preset_label ? sx(data.fix.preset_label) : null;
  const byCase = new Map(cases.map((c) => [c.case_id, c]));
  const caseLink = (caseId: string) => {
    const c = byCase.get(caseId);
    return c ? `Q-${String(c.seq).padStart(3, "0")}` : caseId;
  };
  const deltaTone = rec.net_delta > 0 ? "ok" : rec.net_delta < 0 ? "warn" : "neutral";

  return (
    <section className="failure-receipt" aria-label={tx("Before/After 영수증")}>
      <header className="failure-receipt__head">
        <h3 className="failure-receipt__title">{tx("Before/After 영수증")}</h3>
        <Badge tone={deltaTone}>{tx("개선 {0} · 회귀 {1} · 순변화 {2}", rec.improved, rec.regressed, signed(rec.net_delta))}</Badge>
      </header>
      <p className="muted">
        {tx("같은 질문셋 {0}문항을 실제로 다시 실행한 결과예요. 외부 호출은 없어요.", rec.total)}
      </p>
      {(fixLabel || presetLabel) && (
        <p className="failure-receipt__fix">
          {tx("적용한 수정")}: {fixLabel ?? "—"}
          {presetLabel ? ` · ${presetLabel}` : ""}
        </p>
      )}

      <div className="failure-receipt__compare">
        <div className="failure-receipt__side">
          <span className="muted">{tx("이전")}</span>
          <strong className="mono">
            <Link to={`${base}/${rec.before_run}`}>{rec.before_run}</Link>
          </strong>
          <span>{tx("통과 {0} · 실패 {1}", rec.before.passed, rec.before.failed)}</span>
        </div>
        <span className="failure-receipt__arrow" aria-hidden="true">
          →
        </span>
        <div className="failure-receipt__side">
          <span className="muted">{tx("이후")}</span>
          <strong className="mono">
            <Link to={`${base}/${rec.after_run}`}>{rec.after_run}</Link>
          </strong>
          <span>{tx("통과 {0} · 실패 {1}", rec.after.passed, rec.after.failed)}</span>
        </div>
      </div>
      <p className="field__hint">
        {tx("변화 없는 문항 {0}건 · 순변화는 개선 − 회귀(양수면 실패 감소)예요.", rec.unchanged)}
      </p>

      <ul className="failure-receipt__tags">
        {TAG_ORDER.map((tag) => {
          const t = rec.tags[tag];
          return (
            <li key={tag} className="failure-receipt__tag">
              <div className="failure-receipt__tag-line">
                <Badge tone={t.after > 0 ? "warn" : t.before > 0 ? "ok" : "neutral"}>{TAG_TEXT[tag]()}</Badge>
                <span className="mono">
                  {t.before} → {t.after} ({signed(t.delta)})
                </span>
              </div>
              <span className="muted failure-receipt__tag-detail">
                {tx("해결 {0} · 유지 {1} · 이동 {2} · 유입 {3} · 신규 {4}", t.resolved, t.stayed, t.moved_out, t.moved_in, t.new)}
              </span>
            </li>
          );
        })}
      </ul>
      <p className="field__hint">
        {tx("4태그 밖 실패: 이전 {0} · 이후 {1} · 변화 {2}", rec.untagged_failures.before, rec.untagged_failures.after, signed(rec.untagged_failures.delta))}
      </p>
      {rec.improved_case_ids.length > 0 && (
        <p className="failure-receipt__ids">
          <span className="muted">{tx("개선된 문항")}: </span>
          <span className="mono">{rec.improved_case_ids.map(caseLink).join(", ")}</span>
        </p>
      )}
      {rec.regressed_case_ids.length > 0 && (
        <p className="failure-receipt__ids">
          <span className="muted">{tx("회귀한 문항")}: </span>
          <span className="mono">{rec.regressed_case_ids.map(caseLink).join(", ")}</span>
        </p>
      )}
      <div className="row wrap">
        <Link className="btn btn--secondary btn--sm" to={`${base}/${data.after_evaluation_id}`}>
          {tx("새 평가 열기")}
        </Link>
        <Link className="btn btn--ghost btn--sm" to={`${base}/${eid}`}>
          {tx("이전 평가")}
        </Link>
      </div>
    </section>
  );
}
