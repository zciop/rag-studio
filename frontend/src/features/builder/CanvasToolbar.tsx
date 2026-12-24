// 캔버스 안쪽 상단 플로팅 pill 툴바 — 레인 범례(왼쪽)와 줌/맞춤·자유 구성 도구(오른쪽).
import { Panel, useReactFlow, useViewport, type FitViewOptions } from "@xyflow/react";
import { Icon } from "../../app/icons";
import type { NodeTypeInfo } from "./types";

/** fitView 여백: 위쪽은 플로팅 툴바가 겹치지 않게 넉넉히, 나머지는 좁게. */
export const FIT_VIEW_OPTIONS: FitViewOptions = {
  padding: { top: 54, right: 18, bottom: 18, left: 18 },
  minZoom: 0.55,
  maxZoom: 1.05,
};

export function LaneLegend() {
  return (
    <Panel position="top-left" className="canvas-panel">
      <div className="canvas-legend" role="note" aria-label="레인 범례">
        <span className="canvas-legend__item canvas-legend__item--offline">
          <span className="canvas-legend__dot" aria-hidden="true" />
          구축 레인 (색인)
        </span>
        <span className="canvas-legend__item canvas-legend__item--online">
          <span className="canvas-legend__dot" aria-hidden="true" />
          질문 레인 (검색)
        </span>
      </div>
    </Panel>
  );
}

export function CanvasControls({
  free,
  types,
  onAddNode,
  onAutoLayout,
}: {
  free: boolean;
  types: NodeTypeInfo[];
  onAddNode: (type: string) => void;
  onAutoLayout: () => void;
}) {
  const { zoomIn, zoomOut, fitView } = useReactFlow();
  const { zoom } = useViewport();
  const percent = Math.round(zoom * 100);
  return (
    <Panel position="top-right" className="canvas-panel">
      <div className="canvas-tools">
        {free && (
          <>
            <select
              className="canvas-tools__select"
              aria-label="캔버스에서 노드 추가"
              value=""
              onChange={(e) => {
                if (e.target.value) onAddNode(e.target.value);
              }}
            >
              <option value="">＋ 노드 추가</option>
              {types.map((t) => (
                <option key={t.type} value={t.type}>
                  {(t.lane === "offline" ? "구축 · " : "질문 · ") + t.label}
                </option>
              ))}
            </select>
            <button type="button" className="canvas-tools__btn canvas-tools__btn--text" onClick={onAutoLayout}>
              <Icon name="layout" size={14} />
              자동 정렬
            </button>
            <span className="canvas-tools__sep" aria-hidden="true" />
          </>
        )}
        <button type="button" className="canvas-tools__btn" aria-label="축소" title="축소" onClick={() => zoomOut({ duration: 120 })}>
          <Icon name="minus" size={14} />
        </button>
        <button type="button" className="canvas-tools__zoom mono" title="화면에 맞추기" onClick={() => fitView(FIT_VIEW_OPTIONS)}>
          {percent}%
        </button>
        <button type="button" className="canvas-tools__btn" aria-label="확대" title="확대" onClick={() => zoomIn({ duration: 120 })}>
          <Icon name="plus" size={14} />
        </button>
        <span className="canvas-tools__sep" aria-hidden="true" />
        <button type="button" className="canvas-tools__btn" aria-label="화면에 맞추기" title="화면에 맞추기" onClick={() => fitView(FIT_VIEW_OPTIONS)}>
          <Icon name="fit" size={14} />
        </button>
      </div>
    </Panel>
  );
}
