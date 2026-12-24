// 매끈한 Bezier 연결선 — 선택된 노드에 들어오고 나가는 연결은 인디고/바이올렛 halo로 강조한다(측정값 뱃지 없음).
import { BaseEdge, getBezierPath, type EdgeProps } from "@xyflow/react";

export type EdgeDetour = {
  x0: number;
  x1: number;
  y: number;
};

export type PipelineEdgeData = {
  active?: boolean;
  detour?: EdgeDetour;
  /** 구축 레인(색인)에서 질문 레인의 윗면 포트로 내려오는 연결 */
  entry?: boolean;
};

/** 같은 컬럼의 색인 → 검색 연결: 오른쪽 포트에서 컬럼 사이 빈칸으로 나와 아래로 내려가 윗면 포트로 들어간다. */
function entryPath(sx: number, sy: number, tx: number, ty: number): string {
  const r = 12;
  const k = 5;
  const midX = sx + 10;
  const laneY = ty - r;
  return [
    `M ${sx} ${sy}`,
    `C ${sx + 10} ${sy}, ${midX} ${sy + 4}, ${midX} ${sy + 14}`,
    `L ${midX} ${laneY - r}`,
    `C ${midX} ${laneY - r + k}, ${midX - r + k} ${laneY}, ${midX - r} ${laneY}`,
    `L ${tx + r} ${laneY}`,
    `C ${tx + r - k} ${laneY}, ${tx} ${laneY + r - k}, ${tx} ${ty}`,
  ].join(" ");
}

/** 여러 컬럼을 건너뛰는 연결(질문 → 답변 등)은 중간 노드 카드를 피해 아래로 돌아간다. */
function detourPath(sx: number, sy: number, tx: number, ty: number, d: EdgeDetour): string {
  const r = 16;
  const k = r * 0.45;
  const { x0, x1, y } = d;
  return [
    `M ${sx} ${sy}`,
    `L ${x0 - r} ${sy}`,
    `C ${x0 - r + k} ${sy}, ${x0} ${sy + r - k}, ${x0} ${sy + r}`,
    `L ${x0} ${y - r}`,
    `C ${x0} ${y - r + k}, ${x0 + r - k} ${y}, ${x0 + r} ${y}`,
    `L ${x1 - r} ${y}`,
    `C ${x1 - r + k} ${y}, ${x1} ${y - r + k}, ${x1} ${y - r}`,
    `L ${x1} ${ty + r}`,
    `C ${x1} ${ty + r - k}, ${x1 + r - k} ${ty}, ${x1 + r} ${ty}`,
    `L ${tx} ${ty}`,
  ].join(" ");
}

export function PipelineEdge({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, selected, data }: EdgeProps) {
  const edgeData = data as PipelineEdgeData | undefined;
  const active = !!edgeData?.active;
  const detour = edgeData?.detour;
  const useDetour = !!detour && detour.x0 - 16 > sourceX && detour.x1 + 16 < targetX;
  const useEntry = !!edgeData?.entry && targetY > sourceY + 20 && targetX < sourceX;
  const [path] = getBezierPath({ sourceX, sourceY, sourcePosition, targetX, targetY, targetPosition, curvature: 0.32 });
  const d = useDetour && detour ? detourPath(sourceX, sourceY, targetX, targetY, detour) : useEntry ? entryPath(sourceX, sourceY, targetX, targetY) : path;
  return (
    <>
      {active && <path d={d} className="pedge__halo" />}
      <BaseEdge
        id={id}
        path={d}
        interactionWidth={18}
        className={`pedge ${active ? "pedge--active" : ""} ${selected ? "pedge--selected" : ""}`}
      />
    </>
  );
}
