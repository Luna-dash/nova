import type { Call } from '../../api';
export type ArtifactRef = { session: string; call: string; index: number; path: string; title: string; role: 'deliverable' | 'evidence' };
/** result_json is tool content, not a ToolResult envelope. Do not infer artifacts from verified inputs. */
export function artifactReferences(session: string, calls: Call[]): ArtifactRef[] {
 return calls.flatMap(call => {
  if (call.tool_name !== 'report_task' || call.state !== 'succeeded' || call.effect === 'unknown') return [];
  try {
   const value = JSON.parse(call.result_json || '{}');
   if (!Array.isArray(value?.artifacts)) return [];
   return value.artifacts.slice(0, 20).flatMap((item: unknown, index: number) => {
    const entry = item && typeof item === 'object' ? item as Record<string, unknown> : {};
    const path = typeof item === 'string' ? item : entry.path;
    if (typeof path !== 'string' || !path || path.length > 512 || (typeof item === 'string' && !/\.[^./\\]+$/.test(path))) return [];
    return [{ session, call: call.id, index, path,
     title: typeof entry.title === 'string' && entry.title ? entry.title.slice(0, 200) : path.split(/[/\\]/).at(-1) || path,
     role: entry.role === 'evidence' ? 'evidence' as const : 'deliverable' as const }];
   });
  } catch { return []; }
 });
}
