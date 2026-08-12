import type { Schemas } from '@yuno/contracts';

import { apiRequest } from './client';

export type WorkflowTemplate = Schemas['TemplateRead'];
export type TemplateInstallResult = Schemas['TemplateInstallResult'];

const BASE = '/api/v1';

export async function listTemplates(signal?: AbortSignal): Promise<WorkflowTemplate[]> {
  return apiRequest<WorkflowTemplate[]>(`${BASE}/workflow-templates`, {
    cache: 'no-store',
    ...(signal ? { signal } : {}),
  });
}

/**
 * Installing creates any missing agents, writes the graph, and publishes it, so
 * the workflow is runnable when this resolves. An agent whose slug already
 * exists is reused rather than overwritten.
 */
export async function installTemplate(slug: string): Promise<TemplateInstallResult> {
  return apiRequest<TemplateInstallResult>(`${BASE}/workflow-templates/${slug}/install`, {
    method: 'POST',
  });
}
