import { useEffect, useState, type KeyboardEvent } from 'react';
import { commandDisabled, commandQuery, searchCommands, type CommandContext, type CommandDefinition } from '../../slashCommands';
import { POPOVER_SURFACE_CLASS } from '../ui';

export function useCommandMenu(text: string, session: string, context: CommandContext, complete: (text: string) => void) {
 const [dismissed, setDismissed] = useState(false);
 const [index, setIndex] = useState(0);
 const [focused, setFocused] = useState(false);
 const query = commandQuery(text);
 const items = query === null ? [] : searchCommands(query);
 useEffect(() => { setDismissed(false); setIndex(0); }, [text, session]);
 const open = focused && query !== null && !dismissed;
 const selected = Math.min(index, Math.max(0, items.length - 1));
 function choose(command: CommandDefinition) {
  if (commandDisabled(command, context)) return;
  complete(`/${command.name} `);
  setDismissed(true);
 }
 function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
  if (!open || event.nativeEvent.isComposing) return false;
  if (event.key === 'Escape') { event.preventDefault(); setDismissed(true); return true; }
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
   event.preventDefault();
   if (items.length) setIndex((selected + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length);
   return true;
  }
  if (event.key === 'Tab') {
   if (items.length && !commandDisabled(items[selected], context)) { event.preventDefault(); choose(items[selected]); return true; }
   setDismissed(true);
   return false;
  }
  if (event.key === 'Enter' && !event.shiftKey) {
   if (items.length) { event.preventDefault(); choose(items[selected]); return true; }
  }
  return false;
 }
 return { open, selected, items, choose, onKeyDown, onFocus: () => setFocused(true), onBlur: () => setFocused(false) };
}

export function CommandMenu({ menu, context }: { menu: ReturnType<typeof useCommandMenu>; context: CommandContext }) {
 useEffect(() => {
  if (menu.open) document.getElementById(`slash-command-${menu.selected}`)?.scrollIntoView({ block: 'nearest' });
 }, [menu.open, menu.selected]);
 if (!menu.open) return null;
 return <div id="slash-command-menu" role="listbox" aria-label="快捷命令" className={`absolute bottom-full left-0 right-0 z-30 mb-2 max-h-[min(320px,45vh)] overflow-y-auto p-1.5 ${POPOVER_SURFACE_CLASS}`}>
  {!menu.items.length && <div className="px-3 py-2 text-[13px] text-ink-soft">没有匹配的命令；使用 // 发送以 / 开头的普通消息。</div>}
  {menu.items.map((command, index) => {
   const reason = commandDisabled(command, context);
   return <div key={command.name} id={`slash-command-${index}`} role="option" aria-selected={index === menu.selected} aria-disabled={!!reason}
    onMouseDown={event => event.preventDefault()} onClick={() => menu.choose(command)}
    className={`cursor-pointer rounded-[8px] px-3 py-2 text-[13px] transition-colors duration-[var(--kiki-motion-quick)] ${index === menu.selected ? 'bg-hover' : ''} ${reason ? 'opacity-50' : 'hover:bg-hover'}`}>
    <div className="flex flex-wrap items-center gap-x-3"><span className="font-medium text-ink">/{command.name}{'argument' in command ? ` <${command.argument}>` : ''}</span><span className="text-ink-soft">{command.title}</span></div>
    <div className="mt-0.5 text-[12px] text-ink-faint">{reason || command.description}</div>
   </div>;
  })}
 </div>;
}
