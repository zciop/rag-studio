// 평가 결과의 언어 방향별 표: 질문 언어 → 정답 근거 언어. 언어는 자동 감지값이고, 번역·외부 호출은 하지 않는다.
// 이 표는 진단이다. 독립 자료에서 잰 성능 근거로 쓰지 않는다(절대 규칙 2: 미측정 —, 미지원 N/A).
import { useQuery } from "@tanstack/react-query";
import { api, errorMessage, type LanguageBreakdownInfo, type LanguageGroup } from "../../api/client";
import { Badge, Card, EmptyState, Notice, Spinner } from "../../components/ui";
import { formatMetric } from "../learning/Learning";
import { tx, useLang } from "../../i18n/tx";

/** 감지한 언어 코드의 사람이 읽는 이름. 모르는 코드는 그대로 보인다. */
export function languageName(code: string): string {
  switch (code) {
    case "ko": return tx("한국어");
    case "en": return tx("영어");
    case "ja": return tx("일본어");
    case "zh": return tx("중국어");
    case "latin": return tx("라틴 문자(언어 미확정)");
    case "mixed": return tx("여러 언어");
    case "unknown": return tx("알 수 없음");
    case "none": return tx("근거 없음");
    default: return code;
  }
}

/** "한국어 질문 → 영어 근거". 근거가 없거나 언어를 정하지 못한 쪽은 그 사실을 그대로 말한다. */
export function directionLabel(g: Pick<LanguageGroup, "query_language" | "evidence_language">): string {
  const query = g.query_language === "unknown" ? tx("질문 언어 알 수 없음") : tx("{0} 질문", languageName(g.query_language));
  const evidence = g.evidence_language === "none" ? tx("정답 근거 없음")
    : g.evidence_language === "unknown" ? tx("근거 언어 알 수 없음") : tx("{0} 근거", languageName(g.evidence_language));
  return `${query} → ${evidence}`;
}

function directionBadge(d: LanguageGroup["direction"]) {
  if (d === "cross") return <Badge tone="progress">{tx("교차 언어")}</Badge>;
  if (d === "same") return <Badge tone="neutral">{tx("같은 언어")}</Badge>;
  return <Badge tone="neutral">{tx("판단 어려움")}</Badge>;
}

export function LanguageBreakdownTable({ data, k }: { data: LanguageBreakdownInfo; k: number }) {
  useLang();
  if (data.groups.length === 0) return <EmptyState title={tx("아직 결과가 없어요")} />;
  return (
    <div className="table-scroll" tabIndex={0}><table className="table">
      <thead>
        <tr>
          <th>{tx("언어 방향")}</th>
          <th className="num">{tx("문항")}</th>
          <th className="num">Recall@{k}</th>
          <th className="num">{tx("값")}</th>
          <th className="num">{tx("평가 / 실패")}</th>
        </tr>
      </thead>
      <tbody>
        {data.groups.map((g) => {
          const r = g.metrics.recall;
          const label = directionLabel(g);
          return (
            <tr key={`${g.query_language}-${g.evidence_language}`} data-direction={g.direction}>
              <td>{label} {directionBadge(g.direction)}</td>
              <td className="num">{g.n}</td>
              <td className="num">{r && r.value !== null ? <meter className="bar" min={0} max={1} low={0.5} high={0.8} optimum={1} value={r.value} aria-label={`${label} Recall`} /> : "—"}</td>
              <td className="num">{formatMetric(r)}</td>
              <td className="num muted">{r ? `${r.eligible} / ${r.failed}` : "—"}</td>
            </tr>
          );
        })}
      </tbody>
    </table></div>
  );
}

/** 평가가 끝난 뒤에만 불러온다(enabled). 실행 중에는 문항 수가 바뀌므로 executed를 키에 넣는다. */
export function LanguageBreakdown({ pid, eid, k, enabled, stamp }: { pid: string; eid: string; k: number; enabled: boolean; stamp?: number }) {
  useLang();
  const q = useQuery({
    queryKey: ["eval-breakdown-language", pid, eid, stamp],
    enabled,
    queryFn: () => api.get<LanguageBreakdownInfo>(`/projects/${pid}/evaluations/${eid}/breakdown?by=language`),
  });
  if (!enabled) return null;
  return (
    <Card title={tx("언어 방향별 Recall@{0}", k)} actions={<Badge tone="neutral">{tx("자동 감지")}</Badge>}>
      {q.isLoading ? <Spinner /> : q.isError ? <Notice tone="err">{errorMessage(q.error)}</Notice> : q.data ? <LanguageBreakdownTable data={q.data} k={k} /> : <EmptyState title={tx("아직 결과가 없어요")} />}
      <p className="field__hint">
        {tx("질문과 정답 근거의 언어는 자동으로 감지했고(규칙 v{0}), 번역은 하지 않았어요. 이 표는 진단용이라 성능을 따로 증명하는 근거는 아니에요.", q.data?.language_rules_version ?? "—")}
      </p>
    </Card>
  );
}
