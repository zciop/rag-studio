// 자료 분석(P4-01): 올린 파일을 빠짐없이 세고, 읽지 못한 파일과 자료 특성을 알린 뒤 다음 행동 하나를 권한다.
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, errorMessage, type SourceAnalysis } from "../../api/client";
import { Badge, Button, Card, Notice, Spinner, type Tone } from "../../components/ui";
import { errorText, tx, useLang } from "../../i18n/tx";

const STATE: Record<string, { tone: Tone; label: () => string }> = {
  failed: { tone: "err", label: () => tx("읽기 실패") },
  unreadable: { tone: "err", label: () => tx("글자를 찾지 못함") },
  duplicate: { tone: "neutral", label: () => tx("같은 내용") },
  rejected: { tone: "err", label: () => tx("받지 못함") },
  replaced: { tone: "neutral", label: () => tx("새 버전으로 바뀜") },
  removed: { tone: "neutral", label: () => tx("지운 자료") },
};
const LANGUAGE: Record<string, () => string> = {
  ko: () => tx("한국어"), en: () => tx("영어"), mixed: () => tx("한국어·영어 섞임"), unknown: () => tx("언어를 알 수 없음"),
};
const DOMAIN: Record<string, () => string> = {
  policy: () => tx("규정·계약"), finance: () => tx("재무"), technical: () => tx("기술 문서"), medical: () => tx("의료"),
  education: () => tx("교육"), research: () => tx("연구 논문"), unknown: () => tx("알 수 없음"),
};

export function SourceAnalysisCard({ pid, stamp, onRetry, onUpload, busy }: { pid: string; stamp: string; onRetry: (doc: string) => void; onUpload: () => void; busy: boolean }) {
  useLang();
  const q = useQuery({ queryKey: ["source-analysis", pid, stamp], queryFn: () => api.get<SourceAnalysis>(`/projects/${pid}/source-analysis`), placeholderData: (old) => old });
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)} <Button size="sm" onClick={() => void q.refetch()}>{tx("다시 확인")}</Button></Notice>;
  if (!q.data) return <Spinner label={tx("자료를 분석하는 중")} />;
  const { inputs: n, summary: s, excluded, conflicts, documents, next } = q.data;
  if (n.total === 0) return null;
  const older = documents.filter((d) => d.newer);
  const poor = documents.filter((d) => d.quality !== "good");
  const guessed = documents.filter((d) => d.domain_evidence?.length > 0);
  return (
    <Card emphasis title={tx("자료 분석")}>
      <div className="stack">
      <p>
        <strong>{n.pending ? tx("올린 파일 {0}개 = 읽음 {1} + 제외 {2} + 처리 중 {3}", n.total, n.included, n.excluded, n.pending) : tx("올린 파일 {0}개 = 읽음 {1} + 제외 {2}", n.total, n.included, n.excluded)}</strong>
      </p>
      {next === "goal" && (
        <div className="row wrap">
          <Link className="btn btn--primary btn--md" to={`/projects/${pid}/auto`}>{tx("목적 선택")}</Link>
          <span className="muted">{tx("설정을 몰라도 돼요. 이 컴퓨터에서 후보를 비교해 첫 구성을 만들어요.")}</span>
        </div>
      )}
      {next === "wait" && <p role="status">{tx("파일을 읽고 있어요. 끝나면 목적을 고를 수 있어요.")}</p>}
      {next === "recover" && <Notice tone="warn">{tx("읽을 수 있는 자료가 없어요. 아래 이유를 확인해 다시 읽거나 다른 파일을 올리세요.")} <Button size="sm" onClick={onUpload} disabled={busy}>{tx("다른 파일 올리기")}</Button></Notice>}
      {excluded.length > 0 && (
        <details open={next === "recover"}>
          <summary>{tx("제외된 파일 {0}개와 이유", n.excluded)}</summary>
          <ul className="stack">
            {excluded.map((x, i) => (
              <li key={`${x.document_id ?? x.name}-${i}`}>
                <div className="row wrap">
                  <strong>{x.name}</strong><Badge tone={STATE[x.state]?.tone}>{STATE[x.state]?.label() ?? x.state}</Badge>
                  {x.retry && (x.document_id
                    ? <Button size="sm" disabled={busy} onClick={() => onRetry(x.document_id!)}>{tx("다시 읽기")}</Button>
                    : <Button size="sm" disabled={busy} onClick={onUpload}>{tx("다시 올리기")}</Button>)}
                </div>
                {x.error && <p className="muted">{errorText(x.error)}</p>}
                {x.same_as && <p className="muted">{tx("이미 있는 자료: {0}", x.same_as)}</p>}
              </li>
            ))}
          </ul>
        </details>
      )}
      {s.documents > 0 && (
        <dl className="kv">
          <dt>{tx("파일 형식")}</dt><dd>{Object.entries(s.kinds).map(([k, v]) => `${k.toUpperCase()} ${v}`).join(" · ")}</dd>
          <dt>{tx("언어")}</dt><dd>{Object.entries(s.languages).map(([k, v]) => `${LANGUAGE[k]?.() ?? k} ${v}`).join(" · ")}</dd>
          {s.domains && <><dt>{tx("분야(추정)")}</dt><dd>{Object.entries(s.domains).map(([k, v]) => `${DOMAIN[k]?.() ?? k} ${v}`).join(" · ")}</dd></>}
          <dt>{tx("표가 있는 자료")}</dt><dd>{s.with_tables}</dd>
          <dt>{tx("글자가 없는 쪽")}</dt><dd>{s.scanned_pages}{s.scanned_pages > 0 && ` · ${tx("OCR이 필요해요")}`}</dd>
          <dt>{tx("읽지 않은 그림")}</dt><dd>{s.unchecked_pdfs > 0 ? tx("— · PDF {0}개는 읽기 점검 전이에요", s.unchecked_pdfs) : s.image_regions}</dd>
          <dt>{tx("서로 다른 자료 묶음")}</dt><dd>{tx("{0}개 · 거의 같은 문서는 하나로 세요", s.independent_groups)}</dd>
        </dl>
      )}
      {guessed.length > 0 && (
        <details>
          <summary>{tx("분야를 추정한 근거 {0}개 자료", guessed.length)}</summary>
          <ul className="stack">
            {guessed.slice(0, 10).map((d) => <li key={d.document_id}>{d.name} · {DOMAIN[d.domain]?.() ?? d.domain} · {d.domain_evidence.map((e) => `“${e.term}”`).join(", ")}</li>)}
          </ul>
          <p className="muted">{tx("자료에 나온 낱말로만 짐작했어요. 단서가 부족하면 알 수 없음으로 두고, 구성을 고르는 데는 쓰지 않아요.")}</p>
        </details>
      )}
      {conflicts.length > 0 && (
        <details open>
          <summary>{tx("값이 서로 다른 문서 {0}쌍", conflicts.length)}</summary>
          <ul className="stack">
            {conflicts.slice(0, 5).map((c) => (
              <li key={c.documents.join()}>
                <strong>{c.names.join(" ↔ ")}</strong>
                {c.examples.slice(0, 1).map((e) => <p key={e.a.quote}>“{e.a.quote}” ↔ “{e.b.quote}”</p>)}
              </li>
            ))}
          </ul>
          <p className="muted">{tx("어느 쪽이 맞는지는 정하지 않았어요. 원문을 확인하고 지난 자료는 빼세요.")}</p>
        </details>
      )}
      {(older.length > 0 || poor.length > 0) && (
        <details>
          <summary>{tx("확인하면 좋은 자료 {0}개", new Set([...older, ...poor].map((d) => d.document_id)).size)}</summary>
          <ul className="stack">
            {older.map((d) => <li key={`old-${d.document_id}`}>{d.name} · {tx("더 최근 자료가 있어요: {0}", d.newer)}</li>)}
            {poor.map((d) => <li key={`q-${d.document_id}`}><Link to={`/projects/${pid}/sources/${d.document_id}/review`}>{d.name}</Link> · {d.quality === "poor" ? tx("글자가 깨졌거나 읽지 못했어요") : tx("일부만 읽었거나 확인이 필요해요")}</li>)}
          </ul>
        </details>
      )}
      <p className="muted">{tx("이 컴퓨터에서만 분석했어요 · 외부 호출 0회")}</p>
      </div>
    </Card>
  );
}
