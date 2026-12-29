// 숫자를 확인하지 못해 보류한 칸: 읽은 값과 원문 값을 나란히 보여 주고 원본으로 보낸다.
import { Link } from "react-router-dom";
import type { Locator } from "../../api/client";
import { Badge } from "../../components/ui";
import { tx, useLang } from "../../i18n/tx";
import type { GuardCell, NumberGuard } from "./numberGuard";

export function HeldCells({ guard, href, compare }: { guard: NumberGuard; href: (loc: Locator, cell?: string | null) => string; compare?: (loc: Locator, cell?: string | null) => string }) {
  useLang();
  const conflict = guard.state === "CONFLICT";
  const absent = guard.kind === "absent"; // 표에 없는 수라 견줄 칸은 물은 칸뿐이다
  const row = (cell: GuardCell, label: string, i: number) => {
    const name = [cell.row, cell.column ?? cell.field].filter(Boolean).join(" · ");
    return (
      <li key={`${label}:${i}`} className="quote-card">
        <div className="quote-card__head">
          <strong>{label}</strong>
          {cell.locator && (
            <Link to={href(cell.locator, cell.address)} aria-label={tx("{0} 칸 원본 보기", cell.address ?? "—")}>
              {tx("원본 보기")}
            </Link>
          )}
          {cell.locator && cell.evidence_state && compare && (
            <Link to={compare(cell.locator, cell.address)} aria-label={tx("{0} 칸 표에서 비교", cell.address ?? "—")}>
              {tx("표에서 비교")}
            </Link>
          )}
        </div>
        <p className="quote-card__text">
          {cell.value ?? "—"}
          {cell.unit ? ` ${cell.unit}` : ""}
        </p>
        {cell.conflict?.source && <p className="quote-card__text">{tx("원문: {0}", cell.conflict.source)}</p>}
        <p className="quote-card__span mono">
          {cell.address ?? "—"}
          {name ? ` · ${name}` : ""}
          {!cell.locator && ` · ${tx("원문 위치를 확인하지 못했어요")}`}
        </p>
      </li>
    );
  };
  return (
    <div>
      <p>
        <Badge tone={conflict ? "err" : "warn"}>{conflict ? tx("값 충돌") : tx("확인 필요")}</Badge>{" "}
        {tx("표의 숫자를 확정할 수 없어 답을 보류했어요. 아래 칸을 원본과 비교해 보세요.")}
      </p>
      {absent && <p>{tx("답에 나온 값 {0}: 표와 근거 글 어디에도 없어요.", guard.token ?? "—")}</p>}
      <ul className="quote-list" aria-label={tx("보류한 칸")} style={{ listStyle: "none", padding: 0 }}>
        {!absent && guard.cells.map((c, i) => row(c, guard.token ? tx("답에 나온 값") : tx("읽은 값"), i))}
        {guard.expected.map((c, i) => row(c, tx("물은 칸의 값"), i))}
      </ul>
    </div>
  );
}
