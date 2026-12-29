// A/B 비교 카드 페이지: 완료된 두 평가를 골라 Shareable Eval Card를 보고 Markdown으로 내보낸다.
import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { api, errorMessage, type EvaluationListItem } from "../api/client";
import { Card, EmptyState, Notice, SelectField, Spinner } from "../components/ui";
import { CompareCard } from "../features/eval-compare/CompareCard";
import { ConditionCheck, PairedCard } from "../features/eval-compare/PairedCard";
import type { CompareResult } from "../features/eval-compare/types";
import { formatDateTime } from "../i18n/format";
import { tx, useLang } from "../i18n/tx";

function optionLabel(e: EvaluationListItem): string {
  const when = formatDateTime(e.created_at);
  return `${e.id} · ${e.mode === "answer" ? tx("답변까지") : tx("검색만")} · k=${e.k} · ${e.executed}/${e.total} · ${when}`;
}

export function ComparePage() {
  useLang();
  const { pid = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const evals = useQuery({
    queryKey: ["evaluations", pid],
    queryFn: () => api.get<EvaluationListItem[]>(`/projects/${pid}/evaluations`),
  });
  const done = useMemo(
    () =>
      (evals.data ?? [])
        .filter((e) => !!e.ended_at)
        .slice()
        .sort((x, y) => x.created_at.localeCompare(y.created_at)),
    [evals.data],
  );
  const a = params.get("a") || done[done.length - 2]?.id || "";
  const b = params.get("b") || done[done.length - 1]?.id || "";
  const update = (key: "a" | "b", value: string) => {
    const next = new URLSearchParams();
    next.set("a", key === "a" ? value : a);
    next.set("b", key === "b" ? value : b);
    setParams(next, { replace: true });
  };
  const compare = useQuery({
    queryKey: ["eval-compare", pid, a, b],
    enabled: !!a && !!b && a !== b,
    queryFn: () =>
      api.get<CompareResult>(
        `/projects/${pid}/evaluations:compare?a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`,
      ),
  });
  const options = done.map((e) => ({ value: e.id, label: optionLabel(e) }));

  return (
    <div className="page page--wide">
      <p className="muted">
        <Link to={`/projects/${pid}/evaluations`}>{tx("평가")}</Link>{" "}{tx("/ A/B 비교")}
      </p>
      <header className="page__head">
        <div>
          <h1 className="page__title">{tx("평가 A/B 비교")}</h1>
          <p className="page__sub">
            {tx("두 평가 결과를 정확도·출처 정밀도·속도·예상 비용으로 나란히 비교하고, PR 코멘트·README용 Markdown으로 내보내요.")}
          </p>
        </div>
      </header>

      {evals.isLoading ? (
        <Spinner />
      ) : evals.isError ? (
        <Notice tone="err">{errorMessage(evals.error)}</Notice>
      ) : done.length < 2 ? (
        <EmptyState
          title={tx("비교할 평가가 부족해요")}
          body={tx("완료된 평가가 2개 이상 있어야 A/B 비교 카드를 만들 수 있어요. 평가를 실행한 뒤 다시 오세요.")}
          actions={
            <Link className="btn btn--secondary" to={`/projects/${pid}/evaluations`}>
              {tx("평가 목록")}
            </Link>
          }
        />
      ) : (
        <>
          <Card title={tx("비교할 평가")}>
            <div className="grid-cols-2">
              <SelectField
                id="compare-a"
                label={tx("Run A (기준)")}
                value={a}
                options={options}
                onChange={(e) => update("a", e.target.value)}
              />
              <SelectField
                id="compare-b"
                label={tx("Run B (후보)")}
                value={b}
                options={options}
                onChange={(e) => update("b", e.target.value)}
              />
            </div>
            <p className="field__hint">
              {tx("평가 결과 보기:")}{" "}
              <Link to={`/projects/${pid}/evaluations/${a}`} className="mono">
                {a}
              </Link>{" "}
              ·{" "}
              <Link to={`/projects/${pid}/evaluations/${b}`} className="mono">
                {b}
              </Link>
              {tx(". 조건(평가셋·split·k·스냅샷)이 다르면 우세를 판정하지 않아요. 결과는 참고용이며 공식 점수가 아니에요.")}
            </p>
          </Card>
          {a === b ? (
            <Notice tone="warn">{tx("Run A와 Run B에 서로 다른 평가를 고르세요.")}</Notice>
          ) : compare.isLoading ? (
            <Spinner />
          ) : compare.isError ? (
            <Notice tone="err">{errorMessage(compare.error)}</Notice>
          ) : compare.data ? (
            <>
              <ConditionCheck comparable={compare.data.comparable} conditions={compare.data.conditions} />
              {compare.data.paired && <PairedCard key={`${a}-${b}`} pid={pid} a={a} b={b} paired={compare.data.paired} />}
              <CompareCard payload={compare.data} filename={`eval-compare-${a}-vs-${b}.md`} />
            </>
          ) : null}
        </>
      )}
    </div>
  );
}
