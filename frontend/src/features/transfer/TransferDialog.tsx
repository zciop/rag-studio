// 외부 모델을 부르기 직전에 여는 공용 확인 창(화면 08). 닫기·Esc·취소·로컬 시작은 모두 서버의 승인 대기를 취소한다.
import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../../api/client";
import { Modal } from "../../components/Modal";
import { Badge, Button, Checkbox, Notice, TextField } from "../../components/ui";
import { localeTag, sx, useLang } from "../../i18n/tx";
import { transferError, tt } from "./text";
import type { Transfer, TransferPreview } from "./types";

export function TransferDialog({ transfer, names = {}, onApproved, onCancelled, onLocal }: {
  transfer: TransferPreview;
  names?: Record<string, string>;
  onApproved: (transferId: string) => void;
  onCancelled: () => void;
  onLocal: () => void;
}) {
  useLang();
  const { id, project_id: pid, manifest: m } = transfer;
  const [agreed, setAgreed] = useState(false);
  const [images, setImages] = useState(false);
  const [cap, setCap] = useState(String(transfer.cost_max));
  const url = `/projects/${pid}/transfers/${id}`;
  const approve = useMutation({
    mutationFn: () => api.post<Transfer>(`${url}:approve`, {
      agree: agreed, payload_sha256: transfer.payload_sha256, budget_cap: Number(cap), allow_images: images,
    }),
    onSuccess: () => onApproved(id),
  });
  const cancel = useMutation({ mutationFn: () => api.post<Transfer>(`${url}:cancel`) });
  const cancelThen = (after: () => void) => cancel.mutate(undefined, { onSuccess: () => after() });
  const busy = approve.isPending || cancel.isPending;
  const won = (n: number) => tt("won", { amount: n.toLocaleString(localeTag(), { maximumFractionDigits: 2 }) });
  const plain = (n: number) => n.toLocaleString(localeTag(), { maximumFractionDigits: 2 });
  const limit = Number(cap);
  const capError = !(limit >= transfer.cost_max) ? tt("capLow", { amount: plain(transfer.cost_max) })
    : limit > transfer.remaining ? tt("capHigh", { amount: plain(transfer.remaining) }) : undefined;
  const masked = Object.entries(m.masked);
  const ready = agreed && !capError && (m.images === 0 || images) && !busy;
  const error = approve.error ?? cancel.error;
  return (
    <Modal open onOpenChange={(open) => { if (!open && !busy) cancelThen(onCancelled); }} title={tt("title")} description={tt("desc")}
      footer={<>
        <Button disabled={busy} onClick={() => cancelThen(onCancelled)}>{tt("cancel")}</Button>
        <Button disabled={!ready} onClick={() => approve.mutate()}>{tt("send")}</Button>
        <Button variant="primary" disabled={busy} onClick={() => cancelThen(onLocal)}>{tt("local")}</Button>
      </>}>
      <dl className="kv">
        <dt>{tt("provider")}</dt><dd>{transfer.provider_id} · <span className="mono">{transfer.endpoint}</span></dd>
        <dt>{tt("model")}</dt><dd className="mono">{transfer.model}</dd>
        <dt>{tt("documents")}</dt>
        <dd>{m.documents.length === 0 ? tt("documentsNone") : m.documents.map((d) => {
          const name = names[d.document_id] ?? d.document_id;
          return <div key={d.document_id}>{d.pages.length ? tt("pages", { name, pages: d.pages.join(", ") }) : name}</div>;
        })}</dd>
        <dt>{tt("size")}</dt><dd>{tt("sizeValue", { chars: plain(m.chars), images: m.images })}</dd>
        <dt>{tt("masked")}</dt><dd>{masked.length === 0 ? tt("maskedNone") : masked.map(([kind, n]) => `${sx(kind)} ${n}`).join(" · ")}</dd>
        <dt>{tt("cost")}</dt><dd>{won(transfer.cost_max)} <Badge tone="warn">{tt("estimated")}</Badge></dd>
        <dt>{tt("remaining")}</dt><dd>{won(transfer.remaining)}</dd>
      </dl>
      <details>
        <summary>{tt("preview")}</summary>
        {transfer.preview.map((x, i) => (
          <section key={i}>
            <strong>{tt(`role.${x.role}`)}</strong>
            <p style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{x.text}</p>
          </section>
        ))}
      </details>
      <section>
        <strong>{tt("localTitle")}</strong>
        <ul>{transfer.local_options.map((o) => (
          <li key={o.id}>{tt(`local.${o.id}`)} <Badge tone={o.ready ? "ok" : "neutral"}>{tt(o.ready === null ? "notChecked" : o.ready ? "ready" : "notReady")}</Badge></li>
        ))}</ul>
      </section>
      <TextField id="transfer-cap" label={tt("cap")} hint={tt("capHint")} error={capError} type="number" min={transfer.cost_max} max={transfer.remaining} step="any" value={cap} disabled={busy} onChange={(e) => setCap(e.target.value)} />
      {m.images > 0 && <>
        <Notice tone="warn">{tt("imagesWarn")}</Notice>
        <Checkbox id="transfer-images" label={tt("allowImages", { count: m.images })} checked={images} disabled={busy} onChange={(e) => setImages(e.target.checked)} />
      </>}
      <Checkbox id="transfer-agree" label={tt("agree", { host: transfer.endpoint })} checked={agreed} disabled={busy} onChange={(e) => setAgreed(e.target.checked)} />
      {!!error && <Notice tone="err">{transferError(error)}</Notice>}
    </Modal>
  );
}
