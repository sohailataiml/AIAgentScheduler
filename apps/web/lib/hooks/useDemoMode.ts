'use client';

import { useCallback, useEffect, useState } from 'react';

const STORAGE_KEY = 'yuno.demoMode';
const CHANGE_EVENT = 'yuno:demo-mode';

/**
 * Demo mode is presentation only.
 *
 * It changes what the console emphasises - the active node, the flow of a
 * message, the moment a guardrail fired - and nothing else. It does not reach
 * the API, it is never sent to the server, and no execution path branches on
 * it. If it did, the thing being demonstrated would no longer be the thing that
 * runs in production, which would defeat the entire point of demonstrating it.
 *
 * The preference lives in `localStorage` so it survives navigation, and
 * `?demo=1` turns it on for a link someone can share.
 */
export function readDemoMode(): boolean {
  if (typeof window === 'undefined') {
    return false;
  }
  const params = new URLSearchParams(window.location.search);
  const requested = params.get('demo');
  if (requested === '1' || requested === 'true') {
    return true;
  }
  if (requested === '0' || requested === 'false') {
    return false;
  }
  return window.localStorage.getItem(STORAGE_KEY) === 'on';
}

export function useDemoMode(): [boolean, (next: boolean) => void] {
  // Always false on the first render: the server has no `localStorage`, and
  // reading it during render would make the markup disagree with the server's
  // and trigger a hydration error.
  const [enabled, setEnabled] = useState(false);

  useEffect(() => {
    setEnabled(readDemoMode());

    const sync = () => setEnabled(readDemoMode());
    window.addEventListener(CHANGE_EVENT, sync);
    // Keeps two tabs in agreement.
    window.addEventListener('storage', sync);
    return () => {
      window.removeEventListener(CHANGE_EVENT, sync);
      window.removeEventListener('storage', sync);
    };
  }, []);

  const update = useCallback((next: boolean) => {
    window.localStorage.setItem(STORAGE_KEY, next ? 'on' : 'off');
    setEnabled(next);
    // Notifies every other subscriber in this tab; `storage` only fires in
    // *other* tabs, so without this the toggle and the pages disagree.
    window.dispatchEvent(new Event(CHANGE_EVENT));
  }, []);

  return [enabled, update];
}

export const DEMO_MODE_STORAGE_KEY = STORAGE_KEY;
export const DEMO_MODE_CHANGE_EVENT = CHANGE_EVENT;
