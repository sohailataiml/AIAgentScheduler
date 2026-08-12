'use client';

import { useCallback, useEffect, useMemo, useReducer, useRef } from 'react';

import type { EventRecord } from '@/lib/api/agents';
import { publicApiBaseUrl } from '@/lib/api/config';
import { ALL_EVENT_TYPES, TERMINAL_RUN_EVENTS } from '@/lib/events/types';

const TERMINAL_EVENTS = new Set<string>(TERMINAL_RUN_EVENTS);

export type ConnectionState = 'idle' | 'connecting' | 'open' | 'reconnecting' | 'closed';

export interface RunStreamState {
  events: EventRecord[];
  lastSequence: number;
  connection: ConnectionState;
  /** Text assembled from coalesced `runtime.delta` events. */
  streamedText: string;
  terminalEvent: EventRecord | null;
}

type Action =
  | { kind: 'reset' }
  | { kind: 'connection'; state: ConnectionState }
  | { kind: 'event'; event: EventRecord };

const INITIAL: RunStreamState = {
  events: [],
  lastSequence: 0,
  connection: 'idle',
  streamedText: '',
  terminalEvent: null,
};

/**
 * Reducer for the run timeline.
 *
 * Events are keyed by their durable `sequence`, so a replay after reconnect can
 * never duplicate a row: anything at or below the last sequence we have already
 * rendered is dropped.
 */
export function runStreamReducer(state: RunStreamState, action: Action): RunStreamState {
  switch (action.kind) {
    case 'reset':
      return INITIAL;
    case 'connection':
      return { ...state, connection: action.state };
    case 'event': {
      const { event } = action;
      if (event.sequence <= state.lastSequence) {
        return state;
      }
      const delta =
        event.type === 'runtime.delta' && typeof event.payload?.text === 'string'
          ? String(event.payload.text)
          : '';
      return {
        ...state,
        events: [...state.events, event],
        lastSequence: event.sequence,
        streamedText: state.streamedText + delta,
        terminalEvent: TERMINAL_EVENTS.has(event.type) ? event : state.terminalEvent,
      };
    }
    default:
      return state;
  }
}

/**
 * Subscribe to a run's durable event stream.
 *
 * The browser reconnects automatically and sends `Last-Event-ID`; the server
 * replays from PostgreSQL, so a dropped connection loses nothing. The initial
 * `after` parameter covers the case where this hook remounts.
 */
export function useRunStream(runId: string | null): RunStreamState & { reset: () => void } {
  const [state, dispatch] = useReducer(runStreamReducer, INITIAL);
  const sequenceRef = useRef(0);

  useEffect(() => {
    sequenceRef.current = state.lastSequence;
  }, [state.lastSequence]);

  const reset = useCallback(() => {
    sequenceRef.current = 0;
    dispatch({ kind: 'reset' });
  }, []);

  useEffect(() => {
    if (!runId) {
      return;
    }

    const url = `${publicApiBaseUrl()}/api/v1/events/stream?runId=${runId}&after=${sequenceRef.current}`;
    const source = new EventSource(url);
    dispatch({ kind: 'connection', state: 'connecting' });

    const handleMessage = (message: MessageEvent<string>) => {
      dispatch({ kind: 'connection', state: 'open' });
      try {
        dispatch({ kind: 'event', event: JSON.parse(message.data) as EventRecord });
      } catch {
        // A frame we cannot parse is dropped rather than breaking the timeline.
      }
    };

    source.onopen = () => dispatch({ kind: 'connection', state: 'open' });
    source.onmessage = handleMessage;
    source.onerror = () => {
      // EventSource reconnects on its own unless the server closed cleanly.
      dispatch({
        kind: 'connection',
        state: source.readyState === EventSource.CLOSED ? 'closed' : 'reconnecting',
      });
    };

    // Every frame carries `event: <type>`, so the browser dispatches to a named
    // listener and `onmessage` never fires. Subscribing to the whole catalogue
    // rather than a curated subset is what stops a newly added event type from
    // silently missing the live timeline and appearing only after a reload.
    for (const type of ALL_EVENT_TYPES) {
      source.addEventListener(type, handleMessage as EventListener);
    }

    return () => {
      for (const type of ALL_EVENT_TYPES) {
        source.removeEventListener(type, handleMessage as EventListener);
      }
      source.close();
    };
  }, [runId]);

  return useMemo(() => ({ ...state, reset }), [state, reset]);
}
