// 휴지통의 프로젝트를 완전히 지우는 확인 창. ID를 직접 적어야 지운다.
import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../../api/client";
import { Modal } from "../../components/Modal";
import { Button, Checkbox, Notice, Spinner, TextField } from "../../components/ui";
import { useLang } from "../../i18n/tx";
import { transferError, tt } from "./text";

interface PurgePreview { project_id: string; name: string; rows: Record<string, number>; files: number | null; backups: number }

export function PurgeDialog({ pid, onClose, onDone }: { pid: string; onClose: () => void; onDone: () => void }) {
  useLang();
  const [typed, setTyped] = useState("");
  const [backups, setBackups] = useState(false);
  const preview = useQuery({ queryKey: ["purge-preview", pid], gcTime: 0, queryFn: () => api.get<PurgePreview>(`/projects/${pid}/purge`) });
  const run = useMutation({
    mutationFn: () => api.post(`/projects/${pid}:purge`, { confirm: typed, delete_backups: backups }),
    onSuccess: onDone,
  });
  const p = preview.data;
  return (
    <Modal open onOpenChange={(open) => { if (!open && !run.isPending) onClose(); }} title={tt("purge.title")} description={tt("purge.desc")}
      footer={<>
        <Button disabled={run.isPending} onClick={onClose}>{tt("cancel")}</Button>
        <Button variant="danger" disabled={!p || typed !== pid || run.isPending} onClick={() => run.mutate()}>{tt("purge.run")}</Button>
      </>}>
      {preview.isError ? <Notice tone="err">{transferError(preview.error)}</Notice> : !p ? <Spinner label={tt("loading")} /> : <>
        <p><strong>{p.name}</strong></p>
        <dl className="kv">
          <dt>{tt("purge.rows")}</dt><dd>{tt("purge.count", { count: Object.values(p.rows).reduce((a, b) => a + b, 0) })}</dd>
          <dt>{tt("purge.files")}</dt><dd>{p.files === null ? "—" : tt("purge.count", { count: p.files })}</dd>
          <dt>{tt("purge.kept")}</dt><dd>{tt("purge.keptValue")}</dd>
        </dl>
        {p.backups > 0 && <>
          <Checkbox id="purge-backups" label={tt("purge.backups", { count: p.backups })} checked={backups} disabled={run.isPending} onChange={(e) => setBackups(e.target.checked)} />
          {!backups && <Notice tone="warn">{tt("purge.backupsLeft")}</Notice>}
        </>}
        <TextField id="purge-confirm" label={tt("purge.confirm", { id: pid })} value={typed} autoComplete="off" disabled={run.isPending} onChange={(e) => setTyped(e.target.value)} />
      </>}
      {run.isError && <Notice tone="err">{transferError(run.error)}</Notice>}
    </Modal>
  );
}
