// 외부 자료(P1-02): 폴더·웹·커넥터를 읽기 전용으로 연결하고, 바뀐 것만 가져온다. 외부로 나가는 연결은 동기화할 때마다 동의를 받는다.
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type Feed, type FeedDetail, type FeedItemState, type FeedOutcome, type FeedProvider } from "../api/client";
import { Badge, Button, Card, Checkbox, EmptyState, Notice, SelectField, Spinner, TextField, type Tone } from "../components/ui";
import { useI18n } from "../i18n";
import { errorText } from "../i18n/tx";

const PROVIDERS: FeedProvider[] = ["folder", "web", "tavily", "composio"];
const STATUS_TONE: Record<Feed["status"], Tone> = { active: "ok", disconnected: "neutral", permission: "warn" };
const STATE_TONE: Record<FeedItemState, Tone> = { pending: "neutral", current: "ok", missing: "warn", removed: "neutral", error: "err" };
const OUTCOMES: FeedOutcome[] = ["new", "changed", "returned", "reverted", "duplicate", "unchanged", "missing", "removed", "error"];

function useTime() {
  const { lang } = useI18n();
  return (iso: string | null) => (iso ? new Date(iso).toLocaleString(lang === "ko" ? "ko-KR" : "en-US", { dateStyle: "short", timeStyle: "short" }) : "—");
}

export function FeedsPage() {
  const { t } = useI18n();
  const { pid = "" } = useParams();
  const [open, setOpen] = useState("");
  const list = useQuery({
    queryKey: ["feeds", pid],
    queryFn: () => api.get<Feed[]>(`/projects/${pid}/feeds`),
    refetchInterval: (q) => (q.state.data?.some((f) => f.job_id) ? 1000 : false),
  });
  return (
    <div className="page page--wide">
      <header className="page__head"><div><h1 className="page__title">{t("nav.feeds")}</h1><p className="page__sub">{t("feeds.sub")}</p></div></header>
      <NewFeed pid={pid} onCreated={setOpen} />
      <Card title={t("feeds.list")}>
        {list.isPending ? <Spinner /> : list.isError ? <Notice tone="err">{errorMessage(list.error)}</Notice>
          : !list.data.length ? <EmptyState title={t("feeds.empty")} body={t("feeds.emptyBody")} />
          : <div className="stack">{list.data.map((f) => <FeedRow key={f.id} pid={pid} feed={f} open={open === f.id} onOpen={() => setOpen(open === f.id ? "" : f.id)} />)}</div>}
      </Card>
    </div>
  );
}

function NewFeed({ pid, onCreated }: { pid: string; onCreated: (id: string) => void }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const [provider, setProvider] = useState<FeedProvider>("folder");
  const [name, setName] = useState("");
  const [folder, setFolder] = useState("");
  const [recursive, setRecursive] = useState(true);
  const [urls, setUrls] = useState("");
  const [keyEnv, setKeyEnv] = useState("");
  const [account, setAccount] = useState("");
  const [user, setUser] = useState("");
  const [listTool, setListTool] = useState("");
  const [readTool, setReadTool] = useState("");
  const [readArg, setReadArg] = useState("");
  const [contentPath, setContentPath] = useState("content");
  const web = provider === "web" || provider === "tavily";
  const prefix = provider === "tavily" ? "RS_TAVILY_" : "RS_COMPOSIO_";
  const addresses = urls.split("\n").map((u) => u.trim()).filter(Boolean);
  const body = () => {
    if (provider === "folder") return { provider, name, folder: folder.trim(), recursive };
    if (web) return { provider, name, urls: addresses, api_key_env: provider === "tavily" ? keyEnv.trim() : null };
    return {
      provider, name, connected_account_id: account.trim(), user_id: user.trim(), api_key_env: keyEnv.trim(),
      list_tool: { slug: listTool.trim() }, read_tool: { slug: readTool.trim() }, read_id_argument: readArg.trim(), content_path: contentPath.trim(),
    };
  };
  const ready = !!name.trim() && (provider === "folder" ? !!folder.trim()
    : web ? addresses.length > 0 && (provider === "web" || !!keyEnv.trim())
    : [account, user, keyEnv, listTool, readTool, readArg, contentPath].every((x) => x.trim()));
  const create = useMutation({
    mutationFn: () => api.post<Feed>(`/projects/${pid}/feeds`, body()),
    onSuccess: (f) => { setName(""); onCreated(f.id); void qc.invalidateQueries({ queryKey: ["feeds", pid] }); },
  });
  return (
    <Card title={t("feeds.new")}>
      <div className="grid-cols-2">
        <SelectField id="feed-provider" label={t("feeds.provider")} value={provider} onChange={(e) => { setProvider(e.target.value as FeedProvider); setKeyEnv(""); create.reset(); }}
          options={PROVIDERS.map((p) => ({ value: p, label: t(`feeds.provider.${p}`) }))} />
        <TextField id="feed-name" label={t("feeds.name")} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />
        {provider === "folder" && <TextField id="feed-folder" label={t("feeds.folder")} value={folder} onChange={(e) => setFolder(e.target.value)} hint={t("feeds.folderHint")} />}
        {(provider === "tavily" || provider === "composio") && <TextField id="feed-key" label={t("feeds.key")} value={keyEnv} onChange={(e) => setKeyEnv(e.target.value)} hint={t("feeds.keyHint", { prefix })} />}
        {provider === "composio" && <>
          <TextField id="feed-account" label={t("feeds.account")} value={account} onChange={(e) => setAccount(e.target.value)} />
          <TextField id="feed-user" label={t("feeds.user")} value={user} onChange={(e) => setUser(e.target.value)} />
          <TextField id="feed-list-tool" label={t("feeds.listTool")} value={listTool} placeholder="GOOGLEDRIVE_FIND_FILE" onChange={(e) => setListTool(e.target.value)} />
          <TextField id="feed-read-tool" label={t("feeds.readTool")} value={readTool} placeholder="GOOGLEDRIVE_DOWNLOAD_FILE" onChange={(e) => setReadTool(e.target.value)} hint={t("feeds.readTool.hint")} />
          <TextField id="feed-read-arg" label={t("feeds.readArg")} value={readArg} placeholder="file_id" onChange={(e) => setReadArg(e.target.value)} />
          <TextField id="feed-content" label={t("feeds.contentPath")} value={contentPath} onChange={(e) => setContentPath(e.target.value)} />
        </>}
      </div>
      {provider === "folder" && <Checkbox id="feed-recursive" label={t("feeds.recursive")} checked={recursive} onChange={(e) => setRecursive(e.target.checked)} />}
      {web && <div className="field">
        <label className="field__label" htmlFor="feed-urls">{t("feeds.urls")}</label>
        <textarea id="feed-urls" className="input" rows={4} value={urls} aria-describedby="feed-urls-hint" onChange={(e) => setUrls(e.target.value)} />
        <p id="feed-urls-hint" className="field__hint">{t("feeds.urlsHint")}</p>
      </div>}
      {provider !== "folder" && <Notice tone="warn">{t("feeds.external")} {(provider === "tavily" || provider === "composio") && t("feeds.unverified")} <Link to="/settings/security">{t("feeds.settings")}</Link></Notice>}
      {create.isError && <Notice tone="err">{errorMessage(create.error)} <Link to="/settings/security">{t("feeds.settings")}</Link></Notice>}
      <Button variant="primary" disabled={!ready || create.isPending} onClick={() => create.mutate()}>{t("feeds.save")}</Button>
    </Card>
  );
}

function FeedRow({ pid, feed, open, onOpen }: { pid: string; feed: Feed; open: boolean; onOpen: () => void }) {
  const { t } = useI18n();
  const time = useTime();
  const qc = useQueryClient();
  const [external, setExternal] = useState(false);
  const [credits, setCredits] = useState(false);
  const base = `/projects/${pid}/feeds/${feed.id}`;
  const refresh = () => {
    setExternal(false);
    setCredits(false);
    void qc.invalidateQueries({ queryKey: ["feeds", pid] });
  };
  const sync = useMutation({ mutationFn: () => api.post(`${base}:sync`, { confirm_external: external, confirm_credits: credits }), onSettled: refresh });
  const toggle = useMutation({ mutationFn: (to: "connect" | "disconnect") => api.post(`${base}:${to}`), onSettled: refresh });
  const busy = !!feed.job_id;
  const last = feed.last_sync;
  const off = feed.status === "disconnected";
  return (
    <section className="stack" aria-label={feed.name}>
      <div className="row wrap">
        <strong>{feed.name}</strong>
        <span className="muted">{t(`feeds.provider.${feed.provider}`)} · {feed.config.folder ?? feed.config.connected_account_id ?? feed.config.urls?.[0]}{(feed.config.urls?.length ?? 0) > 1 && ` +${(feed.config.urls?.length ?? 0) - 1}`}</span>
        <Badge tone={busy ? "progress" : STATUS_TONE[feed.status]}>{busy ? t("feeds.syncing") : t(`feeds.status.${feed.status}`)}</Badge>
      </div>
      <p className="muted" role="status">
        {last ? <>{t("feeds.last", { time: time(last.ended_at) })}{OUTCOMES.filter((o) => last.counts[o]).map((o) => ` · ${t(`feeds.count.${o}`, { n: last.counts[o] ?? 0 })}`)}</> : t("feeds.never")}
      </p>
      {last?.error && <Notice tone="warn">{errorText(last.error)} ({last.error.code})</Notice>}
      {!off && feed.external && <Checkbox id={`${feed.id}-external`} label={t("feeds.confirmExternal")} checked={external} onChange={(e) => setExternal(e.target.checked)} />}
      {!off && feed.uses_credits && <Checkbox id={`${feed.id}-credits`} label={t("feeds.confirmCredits")} checked={credits} onChange={(e) => setCredits(e.target.checked)} />}
      <div className="row wrap">
        {off
          ? <Button disabled={toggle.isPending} onClick={() => toggle.mutate("connect")}>{t("feeds.connect")}</Button>
          : <>
            <Button variant="primary" disabled={busy || sync.isPending || (feed.external && !external) || (feed.uses_credits && !credits)} onClick={() => sync.mutate()}>{t("feeds.sync")}</Button>
            <Button disabled={toggle.isPending} title={t("feeds.disconnectHint")} onClick={() => toggle.mutate("disconnect")}>{t("feeds.disconnect")}</Button>
          </>}
        <Button aria-expanded={open} onClick={onOpen}>{t("feeds.open")}</Button>
      </div>
      {(sync.isError || toggle.isError) && <Notice tone="err">{errorMessage(sync.error ?? toggle.error)}</Notice>}
      {open && <FeedEntries pid={pid} feed={feed} />}
    </section>
  );
}

function FeedEntries({ pid, feed }: { pid: string; feed: Feed }) {
  const { t } = useI18n();
  const time = useTime();
  // 동기화가 끝난 시각이 바뀌면 다시 읽는다.
  const q = useQuery({
    queryKey: ["feeds", pid, feed.id, feed.last_sync?.ended_at ?? null],
    queryFn: () => api.get<FeedDetail>(`/projects/${pid}/feeds/${feed.id}`),
    refetchInterval: feed.job_id ? 1000 : false,
  });
  if (q.isPending) return <Spinner />;
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)}</Notice>;
  const { entries, changes } = q.data;
  return (
    <div className="stack" role="group" aria-label={t("feeds.detail", { name: feed.name })}>
      {!entries.length ? <p className="muted">{t("feeds.noEntries")}</p> : (
        <div className="table-scroll" tabIndex={0}><table className="table">
          <thead><tr><th>{t("feeds.origin")}</th><th>{t("feeds.state")}</th><th>{t("feeds.fetched")}</th><th>{t("feeds.hash")}</th></tr></thead>
          <tbody>{entries.map((e) => (
            <tr key={e.id}>
              <td>{e.document_id && e.state !== "removed" ? <Link to={`/projects/${pid}/sources/${e.document_id}/review`}>{e.origin}</Link> : e.origin}{e.error && <div className="muted">{errorText(e.error)}</div>}</td>
              <td><Badge tone={STATE_TONE[e.state]}>{t(`feeds.state.${e.state}`)}</Badge></td>
              <td>{time(e.fetched_at)}</td>
              <td className="mono">{e.sha256?.slice(0, 12) ?? "—"}</td>
            </tr>
          ))}</tbody>
        </table></div>
      )}
      {entries.some((e) => e.state === "missing") && <p className="field__hint">{t("feeds.missingHint")}</p>}
      <details>
        <summary>{t("feeds.changes")} {changes.length}</summary>
        {!changes.length ? <p className="muted">{t("feeds.noChanges")}</p>
          : <ul>{changes.map((c) => <li key={c.id}>{time(c.created_at)} · {t(`feeds.change.${c.kind}`)} · {c.origin ?? "—"}</li>)}</ul>}
      </details>
    </div>
  );
}
