'use client';

import { useRouter } from 'next/navigation';
import { useCallback, useMemo, useState } from 'react';
import ReactFlow, {
  Background,
  Controls,
  MiniMap,
  type Connection,
  type Edge,
  type Node,
  type NodeChange,
  applyNodeChanges,
} from 'reactflow';
import 'reactflow/dist/style.css';

import { Inspector } from '@/components/workflows/Inspector';
import { GraphNode } from '@/components/workflows/GraphNode';
import { NodePalette } from '@/components/workflows/NodePalette';
import { WorkflowSummary } from '@/components/workflows/WorkflowSummary';
import type { Agent } from '@/lib/api/agents';
import type { WorkflowDetail, WorkflowEdge } from '@/lib/api/workflows';
import { useWorkflowEditor } from '@/lib/hooks/useWorkflowEditor';
import {
  addNode,
  applyPositions,
  connect,
  graphLevelIssues,
  removeEdge,
  removeNode,
  toFlowEdges,
  toFlowNodes,
  updateEdge,
  updateNode,
  type FlowEdgeData,
  type FlowNodeData,
  type NodeType,
} from '@/lib/workflow/graph';

const NODE_TYPES = { yuno: GraphNode };

const SAVE_LABELS: Record<string, string> = {
  idle: 'No changes',
  dirty: 'Unsaved changes',
  saving: 'Saving…',
  saved: 'Saved',
  conflict: 'Conflict — reload needed',
  error: 'Could not save',
};

export function WorkflowEditor({
  workflow,
  agents,
}: {
  workflow: WorkflowDetail;
  agents: Agent[];
}) {
  const router = useRouter();
  const editor = useWorkflowEditor(workflow);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);
  const [publishMessage, setPublishMessage] = useState<string | null>(null);

  const flowNodes = useMemo(
    () => toFlowNodes(editor.definition, editor.issues),
    [editor.definition, editor.issues],
  );
  const flowEdges = useMemo(
    () => toFlowEdges(editor.definition, editor.issues),
    [editor.definition, editor.issues],
  );

  const onNodesChange = useCallback(
    (changes: NodeChange[]) => {
      const moved = applyNodeChanges(changes, flowNodes) as Node<FlowNodeData>[];
      // Only positions come back through React Flow; everything else is edited
      // through the inspector so the definition stays the single source.
      if (changes.some((change) => change.type === 'position')) {
        editor.apply(applyPositions(editor.definition, moved));
      }
    },
    [editor, flowNodes],
  );

  const onConnect = useCallback(
    (connection: Connection) => {
      if (!connection.source || !connection.target) {
        return;
      }
      editor.apply(connect(editor.definition, connection.source, connection.target));
    },
    [editor],
  );

  const handleAdd = useCallback(
    (type: NodeType) => {
      const offset = (editor.definition.nodes ?? []).length;
      const result = addNode(editor.definition, type, {
        x: 220 + (offset % 4) * 240,
        y: 340 + Math.floor(offset / 4) * 160,
      });
      editor.apply(result.definition);
      setSelectedNodeId(result.nodeId);
      setSelectedEdgeId(null);
    },
    [editor],
  );

  const handlePublish = useCallback(async () => {
    setPublishMessage(null);
    const result = await editor.publish();
    if (result) {
      setPublishMessage(
        result.created
          ? `Published version ${result.version.version}.`
          : `Version ${result.version.version} was already current.`,
      );
      // The run panel and the published-version section are server-rendered,
      // so refresh the route to make the new version immediately runnable.
      router.refresh();
    }
  }, [editor, router]);

  const presentTypes = useMemo(
    () => new Set((editor.definition.nodes ?? []).map((node) => node.type)),
    [editor.definition],
  );
  const errorCount = editor.issues.filter((issue) => issue.severity === 'error').length;
  const warningCount = editor.issues.filter((issue) => issue.severity === 'warning').length;

  return (
    <div className="editor">
      <div className="editor-toolbar">
        <div className="editor-status" role="status">
          <span className="save-state" data-state={editor.saveState}>
            {SAVE_LABELS[editor.saveState] ?? editor.saveState}
          </span>
          <span className="field-hint">
            draft v{editor.version}
            {editor.publishedVersion
              ? ` · published v${editor.publishedVersion}`
              : ' · never published'}
          </span>
          {errorCount ? (
            <span className="validation-count" data-tone="bad">
              {errorCount} error{errorCount === 1 ? '' : 's'}
            </span>
          ) : (
            <span className="validation-count" data-tone="ok">
              {editor.validating ? 'Checking…' : 'Graph is valid'}
            </span>
          )}
          {warningCount ? (
            <span className="validation-count" data-tone="warn">
              {warningCount} warning{warningCount === 1 ? '' : 's'}
            </span>
          ) : null}
        </div>

        <div className="editor-actions">
          <button
            type="button"
            className="button"
            onClick={() => void editor.saveNow()}
            disabled={editor.saveState === 'saving'}
          >
            Save draft
          </button>
          <button
            type="button"
            className="button primary"
            onClick={() => void handlePublish()}
            disabled={editor.publishing || errorCount > 0}
            title={
              errorCount > 0
                ? 'Fix the errors before publishing.'
                : 'Freeze this draft as a new version'
            }
          >
            {editor.publishing ? 'Publishing…' : 'Publish'}
          </button>
        </div>
      </div>

      {editor.saveError ? (
        <div className="callout" role="alert">
          <h3>
            {editor.saveState === 'conflict' ? 'This workflow changed elsewhere' : 'Save failed'}
          </h3>
          <p>{editor.saveError}</p>
        </div>
      ) : null}

      {editor.publishError ? (
        <div className="callout" role="alert">
          <h3>Could not publish</h3>
          <p>{editor.publishError}</p>
        </div>
      ) : null}

      {publishMessage ? (
        <p className="banner" data-tone="ok" role="status">
          {publishMessage}
        </p>
      ) : null}

      {graphLevelIssues(editor.issues).length ? (
        <ul className="issue-list">
          {graphLevelIssues(editor.issues).map((issue, index) => (
            <li key={`${issue.code}-${index}`} data-severity={issue.severity}>
              <span className="issue-code">{issue.code}</span>
              {issue.message}
            </li>
          ))}
        </ul>
      ) : null}

      <div className="editor-body">
        <aside className="editor-side" aria-label="Node palette">
          <NodePalette onAdd={handleAdd} present={presentTypes} />
        </aside>

        <div className="canvas" data-testid="workflow-canvas">
          <ReactFlow
            nodes={flowNodes}
            edges={flowEdges}
            nodeTypes={NODE_TYPES}
            onNodesChange={onNodesChange}
            onConnect={onConnect}
            onNodeClick={(_event, node: Node<FlowNodeData>) => {
              setSelectedNodeId(node.id);
              setSelectedEdgeId(null);
            }}
            onEdgeClick={(_event, edge: Edge<FlowEdgeData>) => {
              setSelectedEdgeId(edge.id);
              setSelectedNodeId(null);
            }}
            onPaneClick={() => {
              setSelectedNodeId(null);
              setSelectedEdgeId(null);
            }}
            fitView
            proOptions={{ hideAttribution: true }}
          >
            <Background gap={18} />
            <Controls showInteractive={false} />
            <MiniMap pannable zoomable />
          </ReactFlow>
        </div>

        <aside className="editor-side" aria-label="Inspector">
          <Inspector
            definition={editor.definition}
            issues={editor.issues}
            agents={agents}
            selectedNodeId={selectedNodeId}
            selectedEdgeId={selectedEdgeId}
            onUpdateNode={(nodeId, changes) =>
              editor.apply(updateNode(editor.definition, nodeId, changes))
            }
            onUpdateEdge={(edgeId, changes) =>
              editor.apply(updateEdge(editor.definition, edgeId, changes as Partial<WorkflowEdge>))
            }
            onDeleteNode={(nodeId) => {
              editor.apply(removeNode(editor.definition, nodeId));
              setSelectedNodeId(null);
            }}
            onDeleteEdge={(edgeId) => {
              editor.apply(removeEdge(editor.definition, edgeId));
              setSelectedEdgeId(null);
            }}
            onUpdateLimits={(limits) =>
              editor.apply({ ...editor.definition, limits } as typeof editor.definition)
            }
          />
        </aside>
      </div>

      <section className="panel" aria-labelledby="summary-heading">
        <div className="panel-head">
          <h2 id="summary-heading">Workflow summary</h2>
          <span className="field-hint">The same graph as text, and keyboard reachable.</span>
        </div>
        <WorkflowSummary
          definition={editor.definition}
          issues={editor.issues}
          selectedNodeId={selectedNodeId}
          onSelectNode={(nodeId) => {
            setSelectedNodeId(nodeId);
            setSelectedEdgeId(null);
          }}
          onSelectEdge={(edgeId) => {
            setSelectedEdgeId(edgeId);
            setSelectedNodeId(null);
          }}
        />
      </section>
    </div>
  );
}
