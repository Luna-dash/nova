/** Shared TypeScript CJS compiler harness for NOVA Bridge frontend tests (includes useSyncExternalStore). */
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');

const SRC_ROOT = path.resolve(__dirname, '../../src');

function compileTsModule(filePath, mocks = {}, cache = new Map()) {
  const resolved = path.resolve(filePath);
  if (cache.has(resolved)) return cache.get(resolved);
  const mod = new Module(resolved, module);
  mod.filename = resolved;
  mod.paths = Module._nodeModulePaths(path.dirname(resolved));
  cache.set(resolved, mod.exports);

  const origRequire = mod.require.bind(mod);
  mod.require = req => {
    if (Object.prototype.hasOwnProperty.call(mocks, req)) {
      return mocks[req];
    }
    if (req.startsWith('.')) {
      const base = path.resolve(path.dirname(resolved), req);
      for (const candidate of [base, `${base}.ts`, `${base}.tsx`, path.join(base, 'index.ts'), path.join(base, 'index.tsx')]) {
        if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
          if (candidate.endsWith('.ts') || candidate.endsWith('.tsx')) {
            return compileTsModule(candidate, mocks, cache);
          }
          return origRequire(candidate);
        }
      }
    }
    return origRequire(req);
  };

  const code = fs.readFileSync(resolved, 'utf8');
  const transpiled = ts.transpileModule(code, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
    },
    fileName: resolved,
  }).outputText;
  mod._compile(transpiled, resolved);
  cache.set(resolved, mod.exports);
  return mod.exports;
}

function createReactStub() {
  return {
    useState: init => [typeof init === 'function' ? init() : init, () => {}],
    useEffect: () => {},
    useMemo: fn => fn(),
    useRef: init => ({ current: init }),
    useCallback: fn => fn,
    useSyncExternalStore: (_sub, getSnap) => getSnap(),
    Component: class Component {
      constructor(props) { this.props = props; }
    },
  };
}

module.exports = { SRC_ROOT, compileTsModule, createReactStub };
