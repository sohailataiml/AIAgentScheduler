'use client';

import { useRouter } from 'next/navigation';
import { useState } from 'react';

import type { Agent, AgentCreate, AgentUpdate } from '@/lib/api/agents';
import { createAgent, updateAgent } from '@/lib/api/agents';
import { ApiError } from '@/lib/api/client';

interface Props {
  agent?: Agent;
}

interface FieldErrors {
  [field: string]: string;
}

const DEFAULT_PERSONA =
  'You are a concise, factual assistant. Answer in at most three sentences and say when you are unsure.';

export function AgentForm({ agent }: Props) {
  const router = useRouter();
  const isEdit = Boolean(agent);

  const [slug, setSlug] = useState(agent?.slug ?? '');
  const [name, setName] = useState(agent?.name ?? '');
  const [description, setDescription] = useState(agent?.description ?? '');
  const [personaPrompt, setPersonaPrompt] = useState(
    agent?.persona.personaPrompt ?? DEFAULT_PERSONA,
  );
  const [model, setModel] = useState(agent?.persona.model ?? 'default');
  const [temperature, setTemperature] = useState(String(agent?.persona.temperature ?? 0.2));
  const [tools, setTools] = useState((agent?.tools.allowed ?? []).join(', '));
  const [memoryEnabled, setMemoryEnabled] = useState(agent?.memory.enabled ?? true);
  const [maxItems, setMaxItems] = useState(String(agent?.memory.maxItems ?? 10));
  const [maxOutputChars, setMaxOutputChars] = useState(
    String(agent?.guardrails.maxOutputChars ?? 20000),
  );
  const [prohibited, setProhibited] = useState(
    (agent?.guardrails.prohibitedOutputPatterns ?? []).join('\n'),
  );
  const [timeoutSeconds, setTimeoutSeconds] = useState(
    String(agent?.runtime.timeoutSeconds ?? 120),
  );
  const [maxAttempts, setMaxAttempts] = useState(String(agent?.runtime.maxAttempts ?? 3));

  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});

  function buildPayload(): AgentCreate {
    return {
      slug,
      name,
      description,
      persona: {
        personaPrompt,
        model,
        temperature: Number(temperature),
      },
      runtime: {
        timeoutSeconds: Number(timeoutSeconds),
        maxAttempts: Number(maxAttempts),
      },
      tools: {
        allowed: tools
          .split(',')
          .map((tool) => tool.trim())
          .filter(Boolean),
      },
      memory: {
        enabled: memoryEnabled,
        maxItems: Number(maxItems),
      },
      guardrails: {
        maxOutputChars: Number(maxOutputChars),
        prohibitedOutputPatterns: prohibited
          .split('\n')
          .map((pattern) => pattern.trim())
          .filter(Boolean),
      },
    } as AgentCreate;
  }

  async function handleSubmit(formEvent: React.FormEvent) {
    formEvent.preventDefault();
    setSubmitting(true);
    setFormError(null);
    setFieldErrors({});

    try {
      const payload = buildPayload();
      if (isEdit && agent) {
        const update: AgentUpdate = { ...payload, version: agent.version };
        delete (update as { slug?: string }).slug;
        const saved = await updateAgent(agent.id, update);
        router.refresh();
        router.push(`/agents/${saved.id}`);
      } else {
        const created = await createAgent(payload);
        router.push(`/agents/${created.id}`);
      }
    } catch (error) {
      if (error instanceof ApiError) {
        setFormError(error.message);
        setFieldErrors(extractFieldErrors(error));
      } else {
        setFormError('Something went wrong while saving this agent.');
      }
      setSubmitting(false);
    }
  }

  return (
    <form className="form" onSubmit={handleSubmit} noValidate>
      {formError ? (
        <div className="callout" role="alert">
          <h3>{isEdit ? 'Could not save changes' : 'Could not create this agent'}</h3>
          <p>{formError}</p>
        </div>
      ) : null}

      <fieldset className="field-group">
        <legend>Identity</legend>
        <Field label="Slug" hint="Lowercase, hyphenated. Cannot change after creation.">
          <input
            value={slug}
            onChange={(event) => setSlug(event.target.value)}
            disabled={isEdit}
            required
            pattern="[a-z0-9]+(-[a-z0-9]+)*"
            aria-describedby={fieldErrors.slug ? 'slug-error' : undefined}
          />
          <FieldError id="slug-error" message={fieldErrors.slug} />
        </Field>
        <Field label="Name">
          <input value={name} onChange={(event) => setName(event.target.value)} required />
        </Field>
        <Field label="Description">
          <textarea
            value={description}
            onChange={(event) => setDescription(event.target.value)}
            rows={2}
          />
        </Field>
      </fieldset>

      <fieldset className="field-group">
        <legend>Personality and model</legend>
        <Field label="System prompt" hint="Defines the agent's voice, scope, and refusals.">
          <textarea
            value={personaPrompt}
            onChange={(event) => setPersonaPrompt(event.target.value)}
            rows={6}
            required
          />
          <FieldError id="persona-error" message={fieldErrors.personaPrompt} />
        </Field>
        <div className="field-row">
          <Field label="Model">
            <input value={model} onChange={(event) => setModel(event.target.value)} />
          </Field>
          <Field label="Temperature" hint="0 – 2">
            <input
              type="number"
              step="0.1"
              min="0"
              max="2"
              value={temperature}
              onChange={(event) => setTemperature(event.target.value)}
            />
          </Field>
        </div>
      </fieldset>

      <fieldset className="field-group">
        <legend>Runtime</legend>
        <div className="field-row">
          <Field label="Timeout (seconds)">
            <input
              type="number"
              min="5"
              max="900"
              value={timeoutSeconds}
              onChange={(event) => setTimeoutSeconds(event.target.value)}
            />
          </Field>
          <Field label="Max attempts" hint="Retries are counted in PostgreSQL, not the queue.">
            <input
              type="number"
              min="1"
              max="10"
              value={maxAttempts}
              onChange={(event) => setMaxAttempts(event.target.value)}
            />
          </Field>
        </div>
      </fieldset>

      <fieldset className="field-group">
        <legend>Tools</legend>
        <Field
          label="Allowlist"
          hint="Comma separated. Empty means the agent may call no tools. High-risk tools are rejected."
        >
          <input value={tools} onChange={(event) => setTools(event.target.value)} />
          <FieldError id="tools-error" message={fieldErrors.allowed} />
        </Field>
      </fieldset>

      <fieldset className="field-group">
        <legend>Memory</legend>
        <Field label="Enabled">
          <label className="checkbox">
            <input
              type="checkbox"
              checked={memoryEnabled}
              onChange={(event) => setMemoryEnabled(event.target.checked)}
            />
            <span>Include long-term memory in each turn</span>
          </label>
        </Field>
        <Field label="Max items per turn">
          <input
            type="number"
            min="0"
            max="100"
            value={maxItems}
            onChange={(event) => setMaxItems(event.target.value)}
          />
        </Field>
      </fieldset>

      <fieldset className="field-group">
        <legend>Guardrails</legend>
        <Field label="Max output characters">
          <input
            type="number"
            min="1"
            value={maxOutputChars}
            onChange={(event) => setMaxOutputChars(event.target.value)}
          />
        </Field>
        <Field
          label="Prohibited output patterns"
          hint="One regular expression per line. Enforced outside the prompt."
        >
          <textarea
            value={prohibited}
            onChange={(event) => setProhibited(event.target.value)}
            rows={3}
          />
          <FieldError id="patterns-error" message={fieldErrors.prohibitedOutputPatterns} />
        </Field>
      </fieldset>

      <div className="form-actions">
        <button type="submit" className="button primary" disabled={submitting}>
          {submitting ? 'Saving…' : isEdit ? 'Save changes' : 'Create agent'}
        </button>
      </div>
    </form>
  );
}

function Field({
  label,
  hint,
  children,
}: {
  label: string;
  hint?: string;
  children: React.ReactNode;
}) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {hint ? <span className="field-hint">{hint}</span> : null}
      {children}
    </label>
  );
}

function FieldError({ id, message }: { id: string; message?: string }) {
  if (!message) {
    return null;
  }
  return (
    <span className="field-error" id={id} role="alert">
      {message}
    </span>
  );
}

/** Map the API's problem-details validation errors onto form fields. */
function extractFieldErrors(error: ApiError): FieldErrors {
  const raw = error.details?.errors;
  if (!Array.isArray(raw)) {
    return {};
  }
  const mapped: FieldErrors = {};
  for (const item of raw) {
    const entry = item as { loc?: unknown[]; msg?: string };
    const location = Array.isArray(entry.loc) ? entry.loc : [];
    const field = String(location[location.length - 1] ?? '');
    if (field && entry.msg) {
      mapped[field] = entry.msg;
    }
  }
  return mapped;
}
