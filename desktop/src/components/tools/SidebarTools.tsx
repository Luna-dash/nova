/** Kiki PrimaryNav presentation port driven by FeaturePluginRegistry. MIT, see LICENSE-KIKI. */
import { useState } from 'react';
import { ChevronDown, ChevronRight, getToolIcon, ICON_STROKE_WIDTH, type ToolIconName } from '../ui';
import type { DesktopFeatures } from '../../api';
import { getBuiltinFeatureRegistry, type ToolPageKey } from '../../plugins/catalog';

export type ToolPage = ToolPageKey;

export function SidebarTools({ current, onOpen, features, forceExpanded = false }: {
 current: ToolPage | null; onOpen: (page: ToolPage) => void; features?: DesktopFeatures; forceExpanded?: boolean;
}) {
 const [expanded, setExpanded] = useState(() => localStorage.getItem('nova.sidebar.tools') === 'true');
 const toggle = () => setExpanded(value => { localStorage.setItem('nova.sidebar.tools', String(!value)); return !value; });
 const showAll = forceExpanded || expanded;
 const visiblePlugins = getBuiltinFeatureRegistry().navEntries({ features: features ?? {} });
 const renderItem = (plugin: (typeof visiblePlugins)[number]) => {
  const entry = plugin.navEntry!;
  const key = plugin.id;
  const Icon = getToolIcon(entry.icon as ToolIconName);
  const disabled = Boolean(entry.disabled);
  return <li key={key}><button type="button" data-nav-tool={key} disabled={disabled} title={disabled ? (entry.disabledTitle ?? '后端暂不支持') : undefined}
   aria-current={current === key ? 'page' : undefined} onClick={() => { if (!disabled) onOpen(key as ToolPage); }}
   className={`row-interactive flex h-8 w-full items-center gap-2 px-2 text-left text-[13px] disabled:cursor-default disabled:opacity-40 ${current === key ? 'font-medium text-ink' : 'text-ink-soft enabled:hover:text-ink'}`}>
   <span className={current === key ? 'text-ink' : 'text-ink-faint'}><Icon size={16} strokeWidth={ICON_STROKE_WIDTH}/></span><span className="min-w-0 flex-1 truncate">{entry.label}</span>
  </button></li>;
 };
 return <nav aria-label="工具导航" data-primary-nav className="shrink-0 px-2 pb-2">
  <ul className="space-y-px">{visiblePlugins.filter(plugin => showAll || plugin.id === current).map(renderItem)}</ul>
  {!forceExpanded && (
   <button type="button" data-sidebar-secondary-toggle aria-expanded={expanded} onClick={toggle}
    className="row-interactive flex h-8 w-full items-center gap-2 px-2 text-left text-[13px] text-ink-faint hover:text-ink">
    {expanded ? <ChevronDown size={16} strokeWidth={ICON_STROKE_WIDTH}/> : <ChevronRight size={16} strokeWidth={ICON_STROKE_WIDTH}/>}<span>{expanded ? '收起工具' : '更多工具'}</span>
   </button>
  )}
 </nav>;
}
