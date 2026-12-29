// 자료 위험(v6 A07): 개인정보·값 상충·빠진 자료를 규칙으로 찾아 가린 값과 위치(문서·쪽)만 보여 준다.
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, errorMessage, type SourceRiskItem, type SourceRisks } from "../../api/client";
import { Badge, Button, Card, Notice, Spinner, type Tone } from "../../components/ui";
import { tx, useLang } from "../../i18n/tx";

const KIND: Record<string, () => string> = {
  rrn: () => tx("주민등록번호"),
  card: () => tx("카드 번호"),
  passport: () => tx("여권 번호"),
  bank_account: () => tx("계좌 번호"),
  phone: () => tx("전화번호"),
  email: () => tx("이메일"),
  value_conflict: () => tx("값 상충"),
  file_rejected: () => tx("받지 못함"),
  parse_failed: () => tx("읽기 실패"),
  no_text: () => tx("글자를 찾지 못함"),
  ocr_pages: () => tx("글자 층이 없는 쪽"),
  low_text: () => tx("글자가 너무 적은 쪽"),
  broken_text: () => tx("깨진 글자"),
  unread_images: () => tx("읽지 않은 그림"),
};
const SEVERITY: Record<SourceRiskItem["severity"], { tone: Tone; label: () => string }> = {
  high: { tone: "err", label: () => tx("높음") },
  medium: { tone: "warn", label: () => tx("보통") },
  low: { tone: "neutral", label: () => tx("낮음") },
};
const SHOWN = 5;

function where(x: SourceRiskItem): string {
  const pages = x.pages ?? [];
  if (pages.length > 1) return tx("{0}쪽 등 {1}개 쪽", pages.slice(0, 5).join(", ") + (pages.length > 5 ? "…" : ""), x.page_total ?? pages.length);
  return x.page != null ? tx("{0}쪽", x.page) : "";
}

function detail(x: SourceRiskItem): string | null {
  if (x.category === "conflict" && x.other) return `${x.value ?? ""} ↔ ${x.other.value} · ${x.other.name}`;
  if (x.category === "pii") return x.checked === false ? tx("{0} · 앞뒤 낱말로 찾았어요", x.preview) : x.preview;
  if (x.kind === "low_text" && x.chars_per_page != null) return tx("쪽당 평균 {0}자", x.chars_per_page);
  if (x.kind === "unread_images" && x.regions) return tx("그림 영역 {0}개", x.regions);
  return null;
}

function Row({ pid, x }: { pid: string; x: SourceRiskItem }) {
  const name = x.document_id ? <Link to={`/projects/${pid}/sources/${x.document_id}/review`}>{x.name}</Link> : <strong>{x.name}</strong>;
  const place = where(x);
  const more = detail(x);
  return (
    <li>
      <div className="row wrap">
        <Badge tone={SEVERITY[x.severity].tone}>{SEVERITY[x.severity].label()}</Badge>
        <span>{KIND[x.kind]?.() ?? x.kind}</span>
        {name}{place && <span className="muted">{place}</span>}
      </div>
      {more && <p className={x.category === "pii" ? "mono muted" : "muted"}>{more}</p>}
    </li>
  );
}

export function SourceRiskCard({ pid, stamp }: { pid: string; stamp: string }) {
  useLang();
  const q = useQuery({ queryKey: ["source-risks", pid, stamp], queryFn: () => api.get<SourceRisks>(`/projects/${pid}/sources:risks`), placeholderData: (old) => old });
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)} <Button size="sm" onClick={() => void q.refetch()}>{tx("다시 확인")}</Button></Notice>;
  if (!q.data) return <Spinner label={tx("자료 위험을 찾는 중")} />;
  const r = q.data;
  if (!r.counts || (r.documents_scanned === 0 && r.counts.total === 0)) return null;
  const kinds = Object.entries(r.kinds).map(([k, v]) => `${KIND[k]?.() ?? k} ${v}`).join(" · ");
  return (
    <Card title={tx("자료 위험")}>
      <div className="stack">
        {r.counts.total === 0
          ? <p role="status">{tx("규칙으로 찾은 위험이 없어요.")}</p>
          : <>
            <p><strong>{tx("확인할 위험 {0}건", r.counts.total)}</strong></p>
            <div className="row wrap">
              <Badge tone={r.counts.pii ? "err" : "neutral"}>{tx("개인정보 {0}", r.counts.pii)}</Badge>
              <Badge tone={r.counts.conflict ? "warn" : "neutral"}>{tx("값 상충 {0}", r.counts.conflict)}</Badge>
              <Badge tone={r.counts.missing ? "err" : "neutral"}>{tx("빠진 자료 {0}", r.counts.missing)}</Badge>
            </div>
            <p className="muted">{kinds}</p>
            <ul className="stack">{r.items.slice(0, SHOWN).map((x, i) => <Row key={`${x.kind}-${x.document_id ?? x.name}-${x.char_start ?? i}`} pid={pid} x={x} />)}</ul>
            {r.items.length > SHOWN && (
              <details>
                <summary>{tx("나머지 {0}건 보기", r.counts.total - SHOWN)}</summary>
                <ul className="stack">{r.items.slice(SHOWN).map((x, i) => <Row key={`${x.kind}-${x.document_id ?? x.name}-${x.char_start ?? i}`} pid={pid} x={x} />)}</ul>
                {r.truncated && <p className="muted">{tx("앞의 {0}건만 보여 줘요. 개수는 모두 셌어요.", r.items.length)}</p>}
              </details>
            )}
            {r.counts.pii > 0 && <p className="muted">{tx("개인정보는 질문에 답할 때 그대로 나올 수 있어요. 필요 없으면 원본에서 지우고 다시 올리세요.")}</p>}
          </>}
        <p className="muted">{tx("이 컴퓨터에서 규칙으로만 찾았고, 찾은 값은 가려서 보여 줘요 · 외부 호출 {0}회", r.external_calls)}</p>
        {!r.recall_measured && <p className="muted">{tx("정답을 표시한 실제 사례로 잰 탐지율은 아직 없어요. 놓친 위험이 있을 수 있어요.")}</p>}
      </div>
    </Card>
  );
}
