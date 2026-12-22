import { useCallback, useEffect, useState } from 'react';
import { AvatarCompareScene } from './AvatarCompareScene';
import {
  DarkCompareScene,
  MaterialCompareScene,
  PaletteCompareScene,
} from './CompareScenes';
import { HeroControlsScene } from './HeroControlsScene';
import { MaterialPaneScene } from './MaterialPaneScene';
import { PreviewToolbar } from './PreviewToolbar';
import {
  applyPreviewDomState,
  buildPreviewQuery,
  parsePreviewParams,
  type PreviewState,
} from './types';
import { WorkspaceScene } from './WorkspaceScene';

export interface PreviewAppProps {
  initialState: PreviewState;
}

export function PreviewApp({ initialState }: PreviewAppProps) {
  const [state, setState] = useState<PreviewState>(initialState);

  useEffect(() => {
    applyPreviewDomState(state);
    if (typeof window !== 'undefined' && state.chrome) {
      const nextQuery = buildPreviewQuery(state);
      if (window.location.search !== nextQuery) {
        window.history.replaceState(null, '', `${window.location.pathname}${nextQuery}`);
      }
    }
  }, [state]);

  useEffect(() => {
    const onPopState = () => {
      const parsed = parsePreviewParams(window.location.search);
      applyPreviewDomState(parsed);
      setState(parsed);
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);

  const handlePatch = useCallback((patch: Partial<PreviewState>) => {
    setState((prev) => {
      const next = { ...prev, ...patch };
      applyPreviewDomState(next);
      return next;
    });
  }, []);

  const renderScene = () => {
    switch (state.scene) {
      case 'workspace':
        return <WorkspaceScene avatar={state.avatar} popover={state.popover} />;
      case 'workspace-pane':
        return <WorkspaceScene avatar={state.avatar} popover={state.popover} compact />;
      case 'material-pane':
        return <MaterialPaneScene material={state.material} avatar={state.avatar} />;
      case 'palette-compare':
        return <PaletteCompareScene state={state} />;
      case 'material-compare':
        return <MaterialCompareScene state={state} />;
      case 'avatar-compare':
        return <AvatarCompareScene />;
      case 'dark-compare':
        return <DarkCompareScene state={state} />;
      case 'hero-controls':
        return <HeroControlsScene avatar={state.avatar} />;
      default:
        return <WorkspaceScene avatar={state.avatar} popover={state.popover} />;
    }
  };

  return (
    <div className="flex h-screen w-screen flex-col overflow-hidden bg-canvas text-ink">
      {state.chrome && <PreviewToolbar state={state} onChange={handlePatch} />}
      <main className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden">{renderScene()}</main>
    </div>
  );
}
