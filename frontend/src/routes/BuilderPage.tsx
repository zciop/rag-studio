// P04 Builder · 파이프라인 캔버스(가이드 모드) + P05 인스펙터 + 시험 실행 콘솔
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Background, BackgroundVariant, Handle, Position, ReactFlow, type Connection, type Edge, type EdgeTypes, type Node, type NodeProps, type ReactFlowInstance, type XYPosition } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { AdoptionProblem } from "../features/adoption/Adoption";
import { api, ApiError, errorMessage, type JobInfo } from "../api/client";
import { Badge, Button, Card, EmptyState, Notice, Segmented, SelectField, Spinner } from "../components/ui";
import { LoadProblems } from "../components/LoadProblems";
import { useToast } from "../components/Toast";
import { CanvasControls, FIT_VIEW_OPTIONS, LaneLegend } from "../features/builder/CanvasToolbar";
import { Inspector } from "../features/builder/Inspector";
import { PipelineEdge, type EdgeDetour } from "../features/builder/PipelineEdge";
import { PipelineNode, type PipelineNodeData } from "../features/builder/PipelineNode";
import { nodeParamChips } from "../features/builder/nodeChips";
import { RecommendationWizard } from "../features/learning/Learning";
import { StageTimeline } from "../features/evidence/EvidenceReceipt";
import { COL_GAP, layout, NODE_H, NODE_W, toggleReasoning, type ReasoningKind, type Draft, type DryRun, type Issue, type NodeTypeInfo, type Spec, type VersionInfo } from "../features/builder/types";
import { useI18n } from "../i18n";
import { tx } from "../i18n/tx";

import { addNode, connectionError, deleteNode, duplicateNode, historyChange, historyRedo, historyUndo, type SpecHistory } from "../features/builder/freeGraph";
import { SaveTemplateButton } from "./TemplatesPage";

type PortNode = Node<{ label: string; inputs: string[]; output: string }, "ports">;
function PortCard({ data }: NodeProps<PortNode>) {
  const { t } = useI18n();
  return <div className="port-card">
    {data.inputs.map((port, i) => <Handle key={port} type="target" id={port} position={Position.Left} style={{ top: `${(i + 1) * 100 / (data.inputs.length + 1)}%` }} title={port} />)}
    <strong>{data.label}</strong>
    <span className="muted">{data.inputs.join(" · ") || t("builder.free.portNoInputs")} → {data.output}</span>
    <Handle type="source" id={data.output} position={Position.Right} title={data.output} />
  </div>;
}
const nodeTypes = { ports: PortCard, pipeline: PipelineNode };
const edgeTypes: EdgeTypes = { pipeline: PipelineEdge };
const PITCH = NODE_W + COL_GAP;

/** 여러 컬럼을 건너뛰는 가로 연결은 중간 카드를 피해 아래로 돌아가는 우회로를 만든다. */
function detourFor(pos: Record<string, XYPosition>, spec: Spec, a: string, b: string): EdgeDetour | undefined {
  const pa = pos[a];
  const pb = pos[b];
  if (!pa || !pb) return undefined;
  const da = Math.round(pa.x / PITCH);
  const db = Math.round(pb.x / PITCH);
  if (db - da <= 1) return undefined;
  const sy = pa.y + NODE_H / 2;
  const ty = pb.y + NODE_H / 2;
  if (Math.abs(sy - ty) > NODE_H / 4) return undefined;
  let first = -1;
  let last = -1;
  let bottom = 0;
  for (const n of spec.nodes) {
    const p = pos[n.id];
    if (!p) continue;
    const d = Math.round(p.x / PITCH);
    if (d <= da || d >= db) continue;
    if (p.y < sy + 4 && p.y + NODE_H > sy - 4) {
      if (first === -1 || d < first) first = d;
      if (d > last) last = d;
      bottom = Math.max(bottom, p.y + NODE_H);
    }
  }
  if (first === -1) return undefined;
  const x0 = Math.max(first * PITCH - COL_GAP + 6, (first - 1) * PITCH + NODE_W + 6);
  const x1 = Math.min(last * PITCH + NODE_W + COL_GAP - 2, pb.x - 26);
  if (x1 - x0 < 44) return undefined;
  return { x0, x1, y: bottom + 22 };
}

/** 검증 이슈: 영어에서는 코드로 안내를 만들고, 모르는 코드는 서버 메시지를 그대로 보여 준다. */
function issueText(t: (key: string, params?: Record<string, string | number>) => string, lang: string, issue: Issue): string {
  if (lang !== "en") return issue.message;
  const key = `builder.issue.${issue.code}`;
  const text = t(key, { node: issue.node ?? "", param: issue.param ?? "" });
  return text === key ? issue.message : text;
}

export function BuilderPage() {
  const { t } = useI18n();
  const { pid = "" } = useParams();
  const qc = useQueryClient();
  const draft = useQuery({ queryKey: ["draft", pid], queryFn: () => api.get<Draft>(`/projects/${pid}/pipelines/default/draft`) });
  const types = useQuery({ queryKey: ["node-types"], queryFn: () => api.get<NodeTypeInfo[]>("/node-types"), staleTime: Infinity });
  if (draft.isLoading || types.isLoading) return <Spinner label={t("builder.spinner.loading")} />;
  if (draft.isError || types.isError || !draft.data || !types.data) return <Notice tone="err">{errorMessage(draft.error ?? types.error)}</Notice>;
  return <BuilderEditor key={`${pid}:${draft.data.etag}`} pid={pid} draft={draft.data} types={types.data} onSaved={() => qc.invalidateQueries({ queryKey: ["draft", pid] })} />;
}

function BuilderEditor({ pid, draft, types, onSaved }: { pid: string; draft: Draft; types: NodeTypeInfo[]; onSaved: () => void }) {
  const { t, tOr, lang } = useI18n();
  const toast = useToast();
  const qc = useQueryClient();
  const [history, setHistory] = useState<SpecHistory>({ past: [], current: draft.spec, future: [] });
  const spec = history.current;
  const setSpec = (next: Spec | ((s: Spec) => Spec)) => setHistory((h) => historyChange(h, typeof next === "function" ? next(h.current) : next));
  const [mode, setMode] = useState<"guide" | "free">("guide");
  const [positions, setPositions] = useState<Record<string, XYPosition>>({});
  const [edgeSelected, setEdgeSelected] = useState<string | null>(null);
  const [library, setLibrary] = useState("");
  const [connectFrom, setConnectFrom] = useState("");
  const [connectTo, setConnectTo] = useState("");
  const [graphError, setGraphError] = useState<string | null>(null);
  const free = mode === "free";
  const [search, setSearch] = useSearchParams();
  const [wizard, setWizard] = useState(() => search.get("recommend") === "1");
  const closeWizard = () => { setWizard(false); if (search.has("recommend")) { const next = new URLSearchParams(search); next.delete("recommend"); setSearch(next, { replace: true }); } };
  const [selected, setSelected] = useState<string | null>(spec.nodes.find((n) => n.type.startsWith("fuse"))?.id ?? spec.nodes[0]?.id ?? null);
  const canvasRef = useRef<HTMLElement | null>(null);
  const flowRef = useRef<ReactFlowInstance | null>(null);
  const [question, setQuestion] = useState("");
  const [lastResult, setResult] = useState<DryRun | null>(null);
  const [indexJob, setIndexJob] = useState<string | null>(null);
  const dirty = JSON.stringify(spec) !== JSON.stringify(draft.spec);

  const validation = useQuery({
    queryKey: ["validate", pid, JSON.stringify(spec)],
    queryFn: () => api.post<{ issues: Draft["issues"]; config_hash: string; offline_hash: string }>(`/projects/${pid}/pipelines/default:validate`, spec),
  });
  const issues = validation.data?.issues ?? draft.issues;
  const valid = !!validation.data && !validation.isFetching && !validation.isError && issues.length === 0;
  const offlineChanged = validation.data ? validation.data.offline_hash !== draft.offline_hash : false;
  const result = valid && lastResult?.config_hash === validation.data?.config_hash ? lastResult : null;
  const versions = useQuery({ queryKey: ["versions", pid], queryFn: () => api.get<VersionInfo[]>(`/projects/${pid}/pipelines/default/versions`) });

  const job = useQuery({
    queryKey: ["job", indexJob],
    enabled: !!indexJob,
    queryFn: () => api.get<JobInfo>(`/jobs/${indexJob}`),
    refetchInterval: (q) => (q.state.data && ["queued", "running"].includes(q.state.data.status) ? 800 : false),
  });

  const save = useMutation({
    mutationFn: () => api.put<Draft>(`/projects/${pid}/pipelines/default/draft`, spec, draft.etag),
    onSuccess: () => {
      toast({ tone: "ok", message: t("builder.toast.saved") });
      onSaved();
    },
    onError: (e) =>
      toast({ tone: "err", message: e instanceof ApiError && e.body.code === "DRAFT_CONFLICT" ? t("builder.toast.conflict") : errorMessage(e) }),
  });
  const run = useMutation({
    mutationFn: () => api.post<DryRun>(`/projects/${pid}/pipelines/default:dry-run`, { question, spec }),
    onSuccess: setResult,
    onError: (e) => toast({ tone: "err", message: errorMessage(e) }),
  });
  const buildIndex = useMutation({
    mutationFn: () => api.post<{ index_id: string; job_id: string | null; reused: boolean }>(`/projects/${pid}/indexes`, { spec }),
    onSuccess: (r) => {
      if (r.reused) toast({ tone: "neutral", message: t("builder.toast.indexReused") });
      else {
        setIndexJob(r.job_id);
        toast({ tone: "neutral", message: t("builder.toast.indexBuilding") });
      }
    },
    onError: (e) => toast({ tone: "err", message: errorMessage(e) }),
  });
  const freeze = useMutation({
    mutationFn: () => api.post<VersionInfo>(`/projects/${pid}/pipelines/default/versions`, { note: null }),
    onSuccess: (v) => {
      qc.invalidateQueries({ queryKey: ["versions", pid] });
      toast({ tone: "ok", message: t("builder.toast.versionSaved", { seq: v.seq }) });
    },
    onError: (e) => toast({ tone: "err", message: errorMessage(e) }),
  });
  const activate = useMutation({
    mutationFn: ({ vid, accept }: { vid: string; accept: string[] }) => api.post(`/projects/${pid}/pipelines/default/versions/${vid}:activate`, { accept }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["versions", pid] });
      onSaved();
    },
  });

  const pos = useMemo(() => layout(spec), [spec]);
  const nodes: Node[] = spec.nodes.map((n) => {
    const info = types.find((x) => x.type === n.type);
    const bad = issues.some((i) => i.node === n.id);
    const lane = spec.lanes.offline.includes(n.id) ? "offline" : "online";
    const label = `${info ? tOr(`node.${info.type}.label`, info.label) : n.type}${bad ? t("builder.nodeErrorSuffix") : ""}`;
    const common = {
      id: n.id,
      position: free ? positions[n.id] ?? pos[n.id] : pos[n.id],
      draggable: free,
      connectable: free,
      sourcePosition: Position.Right,
      targetPosition: Position.Left,
    };
    if (free) {
      return {
        ...common,
        type: "ports",
        data: { label, inputs: info?.inputs ?? [], output: info?.output ?? "" },
        className: `flow-node flow-node--${lane} ${n.id === selected ? "is-selected" : ""} ${bad ? "is-error" : ""}`,
      };
    }
    const data: PipelineNodeData = {
      label,
      nodeType: n.type,
      lane,
      description: info ? tOr(`node.${info.type}.desc`, info.description) : n.type,
      id: n.id,
      hasIssue: bad,
      active: n.id === selected,
      chips: nodeParamChips(n.params, info?.params_schema.properties ?? {}),
      hasEntry: lane === "online" && spec.edges.some(([a, b]) => b === n.id && spec.lanes.offline.includes(a)),
    };
    return { ...common, type: "pipeline", data, className: `pnode-wrap ${n.id === selected ? "is-selected" : ""}` };
  });
  const outputOf = (id: string) => types.find((x) => x.type === spec.nodes.find((n) => n.id === id)?.type)?.output;
  const edges: Edge[] = spec.edges.map(([a, b]) => {
    const output = outputOf(a);
    const port = types.find((x) => x.type === spec.nodes.find((n) => n.id === b)?.type)?.inputs.find((p) => p.replace(/\*$/, "") === output);
    const id = JSON.stringify([a, b]);
    // 구축 레인(색인) → 질문 레인(검색) 연결은 같은 컬럼에서 윗면 포트로 내려온다.
    const entry = !free && spec.lanes.offline.includes(a) && !spec.lanes.offline.includes(b);
    return {
      id,
      source: a,
      target: b,
      type: "pipeline",
      data: {
        active: a === selected || b === selected,
        entry,
        detour: free || entry ? undefined : detourFor(pos, spec, a, b),
      },
      selected: free && edgeSelected === id,
      ...(free ? { sourceHandle: output, targetHandle: port } : entry ? { targetHandle: "from-index" } : {}),
    };
  });
  const sel = spec.nodes.find((n) => n.id === selected) ?? null;
  const indexing = job.data && ["queued", "running"].includes(job.data.status);

  const updateNode = (id: string, patch: Partial<{ type: string; params: Record<string, unknown> }>) =>
    setSpec((s) => ({ ...s, nodes: s.nodes.map((n) => (n.id === id ? { ...n, ...patch } : n)) }));
  const swap = (id: string, type: string) => {
    const info = types.find((x) => x.type === type);
    const defaults = Object.fromEntries(Object.entries(info?.params_schema.properties ?? {}).filter(([, p]) => p.default !== undefined).map(([k, p]) => [k, p.default]));
    updateNode(id, { type, params: defaults });
  };
  const active = versions.data?.find((v) => v.active);
  const connect = (a: string, b: string, handle?: string | null) => {
    const error = connectionError(spec, types, a, b, handle, t);
    setGraphError(error);
    if (!error) { setSpec((s) => ({ ...s, edges: [...s.edges, [a, b]] })); setResult(null); }
  };
  const removeSelected = () => {
    if (edgeSelected) {
      setSpec((s) => ({ ...s, edges: s.edges.filter((e) => JSON.stringify(e) !== edgeSelected) }));
      setEdgeSelected(null);
    } else if (selected) {
      setSpec((s) => deleteNode(s, selected)); setSelected(null);
    }
    setResult(null);
  };
  const duplicate = () => {
    if (!selected) return;
    const next = duplicateNode(spec, selected);
    if (next) { setSpec(next.spec); setSelected(next.id); setResult(null); }
  };
  const addFromType = (type: string) => {
    const info = types.find((n) => n.type === type);
    if (!info) return;
    const next = addNode(spec, info);
    setSpec(next.spec); setSelected(next.id); setEdgeSelected(null); setResult(null);
  };
  // 캔버스 크기가 바뀌면(뷰포트 리사이즈) 그래프가 잘리지 않게 다시 맞춘다.
  // xyflow가 자기 컨테이너 치수를 다시 재는 다음 틱에 fitView를 호출한다.
  useEffect(() => {
    const el = canvasRef.current;
    if (!el) return;
    let lastW = el.clientWidth;
    let lastH = el.clientHeight;
    let timer = 0;
    const ro = new ResizeObserver(() => {
      const w = el.clientWidth;
      const h = el.clientHeight;
      if (w === lastW && h === lastH) return;
      lastW = w; lastH = h;
      window.clearTimeout(timer);
      timer = window.setTimeout(() => { void flowRef.current?.fitView(FIT_VIEW_OPTIONS); }, 90);
    });
    ro.observe(el);
    return () => { ro.disconnect(); window.clearTimeout(timer); };
  }, []);
  // 모드 전환(가이드 ↔ 자유 구성)은 노드 카드 크기가 달라지므로 다시 맞춘다.
  useEffect(() => {
    const timer = window.setTimeout(() => { void flowRef.current?.fitView(FIT_VIEW_OPTIONS); }, 40);
    return () => window.clearTimeout(timer);
  }, [free]);
  const undo = () => { setHistory(historyUndo); setResult(null); setEdgeSelected(null); };
  const redo = () => { setHistory(historyRedo); setResult(null); setEdgeSelected(null); };
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (!free || document.querySelector('[role="dialog"]') || (e.target instanceof HTMLElement && (e.target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName)))) return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
        e.preventDefault(); setHistory(e.shiftKey ? historyRedo : historyUndo); setResult(null); setEdgeSelected(null);
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "d" && selected) {
        e.preventDefault();
        const next = duplicateNode(spec, selected);
        if (next) { setHistory((h) => historyChange(h, next.spec)); setSelected(next.id); setResult(null); }
      } else if (e.key === "Delete" && (edgeSelected || selected)) {
        e.preventDefault();
        setHistory((h) => historyChange(h, edgeSelected ? { ...h.current, edges: h.current.edges.filter((x) => JSON.stringify(x) !== edgeSelected) } : deleteNode(h.current, selected!)));
        setEdgeSelected(null); setSelected(null); setResult(null);
      }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [free, selected, edgeSelected, spec]);

  const validationLabel = validation.isError
    ? t("builder.sub.validationFailed")
    : validation.isFetching
      ? t("builder.sub.validating")
      : issues.length
        ? t("builder.sub.errorCount", { count: issues.length })
        : t("builder.sub.validationPassed");

  return (
    <div className="page page--wide">
      <header className="page__head">
        <div>
          <h1 className="page__title">{t("builder.title")}</h1>
          <p className="page__sub">
            {free ? t("builder.sub.free") : t("builder.sub.guide")} · {t("builder.sub.nodes", { count: spec.nodes.length })} · {validationLabel} · {t("builder.sub.activeVersion", { version: active ? `v${active.seq}` : t("builder.sub.noVersion") })}
            {dirty && ` · ${t("builder.sub.unsaved")}`}
          </p>
        </div>
        <div className="row wrap page__actions">
          <Link className="btn btn--secondary btn--md" to={`/projects/${pid}/auto`}>{tx("자동 구성")}</Link>
          <Button onClick={() => setWizard(true)}>{t("builder.action.recommend")}</Button>
          <Link className="btn btn--secondary btn--md" to={`/projects/${pid}/builder/versions`}>
            {t("builder.action.compareVersions")}
          </Link>
          <Button onClick={() => setSpec(draft.spec)} disabled={!dirty}>
            {t("builder.action.revert")}
          </Button>
          <Button variant="primary" onClick={() => save.mutate()} disabled={!dirty || save.isPending}>
            {t("builder.action.saveDraft")}
          </Button>
          <Button onClick={() => freeze.mutate()} disabled={dirty || !valid || freeze.isPending} title={dirty ? t("builder.action.saveDraftHint") : undefined}>
            {t("builder.action.saveVersion")}
          </Button>
        </div>
      </header>
      <LoadProblems queries={[versions, job]} />

      {wizard && <RecommendationWizard pid={pid} open={wizard} dirty={dirty} onClose={closeWizard} onApply={(next) => { setSpec(next); setSelected(next.nodes.find((n) => n.type === "fuse.rrf")?.id ?? next.nodes[0]?.id ?? null); setResult(null); closeWizard(); }} />}
      {offlineChanged && <Notice tone="warn">{t("builder.notice.offlineChanged")}</Notice>}

      <div className="row wrap builder-toolbar">
        <Segmented label={t("builder.mode.label")} value={mode} onChange={(next) => { setMode(next); setGraphError(null); setEdgeSelected(null); }} options={[{ value: "guide", label: t("builder.mode.guide") }, { value: "free", label: t("builder.mode.free") }]} />
        <span className="muted">{t("builder.mode.hint")}</span>
      </div>
      {free && <Card title={t("builder.free.title")}>
        <div className="row wrap">
          <Button size="sm" disabled={!history.past.length} onClick={undo}>{t("builder.free.undo")}</Button>
          <Button size="sm" disabled={!history.future.length} onClick={redo}>{t("builder.free.redo")}</Button>
          <Button size="sm" disabled={!selected || !spec.nodes.some((n) => n.id === selected)} onClick={duplicate}>{t("builder.free.duplicate")}</Button>
          <Button size="sm" variant="danger" disabled={!edgeSelected && !sel} onClick={removeSelected}>{t("builder.free.delete")}</Button>
          <Button size="sm" onClick={() => setPositions({})}>{t("builder.free.autoLayout")}</Button>
        </div>
        <div className="grid-cols-2">
          <SelectField id="free-library" label={t("builder.free.addNodeLabel")} value={library} onChange={(e) => setLibrary(e.target.value)} options={[{ value: "", label: t("builder.free.addNodePlaceholder") }, ...types.map((info) => ({ value: info.type, label: (info.lane === "offline" ? t("builder.free.laneOfflinePrefix") : t("builder.free.laneOnlinePrefix")) + tOr(`node.${info.type}.label`, info.label) }))]} />
          <div className="row"><Button disabled={!library} onClick={() => { const info = types.find((n) => n.type === library); if (!info) return; const next = addNode(spec, info); setSpec(next.spec); setSelected(next.id); setEdgeSelected(null); setResult(null); }}>{t("builder.free.addNode")}</Button></div>
          <SelectField id="free-from" label={t("builder.free.fromLabel")} value={connectFrom} onChange={(e) => setConnectFrom(e.target.value)} options={[{ value: "", label: t("builder.free.fromPlaceholder") }, ...spec.nodes.map((n) => ({ value: n.id, label: n.id + " · " + n.type }))]} />
          <SelectField id="free-to" label={t("builder.free.toLabel")} value={connectTo} onChange={(e) => setConnectTo(e.target.value)} options={[{ value: "", label: t("builder.free.toPlaceholder") }, ...spec.nodes.map((n) => ({ value: n.id, label: n.id + " · " + n.type }))]} />
        </div>
        <div className="row wrap">
          <Button disabled={!spec.nodes.some((n) => n.id === connectFrom) || !spec.nodes.some((n) => n.id === connectTo)} onClick={() => connect(connectFrom, connectTo)}>{t("builder.free.addEdge")}</Button>
          <SelectField id="free-edge" label={t("builder.free.edgeLabel")} value={edgeSelected ?? ""} onChange={(e) => { setEdgeSelected(e.target.value || null); setSelected(null); }} options={[{ value: "", label: t("builder.free.edgeLabel") }, ...edges.map((e) => ({ value: e.id, label: e.source + " → " + e.target }))]} />
        </div>
        <p className="muted">{t("builder.free.hint")}</p>
        {graphError && <Notice tone="err">{graphError}</Notice>}
      </Card>}
      {validation.isError && <Notice tone="err">{errorMessage(validation.error)}</Notice>}
      <div className="builder">
        <section className="builder__canvas card" aria-label={t("builder.canvas.aria")} ref={canvasRef}>
          <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes} onInit={(instance) => { flowRef.current = instance; }} onNodeClick={(_, n) => { setSelected(n.id); setEdgeSelected(null); }} onEdgeClick={(_, e) => { if (free) { setEdgeSelected(e.id); setSelected(null); } }} onNodeDragStop={(_, n) => setPositions((p) => ({ ...p, [n.id]: n.position }))} onNodesChange={(changes) => { if (!free) return; const moved = Array.from(changes).filter((change) => change.type === "position" && change.position); if (moved.length) setPositions((p) => { const next = { ...p }; for (const change of moved) if (change.type === "position" && change.position) next[change.id] = change.position; return next; }); }} isValidConnection={(c: Connection | Edge) => free && !connectionError(spec, types, c.source, c.target, c.targetHandle, t)} onConnect={(c) => connect(c.source, c.target, c.targetHandle)} fitView fitViewOptions={FIT_VIEW_OPTIONS} minZoom={0.3} maxZoom={1.6} nodesDraggable={free} nodesConnectable={free} deleteKeyCode={null} proOptions={{ hideAttribution: true }}>
            <Background variant={BackgroundVariant.Dots} gap={20} size={1.4} color="var(--color-canvas-dot)" />
            <LaneLegend />
            <CanvasControls free={free} types={types} onAddNode={addFromType} onAutoLayout={() => setPositions({})} />
          </ReactFlow>
        </section>
        <aside className="builder__inspector" aria-label={t("builder.inspector.aria")}>
          <div className="inspector__head">
            <span className="inspector__title">Inspector</span>
            <span className="inspector__hint">{t("builder.sub.nodes", { count: spec.nodes.length })}</span>
          </div>
          <SelectField
            id="node-pick"
            label={t("builder.nodeSelect.label")}
            value={selected ?? ""}
            onChange={(e) => { setSelected(e.target.value || null); setEdgeSelected(null); }}
            options={[{ value: "", label: t("builder.nodeSelect.label") }, ...spec.nodes.map((n) => { const info = types.find((x) => x.type === n.type); return { value: n.id, label: `${info ? tOr(`node.${info.type}.label`, info.label) : n.type} (${n.id})` }; })]}
            hint={t("builder.nodeSelect.hint")}
          />
          {sel ? (
            <Inspector key={sel.id + sel.type} node={sel} types={types} issues={issues} comparisonEtag={dirty || issues.length ? undefined : draft.etag} onChange={(params) => updateNode(sel.id, { params })} onSwap={(type) => swap(sel.id, type)} />
          ) : (
            <Card>
              <EmptyState title={t("builder.empty.title")} body={t("builder.empty.body")} />
            </Card>
          )}
          {issues.filter((i) => !i.node).map((i) => (
            <Notice key={i.code} tone="err">
              {issueText(t, lang, i)}
            </Notice>
          ))}
        </aside>
      </div>

      {!free && <Card title={t("builder.reasoning.title")}>
        <p className="muted">{t("builder.reasoning.body")}</p>
        <div className="row wrap">
          {([
            ["query.context", t("builder.reasoning.context")],
            ["query.decompose", t("builder.reasoning.decompose")],
            ["filter.temporal", t("builder.reasoning.temporal")],
          ] as [ReasoningKind, string][]).map(([kind, label]) => {
            const existing = spec.nodes.find((n) => n.type === kind);
            const next = toggleReasoning(spec, kind, types);
            return <Button key={kind} size="sm" disabled={!next} onClick={() => {
              if (!next) return;
              setSpec(next);
              setSelected(existing ? next.nodes.find((n) => n.type === "query.input")?.id ?? null : next.nodes.find((n) => n.type === kind)?.id ?? null);
            }}>{t(existing ? "builder.reasoning.removeLabel" : "builder.reasoning.addLabel", { label })}</Button>;
          })}
        </div>
        <p className="field__hint">{t("builder.reasoning.hint")}</p>
      </Card>}

      <Card title={t("builder.dry.title")} actions={<span className="muted mono">config {(validation.data?.config_hash ?? draft.config_hash).slice(0, 8)}</span>}>
        <form
          className="row console"
          onSubmit={(e) => {
            e.preventDefault();
            if (question.trim() && valid) run.mutate();
          }}
        >
          <input className="input console__q" aria-label={t("builder.dry.questionAria")} placeholder={t("builder.dry.questionPlaceholder")} value={question} onChange={(e) => setQuestion(e.target.value)} />
          <Button type="submit" variant="primary" disabled={!question.trim() || run.isPending || !valid}>
            {run.isPending ? t("builder.dry.running") : t("builder.dry.run")}
          </Button>
          <Button onClick={() => buildIndex.mutate()} disabled={buildIndex.isPending || !!indexing || !valid}>
            {indexing ? t("builder.dry.indexing", { done: job.data?.progress_done ?? "—", total: job.data?.progress_total || "—" }) : t("builder.dry.buildIndex")}
          </Button>
        </form>
        {job.data?.status === "failed" && <Notice tone="err">{t("builder.dry.indexFailed", { message: job.data.error?.message ?? "" })}</Notice>}
        {job.data?.status === "succeeded" && <Notice tone="ok">{t("builder.dry.indexSucceeded")}</Notice>}
        {result?.status === "needs_index" && <Notice tone="warn">{lang === "en" ? t("builder.dry.needsIndex") : result.message}</Notice>}
        {result?.status === "invalid" && <Notice tone="err">{t("builder.dry.invalid")}</Notice>}
        {result?.status === "ok" && <DryRunView r={result} />}
      </Card>

      {(versions.data?.length ?? 0) > 0 && (
        <Card title={t("builder.versions.title")}>
          {activate.isError && <AdoptionProblem key={activate.submittedAt} error={activate.error} pending={activate.isPending} onAccept={(accept) => activate.mutate({ vid: activate.variables!.vid, accept })} />}
          <div className="table-scroll" tabIndex={0}><table className="table">
            <thead>
              <tr>
                <th>{t("builder.versions.colVersion")}</th>
                <th>{t("builder.versions.colConfig")}</th>
                <th>{t("builder.versions.colSaved")}</th>
                <th className="table__actions">{t("builder.versions.colStatus")}</th>
              </tr>
            </thead>
            <tbody>
              {versions.data!.map((v) => (
                <tr key={v.id}>
                  <td>v{v.seq}</td>
                  <td className="mono">{v.config_hash.slice(0, 8)}</td>
                  <td className="muted">{new Date(v.created_at).toLocaleString(lang === "ko" ? "ko-KR" : "en-US")}</td>
                  <td className="table__actions">
                    <div className="row wrap">{v.active ? <Badge tone="ok">{t("builder.versions.active")}</Badge> : <Button size="sm" onClick={() => activate.mutate({ vid: v.id, accept: [] })}>{t("builder.versions.activate")}</Button>}<SaveTemplateButton pid={pid} vid={v.id} seq={v.seq} /></div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table></div>
        </Card>
      )}
    </div>
  );
}

function DryRunView({ r }: { r: DryRun }) {
  const { t } = useI18n();
  return (
    <div className="dryrun">
      {r.queries && r.queries.length > 1 && <p className="muted">{t("builder.dry.expandedQueries", { queries: r.queries.join(" / ") })}</p>}
      {r.stage_timings && r.stage_timings.length > 0 && (
        <div className="dna-block">
          <h3 className="dna-block__title">{tx("5단계 실측 시간")}</h3>
          <StageTimeline timings={r.stage_timings} />
        </div>
      )}
      <ol className="stage-list" aria-label={t("builder.dry.stagesAria")}>
        {r.stages?.map((st) => (
          <li key={st.name} className="stage">
            <div className="row">
              <strong>{st.name}</strong>
              <span className="muted">
                {t("builder.dry.candidatesMeta", { count: st.candidates.length, latency: st.latency_ms.toFixed(1) })}
              </span>
            </div>
          </li>
        ))}
      </ol>
      <h3 className="section-title">{t("builder.dry.finalCandidates", { count: r.candidates?.length ?? 0 })}</h3>
      <ol className="result-list" aria-label={t("builder.dry.finalCandidatesAria")}>
        {r.stages?.at(-1)?.candidates.map((c) => (
          <li key={c.chunk_id}>
            <Badge>#{c.rank}</Badge> <span className="muted mono">{c.score_type} {c.score.toFixed(4)}</span> · <span className="muted">{String(c.meta.document ?? "")}</span>
            <p className="result-text">{c.text}</p>
          </li>
        ))}
      </ol>
      {(r.filter_dropped?.length ?? 0) > 0 && <p className="muted">{t("builder.dry.excludedByFilter", { count: r.filter_dropped!.length })}</p>}
    </div>
  );
}
