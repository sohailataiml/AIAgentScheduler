export type StatusTone = 'ok' | 'warn' | 'bad';

const TONE_BY_STATUS: Record<string, StatusTone> = {
  ok: 'ok',
  ready: 'ok',
  alive: 'ok',
  degraded: 'warn',
  queued: 'warn',
  running: 'warn',
  error: 'bad',
  not_ready: 'bad',
  unreachable: 'bad',
};

export function toneForStatus(status: string): StatusTone {
  return TONE_BY_STATUS[status] ?? 'warn';
}

/**
 * Status is carried by the label text and by the marker shape, not by colour
 * alone, so it survives greyscale and colour-vision differences.
 */
export function StatusPill({ status, label }: { status: string; label?: string }) {
  const tone = toneForStatus(status);
  return (
    <span className="status-pill" data-tone={tone} data-status={status}>
      {label ?? status.replace(/_/g, ' ')}
    </span>
  );
}
