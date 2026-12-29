// 19 쉬운 결과: 맞힌 수, 새로 틀린 답, 바로 앞 평가와의 차이. 재지 못한 것은 0점으로 보이지 않게 한다.
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, errorMessage } from "../../api/client";
import { Badge, Button, Card, Notice } from "../../components/ui";
import { tx, useLang } from "../../i18n/tx";
import { METRIC_LABEL } from "../../routes/EvaluationsPage";
import { caseNo, changeText, outcome, OUTCOMES, type EasyResultData } from "./result";

export function EasyResultCard({ pid, eid, stamp }: { pid: string; eid: string; stamp: number }) {
  useLang();
  const [open, setOpen] = useState(false);
  const q = useQuery({ queryKey: ["easy-result", pid, eid, stamp], queryFn: () => api.get<EasyResultData>(`/projects/${pid}/evaluations/${eid}/easy-result`) });
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)}</Notice>;
  const r = q.data;
  if (!r) return null;
  const { counts, previous } = r;
  const measured = r.correct !== null;
  const badge = r.status === "unmeasured" ? tx("미측정") : r.status === "partial" ? tx("일부만 실행") : r.small_sample ? tx("표본 부족") : null;
  return (
    <Card emphasis title={tx("몇 개나 맞혔나요?")} actions={badge && <Badge tone={measured ? "warn" : "neutral"}>{badge}</Badge>}>
      <p className="report__lead">{measured ? tx("{0}개 중 {1}개를 맞혔어요.", r.graded, r.correct) : tx("맞힌 수: — (아직 재지 않았어요. 0점이라는 뜻이 아니에요.)")}</p>
      {!measured && r.status === "unmeasured" && <p>{counts ? tx("정답과 견줄 수 있는 문항이 없어요. 평가셋에 정답을 적은 뒤 다시 평가하세요.") : tx("답변의 맞고 틀림을 채점하지 않은 평가예요. 아래의 검색 지표를 보거나, 답변까지 평가하세요.")}</p>}
      {measured && r.graded < r.total && <p>{tx("전체 {0}문항 중 {1}문항은 채점하지 못해 뺐어요.", r.total, r.total - r.graded)}</p>}
      {measured && r.small_sample && <p>{tx("채점한 문항이 {0}개예요. {1}개보다 적으면 한두 문항으로도 결과가 크게 바뀌어요.", r.graded, r.needed)}</p>}
      {counts && measured && <div role="group" className="evidence-badges" aria-label={tx("결과별 문항 수")}>{OUTCOMES.filter((o) => counts[o.key] > 0).map((o) => <Badge key={o.key} tone={o.tone}>{o.label()} {counts[o.key]}</Badge>)}</div>}
      {measured && (previous ? <>
        <p>{r.new_wrong ? tx("바로 앞 평가에서는 틀리지 않았는데 이번에 틀린 답이 {0}개예요.", r.new_wrong) : tx("새로 틀린 답이 없어요.")}</p>
        <p>{METRIC_LABEL[previous.paired.primary_metric] ?? previous.paired.primary_metric}: {changeText(previous.paired)}{" "}
          <Link to={`/projects/${pid}/compare?a=${previous.evaluation_id}&b=${eid}`}>{tx("바로 앞 평가와 비교")}</Link></p>
        {previous.same_setup && <p className="muted">{tx("두 평가의 RAG 구성은 같아요.")}</p>}
      </> : <p>{tx("같은 조건으로 잰 이전 평가가 없어 나아졌는지는 알 수 없어요.")}</p>)}
      {r.wrong.length > 0 && <div className="row"><Button variant="primary" aria-expanded={open} onClick={() => setOpen(!open)}>{tx("틀린 답 보기")} ({r.wrong.length})</Button></div>}
      {measured && r.wrong.length === 0 && <p>{tx("틀린 답이 없어요. 보류하거나 실패한 문항은 따로 확인하세요.")}</p>}
      {open && <ul aria-label={tx("틀린 답")}>{r.wrong.map((w) => (
        <li key={w.id}><Link to={`/projects/${pid}/evaluations/${eid}/cases/${w.id}`}>{caseNo(w.seq)}</Link> {outcome(w.outcome)?.label()} {w.new && <Badge tone="err">{tx("새로 틀림")}</Badge>}</li>
      ))}</ul>}
    </Card>
  );
}
