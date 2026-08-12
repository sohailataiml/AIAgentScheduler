import type { Schemas } from '@yuno/contracts';

import { apiRequest } from './client';

export type Workflow = Schemas['WorkflowRead'];
export type WorkflowDetail = Schemas['WorkflowDetail'];
export type WorkflowPage = Schemas['Page_WorkflowRead_'];
export type WorkflowDefinition = Schemas['WorkflowDefinition'];
export type WorkflowNode = Schemas['WorkflowNode'];
export type WorkflowEdge = Schemas['WorkflowEdge'];
export type ValidationRead = Schemas['ValidationRead'];
export type ValidationIssue = Schemas['ValidationIssueRead'];
export type PublishResponse = Schemas['PublishResponse'];
export type RunAccepted = Schemas['RunAccepted'];
export type WorkflowVersionSummary = Schemas['WorkflowVersionSummary'];

const BASE = '/api/v1';

export async function listWorkflows(signal?: AbortSignal): Promise<WorkflowPage> {
  return apiRequest<WorkflowPage>(`${BASE}/workflows`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}

export async function getWorkflow(
  workflowId: string,
  signal?: AbortSignal,
): Promise<WorkflowDetail> {
  return apiRequest<WorkflowDetail>(`${BASE}/workflows/${workflowId}`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}

export async function createWorkflow(payload: {
  slug: string;
  name: string;
  description?: string;
}): Promise<WorkflowDetail> {
  return apiRequest<WorkflowDetail>(`${BASE}/workflows`, { method: 'POST', json: payload });
}

export async function saveDraft(
  workflowId: string,
  payload: { definition?: WorkflowDefinition; name?: string; version?: number },
): Promise<WorkflowDetail> {
  return apiRequest<WorkflowDetail>(`${BASE}/workflows/${workflowId}`, {
    method: 'PATCH',
    json: payload,
  });
}

export async function validateWorkflow(
  workflowId: string,
  definition?: WorkflowDefinition,
): Promise<ValidationRead> {
  return apiRequest<ValidationRead>(`${BASE}/workflows/${workflowId}/validate`, {
    method: 'POST',
    json: definition ? { definition } : {},
  });
}

export async function publishWorkflow(workflowId: string, notes = ''): Promise<PublishResponse> {
  return apiRequest<PublishResponse>(`${BASE}/workflows/${workflowId}/publish`, {
    method: 'POST',
    json: { notes },
  });
}

export async function startWorkflowRun(
  workflowId: string,
  input: string,
  idempotencyKey?: string,
): Promise<RunAccepted> {
  return apiRequest<RunAccepted>(`${BASE}/workflows/${workflowId}/runs`, {
    method: 'POST',
    json: { input },
    ...(idempotencyKey ? { headers: { 'Idempotency-Key': idempotencyKey } } : {}),
  });
}

export async function archiveWorkflow(workflowId: string): Promise<WorkflowDetail> {
  return apiRequest<WorkflowDetail>(`${BASE}/workflows/${workflowId}`, { method: 'DELETE' });
}
