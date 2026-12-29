// 휴지통에 있는 프로젝트. 되돌리거나 완전히 지운다. 휴지통이 비었으면 아무것도 보이지 않는다.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type Project } from "../../api/client";
import { Button, Card, Notice } from "../../components/ui";
import { useLang } from "../../i18n/tx";
import { PurgeDialog } from "./PurgeDialog";
import { transferError, tt } from "./text";

export function TrashProjects() {
  useLang();
  const client = useQueryClient();
  const [purging, setPurging] = useState<string | null>(null);
  const list = useQuery({ queryKey: ["projects", "trash"], queryFn: () => api.get<Project[]>("/trash/projects") });
  const refresh = () => client.invalidateQueries({ queryKey: ["projects"] });
  const restore = useMutation({ mutationFn: (pid: string) => api.post(`/projects/${pid}:restore`), onSettled: refresh });
  if (list.isError) return <Notice tone="err">{transferError(list.error)}</Notice>;
  if (!list.data?.length) return null;
  return (
    <Card title={tt("trash.title")}>
      {restore.isError && <Notice tone="err">{transferError(restore.error)}</Notice>}
      {list.data.map((p) => (
        <div className="continue-row" key={p.id}>
          <span>{p.name}</span>
          <div className="row">
            <Button size="sm" disabled={restore.isPending} aria-label={tt("trash.restoreOf", { name: p.name })} onClick={() => restore.mutate(p.id)}>{tt("trash.restore")}</Button>
            <Button size="sm" variant="danger" disabled={restore.isPending} aria-label={tt("trash.purgeOf", { name: p.name })} onClick={() => setPurging(p.id)}>{tt("purge.run")}</Button>
          </div>
        </div>
      ))}
      {purging && <PurgeDialog pid={purging} onClose={() => setPurging(null)} onDone={() => { setPurging(null); void refresh(); }} />}
    </Card>
  );
}
