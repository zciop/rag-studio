// 자동 평가(P4-03): 자료에 맞는 문항 초안을 만들고, 점수를 확정해도 되는 조건을 먼저 알린다.
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type DatasetReadiness, type EvaluationSummary, type JobInfo } from "../../api/client";
import { Badge, Button, Card, Notice } from "../../components/ui";
import { errorText, tx, useLang } from "../../i18n/tx";

const BLOCKER: Record<string, (n: number, need?: number) => string> = {
  NO_REVIEWED: (n) => tx("검수한 문항이 없어요. 초안 {0}개를 확인하세요.", n),
  FEW_DOCUMENTS: (n, need) => tx("서로 다른 자료 묶음이 {0}개예요. {1}개 이상이어야 시험 문항을 따로 둘 수 있어요.", n, need),
  TEST_SMALL: (n, need) => tx("최종 시험 문항이 {0}개예요. {1}개보다 적으면 점수가 크게 흔들려요.", n, need),
  SEEN_IN_DESIGN: (n) => tx("최종 시험 문항 {0}개가 자동 구성을 고를 때 본 자료에서 나왔어요. 보지 않은 자료의 문항으로 바꾸세요.", n),
  BULK_APPROVED: (n) => tx("최종 시험 문항 {0}개는 한꺼번에 승인한 자동 문항이에요. 원문과 하나씩 대조해 다시 확인하세요.", n),
  LEAK: (n) => tx("나눈 문항 사이에 겹치는 자료나 질문이 {0}건 있어요.", n),
};
export const FLAG: Record<string, () => string> = {
  source_mismatch: () => tx("원문과 정답이 달라요"),
  conflicting_sources: () => tx("다른 자료와 값이 달라요"),
  evaluator_held: () => tx("기준 답변기가 답하지 못했어요"),
  evaluator_disagrees: () => tx("기준 답변기의 답과 달라요"),
  bulk_approved: () => tx("한꺼번에 승인했어요. 하나씩 확인해 주세요"),
  answer_found: () => tx("답이 없다고 만들었는데 자료에서 답을 찾았어요"),
};

export function MakeQuestions({ pid, onDone }: { pid: string; onDone: () => void }) {
  useLang();
  const qc = useQueryClient();
  const key = ["auto-evaluation-job", pid];
  const jobs = useQuery({
    queryKey: key,
    queryFn: async () => {
      const last = (await api.get<JobInfo[]>(`/projects/${pid}/jobs`)).find((j) => j.kind === "auto.questions") ?? null;
      if (last && !["queued", "running"].includes(last.status)) onDone();
      return last;
    },
    refetchInterval: (q) => (["queued", "running"].includes(q.state.data?.status ?? "") ? 1000 : false),
  });
  const make = useMutation({ mutationFn: () => api.post(`/projects/${pid}/auto-evaluation`, { count: 60 }), onSuccess: () => qc.invalidateQueries({ queryKey: key }) });
  const working = make.isPending || ["queued", "running"].includes(jobs.data?.status ?? "");
  return (
    <>
      <Button onClick={() => make.mutate()} disabled={working}>{working ? tx("문항을 만드는 중…") : tx("자료로 평가 문항 만들기")}</Button>
      {make.isError && <Notice tone="err">{errorMessage(make.error)} <Link to={`/projects/${pid}/auto`}>{tx("자동 구성으로 가기")}</Link></Notice>}
      {!make.isError && jobs.data?.status === "failed" && <Notice tone="err">{jobs.data.error ? errorText(jobs.data.error) : tx("문항을 만들지 못했어요.")}</Notice>}
    </>
  );
}

export function ReadinessCard({ pid, did, stamp, onShowFlagged }: { pid: string; did: string; stamp: string; onShowFlagged: () => void }) {
  useLang();
  const q = useQuery({ queryKey: ["readiness", pid, did, stamp], queryFn: () => api.get<DatasetReadiness>(`/projects/${pid}/datasets/${did}/readiness`), placeholderData: (old) => old });
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)}</Notice>;
  const r = q.data;
  if (!r || r.dataset_id !== did) return null;
  const check = r.flagged + (r.blockers.find((b) => b.code === "BULK_APPROVED")?.count ?? 0);
  return (
    <Card title={tx("점수를 확정해도 되나요?")} actions={<Badge tone={r.can_confirm ? "ok" : "warn"}>{r.can_confirm ? tx("확정할 수 있어요") : tx("아직 참고용이에요")}</Badge>}>
      {r.can_confirm ? <p>{tx("검수한 문항과 자료 묶음이 충분하고, 나눈 문항 사이에 겹치는 것이 없어요.")}</p> : <ul>{r.blockers.map((b) => <li key={b.code}>{BLOCKER[b.code]?.(b.count, b.need) ?? b.code}</li>)}</ul>}
      <p className="muted">{tx("검수 {0} · 초안 {1} · 자료 묶음 {2} · 최종 시험 {3}문항", r.reviewed, r.drafts, r.document_groups.total, r.splits.test)}</p>
      {check > 0 && (
        <>
          {r.flagged > 0 && <p>{Object.entries(r.flags).map(([k, n]) => `${FLAG[k]?.() ?? k} ${n}`).join(" · ")}</p>}
          <Button variant="primary" onClick={onShowFlagged}>{tx("검수 항목 보기 {0}", check)}</Button>
        </>
      )}
    </Card>
  );
}

/** 평가 결과의 점수가 확정인지 참고용인지. 최종 시험 문항을 모두 실행했고 평가셋 조건도 갖췄을 때만 확정이다. */
export function ScoreStatus({ pid, summary: s, running }: { pid: string; summary: EvaluationSummary; running: boolean }) {
  useLang();
  const did = s.conditions?.dataset_id ?? "";
  const q = useQuery({ queryKey: ["readiness", pid, did, "result"], enabled: !!did, queryFn: () => api.get<DatasetReadiness>(`/projects/${pid}/datasets/${did}/readiness`) });
  if (running || (did && q.isLoading)) return null;
  const why = [
    ...(s.partial ? [tx("{0}문항 중 {1}문항만 실행됐어요", s.total, s.executed)] : []),
    ...(s.conditions?.split === "test" ? [] : [tx("최종 시험(test) 문항으로 잰 점수가 아니에요.")]),
    ...(q.data ? q.data.blockers.map((b) => BLOCKER[b.code]?.(b.count, b.need) ?? b.code) : [tx("평가셋의 검수 상태를 확인하지 못했어요.")]),
  ];
  return (
    <Card title={tx("이 점수를 믿어도 되나요?")} actions={<Badge tone={why.length ? "warn" : "ok"}>{why.length ? tx("참고용 점수") : tx("확정 점수")}</Badge>}>
      <p>{tx("사람이 검수한 문항 {0}개로 쟀어요. 검수하지 않은 초안은 점수에 넣지 않아요.", s.total)}</p>
      {why.length > 0 && <ul>{why.map((x) => <li key={x}>{x}</li>)}</ul>}
      {why.length > 0 && did && <p><Link to={`/projects/${pid}/datasets?ds=${did}`}>{tx("평가셋에서 검수하기")}</Link></p>}
    </Card>
  );
}
