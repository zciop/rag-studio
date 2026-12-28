// 읽기 점검: 쪽마다 구조가 깨질 수 있는 영역을 보여 주고, 로컬 복구와 그림 읽기를 나눠 실행한다.
// 그림은 고른 영역만 보내고, 외부로 보낼 때는 보낼 것과 최대 비용을 확인한 뒤에만 실행한다. 원본과 지금 버전은 그대로 남는다.
import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, errorMessage, type RecoveryPreview, type RecoveryReader, type RegionData, type RegionItem } from "../../api/client";
import { Badge, Button, Card, Checkbox, Notice, SelectField, Spinner, type Tone } from "../../components/ui";
import { Modal } from "../../components/Modal";
import { useUsd } from "../../components/useUsd";
import { localeTag, sx, tx, useLang } from "../../i18n/tx";
import { modeLabel } from "./mode";

const KIND: Record<string, () => string> = {
  scan: () => tx("스캔한 쪽"), image: () => tx("그림"), table: () => tx("표"), chart: () => tx("차트"), formula: () => tx("수식"), columns: () => tx("여러 단"),
};
const REASON: Record<string, () => string> = {
  NO_TEXT_LAYER: () => tx("글자 정보가 없어 지금은 읽지 못해요"),
  OCR_DIGIT_CONFUSION: () => tx("숫자에 글자가 섞여 있어요"),
  RULED_TABLE: () => tx("표의 행과 열을 살려야 해요"),
  NO_RULED_LINES: () => tx("선이 없는 표예요"),
  COLUMNS_UNCLEAR: () => tx("열 위치가 분명하지 않아요"),
  MERGED_CELLS: () => tx("합쳐진 칸이 있어요"),
  CONTINUES_FROM_PREVIOUS_PAGE: () => tx("앞쪽에서 이어진 표예요"),
  TEXT_IN_IMAGE_NOT_READ: () => tx("그림 속 글은 아직 읽지 않았어요"),
  CHART_AXES: () => tx("축과 막대가 있는 차트예요"),
  CHART_CURVES: () => tx("선으로 그린 차트예요"),
  VALUES_NOT_LINKED: () => tx("값과 항목 이름이 이어지지 않아요"),
  MATH_SYMBOLS: () => tx("첨자와 분수 모양이 사라져요"),
  MULTIPLE_COLUMNS: () => tx("여러 단의 글이 섞일 수 있어요"),
};
const STRENGTH: Record<string, { tone: Tone; label: () => string }> = {
  strong: { tone: "err", label: () => tx("위험 높음") },
  medium: { tone: "warn", label: () => tx("위험 보통") },
  weak: { tone: "neutral", label: () => tx("위험 낮음") },
};
const READER: Record<string, () => string> = {
  ollama: () => tx("이 컴퓨터의 모델"), nebius: () => tx("외부 모델 (Nebius)"), fixture: () => tx("시험용 응답"),
};
const FIX: Record<string, string> = { EXTERNAL_BLOCKED: "security", BUDGET_ZERO: "budget", BUDGET_EXCEEDED: "budget", BUDGET_RECONCILIATION_REQUIRED: "budget", PRICE_UNKNOWN: "budget" };

export function RegionRecovery({ pid, doc, revId, failed, onStarted, onPage, onCells }: {
  pid: string;
  doc: string;
  revId: string;
  /** 앞서 실행한 복구가 실패했을 때의 이유. */
  failed: string | null;
  onStarted: (revisionId: string) => void;
  onPage: (page: number) => void;
  onCells: () => void;
}) {
  useLang();
  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set());
  const [open, setOpen] = useState(false);
  const regions = useQuery({ queryKey: ["regions", pid, doc, revId], queryFn: () => api.get<RegionData>(`/projects/${pid}/sources/${doc}/revisions/${revId}/regions`) });
  const start = useMutation({
    mutationFn: (body: { reader: string; regions: string[]; confirm_cost?: boolean }) => api.post<{ revision_id: string }>(`/projects/${pid}/sources/${doc}:recover`, body),
    onSuccess: (r) => { setOpen(false); setPicked(new Set()); onStarted(r.revision_id); },
  });

  if (regions.isLoading) return <Spinner label={tx("쪽마다 읽기 문제를 찾는 중")} />;
  if (regions.isError) return <Notice tone="err">{errorMessage(regions.error)} <Button size="sm" onClick={() => void regions.refetch()}>{tx("다시 시도")}</Button></Notice>;
  const d = regions.data!;
  const all = d.pages.flatMap((p) => p.regions);
  const local = all.filter((r) => r.need === "layout");
  const image = all.filter((r) => r.need === "image");
  const localLeft = local.filter((r) => !r.recovered).length;
  const imageLeft = image.filter((r) => !r.recovered).length;
  const held = all.reduce((n, r) => n + (r.recovered?.held ?? 0), 0);
  const toggle = (id: string) => setPicked((old) => {
    const next = new Set(old);
    if (!next.delete(id)) next.add(id);
    return next;
  });

  return (
    <div className="stack">
      {failed && <Notice tone="err">{tx("복구하지 못했어요. 원본과 이전 버전은 그대로예요.")} {sx(failed)}</Notice>}
      <Card emphasis title={all.length === 0 ? tx("복구할 곳이 없어요") : tx("읽기 문제가 있을 수 있는 곳 {0}개", all.length)}>
        {all.length === 0 ? <p>{tx("검사한 {0}쪽에서 문제를 찾지 못했어요. 모델을 부르지 않고 지금 버전을 그대로 쓰면 돼요.", d.checked_pages)}</p> : (
          <p>{tx("이 컴퓨터에서 고칠 곳 {0}개 · 그림을 읽어야 하는 곳 {1}개 · 복구한 곳 {2}개", localLeft, imageLeft, all.length - localLeft - imageLeft)}</p>
        )}
        {d.checked_pages < d.page_count && <Notice tone="warn">{tx("전체 {0}쪽 중 {1}쪽만 검사했어요.", d.page_count, d.checked_pages)}</Notice>}
        {d.run_mode && <p className="muted">{tx("실행 모드")} <Badge>{modeLabel(d.run_mode)}</Badge></p>}
        {!d.current && <Notice tone="warn">{tx("과거 버전이라 보기만 할 수 있어요.")}</Notice>}
        <div className="row wrap">
          {localLeft > 0 && <Button variant="primary" disabled={!d.current || start.isPending} onClick={() => start.mutate({ reader: "layout", regions: [] })}>{tx("로컬에서 시작")}</Button>}
          {imageLeft > 0 && <Button variant={localLeft > 0 ? "secondary" : "primary"} disabled={!d.current || start.isPending || picked.size === 0} onClick={() => { start.reset(); setOpen(true); }}>{tx("고른 그림 {0}개 읽기", picked.size)}</Button>}
          {held > 0 && <Button variant={localLeft + imageLeft > 0 ? "secondary" : "primary"} onClick={onCells}>{tx("확인할 값 {0}개 보기", held)}</Button>}
        </div>
        {localLeft > 0 && <p className="field__hint">{tx("모델과 외부 전송 없이 표와 단 순서를 복구해 새 버전을 만들어요. 원본은 바뀌지 않아요.")}</p>}
        {start.isError && !open && <Notice tone="err">{errorMessage(start.error)}</Notice>}
      </Card>

      {d.pages.filter((p) => p.regions.length > 0 || p.risk === "unknown").map((p) => (
        <Card key={p.page} title={tx("{0}쪽", p.page)} actions={<Button size="sm" onClick={() => onPage(p.page)}>{tx("원본에서 {0}쪽 보기", p.page)}</Button>}>
          {p.risk === "unknown" && <Notice tone="warn">{tx("이 쪽은 검사하지 못했어요. 원본과 직접 비교하세요.")}</Notice>}
          <ul className="stack">
            {p.regions.map((r) => <Region key={r.id} r={r} checked={picked.has(r.id)} disabled={!d.current || start.isPending} onToggle={() => toggle(r.id)} />)}
          </ul>
        </Card>
      ))}
      {open && <ReadDialog pid={pid} doc={doc} regions={[...picked]} readers={d.readers} max={d.max_regions} pending={start.isPending} error={start.error} onClose={() => setOpen(false)} onRun={(reader, confirm) => start.mutate({ reader, regions: [...picked], confirm_cost: confirm })} />}
    </div>
  );
}

function Region({ r, checked, disabled, onToggle }: { r: RegionItem; checked: boolean; disabled: boolean; onToggle: () => void }) {
  const kind = KIND[r.kind]?.() ?? r.kind;
  const s = STRENGTH[r.strength];
  const done = r.recovered;
  return (
    <li>
      <div className="row wrap">
        {r.need === "image" && !done ? <Checkbox id={`region-${r.id}`} label={tx("{0} 고르기", `${kind} ${r.id}`)} checked={checked} disabled={disabled} onChange={onToggle} /> : <strong>{kind}</strong>}
        {done ? <Badge tone={done.held > 0 ? "warn" : "ok"}>{done.held > 0 ? tx("복구함 · 확인 필요") : tx("복구함")}</Badge> : <Badge tone={s?.tone}>{s?.label() ?? r.strength}</Badge>}
        {done && <Badge>{modeLabel(done.mode)}</Badge>}
        {!done && <span className="muted">{r.need === "layout" ? tx("이 컴퓨터에서 복구 가능") : tx("그림 읽기가 필요함")}</span>}
      </div>
      <p>{r.reasons.map((x) => REASON[x]?.() ?? x).join(" · ")}</p>
      {done && done.verified + done.approved + done.held > 0 && <p className="muted">{tx("자동 확인 {0} · 사람 승인 {1} · 확인 필요 {2}", done.verified, done.approved, done.held)}</p>}
      <details><summary>{tx("자세한 정보")}</summary><p className="mono">{r.id} · bbox [{r.bbox.join(", ")}] pt · {r.reasons.join(", ")}</p></details>
    </li>
  );
}

function ReadDialog({ pid, doc, regions, readers, max, pending, error, onClose, onRun }: {
  pid: string; doc: string; regions: string[]; readers: RecoveryReader[]; max: number; pending: boolean; error: unknown; onClose: () => void; onRun: (reader: string, confirm: boolean) => void;
}) {
  const usd = useUsd();
  const choices = readers.filter((r) => r.id !== "layout");
  const [reader, setReader] = useState((choices.find((r) => !r.blocker && !r.external) ?? choices[0])?.id ?? "ollama");
  const [agreed, setAgreed] = useState(false);
  const picked = choices.find((r) => r.id === reader);
  const preview = useQuery({
    queryKey: ["recover-preview", pid, doc, reader, regions],
    gcTime: 0,
    queryFn: () => api.post<RecoveryPreview>(`/projects/${pid}/sources/${doc}:recover-preview`, { reader, regions }),
  });
  const p = preview.data;
  const sends = !!p && p.external && p.calls > 0;
  const personal = Object.values(p?.personal ?? {}).reduce((a, b) => a + b, 0);
  return (
    <Modal open onOpenChange={(v) => { if (!v && !pending) onClose(); }} title={tx("그림을 무엇으로 읽을까요?")}
      description={tx("고른 영역만 잘라서 읽어요. 읽은 값은 원본과 맞는지 확인하기 전까지 답에 쓰지 않아요.")}
      footer={<><Button disabled={pending} onClick={onClose}>{tx("취소")}</Button>
        <Button variant="primary" disabled={!p || preview.isFetching || !!p.blocker || pending || (sends && !agreed)} onClick={() => onRun(reader, agreed)}>{sends ? tx("확인하고 보내기") : tx("읽기 시작")}</Button></>}>
      <SelectField id="region-reader" label={tx("읽는 방법")} value={reader} disabled={pending} onChange={(e) => { setReader(e.target.value); setAgreed(false); }}
        options={choices.map((r) => ({ value: r.id, label: `${READER[r.id]?.() ?? r.id}${r.blocker ? tx(" · 지금은 쓸 수 없음") : ""}` }))} />
      {picked?.mode === "MOCK" && <Notice tone="warn">{tx("미리 적어 둔 시험용 응답이에요. 실제 모델이 읽은 결과가 아니에요.")}</Notice>}
      {preview.isError ? <Notice tone="err">{errorMessage(preview.error)}</Notice> : !p || preview.isFetching ? <Spinner label={tx("보낼 영역과 비용을 계산하는 중")} /> : <>
        <dl className="kv">
          <dt>{tx("읽을 영역")}</dt><dd>{tx("{0}개 ({1}쪽)", p.regions.length, p.pages.join(", "))}</dd>
          <dt>{tx("저장한 결과를 다시 쓰는 영역")}</dt><dd>{tx("{0}개", p.saved)}</dd>
          <dt>{tx("외부 전송")}</dt><dd>{sends ? tx("영역 {0}개의 이미지를 보내요", p.calls) : tx("없음")}</dd>
          <dt>{tx("최대 비용")}</dt><dd>{sends ? <>{p.cost_max === null ? "—" : tx("{0}원", p.cost_max.toLocaleString(localeTag()))}{usd(p.cost_max)} <Badge tone="warn">{tx("추정")}</Badge></> : tx("{0}원", 0)}</dd>
          <dt>{tx("모델")}</dt><dd className="mono">{picked?.model ?? "—"}</dd>
        </dl>
        {regions.length > max && <Notice tone="warn">{tx("한 번에 {0}개까지 읽을 수 있어요.", max)}</Notice>}
        {personal > 0 && <Notice tone="warn">{tx("개인정보로 보이는 글 {0}개를 찾았어요.", personal)}</Notice>}
        {p.external && p.unreadable > 0 && <p className="muted">{tx("그림 {0}개 속의 개인정보는 미리 확인할 수 없어요. 보내기 전에 원본을 직접 보세요.", p.unreadable)}</p>}
        {p.blocker ? <Notice tone="warn">{sx(p.blocker.message)} {p.external && p.blocker.code !== "PERSONAL_DATA" && <Link to={`/settings/${FIX[p.blocker.code] ?? "models"}`}>{tx("설정에서 고치기")}</Link>}</Notice>
          : sends && <Checkbox id="region-confirm" label={tx("고른 영역의 이미지가 외부로 전송되고 비용이 드는 것을 확인했어요")} checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />}
      </>}
      {!!error && <Notice tone="err">{errorMessage(error)}</Notice>}
    </Modal>
  );
}
