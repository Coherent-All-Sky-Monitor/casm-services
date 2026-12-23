type Counts = Partial<Record<'recovered'|'completed_fired'|'missed_t1'|'missed_t2'|'fire_failed'|'unconfirmed'|'pending'|'unknown', number>>;
type Injections = {status?: string; counts_complete?: boolean; counts?: Counts};
type Health = 'ok'|'late'|'silent'|'unknown'|'yellow';
const labels: Record<Health, string> = {
  ok: 'Recovery OK', yellow: 'Needs attention',
  silent: 'Needs attention', late: 'Pending / incomplete / stale', unknown: 'No measurement',
};

export function injectionRecovery(injections: Injections|null|undefined, fresh: boolean) {
  const c = injections?.counts ?? {}, failures = c.fire_failed ?? 0;
  let health: Health;
  if (!injections || injections.status === 'unavailable') health = 'unknown';
  else if (!fresh || !injections.counts_complete) health = 'late';
  else if (!((c.completed_fired ?? 0) > 0 || failures > 0))
    health = (c.pending ?? 0) + (c.unknown ?? 0) + (c.unconfirmed ?? 0) > 0 ? 'late' : 'unknown';
  // Operator policy: recovered trial count in the rolling 24 h, not a percentage.
  else health = (c.recovered ?? 0) >= 20 ? 'ok' : (c.recovered ?? 0) >= 15 ? 'yellow' : 'silent';
  return {health, label: labels[health]};
}
