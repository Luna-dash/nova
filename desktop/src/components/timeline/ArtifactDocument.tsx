import { memo, useId, useMemo } from 'react';
import { code } from '../../lib/codePlugin';
import { defaultComponents, defaultRehypePlugins, type StreamdownProps } from 'streamdown';
import type { Call } from '../../api';
import { useArtifactSelection } from './Artifacts';
import { artifactReferences } from './artifactReferences';
import { isLocalArtifactLink, resolveArtifactLink } from './artifactLinks';
import { StaticDocument } from './StaticDocument';

type Element = { type: string; tagName?: string; value?: string; properties?: Record<string, unknown>; children?: Element[] };

/** Run after HTML parsing, before the unchanged sanitizer and URL hardener. */
export function artifactLinkPlugin({workspace, refs, prefix}: {workspace: string; refs: ReturnType<typeof artifactReferences>; prefix: string}) {
 return (tree: Element) => {
  function visit(node: Element) {
   if (node.tagName === 'a' && typeof node.properties?.href === 'string') {
    const href = node.properties.href;
    const ref = resolveArtifactLink(href, workspace, refs);
    if (ref) node.properties.href = prefix + refs.indexOf(ref);
    else if (isLocalArtifactLink(href) || href.startsWith('https://nova-artifact.invalid/')) {
     node.tagName = 'span';
     node.properties = { title: '此文件未关联到本轮产物，可复制路径查找' };
     node.children = [...(node.children || []), {type: 'text', value: '（暂不可预览） '},
      {type: 'element', tagName: 'code', children: [{type: 'text', value: href}]}];
    }
   }
   node.children?.forEach(visit);
  }
  visit(tree);
 };
}

const answerPlugins = { code };

/** Only this run's registered references can select the existing artifact panel. */
export const ArtifactDocument = memo(function ArtifactDocument({children, session, workspace, calls, variant}: {children: string; session: string; workspace: string; calls: Call[]; variant?: 'answer'}) {
 const select = useArtifactSelection();
 const id = useId();
 const refs = useMemo(() => artifactReferences(session, calls), [session, calls]);
 const prefix = `https://nova-artifact.invalid/${encodeURIComponent(id)}/`;
 const rehypePlugins = useMemo<StreamdownProps['rehypePlugins']>(() => [
  defaultRehypePlugins.raw,
  // Streamdown caches processors by plugin name and serialized options.
  [artifactLinkPlugin, {workspace, refs, prefix}],
  defaultRehypePlugins.sanitize,
  defaultRehypePlugins.harden,
 ], [workspace, refs, prefix]);
 const components = useMemo<StreamdownProps['components']>(() => ({
  a: props => {
   const ref = refs.find((_, index) => props.href === prefix + index);
   if (!ref) return <defaultComponents.a {...props}/>;
   return <button type="button" data-artifact-link title={`预览产物：${ref.title}`} className="cursor-pointer text-left font-medium text-selected-ink underline" onClick={() => select(ref)}>{props.children}</button>;
  },
 }), [refs, prefix, select]);
 return <StaticDocument mode="static" className={variant === 'answer' ? 'nova-markdown nova-prose' : 'nova-markdown'} plugins={variant === 'answer' ? answerPlugins : undefined} rehypePlugins={rehypePlugins} components={components}>{children}</StaticDocument>;
});
