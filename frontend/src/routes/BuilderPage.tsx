// P04 Builder · 파이프라인 캔버스(가이드 모드) + P05 인스펙터 + 시험 실행 콘솔
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Background, BackgroundVariant, Handle, Position, ReactFlow, type Connection, type Edge, type EdgeTypes, type Node, type NodeProps, type ReactFlowInstance, type XYPosition } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { api, ApiError, errorMessage, type JobInfo } from "../api/client";
import { Badge, Button, Card, EmptyState, Notice, Segmented, SelectField, Spinner } from "../components/ui";
import { useToast } from "../components/Toast";
import { CanvasControls, FIT_VIEW_OPTIONS, LaneLegend } from "../features/builder/CanvasToolbar";
import { Inspector } from "../features/builder/Inspector";
import { PipelineEdge, type EdgeDetour } from "../features/builder/PipelineEdge";
import { PipelineNode, type PipelineNodeData } from "../features/builder/PipelineNode";
import { nodeParamChips } from "../features/builder/nodeChips";
import { RecommendationWizard } from "../features/learning/Learning";
import { COL_GAP, layout, NODE_H, NODE_W, toggleReasoning, type ReasoningKind, type Draft, type DryRun, type NodeTypeInfo, type Spec, type VersionInfo } from "../features/builder/types";

import { addNode, connectionError, deleteNode, duplicateNode, historyChange, historyRedo, historyUndo, type SpecHistory } from "../features/builder/freeGraph";
import { SaveTemplateButton } from "./TemplatesPage";

type PortNode = Node<{ label: string; inputs: string[]; output: string }, "ports">;
function PortCard({ data }: NodeProps<PortNode>) {
  return <div className="port-card">
    {data.inputs.map((port, i) => <Handle key={port} type="target" id={port} position={Position.Left} style={{ top: `${(i + 1) * 100 / (data.inputs.length + 1)}%` }} title={port} />)}
    <strong>{data.label}</strong>
    <span className="muted">{data.inputs.join(" · ") || "입력 없음"} → {data.output}</span>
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

export function BuilderPage() {
  const { pid = "" } = useParams();
  const qc = useQueryClient();
  const draft = useQuery({ queryKey: ["draft", pid], queryFn: () => api.get<Draft>(`/projects/${pid}/pipelines/default/draft`) });
  const types = useQuery({ queryKey: ["node-types"], queryFn: () => api.get<NodeTypeInfo[]>("/node-types"), staleTime: Infinity });
  if (draft.isLoading || types.isLoading) return <Spinner />;
  if (draft.isError || types.isError || !draft.data || !types.data) return <Notice tone="err">{errorMessage(draft.error ?? types.error)}</Notice>;
  return <BuilderEditor key={`${pid}:${draft.data.etag}`} pid={pid} draft={draft.data} types={types.data} onSaved={() => qc.invalidateQueries({ queryKey: ["draft", pid] })} />;
}

function BuilderEditor({ pid, draft, types, onSaved }: { pid: string; draft: Draft; types: NodeTypeInfo[]; onSaved: () => void }) {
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
      toast({ tone: "ok", message: "초안을 저장했어요 — 활성 버전은 그대로예요. 버전으로 저장해야 평가·내보내기에 쓸 수 있어요." });
      onSaved();
    },
    onError: (e) =>
      toast({ tone: "err", message: e instanceof ApiError && e.body.code === "DRAFT_CONFLICT" ? "다른 창에서 초안이 바뀌었어요 — 새로고침해 차이를 확인하세요." : errorMessage(e) }),
  });
  const run = useMutation({
    mutationFn: () => api.post<DryRun>(`/projects/${pid}/pipelines/default:dry-run`, { question, spec }),
    onSuccess: setResult,
    onError: (e) => toast({ tone: "err", message: errorMessage(e) }),
  });
  const buildIndex = useMutation({
    mutationFn: () => api.post<{ index_id: string; job_id: string | null; reused: boolean }>(`/projects/${pid}/indexes`, { spec }),
    onSuccess: (r) => {
      if (r.reused) toast({ tone: "neutral", message: "같은 설정의 색인이 이미 있어요 — 그대로 써요." });
      else {
        setIndexJob(r.job_id);
        toast({ tone: "neutral", message: "색인을 만드는 중이에요 — 그동안 다른 설정을 바꿔도 돼요." });
      }
    },
    onError: (e) => toast({ tone: "err", message: errorMessage(e) }),
  });
  const freeze = useMutation({
    mutationFn: () => api.post<VersionInfo>(`/projects/${pid}/pipelines/default/versions`, { note: null }),
    onSuccess: (v) => {
      qc.invalidateQueries({ queryKey: ["versions", pid] });
      toast({ tone: "ok", message: `v${v.seq}로 저장했어요 — 활성화하면 이 구성으로 평가해요.` });
    },
    onError: (e) => toast({ tone: "err", message: errorMessage(e) }),
  });
  const activate = useMutation({
    mutationFn: (vid: string) => api.post(`/projects/${pid}/pipelines/default/versions/${vid}:activate`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["versions", pid] });
      onSaved();
    },
  });

  const pos = useMemo(() => layout(spec), [spec]);
  const nodes: Node[] = spec.nodes.map((n) => {
    const t = types.find((x) => x.type === n.type);
    const bad = issues.some((i) => i.node === n.id);
    const lane = spec.lanes.offline.includes(n.id) ? "offline" : "online";
    const label = `${t?.label ?? n.type}${bad ? " · 오류" : ""}`;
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
        data: { label, inputs: t?.inputs ?? [], output: t?.output ?? "" },
        className: `flow-node flow-node--${lane} ${n.id === selected ? "is-selected" : ""} ${bad ? "is-error" : ""}`,
      };
    }
    const data: PipelineNodeData = {
      label,
      nodeType: n.type,
      lane,
      description: t?.description ?? n.type,
      id: n.id,
      hasIssue: bad,
      active: n.id === selected,
      chips: nodeParamChips(n.params, t?.params_schema.properties ?? {}),
      hasEntry: lane === "online" && spec.edges.some(([a, b]) => b === n.id && spec.lanes.offline.includes(a)),
    };
    return { ...common, type: "pipeline", data, className: `pnode-wrap ${n.id === selected ? "is-selected" : ""}` };
  });
  const outputOf = (id: string) => types.find((t) => t.type === spec.nodes.find((n) => n.id === id)?.type)?.output;
  const edges: Edge[] = spec.edges.map(([a, b]) => {
    const output = outputOf(a);
    const port = types.find((t) => t.type === spec.nodes.find((n) => n.id === b)?.type)?.inputs.find((p) => p.replace(/\*$/, "") === output);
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
    const t = types.find((x) => x.type === type);
    const defaults = Object.fromEntries(Object.entries(t?.params_schema.properties ?? {}).filter(([, p]) => p.default !== undefined).map(([k, p]) => [k, p.default]));
    updateNode(id, { type, params: defaults });
  };
  const active = versions.data?.find((v) => v.active);
  const connect = (a: string, b: string, handle?: string | null) => {
    const error = connectionError(spec, types, a, b, handle);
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
    const t = types.find((n) => n.type === type);
    if (!t) return;
    const next = addNode(spec, t);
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

  return (
    <div className="page page--wide">
      <header className="page__head">
        <div>
          <h1 className="page__title">Builder</h1>
          <p className="page__sub">
            {free ? "자유 모드" : "가이드 모드"} · 노드 {spec.nodes.length}개 · {validation.isError ? "검증 실패" : validation.isFetching ? "검증 중" : issues.length ? `오류 ${issues.length}건` : "검증 통과"} · 활성 버전 {active ? `v${active.seq}` : "없음"}
            {dirty && " · 저장하지 않은 변경 있음"}
          </p>
        </div>
        <div className="row wrap page__actions">
          <Button onClick={() => setWizard(true)}>추천 구성</Button>
          <Link className="btn btn--secondary btn--md" to={`/projects/${pid}/builder/versions`}>
            버전 비교
          </Link>
          <Button onClick={() => setSpec(draft.spec)} disabled={!dirty}>
            되돌리기
          </Button>
          <Button variant="primary" onClick={() => save.mutate()} disabled={!dirty || save.isPending}>
            초안 저장
          </Button>
          <Button onClick={() => freeze.mutate()} disabled={dirty || !valid || freeze.isPending} title={dirty ? "초안을 먼저 저장하세요" : undefined}>
            버전으로 저장
          </Button>
        </div>
      </header>

      {wizard && <RecommendationWizard pid={pid} open={wizard} dirty={dirty} onClose={closeWizard} onApply={(next) => { setSpec(next); setSelected(next.nodes.find((n) => n.type === "fuse.rrf")?.id ?? next.nodes[0]?.id ?? null); setResult(null); closeWizard(); }} />}
      {offlineChanged && <Notice tone="warn">구축 레인 설정을 바꿨어요 — 이 설정으로 실행하려면 색인을 새로 만들어야 해요. 질문 레인 설정은 재색인 없이 바로 반영돼요.</Notice>}

      <div className="row wrap builder-toolbar">
        <Segmented label="구성 모드" value={mode} onChange={(next) => { setMode(next); setGraphError(null); setEdgeSelected(null); }} options={[{ value: "guide", label: "가이드" }, { value: "free", label: "자유 구성" }]} />
        <span className="muted">전환해도 노드·설정·연결은 그대로 유지돼요.</span>
      </div>
      {free && <Card title="자유 구성 도구">
        <div className="row wrap">
          <Button size="sm" disabled={!history.past.length} onClick={undo}>실행 취소</Button>
          <Button size="sm" disabled={!history.future.length} onClick={redo}>다시 실행</Button>
          <Button size="sm" disabled={!selected || !spec.nodes.some((n) => n.id === selected)} onClick={duplicate}>노드 복제</Button>
          <Button size="sm" variant="danger" disabled={!edgeSelected && !sel} onClick={removeSelected}>선택 삭제</Button>
          <Button size="sm" onClick={() => setPositions({})}>자동 정렬</Button>
        </div>
        <div className="grid-cols-2">
          <SelectField id="free-library" label="추가할 노드" value={library} onChange={(e) => setLibrary(e.target.value)} options={[{ value: "", label: "노드 종류 선택" }, ...types.map((t) => ({ value: t.type, label: (t.lane === "offline" ? "구축 · " : "질문 · ") + t.label }))]} />
          <div className="row"><Button disabled={!library} onClick={() => { const t = types.find((n) => n.type === library); if (!t) return; const next = addNode(spec, t); setSpec(next.spec); setSelected(next.id); setEdgeSelected(null); setResult(null); }}>노드 추가</Button></div>
          <SelectField id="free-from" label="연결 출발 노드" value={connectFrom} onChange={(e) => setConnectFrom(e.target.value)} options={[{ value: "", label: "출발 선택" }, ...spec.nodes.map((n) => ({ value: n.id, label: n.id + " · " + n.type }))]} />
          <SelectField id="free-to" label="연결 도착 노드" value={connectTo} onChange={(e) => setConnectTo(e.target.value)} options={[{ value: "", label: "도착 선택" }, ...spec.nodes.map((n) => ({ value: n.id, label: n.id + " · " + n.type }))]} />
        </div>
        <div className="row wrap">
          <Button disabled={!spec.nodes.some((n) => n.id === connectFrom) || !spec.nodes.some((n) => n.id === connectTo)} onClick={() => connect(connectFrom, connectTo)}>연결 추가</Button>
          <SelectField id="free-edge" label="연결 선택" value={edgeSelected ?? ""} onChange={(e) => { setEdgeSelected(e.target.value || null); setSelected(null); }} options={[{ value: "", label: "연결 선택" }, ...edges.map((e) => ({ value: e.id, label: e.source + " → " + e.target }))]} />
        </div>
        <p className="muted">포트 끌기 또는 출발·도착 선택으로 연결하세요. Ctrl/⌘+Z 실행 취소, Shift+Ctrl/⌘+Z 다시 실행, Ctrl/⌘+D 복제, Delete 삭제. 위치는 현재 편집 화면에서만 유지돼요.</p>
        {graphError && <Notice tone="err">{graphError}</Notice>}
      </Card>}
      {validation.isError && <Notice tone="err">{errorMessage(validation.error)}</Notice>}
      <div className="builder">
        <section className="builder__canvas card" aria-label="파이프라인 캔버스" ref={canvasRef}>
          <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes} onInit={(instance) => { flowRef.current = instance; }} onNodeClick={(_, n) => { setSelected(n.id); setEdgeSelected(null); }} onEdgeClick={(_, e) => { if (free) { setEdgeSelected(e.id); setSelected(null); } }} onNodeDragStop={(_, n) => setPositions((p) => ({ ...p, [n.id]: n.position }))} onNodesChange={(changes) => { if (!free) return; const moved = Array.from(changes).filter((change) => change.type === "position" && change.position); if (moved.length) setPositions((p) => { const next = { ...p }; for (const change of moved) if (change.type === "position" && change.position) next[change.id] = change.position; return next; }); }} isValidConnection={(c: Connection | Edge) => free && !connectionError(spec, types, c.source, c.target, c.targetHandle)} onConnect={(c) => connect(c.source, c.target, c.targetHandle)} fitView fitViewOptions={FIT_VIEW_OPTIONS} minZoom={0.4} maxZoom={1.6} nodesDraggable={free} nodesConnectable={free} deleteKeyCode={null} proOptions={{ hideAttribution: true }}>
            <Background variant={BackgroundVariant.Dots} gap={20} size={1.4} color="var(--color-canvas-dot)" />
            <LaneLegend />
            <CanvasControls free={free} types={types} onAddNode={addFromType} onAutoLayout={() => setPositions({})} />
          </ReactFlow>
        </section>
        <aside className="builder__inspector" aria-label="노드 인스펙터">
          <div className="inspector__head">
            <span className="inspector__title">Inspector</span>
            <span className="inspector__hint">노드 {spec.nodes.length}개</span>
          </div>
          <SelectField
            id="node-pick"
            label="노드 선택"
            value={selected ?? ""}
            onChange={(e) => { setSelected(e.target.value || null); setEdgeSelected(null); }}
            options={[{ value: "", label: "노드 선택" }, ...spec.nodes.map((n) => ({ value: n.id, label: `${types.find((t) => t.type === n.type)?.label ?? n.type} (${n.id})` }))]}
            hint="캔버스에서 눌러도 되고, 키보드로는 여기서 고르세요."
          />
          {sel ? (
            <Inspector key={sel.id + sel.type} node={sel} types={types} issues={issues} comparisonEtag={dirty || issues.length ? undefined : draft.etag} onChange={(params) => updateNode(sel.id, { params })} onSwap={(t) => swap(sel.id, t)} />
          ) : (
            <Card>
              <EmptyState title="노드를 고르세요" body="캔버스에서 노드를 누르면 설정이 여기 나와요." />
            </Card>
          )}
          {issues.filter((i) => !i.node).map((i) => (
            <Notice key={i.code} tone="err">
              {i.message}
            </Notice>
          ))}
        </aside>
      </div>

      {!free && <Card title="맥락·추론 구성 (실험적)">
        <p className="muted">가이드 구성에 필요한 노드만 추가하세요. 적응형·Multi-hop 검색은 BM25 노드의 ‘노드 바꾸기’에서 선택해요. 실제 데이터의 성능 향상은 아직 검증되지 않았어요.</p>
        <div className="row wrap">
          {([["query.context", "대화 맥락"], ["query.decompose", "질문 분해"], ["filter.temporal", "시간 필터"]] as [ReasoningKind, string][]).map(([kind, label]) => {
            const existing = spec.nodes.find((n) => n.type === kind);
            const next = toggleReasoning(spec, kind, types);
            return <Button key={kind} size="sm" disabled={!next} onClick={() => {
              if (!next) return;
              setSpec(next);
              setSelected(existing ? next.nodes.find((n) => n.type === "query.input")?.id ?? null : next.nodes.find((n) => n.type === kind)?.id ?? null);
            }}>{label} {existing ? "제거" : "추가"}</Button>;
          })}
        </div>
        <p className="field__hint">연결이 모호한 구성에서는 추가·제거를 제한해요. 시간 필터의 유효기간은 노드 설정에서 입력하세요.</p>
      </Card>}

      <Card title="시험 실행 (dry-run)" actions={<span className="muted mono">config {(validation.data?.config_hash ?? draft.config_hash).slice(0, 8)}</span>}>
        <form
          className="row console"
          onSubmit={(e) => {
            e.preventDefault();
            if (question.trim() && valid) run.mutate();
          }}
        >
          <input className="input console__q" aria-label="시험 질문" placeholder="예: 연차 휴가는 1년에 며칠인가요?" value={question} onChange={(e) => setQuestion(e.target.value)} />
          <Button type="submit" variant="primary" disabled={!question.trim() || run.isPending || !valid}>
            {run.isPending ? "실행 중…" : "시험 실행"}
          </Button>
          <Button onClick={() => buildIndex.mutate()} disabled={buildIndex.isPending || !!indexing || !valid}>
            {indexing ? `색인 중 ${job.data?.progress_done}/${job.data?.progress_total || "—"}` : "색인 만들기"}
          </Button>
        </form>
        {job.data?.status === "failed" && <Notice tone="err">색인을 만들지 못했어요 — {job.data.error?.message}</Notice>}
        {job.data?.status === "succeeded" && <Notice tone="ok">색인을 만들었어요 — 시험 실행을 누르면 이 색인으로 실행해요.</Notice>}
        {result?.status === "needs_index" && <Notice tone="warn">{result.message}</Notice>}
        {result?.status === "invalid" && <Notice tone="err">검증 오류가 있어 실행하지 않았어요.</Notice>}
        {result?.status === "ok" && <DryRunView r={result} />}
      </Card>

      {(versions.data?.length ?? 0) > 0 && (
        <Card title="버전">
          <table className="table">
            <thead>
              <tr>
                <th>버전</th>
                <th>config</th>
                <th>저장</th>
                <th className="table__actions">상태</th>
              </tr>
            </thead>
            <tbody>
              {versions.data!.map((v) => (
                <tr key={v.id}>
                  <td>v{v.seq}</td>
                  <td className="mono">{v.config_hash.slice(0, 8)}</td>
                  <td className="muted">{new Date(v.created_at).toLocaleString("ko-KR")}</td>
                  <td className="table__actions">
                    <div className="row wrap">{v.active ? <Badge tone="ok">활성</Badge> : <Button size="sm" onClick={() => activate.mutate(v.id)}>활성화</Button>}<SaveTemplateButton pid={pid} vid={v.id} seq={v.seq} /></div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
    </div>
  );
}

function DryRunView({ r }: { r: DryRun }) {
  return (
    <div className="dryrun">
      {r.queries && r.queries.length > 1 && <p className="muted">확장 질의: {r.queries.join(" / ")}</p>}
      <ol className="stage-list" aria-label="단계별 결과">
        {r.stages?.map((st) => (
          <li key={st.name} className="stage">
            <div className="row">
              <strong>{st.name}</strong>
              <span className="muted">
                후보 {st.candidates.length}개 · {st.latency_ms.toFixed(1)} ms
              </span>
            </div>
          </li>
        ))}
      </ol>
      <h3 className="section-title">최종 후보 {r.candidates?.length ?? 0}개</h3>
      <ol className="result-list" aria-label="최종 후보">
        {r.stages?.at(-1)?.candidates.map((c) => (
          <li key={c.chunk_id}>
            <Badge>#{c.rank}</Badge> <span className="muted mono">{c.score_type} {c.score.toFixed(4)}</span> · <span className="muted">{String(c.meta.document ?? "")}</span>
            <p className="result-text">{c.text}</p>
          </li>
        ))}
      </ol>
      {(r.filter_dropped?.length ?? 0) > 0 && <p className="muted">필터로 제외: {r.filter_dropped!.length}개</p>}
    </div>
  );
}
