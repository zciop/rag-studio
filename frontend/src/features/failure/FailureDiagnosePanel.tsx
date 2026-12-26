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
  unsupported_trap: () => tx("근거 없이 답함"),
  table_parse_broken: () => tx("표를 잘못 읽음"),
  retrieval_miss: () => tx("검색 누락"),
  threshold_too_strict: () => tx("기준이 너무 엄격"),
};

// 프리셋 라벨·설명은 runtime/failure_diagnose.py의 문구와 같다.
const PRESET_TEXT: Record<FailureTag, { label: () => string; description: () => string }> = {
  retrieval_miss: {
    label: () => tx("찾는 문서 수 늘리기"),
    description: () =>
      tx("검색할 후보 수(retrieve.k)와 근거 수(answer.evidence_k)를 늘려, 순위 밖으로 밀린 정답 근거를 다시 찾아요."),
  },
  table_parse_broken: {
    label: () => tx("표 다시 읽기"),
    description: () =>
      tx("값을 믿기 어려워 보류한 표의 칸 때문에 답하지 못한 문항이에요. 결과가 없던 수식 칸은 다시 읽어 채울 수 있어요."),
  },
  unsupported_trap: {
    label: () => tx("근거 없으면 답하지 않기"),
    description: () => tx("근거가 없는 질문에는 답하지 않도록 Reader Gate(reader_gate.enabled)를 켜요."),
  },
  threshold_too_strict: {
    label: () => tx("통과 기준 낮추기"),
    description: () =>
      tx("기준이 엄격해 보류된 문항이 통과하도록, 판단 기준을 한 단계 낮춰요."),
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
  status: "running" | "completed" | "stopped";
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
  rerun_blocker: { code: string; message: string } | null;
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
    return tx("이 수정은 아직 지원하지 않아요. 지금은 원인만 알려 드려요.");
  }
  if (b.code === "NO_EFFECT") {
    return tx("지금 구성에서는 후보를 더 찾아도 상위 결과가 바뀌지 않아요. Builder에서 의미 검색이나 재순위를 더한 뒤 다시 평가해 보세요.");
  }
  if (b.code === "MODEL_MISSING") {
    return tx("Reader Gate 모델이 필요해요. 설정 > 모델 라이브러리에서 설치한 뒤 다시 눌러 주세요.");
  }
  if (b.code === "NODE_MISSING") {
    return tx("이 구성을 바꿀 노드가 없어 자동으로 다시 평가할 수 없어요({0}).", b.path ?? "");
  }
  if (b.code === "VALUE_OUT_OF_RANGE") {
    return tx("제안 값이 허용 범위를 넘어 자동으로 적용할 수 없어요({0}).", b.path ?? "");
  }
  return tx("지금은 자동으로 적용할 수 없어요({0}). 직접 바꿔 주세요.", b.path ?? b.code);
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

  const diag = useQuery({
    queryKey: ["failure-diagnosis", pid, eid],
    queryFn: () => api.get<FailureDiagnosis>(diagPath),
    // 다른 화면에서 재실행을 취소하면 평가에는 끝난 시각이 남지 않으므로 상태를 다시 읽는다.
    refetchInterval: (q) => (q.state.data?.latest_rerun?.status === "running" ? 2000 : false),
  });
  const latest = diag.data?.latest_rerun ?? null;
  const afterId = tracked ?? latest?.evaluation_id ?? null;
  const stopped = latest?.evaluation_id === afterId && latest?.status === "stopped";

  const watch = useQuery({
    queryKey: ["failure-rerun", pid, afterId],
    enabled: !!afterId,
    queryFn: () => api.get<EvalProgress>(`${base}/${afterId}`),
    refetchInterval: (q) => (q.state.data?.ended_at || stopped ? false : 1000),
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
  const running = run.isPending || (!!watch.data && !watch.data.ended_at && !stopped);
  const activeTag = latest?.tag ?? run.data?.tag ?? null;
  const activeLabel = latest?.label ?? null;

  if (diag.isLoading) {
    return (
      <Card title={tx("실패 원인 진단")}>
        <Spinner />
      </Card>
    );
  }
  if (diag.isError || !diag.data) {
    return (
      <Card title={tx("실패 원인 진단")}>
        <Notice tone="warn">{errorMessage(diag.error)}</Notice>
      </Card>
    );
  }
  const d = diag.data;

  return (
    <Card
      title={tx("실패 원인 진단")}
      actions={<Badge tone="neutral">{tx("외부 전송 없음")}</Badge>}
    >
      <p className="field__hint">
        {tx("실패한 문항을 4가지 원인으로 나눠요. 원인마다 바꿀 값을 미리 보여 주고, 승인하면 같은 질문으로 다시 평가해 전·후 결과를 보여 줘요.")}
      </p>

      {d.total === 0 ? (
        <Notice tone="neutral">{tx("진단할 문항 결과가 아직 없어요.")}</Notice>
      ) : (
        <>
          <div className="failure-tags" role="group" aria-label={tx("원인별 실패 건수")}>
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
            {tx("통과 {0} · 실패 {1} · 원인 미확인 {2}", d.passed, d.failed, d.untagged_failures)}
          </p>

          {d.failed === 0 ? (
            <Notice tone="ok">{tx("실패한 문항이 없어요. 이 평가는 모두 통과했어요.")}</Notice>
          ) : d.fix_plan.length === 0 ? (
            <Notice tone="neutral">{tx("실패한 문항의 원인을 4가지로 나누지 못했어요. 문항 화면에서 직접 확인해 보세요.")}</Notice>
          ) : (
            <div className="failure-fixes">
              <h3 className="failure-fixes__title">{tx("원인별 수정 제안")}</h3>
              {d.rerun_blocker && <Notice tone="neutral">{sx(d.rerun_blocker.message)}</Notice>}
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
                          disabled={running || !!d.rerun_blocker}
                          onClick={() => run.mutate(item.tag)}
                        >
                          {isThis && running ? tx("다시 평가 중…") : tx("같은 질문으로 다시 평가")}
                        </Button>
                      ) : (
                        item.tag !== "table_parse_broken" && <Badge tone="neutral">
                          {item.apply_blockers.some((b) => b.code === "PRESET_NOT_WIRED") ? tx("아직 지원하지 않아요") : tx("지금은 적용할 수 없어요")}
                        </Badge>
                      )}
                    </header>
                    <p className="failure-fix__desc">{preset.description()}</p>
                    {item.tag !== "table_parse_broken" && <div className="table-scroll" tabIndex={0}><table className="table failure-diff">
                      <thead>
                        <tr>
                          <th>{tx("설정")}</th>
                          <th>{tx("현재")}</th>
                          <th>{tx("제안 값")}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {item.preset.changes.map((c) => (
                          <tr key={c.path}>
                            <td className="mono failure-diff__path">{c.path}</td>
                            <td className="mono">
                              {c.from_known ? fmtValue(c.from) : <span className="muted">{tx("알 수 없음")}</span>}
                            </td>
                            <td className="mono failure-diff__to">{fmtValue(c.to)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table></div>}
                    {item.applicable && item.target_nodes.length > 0 && (
                      <p className="field__hint">
                        {tx("바꿀 노드: {0}", item.target_nodes.join(", "))}
                      </p>
                    )}
                    {item.tag === "table_parse_broken" && <TableRecovery pid={pid} eid={eid} />}
                    {item.apply_blockers.filter((b) => !(item.tag === "table_parse_broken" && b.code === "PRESET_NOT_WIRED")).map((b, i) => (
                      <Notice key={`${b.code}-${i}`} tone="warn">
                        {blockerText(b)}
                      </Notice>
                    ))}
                    <p className="failure-fix__cases">
                      <span className="muted">{tx("관련 문항")}: </span>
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
            <Notice tone="progress">{tx("바꾼 설정으로 같은 질문을 다시 평가할 준비를 하고 있어요…")}</Notice>
          )}
          {stopped && <Notice tone="warn">{tx("다시 평가가 끝나기 전에 멈췄어요. 같은 버튼을 누르면 처음부터 다시 평가해요.")}</Notice>}
          {!!afterId && watch.data && !watch.data.ended_at && !stopped && (
            <Notice tone="progress">
              {activeTag ? `${TAG_TEXT[activeTag]()} · ` : ""}
              {tx("같은 질문으로 다시 평가 중 — {0}/{1}문항", watch.data.executed, watch.data.total)}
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

type Recovery = {
  cases: number;
  documents: { document_id: string; name: string; held: number; filled: number; cells: { address: string; before: string; after: string | null }[] }[];
  job_ids: string[];
};

/** 보류된 수식 칸을 로컬에서 다시 계산해 읽는다. 먼저 채워질 칸을 보여 주고, 승인하면 새 자료 버전을 만든다. */
function TableRecovery({ pid, eid }: { pid: string; eid: string }) {
  useLang();
  const path = `/projects/${pid}/evaluations/${eid}/table-recovery`;
  const preview = useQuery({
    queryKey: ["table-recovery", pid, eid],
    queryFn: () => api.post<Recovery>(path, { confirmed: false }),
  });
  const apply = useMutation({ mutationFn: () => api.post<Recovery>(path, { confirmed: true }) });
  if (preview.isLoading) return <Spinner />;
  if (preview.isError || !preview.data) return <Notice tone="warn">{errorMessage(preview.error)}</Notice>;
  const docs = preview.data.documents.filter((d) => d.filled > 0);
  if (apply.data) {
    return (
      <Notice tone="ok">
        {tx("표를 다시 읽은 새 자료 버전을 만들고 있어요. 자료 화면에서 끝난 것을 확인하고, 검색 색인을 새로 만든 뒤 다시 평가하세요.")}{" "}
        <Link to={`/projects/${pid}/sources`}>{tx("자료 화면으로")}</Link>
      </Notice>
    );
  }
  if (docs.length === 0) {
    return <Notice tone="neutral">{tx("다시 읽어도 채울 수 있는 칸이 없어요. Excel에서 다시 계산해 저장한 뒤 올려 주세요.")}</Notice>;
  }
  return (
    <div className="failure-recovery">
      <p className="field__hint">{tx("파일에 결과가 없던 수식 칸을 이 컴퓨터에서 계산해 채워요. 원래 자료 버전과 평가는 그대로 남아요.")}</p>
      <ul>
        {docs.map((d) => (
          <li key={d.document_id}>
            <strong>{d.name}</strong> {tx("보류된 칸 {0}개 중 {1}개를 채울 수 있어요", d.held, d.filled)}
            {d.cells[0]?.after && <div className="mono">{d.cells[0].after}</div>}
          </li>
        ))}
      </ul>
      <Button variant="primary" size="sm" disabled={apply.isPending} onClick={() => apply.mutate()}>
        {apply.isPending ? tx("표를 다시 읽는 중…") : tx("표 다시 읽기")}
      </Button>
      {apply.isError && <Notice tone="warn">{errorMessage(apply.error)}</Notice>}
    </div>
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
    <section className="failure-receipt" aria-label={tx("전·후 비교")}>
      <header className="failure-receipt__head">
        <h3 className="failure-receipt__title">{tx("전·후 비교")}</h3>
        <Badge tone={deltaTone}>{tx("좋아짐 {0} · 나빠짐 {1} · 순변화 {2}", rec.improved, rec.regressed, signed(rec.net_delta))}</Badge>
      </header>
      <p className="muted">
        {tx("같은 질문 {0}개를 실제로 다시 평가한 결과예요. 외부로 보낸 요청은 없어요.", rec.total)}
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
        {tx("변화 없는 문항 {0}개 · 순변화는 좋아짐 − 나빠짐이에요. 양수면 실패가 그만큼 줄었어요.", rec.unchanged)}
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
                {tx("해결 {0} · 유지 {1} · 빠짐 {2} · 들어옴 {3} · 새 실패 {4}", t.resolved, t.stayed, t.moved_out, t.moved_in, t.new)}
              </span>
            </li>
          );
        })}
      </ul>
      <p className="field__hint">
        {tx("원인 미확인 실패: 이전 {0} · 이후 {1} · 변화 {2}", rec.untagged_failures.before, rec.untagged_failures.after, signed(rec.untagged_failures.delta))}
      </p>
      {rec.improved_case_ids.length > 0 && (
        <p className="failure-receipt__ids">
          <span className="muted">{tx("좋아진 문항")}: </span>
          <span className="mono">{rec.improved_case_ids.map(caseLink).join(", ")}</span>
        </p>
      )}
      {rec.regressed_case_ids.length > 0 && (
        <p className="failure-receipt__ids">
          <span className="muted">{tx("나빠진 문항")}: </span>
          <span className="mono">{rec.regressed_case_ids.map(caseLink).join(", ")}</span>
        </p>
      )}
      <div className="row wrap">
        <Link className="btn btn--secondary btn--sm" to={`${base}/${data.after_evaluation_id}`}>
          {tx("새 평가 보기")}
        </Link>
        <Link className="btn btn--ghost btn--sm" to={`${base}/${eid}`}>
          {tx("이전 평가")}
        </Link>
      </div>
    </section>
  );
}
