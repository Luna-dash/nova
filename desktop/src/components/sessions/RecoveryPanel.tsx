import type { Snapshot } from '../../api';
import { recoveryView } from './recoveryStatus';

/** Read-only warning, absent during normal operation. Never dispatches work. */
export function RecoveryPanel({ snapshot }: { snapshot: Snapshot }) {
 const view = recoveryView(snapshot);
 if (!view) return null;
 return <section role="status" data-recovery-warning aria-label={view.heading} className="mb-4 rounded-[10px] border border-amber-rule/45 bg-amber-card px-3 py-2.5 text-[13px] text-ink shadow-[var(--shadow-rim-top)]">
  <strong className="font-medium text-ink">{view.heading}</strong>
  <p className="mt-1 text-ink-soft">{view.description}</p>
  {view.operations && <p className="mt-1 break-words text-ink-soft">涉及操作：{view.operations}</p>}
 </section>;
}
