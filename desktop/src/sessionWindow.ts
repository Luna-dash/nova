import type { SessionsListInput, SessionsListOutput } from './generated/bridgeContract';

type ReadPage = (args: SessionsListInput) => Promise<SessionsListOutput>;
export type SessionView = SessionsListOutput & { includedId?: string };

// One instance per filter. Callers serialize reads and coalesce refresh events.
// Commit only complete windows: a failed page must not lose the old cursor.
export class SessionWindow {
  private view?: SessionView;
  private depth = 1;
  private append = false;

  constructor(readonly query = '') {}

  requestMore(): boolean {
    if (this.append || !this.view?.has_more || !this.view.next_cursor) return false;
    this.append = true;
    return true;
  }

  async read(fetch: ReadPage, selectedId: string): Promise<SessionView> {
    const previous = this.append ? this.view : undefined;
    this.append = false;
    const filter = this.query ? { query: this.query } : {};
    const includedId = previous ? previous.includedId : (!this.query && selectedId) || undefined;
    // Keep the default first request compatible with NovaLink's {} snapshot key.
    const first = previous ?? await fetch({ ...filter, ...(includedId ? { include_session: includedId } : {}) });
    const target = this.depth + (previous ? 1 : 0);
    let depth = previous ? this.depth : 1;
    let last = first;
    const rows = new Map(first.sessions.map(row => [row.id, row]));
    while (depth < target && last.has_more && last.next_cursor) {
      last = await fetch({ ...filter, cursor: last.next_cursor });
      for (const row of last.sessions) rows.set(row.id, row);
      depth++;
    }
    this.depth = depth;
    this.view = { ...last, includedId, sessions: [...rows.values()] };
    return this.view;
  }
}

// Stars are local to this node. Resolve only those IDs, not the whole archive.
export async function readStarred(fetch: ReadPage, ids: Set<string>, query: string): Promise<SessionView> {
  const keys = [...ids];
  const sessions: SessionsListOutput['sessions'] = [];
  const limit = 200;
  for (let i = 0; i < keys.length; i += limit) {
    const page = await fetch({ session_ids: keys.slice(i, i + limit), limit, ...(query ? { query } : {}) });
    sessions.push(...page.sessions);
  }
  sessions.sort((a, b) => String(b.updated_at).localeCompare(String(a.updated_at)) || String(a.id).localeCompare(String(b.id)));
  return { sessions, demo: false, features: {}, has_more: false };
}

// Desktop events and user pagination share one reader. A refresh arriving
// during an append must rebuild the new depth, not race the cursor update.
export class SessionListLoader {
  private pages = new SessionWindow();
  private inFlight: Promise<void> | null = null;
  private dirty = false;

  setQuery(query: string): boolean {
    if (this.pages.query === query) return false;
    this.pages = new SessionWindow(query);
    return true;
  }

  requestMore(): boolean {
    return this.pages.requestMore();
  }

  refresh(fetch: ReadPage, selected: () => string, publish: (view: SessionView) => void): Promise<void> {
    if (this.inFlight) {
      this.dirty = true;
      return this.inFlight;
    }
    this.inFlight = (async () => {
      try {
        do {
          this.dirty = false;
          const pages = this.pages;
          try {
            const view = await pages.read(fetch, selected());
            if (pages === this.pages) publish(view);
          } catch (error) {
            if (!this.dirty && pages === this.pages) throw error;
          }
        } while (this.dirty);
      } finally {
        this.inFlight = null;
      }
    })();
    return this.inFlight;
  }
}

// Only a fresh unfiltered read that asked for this exact ID can prove deletion.
export function reconcileSelection(view: SessionView, selected: string, fromCache: boolean): string {
  if (selected && (fromCache || view.includedId !== selected || view.sessions.some(s => s.id === selected))) {
    return selected;
  }
  return String(view.sessions[0]?.id ?? '');
}
