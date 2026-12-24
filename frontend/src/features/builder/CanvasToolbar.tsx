// 캔버스 안쪽 상단 플로팅 pill 툴바 — 레인 범례(왼쪽)와 줌/맞춤·자유 구성 도구(오른쪽).
import { Panel, useReactFlow, useViewport, type FitViewOptions } from "@xyflow/react";
import { Icon } from "../../app/icons";
import { useI18n } from "../../i18n";
import type { NodeTypeInfo } from "./types";

/** fitView 여백: 위쪽은 플로팅 툴바가 겹치지 않게 넉넉히, 나머지는 좁게. */
export const FIT_VIEW_OPTIONS: FitViewOptions = {
  padding: { top: 54, right: 18, bottom: 18, left: 18 },
  minZoom: 0.55,
  maxZoom: 1.05,
};

export function LaneLegend() {
  const { t } = useI18n();
  return (
    <Panel position="top-left" className="canvas-panel">
      <div className="canvas-legend" role="note" aria-label={t("builder.canvas.legend")}>
        <span className="canvas-legend__item canvas-legend__item--offline">
          <span className="canvas-legend__dot" aria-hidden="true" />
          {t("builder.lane.offline")}
        </span>
        <span className="canvas-legend__item canvas-legend__item--online">
          <span className="canvas-legend__dot" aria-hidden="true" />
          {t("builder.lane.online")}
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
  const { t, tOr } = useI18n();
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
              aria-label={t("builder.canvas.addNode")}
              value=""
              onChange={(e) => {
                if (e.target.value) onAddNode(e.target.value);
              }}
            >
              <option value="">{`＋ ${t("builder.free.addNode")}`}</option>
              {types.map((info) => (
                <option key={info.type} value={info.type}>
                  {t(info.lane === "offline" ? "builder.free.laneOfflinePrefix" : "builder.free.laneOnlinePrefix") + tOr(`node.${info.type}.label`, info.label)}
                </option>
              ))}
            </select>
            <button type="button" className="canvas-tools__btn canvas-tools__btn--text" onClick={onAutoLayout}>
              <Icon name="layout" size={14} />
              {t("builder.free.autoLayout")}
            </button>
            <span className="canvas-tools__sep" aria-hidden="true" />
          </>
        )}
        <button type="button" className="canvas-tools__btn" aria-label={t("builder.canvas.zoomOut")} title={t("builder.canvas.zoomOut")} onClick={() => zoomOut({ duration: 120 })}>
          <Icon name="minus" size={14} />
        </button>
        <button type="button" className="canvas-tools__zoom mono" title={t("builder.canvas.fit")} onClick={() => fitView(FIT_VIEW_OPTIONS)}>
          {percent}%
        </button>
        <button type="button" className="canvas-tools__btn" aria-label={t("builder.canvas.zoomIn")} title={t("builder.canvas.zoomIn")} onClick={() => zoomIn({ duration: 120 })}>
          <Icon name="plus" size={14} />
        </button>
        <span className="canvas-tools__sep" aria-hidden="true" />
        <button type="button" className="canvas-tools__btn" aria-label={t("builder.canvas.fit")} title={t("builder.canvas.fit")} onClick={() => fitView(FIT_VIEW_OPTIONS)}>
          <Icon name="fit" size={14} />
        </button>
      </div>
    </Panel>
  );
}
