// A/B 비교 리포트 카드(Shareable Eval Card) — 정확도·출처 정밀도·속도·예상 비용과 Δ, 우세 요약.
// 측정되지 않은 값은 N/A로 표시하고, 원클릭 Markdown 복사·다운로드를 제공한다.
import { useToast } from "../../components/Toast";
import { Badge, Button, Card } from "../../components/ui";
import { formatDelta, formatValue, winnerLabel, winnerTone } from "./format";
import type { ComparePayload, CompareRunMeta } from "./types";

function RunMeta({ tag, meta }: { tag: string; meta: CompareRunMeta }) {
  return (
    <div className="compare-meta__item">
      <span className="compare-meta__tag">{tag}</span>
      <strong className="compare-meta__name">{meta.label ?? tag}</strong>
      <span className="compare-meta__sub">
        {[
          meta.n !== null ? `${meta.n}문항` : null,
          meta.mode,
          meta.source,
        ]
          .filter(Boolean)
          .join(" · ")}
      </span>
      {meta.cost_basis && <span className="compare-meta__sub">비용 근거: {meta.cost_basis}</span>}
    </div>
  );
}

export function CompareCard({ payload, filename = "eval-ab-compare.md" }: { payload: ComparePayload; filename?: string }) {
  const { card, markdown } = payload;
  const toast = useToast();

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(markdown);
      toast({ tone: "ok", message: "Markdown 비교 표를 복사했어요 — PR 코멘트나 README에 붙여넣으세요." });
    } catch {
      toast({ tone: "err", message: "클립보드에 복사하지 못했어요. ‘Markdown 다운로드’로 파일을 받아 주세요." });
    }
  };

  const download = () => {
    if (typeof URL.createObjectURL !== "function") {
      toast({ tone: "err", message: "이 환경에서는 파일을 내려받을 수 없어요. Markdown 미리보기를 복사하세요." });
      return;
    }
    const url = URL.createObjectURL(new Blob([markdown], { type: "text/markdown;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    toast({ tone: "ok", message: `${filename} 파일을 내려받았어요.` });
  };

  return (
    <Card
      title="A/B 비교 카드"
      className="compare-card"
      actions={
        <div className="row">
          <Button size="sm" onClick={() => void copy()}>
            Markdown 복사
          </Button>
          <Button size="sm" onClick={download}>
            Markdown 다운로드
          </Button>
        </div>
      }
    >
      <p className="report__lead">{card.summary.line}</p>

      <div className="compare-meta">
        <RunMeta tag="Run A" meta={card.left} />
        <RunMeta tag="Run B" meta={card.right} />
      </div>

      {card.warnings.length > 0 && (
        <ul className="compare-notes compare-notes--warn" aria-label="비교 시 주의">
          {card.warnings.map((warning) => (
            <li key={warning}>⚠️ {warning}</li>
          ))}
        </ul>
      )}

      <div className="compare-table-wrap">
        <table className="table compare-table">
        <caption className="sr-only">
          Run A({card.left.label ?? "A"})와 Run B({card.right.label ?? "B"})의 지표 비교. Δ는 B − A.
        </caption>
        <thead>
          <tr>
            <th scope="col">구분</th>
            <th scope="col">지표</th>
            <th scope="col" className="compare-num">
              Run A{card.left.label ? <span className="compare-th-sub">{card.left.label}</span> : null}
            </th>
            <th scope="col" className="compare-num">
              Run B{card.right.label ? <span className="compare-th-sub">{card.right.label}</span> : null}
            </th>
            <th scope="col" className="compare-num">
              Δ (B−A)
            </th>
            <th scope="col" className="compare-win">
              우세
            </th>
          </tr>
        </thead>
        <tbody>
          {card.sections.flatMap((section) =>
            section.rows.map((row, index) => (
              <tr key={`${section.key}-${row.key}`}>
                {index === 0 && (
                  <th scope="rowgroup" rowSpan={section.rows.length} className="compare-section">
                    {section.title}
                    <span className="compare-section__verdict">{section.verdict}</span>
                  </th>
                )}
                <td>{row.label}</td>
                <td className="compare-num">{formatValue(row.a, row.unit, row.a_currency)}</td>
                <td className="compare-num">{formatValue(row.b, row.unit, row.b_currency)}</td>
                <td className="compare-num">{formatDelta(row.delta, row.unit)}</td>
                <td className="compare-win">
                  {row.winner === null ? (
                    <span className="muted">—</span>
                  ) : (
                    <Badge tone={winnerTone(row.winner)}>{winnerLabel(row.winner)}</Badge>
                  )}
                </td>
              </tr>
            )),
          )}
        </tbody>
        </table>
      </div>

      {card.notes.length > 0 && (
        <ul className="compare-notes" aria-label="참고">
          {card.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      )}
      <p className="field__hint">
        N/A는 측정되지 않은 값이며 0으로 채우지 않아요. Δ = Run B − Run A, 속도·비용은 낮을수록 우세해요.
      </p>

      <details className="compare-md-wrap">
        <summary>Markdown 미리보기 (PR 코멘트·README에 붙여넣기)</summary>
        <pre className="compare-md" tabIndex={0}>
          {markdown}
        </pre>
      </details>
    </Card>
  );
}
