'use client';

import { memo } from 'react';
import { Handle, Position, type NodeProps } from 'reactflow';

import { NODE_TYPE_LABELS, type FlowNodeData } from '@/lib/workflow/graph';

/**
 * One node on the canvas.
 *
 * Status is carried by the badge text as well as the border colour, and every
 * node exposes its validation problems as text so the graph stays readable
 * without relying on the highlight alone.
 */
function GraphNodeComponent({ data, selected }: NodeProps<FlowNodeData>) {
  const hasErrors = data.issues.some((issue) => issue.severity === 'error');
  const hasWarnings = data.issues.some((issue) => issue.severity === 'warning');

  return (
    <div
      className="graph-node"
      data-node-type={data.nodeType}
      data-selected={selected || undefined}
      data-invalid={hasErrors || undefined}
      data-warning={(!hasErrors && hasWarnings) || undefined}
      data-run-status={data.runStatus}
    >
      {data.nodeType !== 'trigger' ? (
        <Handle type="target" position={Position.Left} aria-label="Inbound connection" />
      ) : null}

      <div className="graph-node-kind">{NODE_TYPE_LABELS[data.nodeType] ?? data.nodeType}</div>
      <div className="graph-node-label">{data.label}</div>

      {data.runStatus ? (
        <div className="graph-node-status">
          {data.runStatus.replace(/_/g, ' ')}
          {data.iterations && data.iterations > 1 ? ` · ${data.iterations}×` : ''}
        </div>
      ) : null}

      {hasErrors ? (
        <div className="graph-node-issue" role="note">
          {data.issues.find((issue) => issue.severity === 'error')?.message}
        </div>
      ) : null}

      {data.nodeType !== 'end' ? (
        <Handle type="source" position={Position.Right} aria-label="Outbound connection" />
      ) : null}
    </div>
  );
}

export const GraphNode = memo(GraphNodeComponent);
