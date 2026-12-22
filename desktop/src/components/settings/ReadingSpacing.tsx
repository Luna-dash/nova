import { useLayoutEffect, useRef, useState, type CSSProperties } from 'react';
import { Button, PopoverPanel, SlidersHorizontal, ICON_STROKE_WIDTH } from '../ui';
import { useReadingPreferences } from '../../readingPreferences';
import { DensityControls } from './DensityControls';

export function ReadingSpacing() {
  const { prefs, update, setDensity, reset } = useReadingPreferences();
  const [open, setOpen] = useState(false);
  const [placement, setPlacement] = useState<CSSProperties>();
  const triggerRef = useRef<HTMLButtonElement>(null);

  useLayoutEffect(() => {
    if (!open) return;
    const position = () => {
      const rect = triggerRef.current?.getBoundingClientRect();
      if (!rect) return;
      const width = Math.min(308, window.innerWidth - 16);
      const maxHeight = Math.max(160, window.innerHeight - rect.bottom - 18);
      setPlacement({
        position: 'fixed',
        top: rect.bottom + 6,
        right: Math.min(window.innerWidth - width - 8, Math.max(8, window.innerWidth - rect.right)),
        width,
        maxHeight,
        zIndex: 50,
      });
    };
    position();
    window.addEventListener('resize', position);
    window.addEventListener('scroll', position, true);
    return () => {
      window.removeEventListener('resize', position);
      window.removeEventListener('scroll', position, true);
    };
  }, [open]);

  return (
    <div className="relative shrink-0" data-reading-spacing>
      <Button
        ref={triggerRef}
        type="button"
        variant="ghost"
        size="sm"
        aria-label="阅读间距"
        title="调节会话字号、内容密度、框格重量与边距"
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen((v) => !v)}
        className={open ? 'bg-hover text-ink' : ''}
      >
        <SlidersHorizontal size={15} strokeWidth={ICON_STROKE_WIDTH} />
        <span>阅读排版</span>
      </Button>
      <PopoverPanel
        open={open}
        onClose={() => setOpen(false)}
        anchorRef={triggerRef}
        portal
        initialFocus
        role="dialog"
        aria-label="阅读间距"
        style={placement}
        className="overflow-y-auto p-4 text-[12px] text-ink"
      >
        <DensityControls
          compact
          prefs={prefs}
          onUpdate={update}
          onDensityChange={setDensity}
          onReset={reset}
        />
      </PopoverPanel>
    </div>
  );
}
