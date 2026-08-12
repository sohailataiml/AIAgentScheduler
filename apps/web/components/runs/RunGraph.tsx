'use client';

import { useMemo } from 'react';
import ReactFlow, { Background, Controls, type Edge, type Node } from 'reactflow';
import 'reactflow/dist/style.css';

import { GraphNode } from '@/components/workflows/GraphNode';
import type { RunDetail } from '@/lib/api/runs';
import {
  toFlowEdges,
  toFlowNodes,
  type FlowEdgeData,
  type FlowNodeData,
} from '@/lib/workflow/graph';
import type { RunOverlay } from '@/lib/workflow/overlay';

const NODE_TYPES = { yuno: GraphNode };

const ACTIVE_STATUSES = new Set(['running', 'queued', 'retry_wait']);

/** The published graph with each node and edge coloured by what actually happened. */
export function RunGraph({
  run,
  overlay,
  onSelectNode,
  highlightActive = false,
}: {
  run: RunDetail;
  overlay: RunOverlay;
  onSelectNode?: (nodeKey: string) => void;
  /** Demo mode: emphasise where the run is right now. Presentation only. */
  highlightActive?: boolean;
}) {
  const nodes = useMemo<Node<FlowNodeData>[]>(() => {
    if (!run.definition) {
      return [];
    }
    return toFlowNodes(run.definition).map((node) => {
      const state = overlay.nodes[node.id];
      const status = state?.status ?? 'not_reached';
      return {
        ...node,
        draggable: false,
        // The class rather than `data` so the highlight is pure CSS and cannot
        // change how the node is rendered or what it reports.
        className: highlightActive && ACTIVE_STATUSES.has(status) ? 'graph-node-active' : undefined,
        data: {
          ...node.data,
          runStatus: status,
          iterations: state?.iterations ?? 0,
        },
      };
    });
  }, [run.definition, overlay, highlightActive]);

  const edges = useMemo<Edge<FlowEdgeData>[]>(() => {
    if (!run.definition) {
      return [];
    }
    return toFlowEdges(run.definition).map((edge) => {
      const state = overlay.edges[edge.id];
      return {
        ...edge,
        // In demo mode every traversed edge animates so the path a message took
        // is visible after the fact; otherwise only a live run animates.
        animated: state?.resolution === 'taken' && (highlightActive || run.status === 'running'),
        className: `run-edge run-edge-${state?.resolution ?? 'unresolved'}`,
        label:
          state && state.traversals > 1 ? `${edge.label ?? ''} ×${state.traversals}` : edge.label,
      };
    });
  }, [run.definition, overlay, run.status, highlightActive]);

  if (!run.definition) {
    return (
      <p className="panel-note">
        This run is an agent test turn, so it has no workflow graph to overlay.
      </p>
    );
  }

  return (
    <div className="canvas canvas-readonly" data-testid="run-graph">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={NODE_TYPES}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={Boolean(onSelectNode)}
        onNodeClick={(_event, node) => onSelectNode?.(node.id)}
        fitView
        proOptions={{ hideAttribution: true }}
      >
        <Background gap={18} />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}
