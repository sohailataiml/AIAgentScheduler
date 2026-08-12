/**
 * Conversion between the stored workflow definition and React Flow's shapes.
 *
 * Kept free of React so it can be unit tested directly. Node and edge ids are
 * generated on the client and never change afterwards: the server keys node
 * executions by `(run, nodeKey, iteration)`, so a renamed id would orphan a
 * run's history.
 */
import type { Edge, Node } from 'reactflow';

import type { ValidationIssue, WorkflowDefinition, WorkflowEdge } from '@/lib/api/workflows';

export type NodeType = 'trigger' | 'agent' | 'router' | 'merge' | 'telegram_output' | 'end';

export interface NodeTypeSpec {
  type: NodeType;
  label: string;
  description: string;
  /** A trigger is created with the workflow and never added twice. */
  unique?: boolean;
}

export const NODE_TYPES: readonly NodeTypeSpec[] = [
  {
    type: 'trigger',
    label: 'Trigger',
    description: 'Entry point. The run input becomes this node’s output.',
    unique: true,
  },
  { type: 'agent', label: 'Agent', description: 'Runs one turn for a configured agent.' },
  {
    type: 'router',
    label: 'Router',
    description: 'Chooses outgoing edges using conditions on this node’s output.',
  },
  { type: 'merge', label: 'Merge', description: 'Waits for every active inbound branch.' },
  {
    type: 'telegram_output',
    label: 'Channel reply',
    description: 'Records an outbound message for the chat that started the run.',
  },
  { type: 'end', label: 'End', description: 'Marks a branch complete.' },
];

export const NODE_TYPE_LABELS: Record<string, string> = Object.fromEntries(
  NODE_TYPES.map((spec) => [spec.type, spec.label]),
);

export interface FlowNodeData {
  nodeType: NodeType;
  label: string;
  config: Record<string, unknown>;
  /** Validation issues addressed to this node, for the canvas highlight. */
  issues: ValidationIssue[];
  /** Live execution status when a run overlay is applied. */
  runStatus?: string;
  iterations?: number;
}

export interface FlowEdgeData {
  condition: WorkflowEdge['condition'];
  loop?: WorkflowEdge['loop'];
  issues: ValidationIssue[];
  resolution?: 'taken' | 'skipped';
}

const ID_ALPHABET = 'abcdefghijklmnopqrstuvwxyz0123456789';

/** A stable, URL-safe id the server will accept as a node or edge key. */
export function generateId(prefix: string): string {
  let suffix = '';
  const random =
    typeof globalThis.crypto?.getRandomValues === 'function'
      ? globalThis.crypto.getRandomValues(new Uint8Array(6))
      : Uint8Array.from({ length: 6 }, () => Math.floor(Math.random() * 256));
  for (const byte of random) {
    suffix += ID_ALPHABET[byte % ID_ALPHABET.length];
  }
  return `${prefix}-${suffix}`;
}

export function defaultConfigFor(type: NodeType): Record<string, unknown> {
  switch (type) {
    case 'agent':
      return { agentId: '', inputTemplate: '' };
    case 'router':
      return { mode: 'first_match' };
    case 'merge':
      return { sources: [], strategy: 'by_source_key' };
    case 'telegram_output':
      return { chatSource: 'trigger' };
    default:
      return {};
  }
}

/** A brand-new workflow starts with a trigger and an end, already connected. */
export function starterDefinition(): WorkflowDefinition {
  const trigger = generateId('trigger');
  const end = generateId('end');
  const definition: WorkflowDefinition = {
    schemaVersion: 1,
    nodes: [
      { id: trigger, type: 'trigger', label: 'Request', position: { x: 80, y: 200 }, config: {} },
      { id: end, type: 'end', label: 'Done', position: { x: 520, y: 200 }, config: {} },
    ],
    edges: [
      {
        id: generateId('e'),
        source: trigger,
        target: end,
        label: '',
        condition: { type: 'always' },
      },
    ],
    limits: { maxNodeExecutions: 50, maxRunSeconds: 900 },
  };
  return definition;
}

export function toFlowNodes(
  definition: WorkflowDefinition,
  issues: ValidationIssue[] = [],
): Node<FlowNodeData>[] {
  return (definition.nodes ?? []).map((node) => ({
    id: node.id,
    type: 'yuno',
    position: {
      x: Number(node.position?.x ?? 0),
      y: Number(node.position?.y ?? 0),
    },
    data: {
      nodeType: node.type as NodeType,
      label: node.label || NODE_TYPE_LABELS[node.type] || node.type,
      config: (node.config ?? {}) as Record<string, unknown>,
      issues: issues.filter((issue) => issue.nodeId === node.id),
    },
  }));
}

export function toFlowEdges(
  definition: WorkflowDefinition,
  issues: ValidationIssue[] = [],
): Edge<FlowEdgeData>[] {
  return (definition.edges ?? []).map((edge) => ({
    id: edge.id,
    source: edge.source,
    target: edge.target,
    label: edgeLabel(edge),
    animated: Boolean(edge.loop),
    data: {
      condition: edge.condition,
      ...(edge.loop ? { loop: edge.loop } : {}),
      issues: issues.filter((issue) => issue.edgeId === edge.id),
    },
  }));
}

export function edgeLabel(edge: WorkflowEdge): string {
  if (edge.label) {
    return edge.label;
  }
  const condition = edge.condition;
  if (!condition || condition.type === 'always') {
    return edge.loop ? `loop ×${edge.loop.maxIterations}` : '';
  }
  if (condition.type === 'otherwise') {
    return 'otherwise';
  }
  const tail = condition.operator === 'exists' ? '' : ` ${String(condition.value ?? '')}`;
  return `${leafOf(condition.path)} ${condition.operator}${tail}`;
}

function leafOf(path: string): string {
  const parts = path.split('.');
  return parts[parts.length - 1] ?? path;
}

/** Write canvas positions back into the definition without touching anything else. */
export function applyPositions(
  definition: WorkflowDefinition,
  nodes: Node<FlowNodeData>[],
): WorkflowDefinition {
  const positions = new Map(nodes.map((node) => [node.id, node.position]));
  return {
    ...definition,
    nodes: (definition.nodes ?? []).map((node) => {
      const position = positions.get(node.id);
      return position ? { ...node, position: { x: position.x, y: position.y } } : node;
    }),
  };
}

export function addNode(
  definition: WorkflowDefinition,
  type: NodeType,
  position: { x: number; y: number },
): { definition: WorkflowDefinition; nodeId: string } {
  const nodeId = generateId(type === 'telegram_output' ? 'reply' : type);
  return {
    nodeId,
    definition: {
      ...definition,
      nodes: [
        ...(definition.nodes ?? []),
        {
          id: nodeId,
          type,
          label: NODE_TYPE_LABELS[type] ?? type,
          position,
          config: defaultConfigFor(type),
        },
      ],
    } as WorkflowDefinition,
  };
}

export function removeNode(definition: WorkflowDefinition, nodeId: string): WorkflowDefinition {
  return {
    ...definition,
    nodes: (definition.nodes ?? []).filter((node) => node.id !== nodeId),
    // Deleting a node must delete its edges too, or the graph is left dangling.
    edges: (definition.edges ?? []).filter(
      (edge) => edge.source !== nodeId && edge.target !== nodeId,
    ),
  } as WorkflowDefinition;
}

export function connect(
  definition: WorkflowDefinition,
  source: string,
  target: string,
): WorkflowDefinition {
  const exists = (definition.edges ?? []).some(
    (edge) => edge.source === source && edge.target === target,
  );
  if (exists) {
    return definition;
  }
  return {
    ...definition,
    edges: [
      ...(definition.edges ?? []),
      { id: generateId('e'), source, target, label: '', condition: { type: 'always' } },
    ],
  } as WorkflowDefinition;
}

export function removeEdge(definition: WorkflowDefinition, edgeId: string): WorkflowDefinition {
  return {
    ...definition,
    edges: (definition.edges ?? []).filter((edge) => edge.id !== edgeId),
  } as WorkflowDefinition;
}

export function updateNode(
  definition: WorkflowDefinition,
  nodeId: string,
  changes: { label?: string; config?: Record<string, unknown> },
): WorkflowDefinition {
  return {
    ...definition,
    nodes: (definition.nodes ?? []).map((node) =>
      node.id === nodeId
        ? {
            ...node,
            ...(changes.label !== undefined ? { label: changes.label } : {}),
            ...(changes.config !== undefined ? { config: changes.config } : {}),
          }
        : node,
    ),
  } as WorkflowDefinition;
}

export function updateEdge(
  definition: WorkflowDefinition,
  edgeId: string,
  changes: Partial<Pick<WorkflowEdge, 'condition' | 'loop' | 'label'>>,
): WorkflowDefinition {
  return {
    ...definition,
    edges: (definition.edges ?? []).map((edge) =>
      edge.id === edgeId ? ({ ...edge, ...changes } as WorkflowEdge) : edge,
    ),
  } as WorkflowDefinition;
}

/** Deep-ish equality good enough to decide whether autosave has anything to do. */
export function definitionsEqual(a: WorkflowDefinition, b: WorkflowDefinition): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

export function issuesFor(
  issues: ValidationIssue[],
  target: { nodeId?: string; edgeId?: string },
): ValidationIssue[] {
  return issues.filter((issue) =>
    target.nodeId ? issue.nodeId === target.nodeId : issue.edgeId === target.edgeId,
  );
}

/** Issues that belong to the graph as a whole rather than one element. */
export function graphLevelIssues(issues: ValidationIssue[]): ValidationIssue[] {
  return issues.filter((issue) => !issue.nodeId && !issue.edgeId);
}
