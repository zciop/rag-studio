// 답에 쓴 표의 칸, 답에서 뺀 근거와 그 이유, 보류했을 때 필요한 자료. 값은 저장된 실행 기록에서만 온다.
import { Link } from "react-router-dom";
import type { Locator } from "../../api/client";
import { Badge, Notice } from "../../components/ui";
import { sx, tx, useLang } from "../../i18n/tx";
import type { GuardCell } from "./numberGuard";

type Href = (loc: Locator, cell?: string | null) => string;

export interface TableAnswer {
  label?: string;
  result?: string;
  formula?: string | null;
  document?: string | null;
  cells?: GuardCell[];
}

export interface ExcludedNumber {
  state: string;
  kind: string;
  token?: string;
  asked_years?: number[];
  cells: GuardCell[];
  expected?: GuardCell[];
}

function SourceLink({ cell, href }: { cell: GuardCell; href: Href }) {
  if (!cell.locator) return <span className="muted">{tx("원문 위치를 확인하지 못했어요")}</span>;
  return <Link to={href(cell.locator, cell.address)} aria-label={tx("{0} 칸 원본 보기", cell.address ?? "—")}>{tx("원본 보기")}</Link>;
}

/** 표에서 계산한 답이 쓴 칸. */
export function UsedCells({ table, href }: { table: TableAnswer; href: Href }) {
  useLang();
  const cells = table.cells ?? [];
  if (!cells.length) return null;
  return (
    <div className="dna-block">
      <h3 className="dna-block__title">{tx("답에 쓴 표의 칸 {0}개", cells.length)}</h3>
      {table.formula && <p className="mono">{tx("계산식: {0}", table.formula)}</p>}
      <div className="table-scroll" tabIndex={0}>
        <table className="table">
          <thead><tr><th>{tx("칸")}</th><th>{tx("행")}</th><th>{tx("열")}</th><th className="num">{tx("값")}</th><th>{tx("원문")}</th></tr></thead>
          <tbody>
            {cells.map((c, i) => (
              <tr key={`${c.address}:${i}`}><td className="mono">{c.address ?? "—"}</td><td>{c.row ?? "—"}</td><td>{c.column ?? "—"}</td><td className="num">{c.value ?? "—"}</td><td><SourceLink cell={c} href={href} /></td></tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function reason(x: ExcludedNumber): string {
  const cell = x.cells[0];
  const where = cell?.column ?? cell?.row ?? "—";
  if (x.kind === "period") return tx("물은 연도({0})가 아니라 ‘{1}’의 값이에요.", (x.asked_years ?? []).join(", "), where);
  if (x.kind === "unverified") return tx("원본과 아직 맞춰 보지 못한 칸의 값이에요.");
  if (x.kind === "absent") return tx("표와 근거 글 어디에도 없는 값이에요.");
  return tx("표에서 확인한 값과 달라요.");
}

/** 답에서 뺀 숫자와 이유. 답에 그대로 남은 숫자는 뺐다고 하지 않는다. */
export function ExcludedEvidence({ items, answer, href }: { items: ExcludedNumber[]; answer: string | null; href: Href }) {
  useLang();
  if (!items.length) return null;
  return (
    <div className="dna-block">
      <h3 className="dna-block__title">{tx("제외한 근거와 이유")}</h3>
      <ul className="quote-list" aria-label={tx("제외한 근거와 이유")} style={{ listStyle: "none", padding: 0 }}>
        {items.map((x, i) => {
          const left = !!x.token && !!answer?.includes(x.token);
          return (
            <li key={`${x.token}:${i}`} className="quote-card">
              <div className="quote-card__head">
                <Badge tone="warn">{left ? tx("답에 남은 숫자 · 물은 값 아님") : tx("답에서 뺌")}</Badge>
                <strong>{x.token ?? x.cells[0]?.value ?? "—"}</strong>
                {x.cells[0] && <SourceLink cell={x.cells[0]} href={href} />}
              </div>
              <p className="quote-card__text">{reason(x)}</p>
              {x.cells[0] && <p className="quote-card__span mono">{[x.cells[0].address, x.cells[0].row, x.cells[0].column].filter(Boolean).join(" · ")}</p>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** 보류한 이유와, 답하려면 무엇이 필요한지. */
export function HeldReason({ why, need }: { why: string | null | undefined; need: "cells" | "values" | "source" }) {
  useLang();
  const next = {
    cells: tx("보류한 칸을 원본과 비교해 승인하거나, 값을 글자로 읽을 수 있는 파일을 올려 주세요."),
    values: tx("계산에 쓸 값이 모두 있는 표가 필요해요. 그 표가 있는 문서를 올리거나, 질문에 항목과 연도를 적어 주세요."),
    source: tx("답이 적힌 문서를 자료에 더하거나, 질문에 문서와 항목 이름을 적어 주세요."),
  }[need];
  return (
    <Notice tone="warn">
      {why && <p><strong>{tx("보류한 이유")}</strong> {sx(why)}</p>}
      <p><strong>{tx("필요한 자료")}</strong> {next}</p>
    </Notice>
  );
}
