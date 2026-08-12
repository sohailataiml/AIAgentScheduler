import { describe, expect, it } from 'vitest';

import type { WorkflowDefinition } from '@/lib/api/workflows';
import {
  addNode,
  applyPositions,
  connect,
  defaultConfigFor,
  definitionsEqual,
  edgeLabel,
  generateId,
  graphLevelIssues,
  removeEdge,
  removeNode,
  starterDefinition,
  toFlowEdges,
  toFlowNodes,
  updateEdge,
  updateNode,
} from '@/lib/workflow/graph';

const NODE_KEY = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/;

describe('generateId', () => {
  it('produces ids the server will accept as node keys', () => {
    for (const prefix of ['agent', 'router', 'e']) {
      expect(generateId(prefix)).toMatch(NODE_KEY);
    }
  });

  it('is unique across many calls', () => {
    const ids = new Set(Array.from({ length: 200 }, () => generateId('agent')));

    expect(ids.size).toBe(200);
  });
});

describe('starterDefinition', () => {
  it('gives a new workflow a connected trigger and end', () => {
    const definition = starterDefinition();

    expect(definition.nodes).toHaveLength(2);
    expect(definition.edges).toHaveLength(1);
    const [edge] = definition.edges ?? [];
    expect(edge?.source).toBe(definition.nodes?.[0]?.id);
    expect(edge?.target).toBe(definition.nodes?.[1]?.id);
  });
});

describe('editing operations', () => {
  it('adds a node with the defaults for its type', () => {
    const { definition, nodeId } = addNode(starterDefinition(), 'agent', { x: 10, y: 20 });

    const added = definition.nodes?.find((node) => node.id === nodeId);
    expect(added?.type).toBe('agent');
    expect(added?.config).toEqual(defaultConfigFor('agent'));
    expect(added?.position).toEqual({ x: 10, y: 20 });
  });

  it('deleting a node also deletes its edges', () => {
    const base = starterDefinition();
    const triggerId = base.nodes?.[0]?.id ?? '';

    const result = removeNode(base, base.nodes?.[1]?.id ?? '');

    expect(result.nodes).toHaveLength(1);
    expect(result.edges).toHaveLength(0);
    expect(result.nodes?.[0]?.id).toBe(triggerId);
  });

  it('connect adds an edge between two nodes', () => {
    const base = addNode(starterDefinition(), 'agent', { x: 0, y: 0 });
    const triggerId = base.definition.nodes?.[0]?.id ?? '';

    const result = connect(base.definition, triggerId, base.nodeId);

    expect(result.edges).toHaveLength(2);
    expect(result.edges?.some((edge) => edge.target === base.nodeId)).toBe(true);
  });

  it('connect refuses to duplicate an existing connection', () => {
    const base = starterDefinition();
    const [edge] = base.edges ?? [];

    const result = connect(base, edge?.source ?? '', edge?.target ?? '');

    expect(result).toBe(base);
  });

  it('removeEdge leaves the nodes alone', () => {
    const base = starterDefinition();

    const result = removeEdge(base, base.edges?.[0]?.id ?? '');

    expect(result.edges).toHaveLength(0);
    expect(result.nodes).toHaveLength(2);
  });

  it('updateNode changes only the named node', () => {
    const base = starterDefinition();
    const target = base.nodes?.[1]?.id ?? '';

    const result = updateNode(base, target, { label: 'Finished' });

    expect(result.nodes?.[1]?.label).toBe('Finished');
    expect(result.nodes?.[0]?.label).toBe(base.nodes?.[0]?.label);
  });

  it('updateEdge can mark an edge as a bounded feedback edge', () => {
    const base = starterDefinition();
    const edgeId = base.edges?.[0]?.id ?? '';

    const result = updateEdge(base, edgeId, { loop: { maxIterations: 2 } });

    expect(result.edges?.[0]?.loop?.maxIterations).toBe(2);
  });

  it('applyPositions writes canvas coordinates back without touching config', () => {
    const base = starterDefinition();
    const nodes = toFlowNodes(base).map((node) => ({ ...node, position: { x: 999, y: 111 } }));

    const result = applyPositions(base, nodes);

    expect(result.nodes?.[0]?.position).toEqual({ x: 999, y: 111 });
    expect(result.nodes?.[0]?.config).toEqual(base.nodes?.[0]?.config);
  });
});

describe('React Flow conversion', () => {
  const definition = starterDefinition();

  it('maps every node and edge onto the canvas', () => {
    expect(toFlowNodes(definition)).toHaveLength(2);
    expect(toFlowEdges(definition)).toHaveLength(1);
  });

  it('attaches validation issues to the element they name', () => {
    const nodeId = definition.nodes?.[1]?.id ?? '';
    const issues = [
      { code: 'orphan_node', message: 'No inbound edge.', severity: 'error' as const, nodeId },
      {
        code: 'dangling_edge',
        message: 'Points nowhere.',
        severity: 'error' as const,
        edgeId: definition.edges?.[0]?.id ?? '',
      },
    ];

    const nodes = toFlowNodes(definition, issues);
    const edges = toFlowEdges(definition, issues);

    expect(nodes.find((node) => node.id === nodeId)?.data.issues).toHaveLength(1);
    expect(nodes[0]?.data.issues).toHaveLength(0);
    expect(edges[0]?.data?.issues).toHaveLength(1);
  });

  it('separates graph-level issues from element issues', () => {
    const issues = [
      { code: 'missing_trigger', message: 'No trigger.', severity: 'error' as const },
      { code: 'orphan_node', message: 'Orphan.', severity: 'error' as const, nodeId: 'a' },
    ];

    expect(graphLevelIssues(issues)).toHaveLength(1);
  });
});

describe('edgeLabel', () => {
  it('summarises an expression condition', () => {
    const label = edgeLabel({
      id: 'e1',
      source: 'a',
      target: 'b',
      label: '',
      condition: {
        type: 'expression',
        path: '$.output.data.decision',
        operator: 'eq',
        value: 'reject',
      },
    } as never);

    expect(label).toBe('decision eq reject');
  });

  it('names the default branch', () => {
    const label = edgeLabel({
      id: 'e1',
      source: 'a',
      target: 'b',
      label: '',
      condition: { type: 'otherwise' },
    } as never);

    expect(label).toBe('otherwise');
  });

  it('shows the iteration bound on an unconditional loop edge', () => {
    const label = edgeLabel({
      id: 'e1',
      source: 'a',
      target: 'b',
      label: '',
      condition: { type: 'always' },
      loop: { maxIterations: 3 },
    } as never);

    expect(label).toBe('loop ×3');
  });

  it('prefers an author-supplied label', () => {
    const label = edgeLabel({
      id: 'e1',
      source: 'a',
      target: 'b',
      label: 'needs revision',
      condition: { type: 'otherwise' },
    } as never);

    expect(label).toBe('needs revision');
  });
});

describe('definitionsEqual', () => {
  it('detects an unchanged definition so autosave stays quiet', () => {
    const definition = starterDefinition();

    expect(definitionsEqual(definition, structuredClone(definition))).toBe(true);
  });

  it('detects a real change', () => {
    const base = starterDefinition();
    const changed = updateNode(base, base.nodes?.[0]?.id ?? '', { label: 'Renamed' });

    expect(definitionsEqual(base, changed)).toBe(false);
  });

  it('treats a moved node as a change worth saving', () => {
    const base = starterDefinition();
    const moved: WorkflowDefinition = {
      ...base,
      nodes: (base.nodes ?? []).map((node) => ({ ...node, position: { x: 1, y: 1 } })),
    };

    expect(definitionsEqual(base, moved)).toBe(false);
  });
});
