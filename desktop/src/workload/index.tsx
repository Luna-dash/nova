/** NovaLink WorkloadPlugin entry for NOVA Chat (built as single-file ESM src/nova/novalink_web/nova-workload.js). */
import { createRoot } from 'react-dom/client';
import type { WorkloadContext, WorkloadPlugin } from '../bridge/novalinkTypes';
import { NovaRemoteWorkload } from './NovaRemoteWorkload';
import cssText from './workload.css?inline';

let injectedStyle = false;

function ensureStyles(): void {
  if (injectedStyle || typeof document === 'undefined') return;
  injectedStyle = true;
  const style = document.createElement('style');
  style.dataset.workload = 'nova';
  style.textContent = cssText;
  document.head.append(style);
}

export const plugin: WorkloadPlugin = {
  mount(container: HTMLElement, ctx: WorkloadContext) {
    ensureStyles();
    if (!container.dataset.workloadId) {
      container.dataset.workloadId = ctx.workload?.id || 'nova';
    }
    const root = createRoot(container);
    root.render(<NovaRemoteWorkload ctx={ctx} />);
    return () => {
      root.unmount();
    };
  },
};

export const mount = plugin.mount;
export default plugin;
