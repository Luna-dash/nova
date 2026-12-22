import type { ArtifactRef } from './artifactReferences';

/** Lexical matching only. File access is still authorized by the artifact API. */
function normalizePath(value: string): string | null {
 if (!value || /[\x00-\x1f]/.test(value)) return null;
 const path = value.replace(/\\/g, '/');
 const absolute = /^(?:[a-z]:\/|\/)/i.test(path);
 const parts: string[] = [];
 for (const part of path.split('/')) {
  if (!part || part === '.') continue;
  if (part === '..') { if (!parts.length) return null; parts.pop(); }
  else parts.push(part);
 }
 const result = (path.startsWith('/') ? '/' : '') + parts.join('/');
 return absolute && /^[a-z]:/i.test(result) ? result.toLowerCase() : result;
}

export function isLocalArtifactLink(url: string): boolean {
 // Markdown percent-encodes backslashes in Windows link destinations.
 return !url.startsWith('#') && !url.startsWith('//') &&
  (!/^[a-z][a-z\d+.-]*:/i.test(url) || /^[a-z]:(?:[/\\]|%5c|%2f)/i.test(url) || /^file:/i.test(url) || /^[^:/\\?#]+\.[^:/\\?#]+:[1-9]\d*(?::[1-9]\d*)?$/.test(url));
}

export function resolveArtifactLink(url: string, workspace: string, refs: ArtifactRef[]): ArtifactRef | undefined {
 if (!isLocalArtifactLink(url)) return;
 let source = url;
 if (/^file:/i.test(source)) {
  try {
   const file = new URL(source);
   if (file.host && file.host !== 'localhost' || file.search) return;
   source = file.pathname.replace(/^\/([a-z]:\/)/i, '$1') + file.hash;
  } catch { return; }
 }
 // Source references select the registered file; the preview does not jump to a line.
 source = source.replace(/#L[1-9]\d*(?:C[1-9]\d*)?(?:-L?[1-9]\d*(?:C[1-9]\d*)?)?$/i, '');
 if (/[?#]/.test(source)) return;
 let decoded: string;
 try { decoded = decodeURIComponent(source); } catch { return; }
 if (/[?#]/.test(decoded)) return;
 const filePath = decoded.replace(/:[1-9]\d*(?::[1-9]\d*)?$/, '');
 const absolute = /^(?:[a-z]:[/\\]|\/)/i.test(filePath);
 const target = normalizePath(absolute ? filePath : `${workspace}/${filePath}`);
 if (!target) return;
 const matches = refs.filter(ref => normalizePath(/^(?:[a-z]:[/\\]|\/)/i.test(ref.path) ? ref.path : `${workspace}/${ref.path}`) === target);
 // Repeated reports of the same file are fine; no basename or suffix guessing.
 return matches.at(-1);
}
