/** Frontend FeaturePluginRegistry + local PluginErrorBoundary for isolated UI slots. */
import { Component, createElement, type ComponentType, type ErrorInfo, type ReactNode } from 'react';
import type { DesktopFeatures } from '../api';
import type { BridgeSurface } from './transport';

export interface PluginNavBadge {
  readonly text: string;
  readonly tone?: 'neutral' | 'accent' | 'warning' | 'danger';
}

export interface PluginSlashCommand {
  readonly name: string;
  readonly title: string;
  readonly description: string;
  readonly keywords: readonly string[];
  readonly argument?: string;
  readonly requiresSession?: boolean;
  readonly requiresBusy?: boolean;
}

export interface NovaFeaturePlugin {
  readonly id: string;
  readonly requiredFeature?: keyof DesktopFeatures;
  readonly surfaces?: readonly BridgeSurface[];
  readonly navEntry?: {
    readonly icon: string;
    readonly label: string;
    readonly order: number;
    readonly disabled?: boolean;
    readonly disabledTitle?: string;
    readonly badge?: () => PluginNavBadge | null;
  };
  readonly toolPage?: {
    readonly title: string;
    readonly subtitle: string;
    readonly description: string;
    readonly disabledNotice?: string;
    readonly Component?: ComponentType<Record<string, unknown>>;
  };
  readonly settingsTab?: {
    readonly id: string;
    readonly label: string;
    readonly subtitle: string;
    readonly description: string;
    readonly icon: string;
    readonly order: number;
    readonly Component?: ComponentType<Record<string, unknown>>;
  };
  readonly slashCommands?: readonly PluginSlashCommand[];
  readonly topics?: readonly string[];
}

export class FeaturePluginRegistry {
  private plugins = new Map<string, NovaFeaturePlugin>();

  register(plugin: NovaFeaturePlugin): () => void {
    if (this.plugins.has(plugin.id)) {
      throw new Error(`Duplicate frontend feature plugin id: ${plugin.id}`);
    }
    this.plugins.set(plugin.id, plugin);
    return () => {
      this.plugins.delete(plugin.id);
    };
  }

  get(id: string): NovaFeaturePlugin | undefined {
    return this.plugins.get(id);
  }

  list(filter?: { surface?: BridgeSurface; features?: DesktopFeatures }): NovaFeaturePlugin[] {
    const out: NovaFeaturePlugin[] = [];
    for (const plugin of this.plugins.values()) {
      if (filter?.surface && plugin.surfaces && !plugin.surfaces.includes(filter.surface)) {
        continue;
      }
      if (plugin.requiredFeature && filter?.features !== undefined && !filter.features[plugin.requiredFeature]) {
        continue;
      }
      out.push(plugin);
    }
    return out;
  }

  navEntries(filter?: { surface?: BridgeSurface; features?: DesktopFeatures }): NovaFeaturePlugin[] {
    return this.list(filter)
      .filter(p => Boolean(p.navEntry))
      .sort((a, b) => (a.navEntry!.order - b.navEntry!.order) || a.id.localeCompare(b.id));
  }

  settingsTabs(filter?: { surface?: BridgeSurface; features?: DesktopFeatures }): NovaFeaturePlugin[] {
    return this.list(filter)
      .filter(p => Boolean(p.settingsTab))
      .sort((a, b) => (a.settingsTab!.order - b.settingsTab!.order) || a.id.localeCompare(b.id));
  }

  slashCommands(filter?: { surface?: BridgeSurface; features?: DesktopFeatures }): PluginSlashCommand[] {
    const out: PluginSlashCommand[] = [];
    for (const plugin of this.list(filter)) {
      if (plugin.slashCommands) {
        out.push(...plugin.slashCommands);
      }
    }
    return out;
  }
}

interface BoundaryProps {
  readonly pluginId: string;
  readonly children: ReactNode;
}
interface BoundaryState {
  readonly error: Error | null;
}

/** Isolates a single plugin's render failure so the main chat window never white-screens. */
export class PluginErrorBoundary extends Component<BoundaryProps, BoundaryState> {
  state: BoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): BoundaryState {
    return { error };
  }

  componentDidCatch(_error: Error, _info: ErrorInfo): void {
    // Captured in state for inline recovery UI.
  }

  private handleReset = (): void => {
    this.setState({ error: null });
  };

  render(): ReactNode {
    if (this.state.error) {
      return createElement(
        'div',
        {
          role: 'alert',
          'data-plugin-error': this.props.pluginId,
          className: 'rounded-[12px] border border-danger/30 bg-danger-soft/50 p-4 text-[13px] text-ink space-y-2',
        },
        createElement('p', { className: 'font-medium text-danger' }, `插件视图「${this.props.pluginId}」渲染异常`),
        createElement('p', { className: 'text-[12px] text-ink-soft break-words' }, this.state.error.message || '未知界面错误'),
        createElement(
          'button',
          {
            type: 'button',
            onClick: this.handleReset,
            className: 'btn btn-secondary h-7 px-2.5 text-[12px]',
          },
          '重试加载',
        ),
      );
    }
    return this.props.children;
  }
}
