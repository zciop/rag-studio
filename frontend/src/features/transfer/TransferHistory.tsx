// 외부 전송 이력(화면 25). 무엇이 나갔는지, 비용이 확인됐는지, 다시 하려면 무엇을 해야 하는지 보여 준다.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { Badge, Button, Notice, Spinner, type Tone } from "../../components/ui";
import { localeTag, useLang } from "../../i18n/tx";
import { transferError, tt } from "./text";
import type { Transfer, TransferStatus } from "./types";

const TONE: Record<TransferStatus, Tone> = {
  pending: "neutral", approved: "progress", running: "progress", succeeded: "ok", failed: "err",
  cancelled: "neutral", expired: "neutral", interrupted: "warn", unknown: "warn",
};

export function TransferHistory({ pid }: { pid: string }) {
  useLang();
  const client = useQueryClient();
  const key = ["transfers", pid];
  const list = useQuery({ queryKey: key, queryFn: () => api.get<Transfer[]>(`/projects/${pid}/transfers`) });
  const cancel = useMutation({
    mutationFn: (id: string) => api.post<Transfer>(`/projects/${pid}/transfers/${id}:cancel`),
    onSettled: () => client.invalidateQueries({ queryKey: key }),
  });
  return (
    <section aria-label={tt("history")}>
      <h2 className="section-title">{tt("history")}</h2>
      {cancel.isError && <Notice tone="err">{transferError(cancel.error)}</Notice>}
      {list.isError ? <Notice tone="err">{transferError(list.error)}</Notice>
        : !list.data ? <Spinner label={tt("loading")} />
        : list.data.length === 0 ? <p className="muted">{tt("historyEmpty")}</p>
        : <ul>{list.data.map((x) => (
          <li key={x.id}>
            <div className="row wrap">
              <Badge tone={TONE[x.status]}>{tt(`status.${x.status}`)}</Badge>
              <span>{tt(x.sent === null ? "sent.unknown" : x.sent ? "sent.yes" : "sent.no")}</span>
              <span className="mono">{x.endpoint} · {x.model}</span>
              <time dateTime={x.created_at}>{new Date(x.created_at).toLocaleString(localeTag())}</time>
              {x.sent !== false && <span>{x.cost === null ? tt("costUnknown") : tt("won", { amount: x.cost.toLocaleString(localeTag(), { maximumFractionDigits: 2 }) })}</span>}
              {["pending", "approved", "running"].includes(x.status) && <Button size="sm" disabled={cancel.isPending} onClick={() => cancel.mutate(x.id)}>{tt("stopSending")}</Button>}
            </div>
            {x.recovery && <p className="muted">{tt(`next.${x.recovery.next}`)}</p>}
          </li>
        ))}</ul>}
    </section>
  );
}
