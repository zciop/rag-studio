// 가이드 모드 파이프라인 노드 카드: 아이콘 + 굵은 노드명 + 상태/레인 배지, 한 줄 설명, 실제 파라미터 칩, 좌우 port 도트.
import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import { Icon, iconForNodeType } from "../../app/icons";
import { useI18n } from "../../i18n";

export type PipelineNodeData = {
  label: string;
  nodeType: string;
  lane: "offline" | "online";
  description: string;
  id: string;
  hasIssue: boolean;
  active: boolean;
  chips: string[];
  /** 색인(구축 레인)에서 내려오는 연결을 받는 윗면 포트가 있는지 */
  hasEntry: boolean;
};

export type PipelineFlowNode = Node<PipelineNodeData, "pipeline">;

export function PipelineNode({ data }: NodeProps<PipelineFlowNode>) {
  const { t } = useI18n();
  const laneLabel = t(data.lane === "offline" ? "builder.node.laneOffline" : "builder.node.laneOnline");
  return (
    <div
      className={`pnode ${data.lane === "offline" ? "pnode--offline" : "pnode--online"} ${data.active ? "is-selected" : ""} ${data.hasIssue ? "is-error" : ""}`}
      title={data.id}
    >
      <Handle type="target" position={Position.Left} className="pnode__handle" />
      {data.hasEntry && <Handle type="target" id="from-index" position={Position.Top} className="pnode__handle pnode__handle--entry" />}
      <div className="pnode__head">
        <span className="pnode__icon">
          <Icon name={iconForNodeType(data.nodeType)} size={15} />
        </span>
        <span className="pnode__label" title={data.label}>
          {data.label}
        </span>
        {data.active ? (
          <span className="pnode__badge pnode__badge--active">ACTIVE</span>
        ) : (
          <span className={`pnode__badge pnode__badge--${data.lane}`}>{laneLabel}</span>
        )}
      </div>
      <p className="pnode__meta" title={data.description}>
        {data.description}
      </p>
      {data.chips.length > 0 && (
        <div className="pnode__foot">
          {data.chips.map((chip) => (
            <span className="pnode__chip" key={chip}>
              {chip}
            </span>
          ))}
        </div>
      )}
      <Handle type="source" position={Position.Right} className="pnode__handle" />
    </div>
  );
}
