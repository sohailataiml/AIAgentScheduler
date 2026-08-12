'use client';

import { useCallback, useEffect, useRef, useState } from 'react';

import type { ValidationIssue, WorkflowDefinition, WorkflowDetail } from '@/lib/api/workflows';
import { publishWorkflow, saveDraft, validateWorkflow } from '@/lib/api/workflows';
import { ApiError } from '@/lib/api/client';
import { definitionsEqual } from '@/lib/workflow/graph';

export type SaveState = 'idle' | 'dirty' | 'saving' | 'saved' | 'conflict' | 'error';

const AUTOSAVE_DELAY_MS = 900;

export interface WorkflowEditorState {
  definition: WorkflowDefinition;
  saveState: SaveState;
  saveError: string | null;
  issues: ValidationIssue[];
  validating: boolean;
  publishing: boolean;
  publishError: string | null;
  version: number;
  publishedVersion: number | null;
  hasUnpublishedChanges: boolean;
}

/**
 * Owns the draft, its autosave, and its validation.
 *
 * Autosave is debounced and always sends the optimistic `version` the editor
 * last read, so a second editor's change surfaces as a conflict instead of
 * being silently overwritten. Validation runs against the on-canvas graph, so
 * problems appear before the save round-trip finishes.
 */
export function useWorkflowEditor(workflow: WorkflowDetail) {
  const [definition, setDefinition] = useState<WorkflowDefinition>(workflow.draft);
  const [version, setVersion] = useState(workflow.version);
  const [publishedVersion, setPublishedVersion] = useState<number | null>(
    workflow.published?.version ?? null,
  );
  const [hasUnpublishedChanges, setHasUnpublishedChanges] = useState(
    workflow.hasUnpublishedChanges,
  );

  const [saveState, setSaveState] = useState<SaveState>('idle');
  const [saveError, setSaveError] = useState<string | null>(null);
  const [issues, setIssues] = useState<ValidationIssue[]>([]);
  const [validating, setValidating] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const [publishError, setPublishError] = useState<string | null>(null);

  const savedRef = useRef<WorkflowDefinition>(workflow.draft);
  const versionRef = useRef(workflow.version);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    versionRef.current = version;
  }, [version]);

  const persist = useCallback(
    async (candidate: WorkflowDefinition) => {
      setSaveState('saving');
      setSaveError(null);
      try {
        const saved = await saveDraft(workflow.id, {
          definition: candidate,
          version: versionRef.current,
        });
        savedRef.current = candidate;
        setVersion(saved.version);
        setHasUnpublishedChanges(saved.hasUnpublishedChanges);
        setSaveState('saved');
      } catch (error) {
        if (error instanceof ApiError && error.status === 409) {
          setSaveState('conflict');
          setSaveError(error.message);
          return;
        }
        setSaveState('error');
        setSaveError(error instanceof ApiError ? error.message : 'Could not save the draft.');
      }
    },
    [workflow.id],
  );

  const revalidate = useCallback(
    async (candidate: WorkflowDefinition) => {
      setValidating(true);
      try {
        const report = await validateWorkflow(workflow.id, candidate);
        setIssues(report.issues ?? []);
      } catch {
        // A failed validation call must not block editing; the publish attempt
        // will surface the same problems authoritatively.
      } finally {
        setValidating(false);
      }
    },
    [workflow.id],
  );

  /** Apply an edit: update the canvas now, autosave and validate shortly after. */
  const apply = useCallback(
    (next: WorkflowDefinition, { immediate = false } = {}) => {
      setDefinition(next);
      if (definitionsEqual(next, savedRef.current)) {
        return;
      }
      setSaveState('dirty');

      if (timerRef.current) {
        clearTimeout(timerRef.current);
      }
      timerRef.current = setTimeout(
        () => {
          void persist(next);
          void revalidate(next);
        },
        immediate ? 0 : AUTOSAVE_DELAY_MS,
      );
    },
    [persist, revalidate],
  );

  const saveNow = useCallback(async () => {
    if (timerRef.current) {
      clearTimeout(timerRef.current);
    }
    await persist(definition);
    await revalidate(definition);
  }, [definition, persist, revalidate]);

  const publish = useCallback(async () => {
    setPublishing(true);
    setPublishError(null);
    try {
      if (!definitionsEqual(definition, savedRef.current)) {
        await persist(definition);
      }
      const result = await publishWorkflow(workflow.id);
      setPublishedVersion(result.version.version);
      setHasUnpublishedChanges(false);
      setIssues([]);
      return result;
    } catch (error) {
      if (error instanceof ApiError) {
        setPublishError(error.message);
        const reported = (error.details as { issues?: ValidationIssue[] })?.issues;
        if (Array.isArray(reported)) {
          setIssues(reported);
        }
      } else {
        setPublishError('Could not publish this workflow.');
      }
      return null;
    } finally {
      setPublishing(false);
    }
  }, [definition, persist, workflow.id]);

  // Validate once on open so an already-broken draft is visible immediately.
  useEffect(() => {
    void revalidate(workflow.draft);
  }, [revalidate, workflow.draft]);

  useEffect(
    () => () => {
      if (timerRef.current) {
        clearTimeout(timerRef.current);
      }
    },
    [],
  );

  // Guard against losing unsaved work on navigation or reload.
  const unsaved = saveState === 'dirty' || saveState === 'saving' || saveState === 'error';
  useEffect(() => {
    if (!unsaved) {
      return;
    }
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [unsaved]);

  return {
    definition,
    apply,
    saveNow,
    publish,
    saveState,
    saveError,
    issues,
    validating,
    publishing,
    publishError,
    version,
    publishedVersion,
    hasUnpublishedChanges,
    hasUnsavedChanges: unsaved,
  };
}

export const AUTOSAVE_DELAY = AUTOSAVE_DELAY_MS;
