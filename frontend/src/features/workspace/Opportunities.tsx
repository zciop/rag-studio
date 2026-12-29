// v6 A01 자료에서 찾은 쓰임새: 올린 자료의 모양을 보고 할 수 있는 일을 근거와 함께 보여 준다.
// 제안일 뿐이라 답으로 저장하지 않는다. 사람이 근거를 보고 목표로 고른다.
import type { Opportunities as View, Opportunity } from "../../api/client";
import { Badge, Button } from "../../components/ui";
import { tx } from "../../i18n/tx";

const WHY: Record<Opportunity["goal"], (n: number) => string> = {
  numbers: (n) => tx("숫자가 든 표가 문서 {0}개에 있어요. 칸을 찾아 직접 계산할 수 있어요.", n),
  changes: (n) => tx("개정·변경 표시나 여러 판이 문서 {0}개에 있어요.", n),
  compare: (n) => tx("내용이 거의 같은 문서가 {0}개 있어요. 판끼리 비교할 수 있어요.", n),
  practice: (n) => tx("학습 목표·문제 같은 공부 자료가 문서 {0}개에 있어요.", n),
  plan: (n) => tx("요구사항·인터뷰 같은 글이 문서 {0}개에 있어요.", n),
  ask: (n) => tx("읽은 글이 문서 {0}개에 있어요. 자료에서 답을 찾아 근거와 함께 보여 줄 수 있어요.", n),
};

export function Opportunities({ view, labels, picked, onToggle, busy }: { view: View | undefined; labels: Record<string, () => string>; picked: string[]; onToggle: (goal: string) => void; busy: boolean }) {
  if (!view || view.opportunities.length === 0) return null;
  return (
    <section className="stack" aria-label={tx("자료에서 찾은 쓰임새")}>
      <h3 className="section-title">{tx("자료에서 찾은 쓰임새")}</h3>
      <p className="muted">{tx("올린 자료 {0}개의 모양을 보고 규칙으로 찾았어요. 근거를 보고 맞는 것만 골라 주세요.", view.documents)}</p>
      <ul className="stack">
        {view.opportunities.map((o) => {
          const first = o.evidence[0]!;
          const on = picked.includes(o.goal);
          return (
            <li key={o.goal} className="stack">
              <div className="row wrap">
                <strong>{labels[o.goal]?.() ?? o.goal}</strong>
                <Badge tone={o.strength === "strong" ? "ok" : "neutral"}>{o.strength === "strong" ? tx("근거 많음") : tx("근거 적음")}</Badge>
                <Button size="sm" disabled={busy} aria-pressed={on} onClick={() => onToggle(o.goal)}>{on ? tx("고름") : tx("목표로 고르기")}</Button>
              </div>
              <p className="muted">{WHY[o.goal](o.documents)}</p>
              <blockquote className="mono">
                {first.page != null ? tx("{0} {1}쪽", first.document, first.page) : first.document}: “{first.quote}{first.truncated ? "…" : ""}”
              </blockquote>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
