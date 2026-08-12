/**
 * Projects a run's durable state onto its workflow graph.
 *
 * Pure so it can be tested directly, and so the same projection works whether
 * the state came from the initial page load or from an SSE update.
 */
import type { RunDetail, RunEdgeRead, RunNodeRead } from '@/lib/api/runs';

export type OverlayStatus =
  | 'pending'
  | 'queued'
  | 'running'
  | 'retry_wait'
  | 'succeeded'
  | 'failed'
  | 'cancelled'
  | 'timed_out'
  | 'skipped'
  | 'not_reached';

/** Later statuses win when a node ran more than once, so the overlay shows the outcome. */
const STATUS_PRECEDENCE: OverlayStatus[] = [
  'not_reached',
  'skipped',
  'succeeded',
  'cancelled',
  'pending',
  'queued',
  'retry_wait',
  'running',
  'timed_out',
  'failed',
];

export interface NodeOverlay {
  status: OverlayStatus;
  executions: RunNodeRead[];
  attempts: number;
  iterations: number;
}

export interface EdgeOverlay {
  resolution: 'taken' | 'skipped' | 'unresolved';
  traversals: number;
}

export interface RunOverlay {
  nodes: Record<string, NodeOverlay>;
  edges: Record<string, EdgeOverlay>;
}

export function buildOverlay(run: RunDetail): RunOverlay {
  const nodes: Record<string, NodeOverlay> = {};

  for (const node of run.nodes ?? []) {
    const current = nodes[node.nodeKey];
    const status = node.status as OverlayStatus;
    if (!current) {
      nodes[node.nodeKey] = {
        status,
        executions: [node],
        attempts: node.attempt,
        iterations: 1,
      };
      continue;
    }
    current.executions.push(node);
    current.attempts = Math.max(current.attempts, node.attempt);
    current.iterations += 1;
    current.status = strongerStatus(current.status, status);
  }

  // Nodes in the definition that never ran are explicitly "not reached" rather
  // than simply absent, so the overlay can grey them out.
  for (const node of run.definition?.nodes ?? []) {
    if (!nodes[node.id]) {
      nodes[node.id] = { status: 'not_reached', executions: [], attempts: 0, iterations: 0 };
    }
  }

  const edges: Record<string, EdgeOverlay> = {};
  for (const edge of run.edges ?? []) {
    const current = edges[edge.edgeId];
    const resolution = edge.resolution as 'taken' | 'skipped';
    if (!current) {
      edges[edge.edgeId] = { resolution, traversals: 1 };
      continue;
    }
    current.traversals += 1;
    // A single traversal that fired is what matters for the overlay.
    if (resolution === 'taken') {
      current.resolution = 'taken';
    }
  }
  for (const edge of run.definition?.edges ?? []) {
    if (!edges[edge.id]) {
      edges[edge.id] = { resolution: 'unresolved', traversals: 0 };
    }
  }

  return { nodes, edges };
}

export function strongerStatus(a: OverlayStatus, b: OverlayStatus): OverlayStatus {
  return STATUS_PRECEDENCE.indexOf(b) > STATUS_PRECEDENCE.indexOf(a) ? b : a;
}

/** The most recent execution of a node, for the input/output inspector. */
export function latestExecution(overlay: NodeOverlay): RunNodeRead | null {
  if (overlay.executions.length === 0) {
    return null;
  }
  return [...overlay.executions].sort((left, right) => right.iteration - left.iteration)[0] ?? null;
}

export function countByResolution(edges: RunEdgeRead[]): { taken: number; skipped: number } {
  return edges.reduce(
    (totals, edge) => {
      if (edge.resolution === 'taken') {
        totals.taken += 1;
      } else {
        totals.skipped += 1;
      }
      return totals;
    },
    { taken: 0, skipped: 0 },
  );
}

const SENSITIVE_KEY = /(token|secret|password|authorization|api[-_]?key|credential)/i;
const REDACTED = '***redacted***';

/**
 * Scrub anything secret-shaped before showing a node's payload.
 *
 * Run inputs and outputs are operator-visible data that can contain whatever an
 * agent produced, so the UI redacts on the way to the screen rather than
 * trusting the payload.
 */
export function redact(value: unknown, depth = 0): unknown {
  if (depth > 6) {
    return '…';
  }
  if (Array.isArray(value)) {
    return value.map((item) => redact(item, depth + 1));
  }
  if (value && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>).map(([key, nested]) => [
        key,
        SENSITIVE_KEY.test(key) && nested ? REDACTED : redact(nested, depth + 1),
      ]),
    );
  }
  return value;
}
