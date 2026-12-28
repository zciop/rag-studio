// Evidence DNA: 원본 → 파싱 → 구조화 → 검색 → 컨텍스트 → 답변 주장. 저장된 실행을 읽기만 하고 다시 실행하지 않는다.
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, errorMessage, type EvidenceChainData, type EvidenceChainItem } from "../../api/client";
import { Badge, Notice, Spinner } from "../../components/ui";
import { modeLabel } from "../recovery/mode";
import { tx, useLang } from "../../i18n/tx";
import { sourceHref, type Origin } from "./sourceLink";

const FOCUS: Record<string, () => string> = {
  cited: () => tx("답이 인용한 근거를 따라가요."),
  held: () => tx("보류한 칸이 있는 근거를 따라가요."),
  top: () => tx("인용이 없어 검색 1위 근거를 따라가요."),
  none: () => tx("검색된 근거가 없어요."),
};

function Item({ pid, item, origin }: { pid: string; item: EvidenceChainItem; origin: Origin }) {
  if (item.missing) return <Notice tone="warn">{tx("이 근거의 원문 조각이 지금 색인에 없어요. 위치를 확인할 수 없어요.")} <span className="mono">{item.chunk_id}</span></Notice>;
  const { source: s, parse: p, structure: b, retrieval, context } = item;
  const ranks = Object.entries(retrieval);
  const steps: [string, React.ReactNode][] = [
    [tx("원본"), <>
      {s.name} · v{s.revision_seq} {s.page ? tx("· {0}쪽", s.page) : ""}{" "}
      {s.deleted ? <Badge tone="err">{tx("삭제한 문서")}</Badge> : s.current ? <Badge tone="ok">{tx("현재 버전")}</Badge> : <Badge tone="warn">{tx("과거 버전")}</Badge>}{" "}
      <span className="mono muted">{s.sha256.slice(0, 12)}</span>{" "}
      <Link to={sourceHref(pid, item.locator, origin)}>{tx("원본 보기")}</Link>
    </>],
    [tx("파싱"), <>{p.parser ?? "—"}{p.warnings > 0 && <> · {tx("경고 {0}개", p.warnings)}</>}{p.reviewed && <> <Badge>{tx("사람이 칸을 검토함")}</Badge></>}{(p.recovery ?? []).map((r) => <span key={r.region}> · {tx("복구한 영역 {0}", r.region)} <Badge>{modeLabel(r.mode)}</Badge></span>)}</>],
    [tx("구조화"), b.cells ? tx("표 칸 {0}개 · 확인 {1} · 사람 승인 {2} · 보류 {3}", b.cells, b.verified - b.approved, b.approved, b.held) : tx("표 칸 없음")],
    [tx("검색"), ranks.length ? ranks.map(([name, rank]) => `${name} ${rank === null ? "—" : tx("{0}위", rank)}`).join(" → ") : "—"],
    [tx("컨텍스트"), context === null ? tx("답변 단계에 전달되지 않음") : tx("답변 단계에 {0}번째로 전달", context)],
  ];
  return (
    <dl className="kv">
      {steps.map(([name, body]) => <div key={name} style={{ display: "contents" }}><dt>{name}</dt><dd>{body}</dd></div>)}
    </dl>
  );
}

export function EvidenceChain({ pid, runId, origin = {}, showCase = true }: { pid: string; runId: string; origin?: Origin; showCase?: boolean }) {
  useLang();
  const q = useQuery({ queryKey: ["evidence-chain", pid, runId], queryFn: () => api.get<EvidenceChainData>(`/projects/${pid}/runs/${runId}/evidence`) });
  if (q.isLoading) return <Spinner />;
  if (q.isError || !q.data) return <Notice tone="err">{errorMessage(q.error)}</Notice>;
  const d = q.data;
  const from = { ...origin, run: runId };
  return (
    <div className="stack" aria-label={tx("근거 사슬")} role="group">
      <p className="muted">{(FOCUS[d.focus] ?? FOCUS.none!)()}</p>
      {d.items.map((item) => <Item key={item.chunk_id} pid={pid} item={item} origin={from} />)}
      <div>
        <strong>{tx("답변 주장")}</strong>
        {d.claims.length === 0 ? <p className="muted">{d.held ? tx("숫자를 확정하지 못해 주장하지 않았어요.") : tx("답이 없어 확인할 주장이 없어요.")}</p> : (
          <ul className="quote-list" style={{ listStyle: "none", padding: 0 }}>
            {d.claims.map((c, i) => (
              <li key={i} className="quote-card">
                <p className="quote-card__text">{c.text ?? "—"}</p>
                {c.formula && <p className="quote-card__span mono">{c.formula}</p>}
                <p className="row wrap">
                  {c.support.length === 0 && <Badge tone="warn">{tx("연결된 근거 없음")}</Badge>}
                  {c.support.map((x, j) => x.locator
                    ? <Link key={j} to={sourceHref(pid, x.locator, { ...from, cell: x.address })}>{x.address ? tx("{0} 칸 원본 보기", x.address) : tx("근거 {0} 원본 보기", j + 1)}</Link>
                    : <span key={j} className="muted">{tx("원문 위치를 확인하지 못했어요")}</span>)}
                </p>
              </li>
            ))}
          </ul>
        )}
      </div>
      <p className="muted mono">{d.run_id} · {d.config_hash?.slice(0, 12)} · {d.snapshot_id}</p>
      {showCase && d.case && <Link to={`/projects/${pid}/evaluations/${d.case.evaluation_id}/cases/${d.case.case_result_id}`}>{tx("이 실행의 실패 분석 보기")}</Link>}
    </div>
  );
}
