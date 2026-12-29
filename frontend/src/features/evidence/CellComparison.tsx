// 16 복구 비교: 원본 · 복구 전 글 · 복구한 칸을 나란히 보고, 사람이 확인한 칸만 승인한다. 승인 전에는 아무것도 바뀌지 않는다.
import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useMutation } from "@tanstack/react-query";
import { api, errorMessage, type CellReviewData, type RecoveredCell } from "../../api/client";
import { Badge, Button, Card, Checkbox, Notice, type Tone } from "../../components/ui";
import { Modal } from "../../components/Modal";
import { tx, useLang } from "../../i18n/tx";

const GROUP: Record<RecoveredCell["group"], { tone: Tone; label: () => string }> = {
  verified: { tone: "ok", label: () => tx("자동 확인") },
  approved: { tone: "ok", label: () => tx("사람 승인") },
  open: { tone: "warn", label: () => tx("확인 필요") },
  conflict: { tone: "err", label: () => tx("값 충돌") },
  rejected: { tone: "neutral", label: () => tx("제외됨") },
};
const CHECK: Record<string, () => string> = {
  text_layer: () => tx("원본 글자와 같음"),
  text_layer_conflict: () => tx("원본 글자와 다름"),
  arithmetic: () => tx("표의 합계 계산으로 확인"),
  no_text_layer: () => tx("비교할 글자가 원본에 없음"),
  text_number_missing: () => tx("문장의 숫자가 원본 글자에 없음"),
  row_width: () => tx("행의 칸 수가 머리글과 다름"),
  header_conflict: () => tx("열 이름이 원본과 다름"),
  header_unconfirmed: () => tx("열 이름을 원본에서 확인하지 못함"),
  owner_unconfirmed: () => tx("행이 속한 묶음 이름을 원본에서 확인하지 못함"),
  unit_conflict: () => tx("단위가 원본과 다름"),
  unit_unconfirmed: () => tx("단위를 원본에서 확인하지 못함"),
  human_approved: () => tx("사람이 원본과 비교해 승인"),
  human_rejected: () => tx("사람이 틀린 값으로 제외"),
};
const keyOf = (c: RecoveredCell) => `${c.char_start}:${c.address}`;
const digits = (text: string) => text.replace(/[,\s]/g, "");
/** 수 하나가 앞뒤 숫자와 붙지 않고 그대로 있는지. */
const has = (text: string, value: string) => {
  const want = digits(value).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return !!want && new RegExp(`(?<![\\d.])${want}(?![\\d]|\\.\\d)`).test(text.replace(/(\d),(?=\d)/g, "$1"));
};

export function CellComparison({ pid, doc, data, page, original, onSaved }: {
  pid: string;
  doc: string;
  data: CellReviewData;
  page: number | null;
  original: ReactNode;
  onSaved: (revisionId: string) => void;
}) {
  useLang();
  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set());
  const [open, setOpen] = useState(false);
  const [checked, setChecked] = useState(false);
  const items = data.items.filter((c) => page === null || c.page === null || c.page === page);
  const free = data.current ? items.filter((c) => c.can_decide) : [];
  const chosen = data.items.filter((c) => picked.has(keyOf(c)));
  const before = data.before?.pages[page === null ? "" : String(page)] ?? null;
  const save = useMutation({
    mutationFn: (decision: "approve" | "reject") => api.post<{ revision_id: string }>(`/projects/${pid}/sources/${doc}/revisions/${data.revision.id}/cells:review`, {
      confirmed: checked,
      items: chosen.map((c) => ({ char_start: c.char_start, address: c.address, part: c.part, decision })),
    }),
    onSuccess: (r) => { setOpen(false); setPicked(new Set()); setChecked(false); onSaved(r.revision_id); },
  });
  const toggle = (cells: RecoveredCell[]) => setPicked((old) => {
    const next = new Set(old);
    const all = cells.every((c) => next.has(keyOf(c)));
    for (const c of cells) if (all) next.delete(keyOf(c)); else next.add(keyOf(c));
    return next;
  });
  const n = data.counts;
  const oldText = (c: RecoveredCell) => before === null ? "—" : c.value && has(before, c.value) ? tx("같은 값 있음") : tx("없던 값");

  return (
    <div className="stack">
      <p>{tx("칸 {0}개 · 자동 확인 {1} · 사람 승인 {2} · 확인 필요 {3} · 값 충돌 {4} · 제외 {5}", n.total, n.verified, n.approved, n.open, n.conflict, n.rejected)}</p>
      {!data.current && <Notice tone="warn">{tx("과거 버전이라 보기만 할 수 있어요.")}</Notice>}
      <div className="grid-2">
        <Card title={tx("원본")}>{original}</Card>
        <Card title={data.before ? tx("복구 전에 읽은 글 (v{0})", data.before.seq) : tx("복구 전에 읽은 글")}>
          {before ? <pre className="mono" tabIndex={0} style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{before}</pre> : <p className="muted">{tx("이 쪽에서 글자를 읽지 못했어요. 원본과 직접 비교하세요.")}</p>}
        </Card>
      </div>
      <Card title={tx("복구한 표의 칸")}>
        <p className="field__hint">{tx("같은 행이나 열에 확인하지 못한 칸이 남으면 그 행의 값으로 답하지 않아요. 답에 쓸 행과 열을 함께 확인하세요. 원본과 다른 칸은 승인할 수 없어요.")}</p>
        <div className="table-scroll" tabIndex={0}>
          <table className="table">
            <thead><tr><th>{tx("선택")}</th><th>{tx("칸")}</th><th>{tx("행")}</th><th>{tx("열")}</th><th className="num">{tx("복구한 값")}</th><th>{tx("복구 전 글")}</th><th>{tx("상태")}</th><th>{tx("확인 근거")}</th></tr></thead>
            <tbody>
              {items.map((c, i) => {
                const row = free.filter((x) => x.char_start === c.char_start);
                const first = items.findIndex((x) => x.char_start === c.char_start) === i;
                return (
                  <tr key={keyOf(c)}>
                    <td>{data.current && c.can_decide ? <input type="checkbox" aria-label={tx("{0} 칸 선택", c.address)} checked={picked.has(keyOf(c))} onChange={() => toggle([c])} /> : "—"}</td>
                    <td className="mono">{c.address}</td>
                    <td>{c.row ?? "—"}{first && row.length > 1 && <> <Button size="sm" variant="ghost" onClick={() => toggle(row)} aria-label={tx("{0} 행 전체 선택", c.row ?? c.address)}>{tx("행 선택")}</Button></>}</td>
                    <td>{c.field ?? "—"}</td>
                    <td className="num">{c.value ?? "—"}{c.unit ? ` ${c.unit}` : ""}</td>
                    <td>{oldText(c)}</td>
                    <td><Badge tone={GROUP[c.group].tone}>{GROUP[c.group].label()}</Badge></td>
                    <td>
                      {c.check ? CHECK[c.check]?.() ?? c.check : "—"}
                      {c.conflict && <div className="muted">{tx("읽은 값 {0} · 원본 {1}", c.conflict.read ?? "—", c.conflict.source ?? "—")}</div>}
                      {c.review && <div className="muted">{tx("{0} · v{1}에서 검토", c.review.at.slice(0, 10), c.review.base_seq)}</div>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <div className="row wrap case-review__actions">
          <Button disabled={!free.length} onClick={() => toggle(free)}>{tx("확인할 칸 모두 선택")}</Button>
          <Button variant="primary" disabled={!chosen.length || !data.current} onClick={() => { save.reset(); setChecked(false); setOpen(true); }}>{tx("변경 검토")}</Button>
        </div>
      </Card>
      {n.approved > 0 && <Notice>{tx("승인한 칸을 답에 쓰려면 이 버전으로 스냅샷과 색인을 새로 만드세요.")} <Link to={`/projects/${pid}/sources`}>{tx("자료 화면")}</Link></Notice>}
      <Modal
        open={open}
        onOpenChange={(o) => !save.isPending && setOpen(o)}
        title={tx("칸 {0}개 검토", chosen.length)}
        description={tx("새 버전을 만들어 저장해요. 원본 파일과 지금 버전은 그대로 남아요.")}
        footer={<>
          <Button variant="ghost" disabled={save.isPending} onClick={() => setOpen(false)}>{tx("취소")}</Button>
          <Button disabled={!checked || save.isPending} onClick={() => save.mutate("reject")}>{tx("틀린 값으로 제외")}</Button>
          <Button variant="primary" disabled={!checked || save.isPending} onClick={() => save.mutate("approve")}>{tx("맞는 값으로 승인")}</Button>
        </>}
      >
        <div className="table-scroll" tabIndex={0}>
          <table className="table">
            <thead><tr><th>{tx("칸")}</th><th>{tx("행")}</th><th>{tx("열")}</th><th className="num">{tx("복구한 값")}</th></tr></thead>
            <tbody>{chosen.map((c) => <tr key={keyOf(c)}><td className="mono">{c.address}</td><td>{c.row ?? "—"}</td><td>{c.field ?? "—"}</td><td className="num">{c.value}{c.unit ? ` ${c.unit}` : ""}</td></tr>)}</tbody>
          </table>
        </div>
        <Checkbox id="cells-compared" label={tx("값·행·열·단위를 원본과 하나씩 비교했어요")} checked={checked} onChange={(e) => setChecked(e.target.checked)} />
        {save.isError && <Notice tone="err">{errorMessage(save.error)}</Notice>}
      </Modal>
    </div>
  );
}
