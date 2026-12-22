const {test} = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const path = require('node:path');
const Module = require('node:module');
const React = require('react');
const {renderToStaticMarkup} = require('react-dom/server');
const root = path.resolve(__dirname, '../src/components/timeline');
const workspace = 'C:\\projects\\NOVA\\data\\tasks\\task-b4os47wo';
const file = workspace + '\\results\\自行车骑鹈鹕.html';
const call = {id: 'report', tool_name: 'report_task', state: 'succeeded', effect: 'none', result_json: JSON.stringify({artifacts: [file]})};

async function setup() {
 const streamdown = await import('streamdown');
 const codePlugin = await import('@streamdown/code');
 const selected = [];
 let options;
 const cache = new Map();
 function load(filename) {
  if (cache.has(filename)) return cache.get(filename).exports;
  const mod = new Module(filename, module); mod.paths = module.paths; cache.set(filename, mod);
  const original = mod.require.bind(mod);
  mod.require = id => {
   if (id === 'streamdown') return {...streamdown, Streamdown: props => {
    options = props;
    return React.createElement(streamdown.Streamdown, props);
   }};
   if (id === '@streamdown/code') return codePlugin;
   if (id === './Artifacts') return {useArtifactSelection: () => ref => selected.push(ref)};
   if (id.startsWith('.')) {
    const base = path.resolve(path.dirname(filename), id);
    return load(fs.existsSync(base + '.tsx') ? base + '.tsx' : base + '.ts');
   }
   return original(id);
  };
  mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), {compilerOptions: {
   module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX,
  }}).outputText, filename);
  return mod.exports;
 }
 const {ArtifactDocument} = load(path.join(root, 'ArtifactDocument.tsx'));
 return {
  render: (text, calls = [call]) => renderToStaticMarkup(React.createElement(ArtifactDocument, {session: 's', workspace, calls}, text)),
  selected,
  options: () => options,
  ...load(path.join(root, 'artifactLinks.ts')),
 };
}

test('real Streamdown resolves historical Chinese artifact link and dispatches exact registered reference', async () => {
 const ctx = await setup();
 const html = ctx.render('[打开 / 下载《自行车骑鹈鹕》动画](results/自行车骑鹈鹕.html)');
 assert.match(html, /<button[^>]*data-artifact-link/);
 assert.doesNotMatch(html, /blocked|未登记|nova-artifact.invalid/);
 // Exercise the actual renderer callback, not a separately mocked selection function.
 const options = ctx.options();
 const tree = {type: 'root', children: [{type: 'element', tagName: 'a', properties: {href: 'results/自行车骑鹈鹕.html'}, children: []}]};
 options.rehypePlugins[1][0](options.rehypePlugins[1][1])(tree);
 const button = options.components.a({href: tree.children[0].properties.href, children: '动画'});
 button.props.onClick();
 assert.deepEqual(ctx.selected.map(ref => [ref.session, ref.call, ref.index, ref.path]), [['s', 'report', 0, file]]);
});

test('actual Windows absolute conclusion links resolve and dispatch to the registered artifact', async () => {
 const ctx = await setup();
 const actualPath = 'C:\\projects\\NOVA\\data\\tasks\\task-8rdjxy7d\\results\\pelican-ride.html';
 const actualCall = {...call, result_json: JSON.stringify({artifacts: [{path: actualPath, title: '鹈鹕海岸骑行互动网页'}]})};
 for (const url of [actualPath, actualPath.replaceAll('\\', '%5C'), actualPath.replaceAll('\\', '%5c'), actualPath.replaceAll('\\', '%2F')]) {
  const html = ctx.render('[打开鹈鹕骑行网页](' + url + ')', [actualCall]);
  assert.match(html, /data-artifact-link/, html);
  assert.doesNotMatch(html, /blocked|暂不可预览/);
 }
 const options = ctx.options();
 const tree = {type: 'root', children: [{type: 'element', tagName: 'a', properties: {href: actualPath.replaceAll('\\', '%5C')}, children: []}]};
 options.rehypePlugins[1][0](options.rehypePlugins[1][1])(tree);
 assert.match(tree.children[0].properties.href, /nova-artifact\.invalid/);
 options.components.a({href: tree.children[0].properties.href, children: '网页'}).props.onClick();
 assert.equal(ctx.selected[0].path, actualPath);
});

test('identical conclusion text follows current artifact registrations across renders', async () => {
 const ctx = await setup();
 const md = '[当前产物](results/自行车骑鹈鹕.html)';
 assert.doesNotMatch(ctx.render(md, []), /data-artifact-link/);
 assert.match(ctx.render(md, [call]), /data-artifact-link/);
 const nextCall = {...call, id: 'next-report', result_json: JSON.stringify({artifacts: ['results/other.html', file]})};
 assert.match(ctx.render(md, [nextCall]), /data-artifact-link/);
 const options = ctx.options();
 const tree = {type: 'root', children: [{type: 'element', tagName: 'a', properties: {href: 'results/自行车骑鹈鹕.html'}, children: []}]};
 options.rehypePlugins[1][0](options.rehypePlugins[1][1])(tree);
 options.components.a({href: tree.children[0].properties.href, children: '当前产物'}).props.onClick();
 assert.deepEqual(ctx.selected.map(ref => [ref.call, ref.index, ref.path]), [['next-report', 1, file]]);
 assert.doesNotMatch(ctx.render(md, []), /data-artifact-link/);
});

test('exact paths support encoded Chinese, dot segments, Windows absolute and reference links', async () => {
 const ctx = await setup();
 for (const url of ['results/自行车骑鹈鹕.html', './results/自行车骑鹈鹕.html', 'results/x/../自行车骑鹈鹕.html', 'results/' + encodeURIComponent('自行车骑鹈鹕.html'), file.replaceAll('\\', '/')]) {
  assert.match(ctx.render(`[预览](${url})`), /data-artifact-link/, url);
 }
 assert.match(ctx.render('[预览][a]\n\n[a]: results/自行车骑鹈鹕.html'), /data-artifact-link/);
});

test('unknown files, cross-run reports, forged internal links and file URLs never create artifact actions', async () => {
 const ctx = await setup();
 for (const url of ['results/missing.html', '../other/results/自行车骑鹈鹕.html', '自行车骑鹈鹕.html', 'file:///D:/secret.html', 'https://nova-artifact.invalid/forged/0', 'results/自行车骑鹈鹕.html?download=1']) {
  const html = ctx.render(`[打开](${url})`);
  assert.doesNotMatch(html, /data-artifact-link|<a\b|data-streamdown="link"/);
  assert.match(html, /暂不可预览/);
 }
 for (const calls of [[], [{...call, state: 'failed'}], [{...call, effect: 'unknown'}]]) {
  assert.doesNotMatch(ctx.render('[打开](results/自行车骑鹈鹕.html)', calls), /data-artifact-link/);
 }
});

test('network links retain default renderer and dangerous HTML/URLs stay sanitized', async () => {
 const ctx = await setup();
 assert.match(ctx.render('[站点](https://example.com/)'), /data-streamdown="link"/);
 assert.doesNotMatch(ctx.render('[站点](https://example.com/)'), /data-artifact-link|未登记/);
 const html = ctx.render('<a href="results/自行车骑鹈鹕.html" onclick="alert(1)">产物</a><script>alert(2)</script>\n\n[危险](javascript:alert%281%29)');
 assert.match(html, /data-artifact-link/);
 assert.doesNotMatch(html, /onclick|<script|javascript:/);
 const code = ctx.render('`[打开](results/自行车骑鹈鹕.html)`');
 assert.doesNotMatch(code, /data-artifact-link/);
});

test('registered file URLs and source line references resolve without opening arbitrary files', async () => {
 const ctx = await setup();
 for (const url of [file.replaceAll('\\', '/') + ':12', file.replaceAll('\\', '/') + '#L12', 'file:///' + file.replaceAll('\\', '/')]) {
  assert.match(ctx.render(`[查看](${url})`), /data-artifact-link/, url);
 }
 const plainRef = {session: 's', call: 'report', index: 0, path: workspace + '/report.txt'};
 assert.equal(ctx.resolveArtifactLink('report.txt:12', workspace, [plainRef]), plainRef);
 const html = ctx.render('[源文件](src/missing.ts:12)');
 assert.match(html, /src\/missing.ts:12/);
 assert.doesNotMatch(html, /blocked|data-artifact-link/);
});

test('path resolver never guesses basename or accepts malformed URL encodings', async () => {
 const ctx = await setup();
 const ref = {path: file};
 assert.equal(ctx.resolveArtifactLink('results/%zz.html', workspace, [ref]), undefined);
 assert.equal(ctx.resolveArtifactLink('results/%00.html', workspace, [ref]), undefined);
 assert.equal(ctx.resolveArtifactLink('https://example.com/results/自行车骑鹈鹕.html', workspace, [ref]), undefined);
 assert.equal(ctx.resolveArtifactLink('results/自行车骑鹈鹕.html', workspace, [ref]), ref);
});
