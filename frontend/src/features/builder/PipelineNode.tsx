// 가이드 모드 파이프라인 노드 카드: 아이콘 + 라벨 + 설명 + 레인/ID 푸터, 좌우 port 도트.
import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import { Icon, iconForNodeType } from "../../app/icons";

export type PipelineNodeData = {
  label: string;
  nodeType: string;
  lane: "offline" | "online";
  description: string;
  id: string;
  hasIssue: boolean;
};

export type PipelineFlowNode = Node<PipelineNodeData, "pipeline">;

export function PipelineNode({ data, selected }: NodeProps<PipelineFlowNode>) {
  const laneLabel = data.lane === "offline" ? "구축" : "질문";
  return (
    <div
      className={`pnode ${data.lane === "offline" ? "pnode--offline" : "pnode--online"} ${selected ? "is-selected" : ""} ${data.hasIssue ? "is-error" : ""}`}
    >
      <Handle type="target" position={Position.Left} className="pnode__handle" />
      <div className="pnode__head">
        <span className="pnode__icon">
          <Icon name={iconForNodeType(data.nodeType)} size={15} />
        </span>
        <span className="pnode__label">{data.label}</span>
      </div>
      <p className="pnode__meta" title={data.description}>
        {data.description}
      </p>
      <div className="pnode__foot">
        <span className="pnode__id">{data.id}</span>
        <span className={`pnode__lane pnode__lane--${data.lane}`}>
          <span className="pnode__lane-dot" aria-hidden="true" />
          {laneLabel}
        </span>
      </div>
      <Handle type="source" position={Position.Right} className="pnode__handle" />
    </div>
  );
}
