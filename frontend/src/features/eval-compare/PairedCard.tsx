// 18 비교: 조건이 같은지 먼저 확인하고, 같을 때만 문항별 차이를 보여 준다.
import { useState } from "react";
import { Link } from "react-router-dom";
import { Badge, Button, Card, Notice } from "../../components/ui";
import { sx, tx, useLang } from "../../i18n/tx";
import { DecisionBadge, adoptionReason } from "../adoption/Adoption";
import { METRIC_LABEL } from "../../routes/EvaluationsPage";
import { caseNo, changeText, outcome, OUTCOMES, type CaseChange, type PairedResult } from "./result";

export interface Condition { key: string; label: string; a: unknown; b: unknown; same: boolean }

const shown = (x: unknown) => (x === null || x === undefined || x === "" ? "—" : String(x));

export function ConditionCheck({ comparable, conditions }: { comparable: boolean; conditions: Condition[] }) {
  useLang();
  return (
    <Card title={tx("같은 조건인가요?")} actions={<Badge tone={comparable ? "ok" : "warn"}>{comparable ? tx("조건이 같아요") : tx("우세를 판정하지 않아요")}</Badge>}>
      {!comparable && <Notice tone="warn">{tx("조건이 다르거나 끝까지 실행하지 않은 평가가 있어요. 값은 볼 수 있지만 어느 쪽이 나은지는 말할 수 없어요.")}</Notice>}
      <details open={!comparable}>
        <summary>{tx("확인한 조건 {0}개", conditions.length)}</summary>
        <div className="table-scroll" tabIndex={0} role="group" aria-label={tx("확인한 조건")}><table className="table">
          <thead><tr><th scope="col">{tx("조건")}</th><th scope="col">Run A</th><th scope="col">Run B</th><th scope="col">{tx("결과")}</th></tr></thead>
          <tbody>{conditions.map((c) => (
            <tr key={c.key}>
              <th scope="row">{sx(c.label)}</th><td>{shown(c.a)}</td><td>{shown(c.b)}</td>
              <td><Badge tone={c.same ? "ok" : "err"}>{c.same ? tx("같음") : tx("다름")}</Badge></td>
            </tr>
          ))}</tbody>
        </table></div>
      </details>
    </Card>
  );
}

function Side({ base, eid, side }: { base: string; eid: string; side: CaseChange["before"] }) {
  const kind = outcome(side.outcome);
  return (
    <Link to={`${base}/evaluations/${eid}/cases/${side.id}`}>
      {kind?.label() ?? tx("점수")}{side.score !== null && ` ${side.score.toFixed(3)}`}
    </Link>
  );
}

export function PairedCard({ pid, a, b, paired }: { pid: string; a: string; b: string; paired: PairedResult }) {
  useLang();
  const [open, setOpen] = useState(false);
  const base = `/projects/${pid}`;
  const { counts } = paired;
  const metric = METRIC_LABEL[paired.primary_metric] ?? paired.primary_metric;
  return (
    <Card emphasis title={tx("문항별 비교")} actions={<DecisionBadge decision={paired.decision} />}>
      <p className="report__lead">{metric}: {changeText(paired)}</p>
      {paired.small_sample && <p><Badge tone="warn">{tx("표본 부족")}</Badge></p>}
      <div className="table-scroll" tabIndex={0} role="group" aria-label={tx("문항별 비교")}><table className="table">
        <thead><tr><th scope="col">{tx("항목")}</th><th scope="col" className="num">Run A</th><th scope="col" className="num">Run B</th></tr></thead>
        <tbody>
          {counts
            ? OUTCOMES.map((o) => <tr key={o.key}><th scope="row">{o.label()}</th><td className="num">{counts.before[o.key]}</td><td className="num">{counts.after[o.key]}</td></tr>)
            : <tr><th scope="row">{tx("답변 결과")}</th><td className="num">—</td><td className="num">—</td></tr>}
          <tr><th scope="row">{metric}</th><td className="num">{paired.scores.n ? paired.scores.before.toFixed(3) : "—"}</td><td className="num">{paired.scores.n ? paired.scores.after.toFixed(3) : "—"}</td></tr>
        </tbody>
      </table></div>
      {!counts && <p className="muted">{tx("검색만 잰 평가라 답이 맞았는지는 재지 않았어요.")}</p>}
      {paired.reasons.length > 0 && <ul>{paired.reasons.map((r) => <li key={r.code}>{adoptionReason(r)}</li>)}</ul>}
      <div className="row"><Button variant="primary" aria-expanded={open} onClick={() => setOpen(!open)}>{tx("차이 보기")} ({paired.changes.length})</Button></div>
      {open && (paired.changes.length === 0 ? <p>{tx("결과가 달라진 문항이 없어요.")}</p> : (
        <div className="table-scroll" tabIndex={0} role="group" aria-label={tx("결과가 달라진 문항")}><table className="table">
          <thead><tr><th scope="col">{tx("문항")}</th><th scope="col">Run A</th><th scope="col">Run B</th></tr></thead>
          <tbody>{paired.changes.map((c) => (
            <tr key={c.case_id}><th scope="row">{caseNo(c.seq)}</th><td><Side base={base} eid={a} side={c.before} /></td><td><Side base={base} eid={b} side={c.after} /></td></tr>
          ))}</tbody>
        </table></div>
      ))}
    </Card>
  );
}
