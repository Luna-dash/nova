import { useEffect, useState } from 'react';
import type {
  WebSearchAccountConfig,
  WebSearchConfig,
  WebSearchTestResult,
} from '../../api';
import { getBridgeClient } from '../../bridge';
import { getWebSearchStore } from '../../bridge/stores';
import { Badge, Button, Card, Notice } from '../ui';

type ProviderKey = 'tavily' | 'tinyfish' | 'firecrawl';
type OrderKey = 'search_order' | 'fetch_order' | 'map_order';

const PROVIDER_META: Record<ProviderKey, {
  title: string;
  subtitle: string;
  defaultBase?: string;
  defaultSearchUrl?: string;
  defaultFetchUrl?: string;
  testMode: 'search' | 'fetch';
  testLabel: string;
  keyLabel: string;
}> = {
  tavily: {
    title: 'Tavily',
    subtitle: '主力搜索与网页提取，支持多账号按序切换',
    defaultBase: 'https://api.tavily.com',
    testMode: 'search',
    testLabel: '测试搜索',
    keyLabel: 'API Key',
  },
  tinyfish: {
    title: 'TinyFish',
    subtitle: '免费搜索备份与网页抓取，支持多账号轮换',
    defaultSearchUrl: 'https://api.search.tinyfish.ai',
    defaultFetchUrl: 'https://api.fetch.tinyfish.ai',
    testMode: 'search',
    testLabel: '测试搜索',
    keyLabel: 'X-API-Key',
  },
  firecrawl: {
    title: 'Firecrawl',
    subtitle: '动态网页抓取与站点地图，可配多账号分摊额度',
    defaultBase: 'https://api.firecrawl.dev/v1',
    testMode: 'fetch',
    testLabel: '测试抓取',
    keyLabel: 'API Key',
  },
};

function draftId(provider: ProviderKey, accId: string): string {
  return `${provider}:${accId}`;
}

function formatError(err: unknown): string {
  if (err instanceof Error && err.message) return err.message;
  if (err && typeof err === 'object' && 'message' in err && typeof (err as { message?: unknown }).message === 'string') {
    return (err as { message: string }).message;
  }
  return String(err);
}

function isRevisionConflictError(err: unknown): boolean {
  if (err && typeof err === 'object' && (err as { code?: unknown }).code === 'web_search/revision_conflict') {
    return true;
  }
  const text = formatError(err);
  return text.includes('web_search/revision_conflict') || text.includes('已被其他操作更新');
}

// Cross-mount coordinator for an active web_search.save_config call so switching tabs
// and remounting WebSearchSettings waits for the in-flight save instead of racing stale reads.
let inflightSave: Promise<WebSearchConfig> | null = null;

export function resetWebSearchSettingsStateForTesting(): void {
  inflightSave = null;
}

function serializeComparable(cfg: WebSearchConfig): string {
  return JSON.stringify({
    enabled: cfg.enabled,
    proxy: (cfg.proxy || '').trim(),
    allow_firecrawl_fallback: cfg.allow_firecrawl_fallback,
    search_order: cfg.search_order,
    fetch_order: cfg.fetch_order,
    map_order: cfg.map_order,
    tavily: {
      enabled: cfg.tavily.enabled,
      search_depth: cfg.tavily.search_depth || 'basic',
      accounts: (cfg.tavily.accounts || []).map((a) => ({
        id: a.id, label: a.label, enabled: a.enabled, api_base: a.api_base || '',
      })),
    },
    tinyfish: {
      enabled: cfg.tinyfish.enabled,
      accounts: (cfg.tinyfish.accounts || []).map((a) => ({
        id: a.id, label: a.label, enabled: a.enabled, search_url: a.search_url || '', fetch_url: a.fetch_url || '',
      })),
    },
    firecrawl: {
      enabled: cfg.firecrawl.enabled,
      accounts: (cfg.firecrawl.accounts || []).map((a) => ({
        id: a.id, label: a.label, enabled: a.enabled, api_base: a.api_base || '',
      })),
    },
  });
}

export function WebSearchSettings({ embedded = false }: { embedded?: boolean } = {}) {
  const [cfg, setCfg] = useState<WebSearchConfig | null>(null);
  const [savedSnapshot, setSavedSnapshot] = useState('');
  const [draftKeys, setDraftKeys] = useState<Record<string, string>>({});
  const [pendingClearKeys, setPendingClearKeys] = useState<Record<string, boolean>>({});
  const [operation, setOperation] = useState<'save' | 'reload' | null>(() => inflightSave ? 'save' : null);
  const busy = operation !== null;
  const saving = operation === 'save';
  const reloading = operation === 'reload';
  const [testing, setTesting] = useState<string>('');
  const [testResult, setTestResult] = useState<WebSearchTestResult | null>(null);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [conflictStale, setConflictStale] = useState(false);
  const [mountedGuard] = useState(() => ({ active: true }));

  function applyLoadedConfig(res: WebSearchConfig) {
    getWebSearchStore().acceptView(res);
    setCfg(res);
    setSavedSnapshot(serializeComparable(res));
    setDraftKeys({});
    setPendingClearKeys({});
    setConflictStale(false);
  }

  function loadLatest(shouldApply: () => boolean) {
    return getBridgeClient()
      .call('web_search.get_config', {})
      .then((raw) => {
        const res = raw as unknown as WebSearchConfig;
        if (shouldApply()) {
          applyLoadedConfig(res);
        }
      })
      .catch((e) => {
        if (shouldApply()) setError(formatError(e));
      });
  }

  useEffect(() => {
    let active = true;
    mountedGuard.active = true;
    const pending = inflightSave;
    if (pending) {
      setOperation('save');
      setError('');
      void pending
        .then((saved) => {
          if (!active) return;
          applyLoadedConfig(saved);
          setNotice('已保存，新会话将立即使用更新后的搜索配置。');
        })
        .catch((e) => {
          if (!active) return;
          setError(formatError(e));
          return loadLatest(() => active);
        })
        .finally(() => {
          if (active) setOperation(null);
        });
    } else {
      void loadLatest(() => active);
    }
    return () => {
      active = false;
      mountedGuard.active = false;
    };
  }, []);

  const hasDraftKeys = Object.values(draftKeys).some((v) => v.trim().length > 0);
  const hasPendingClears = Object.values(pendingClearKeys).some(Boolean);
  const isDirty = Boolean(cfg && (
    serializeComparable(cfg) !== savedSnapshot || hasDraftKeys || hasPendingClears
  ));

  function updateProviderAccounts(
    provider: ProviderKey,
    updater: (accounts: WebSearchAccountConfig[]) => WebSearchAccountConfig[],
  ) {
    if (busy) return;
    setCfg((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        [provider]: {
          ...prev[provider],
          accounts: updater(prev[provider].accounts || []),
        },
      };
    });
  }

  function addAccount(provider: ProviderKey) {
    if (!cfg || busy) return;
    const list = cfg[provider].accounts || [];
    const idx = list.length + 1;
    const id = `acc-${Date.now().toString(36).slice(-5)}-${idx}`;
    const meta = PROVIDER_META[provider];
    const next: WebSearchAccountConfig = {
      id,
      label: `账号 ${idx}`,
      enabled: true,
      has_key: false,
      key_source: 'none',
      key_masked: '',
      ...(provider === 'tinyfish'
        ? { search_url: meta.defaultSearchUrl, fetch_url: meta.defaultFetchUrl }
        : { api_base: meta.defaultBase }),
    };
    updateProviderAccounts(provider, (accounts) => [...accounts, next]);
  }

  function removeAccount(provider: ProviderKey, accId: string) {
    if (busy) return;
    const key = draftId(provider, accId);
    updateProviderAccounts(provider, (accounts) => accounts.filter((a) => a.id !== accId));
    setDraftKeys((prev) => {
      const next = { ...prev };
      delete next[key];
      return next;
    });
    setPendingClearKeys((prev) => {
      const next = { ...prev };
      delete next[key];
      return next;
    });
  }

  function moveOrder(orderKey: OrderKey, index: number, delta: -1 | 1) {
    if (busy) return;
    setCfg((prev) => {
      if (!prev) return prev;
      const list = [...prev[orderKey]];
      const target = index + delta;
      if (target < 0 || target >= list.length) return prev;
      [list[index], list[target]] = [list[target], list[index]];
      return { ...prev, [orderKey]: list };
    });
  }

  async function reloadFromServer() {
    if (busy || inflightSave) return;
    setOperation('reload');
    setError('');
    setNotice('');
    try {
      await loadLatest(() => mountedGuard.active);
    } finally {
      if (mountedGuard.active) setOperation(null);
    }
  }

  async function save() {
    if (!cfg || busy || inflightSave) return;
    setOperation('save');
    setError('');
    setNotice('');
    setConflictStale(false);
    let savePromise: Promise<WebSearchConfig> | null = null;
    try {
      const serializeAccounts = (provider: ProviderKey) =>
        (cfg[provider].accounts || []).map((acc) => {
          const dKey = draftId(provider, acc.id);
          const isClear = Boolean(pendingClearKeys[dKey]);
          const typedKey = (draftKeys[dKey] || '').trim();
          const base: Record<string, unknown> = {
            id: acc.id,
            label: acc.label,
            enabled: acc.enabled,
            key_source: acc.key_source,
            ...(provider === 'tinyfish'
              ? { search_url: acc.search_url ?? '', fetch_url: acc.fetch_url ?? '' }
              : { api_base: acc.api_base ?? '' }),
          };
          if (isClear) {
            base.clear_key = true;
          } else if (typedKey) {
            base.api_key = typedKey;
          }
          return base;
        });

      const payload = {
        enabled: cfg.enabled,
        proxy: (cfg.proxy || '').trim(),
        search_order: cfg.search_order,
        fetch_order: cfg.fetch_order,
        map_order: cfg.map_order,
        allow_firecrawl_fallback: cfg.allow_firecrawl_fallback,
        tavily: {
          enabled: cfg.tavily.enabled,
          search_depth: cfg.tavily.search_depth || 'basic',
          accounts: serializeAccounts('tavily'),
        },
        tinyfish: {
          enabled: cfg.tinyfish.enabled,
          accounts: serializeAccounts('tinyfish'),
        },
        firecrawl: {
          enabled: cfg.firecrawl.enabled,
          accounts: serializeAccounts('firecrawl'),
        },
      };
      const saveArgs: { config: typeof payload; revision?: string } = { config: payload };
      if (cfg.revision) {
        saveArgs.revision = cfg.revision;
      }
      savePromise = (
        getBridgeClient().call('web_search.save_config', saveArgs) as Promise<unknown>
      ).then((raw) => {
        const saved = raw as WebSearchConfig;
        getWebSearchStore().acceptView(saved);
        return saved;
      });
      inflightSave = savePromise;
      const saved = await savePromise;
      if (!mountedGuard.active) return;
      applyLoadedConfig(saved);
      setNotice('已保存，新会话将立即使用更新后的搜索配置。');
    } catch (e) {
      if (!mountedGuard.active) return;
      setError(formatError(e));
      if (isRevisionConflictError(e)) {
        setConflictStale(true);
      }
    } finally {
      if (savePromise && inflightSave === savePromise) {
        inflightSave = null;
      }
      if (mountedGuard.active) {
        setOperation(null);
      }
    }
  }

  async function runTest(provider: string, accountId?: string, mode?: 'search' | 'fetch' | 'map') {
    if (testing || busy || inflightSave) return;
    const tag = accountId ? `${provider}:${accountId}` : `${provider}:${mode || ''}`;
    setTesting(tag);
    setError('');
    setTestResult(null);
    try {
      const res = await getBridgeClient().call('web_search.test_provider', {
        provider,
        ...(accountId ? { account_id: accountId } : {}),
        ...(mode ? { mode } : {}),
      }) as unknown as WebSearchTestResult;
      if (!mountedGuard.active) return;
      setTestResult(res);
      const refreshed = await getBridgeClient().call('web_search.get_config', {}) as unknown as WebSearchConfig;
      getWebSearchStore().acceptView(refreshed);
      if (!mountedGuard.active) return;
      setCfg((prev) => {
        if (!prev) return refreshed;
        const mergeProvider = (p: ProviderKey) => {
          const freshById = new Map((refreshed[p].accounts || []).map((a) => [a.id, a]));
          return {
            ...prev[p],
            active_count: refreshed[p].active_count,
            accounts: (prev[p].accounts || []).map((acc) => {
              const f = freshById.get(acc.id);
              return f ? { ...acc, cooldown_reason: f.cooldown_reason, cooldown_remaining_s: f.cooldown_remaining_s } : acc;
            }),
          };
        };
        return {
          ...prev,
          tavily: mergeProvider('tavily'),
          tinyfish: mergeProvider('tinyfish'),
          firecrawl: mergeProvider('firecrawl'),
        };
      });
    } catch (e) {
      if (mountedGuard.active) setError(formatError(e));
    } finally {
      if (mountedGuard.active) setTesting('');
    }
  }

  const renderBox = (key: string | undefined, extraClass: string, content: import('react').ReactNode) => (
    embedded
      ? <div key={key} className={`nova-settings-card p-4 sm:p-5 ${extraClass}`}>{content}</div>
      : <Card key={key} elevation="flat" padding="md" className={extraClass}>{content}</Card>
  );

  return (
    <section data-settings-card="st-card-web-search" className={embedded ? 'space-y-6' : 'scroll-mt-4 space-y-3 border-t border-hairline pt-6 first:border-t-0 first:pt-0'}>
      {!embedded && (
        <div className="flex items-center justify-between gap-3">
          <div>
            <h2 className="font-display text-[18px] leading-6 text-ink">联网搜索与抓取</h2>
            <p className="mt-1 text-[13px] text-ink-faint">
              配置联网搜索与网页抓取服务，支持多账号轮换与故障自动切换。
            </p>
          </div>
          {cfg && (
            <label className="inline-flex cursor-pointer items-center gap-2 text-[13px] text-ink">
              <input
                type="checkbox"
                checked={cfg.enabled}
                disabled={busy}
                onChange={(e) => { if (!busy) setCfg({ ...cfg, enabled: e.target.checked }); }}
              />
              启用工具
            </label>
          )}
        </div>
      )}

      {!cfg && !error && (
        <Notice tone="info">
          {saving ? '正在保存联网搜索配置，请稍候…' : '正在读取联网搜索配置…'}
        </Notice>
      )}

      {cfg && (
        <>
          <div data-settings-subtopic="proxy-and-toggle">
            {embedded && (
              <div className="nova-settings-topic-head">
                <h3 className="nova-settings-topic-title">总开关与网络代理</h3>
                <label className="inline-flex shrink-0 cursor-pointer items-center gap-2 text-[13px] font-medium text-ink">
                  <input
                    type="checkbox"
                    checked={cfg.enabled}
                    disabled={busy}
                    onChange={(e) => { if (!busy) setCfg({ ...cfg, enabled: e.target.checked }); }}
                  />
                  启用联网搜索
                </label>
              </div>
            )}
            {renderBox(
              undefined,
              'space-y-2.5',
              <div className="grid gap-4 sm:grid-cols-2">
                <label className="space-y-1.5 text-[12px] text-ink-muted">
                  <span className="font-medium text-ink">网络代理</span>
                  <input
                    type="text"
                    aria-label="联网搜索代理"
                    value={cfg.proxy || ''}
                    disabled={busy}
                    onChange={(e) => { if (!busy) setCfg({ ...cfg, proxy: e.target.value }); }}
                    placeholder="留空自动跟随系统代理；填 direct 强制直连"
                    className="w-full rounded-[var(--r-sm)] border border-hairline bg-canvas px-2.5 py-1.5 text-[12px] text-ink disabled:cursor-not-allowed disabled:opacity-60"
                  />
                  <span className="block text-[11px] text-ink-faint">
                    支持 http / https / socks5 地址，留空则自动使用系统代理。
                  </span>
                </label>
                <div className="space-y-1.5 text-[12px] text-ink-muted">
                  <span className="font-medium text-ink">基础连通测试</span>
                  <div className="flex flex-wrap items-center gap-2 pt-0.5">
                    <Button
                      size="sm"
                      variant="secondary"
                      loading={testing === 'direct_http:fetch'}
                      disabled={!!testing || busy || isDirty}
                      onClick={() => void runTest('direct_http', undefined, 'fetch')}
                    >
                      测试直连抓取
                    </Button>
                    <Button
                      size="sm"
                      variant="secondary"
                      loading={testing === 'ddg:search'}
                      disabled={!!testing || busy || isDirty}
                      onClick={() => void runTest('ddg', undefined, 'search')}
                    >
                      测试 DuckDuckGo
                    </Button>
                  </div>
                  <span className="block text-[11px] text-ink-faint">
                    {isDirty ? '存在未保存修改，请先点击底部保存再运行测试。' : '使用当前已保存的代理和账号配置发起测试。'}
                  </span>
                </div>
              </div>,
            )}
          </div>

          <div data-settings-subtopic="search-providers">
            {embedded && (
              <div className="nova-settings-topic-head">
                <h3 className="nova-settings-topic-title">搜索引擎账号</h3>
              </div>
            )}
            <div className="space-y-3">
              {(['tavily', 'tinyfish', 'firecrawl'] as ProviderKey[]).map((provider) => {
                const meta = PROVIDER_META[provider];
                const section = cfg[provider];
                const accounts = section.accounts || [];
                return renderBox(
                  provider,
                  'space-y-3',
                  <>
                    <div className="flex flex-wrap items-start justify-between gap-2.5">
                      <div>
                        <div className="flex flex-wrap items-center gap-2">
                          <strong className="text-[14px] text-ink">{meta.title}</strong>
                          <Badge tone={section.configured_count > 0 ? 'success' : 'neutral'}>
                            {section.configured_count > 0
                              ? `${section.active_count}/${section.configured_count} 可用`
                              : '未配 Key'}
                          </Badge>
                        </div>
                        <p className="mt-0.5 text-[12px] text-ink-faint">{meta.subtitle}</p>
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        <label className="inline-flex items-center gap-1.5 text-[12px] text-ink-muted">
                          <input
                            type="checkbox"
                            checked={section.enabled}
                            disabled={busy}
                            onChange={(e) => { if (!busy) setCfg({ ...cfg, [provider]: { ...section, enabled: e.target.checked } }); }}
                          />
                          启用
                        </label>
                        {provider === 'tavily' && (
                          <label className="inline-flex items-center gap-1.5 text-[12px] text-ink-muted">
                            <span>深度</span>
                            <select
                              aria-label="Tavily 搜索深度"
                              value={section.search_depth || 'basic'}
                              disabled={busy}
                              onChange={(e) => {
                                if (!busy) {
                                  setCfg({
                                    ...cfg,
                                    tavily: { ...section, search_depth: e.target.value as 'basic' | 'advanced' },
                                  });
                                }
                              }}
                              className="rounded-[var(--r-sm)] border border-hairline bg-canvas px-1.5 py-0.5 text-[12px] text-ink disabled:cursor-not-allowed disabled:opacity-60"
                            >
                              <option value="basic">basic</option>
                              <option value="advanced">advanced</option>
                            </select>
                          </label>
                        )}
                        {provider === 'firecrawl' && (
                          <label className="inline-flex items-center gap-1.5 text-[12px] text-ink-muted">
                            <input
                              type="checkbox"
                              checked={cfg.allow_firecrawl_fallback}
                              disabled={busy}
                              onChange={(e) => { if (!busy) setCfg({ ...cfg, allow_firecrawl_fallback: e.target.checked }); }}
                            />
                            失败自动兜底
                          </label>
                        )}
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={busy || accounts.length >= 16}
                          onClick={() => addAccount(provider)}
                        >
                          + 添加账号
                        </Button>
                        <Button
                          size="sm"
                          variant="secondary"
                          loading={testing === `${provider}:${meta.testMode}`}
                          disabled={!!testing || busy || isDirty}
                          onClick={() => void runTest(provider, undefined, meta.testMode)}
                        >
                          {meta.testLabel}
                        </Button>
                      </div>
                    </div>

                    {accounts.length === 0 ? (
                      <p className="text-[12px] text-ink-faint">暂无账号，点击右上角「+ 添加账号」。</p>
                    ) : (
                      <div className="space-y-2.5">
                        {accounts.map((acc) => {
                          const dKey = draftId(provider, acc.id);
                          const isEnvKey = acc.key_source === 'env';
                          const markedClear = Boolean(pendingClearKeys[dKey]);
                          const hasUnsavedKey = !!(draftKeys[dKey] || '').trim();
                          return (
                            <div
                              key={acc.id}
                              className="space-y-2.5 rounded-[10px] border border-hairline bg-well/45 p-3"
                            >
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <div className="flex flex-wrap items-center gap-2">
                                  <input
                                    type="text"
                                    value={acc.label}
                                    disabled={busy}
                                    onChange={(e) =>
                                      updateProviderAccounts(provider, (list) =>
                                        list.map((item) => item.id === acc.id ? { ...item, label: e.target.value } : item),
                                      )
                                    }
                                    placeholder="账号名称"
                                    className="w-36 rounded-[var(--r-sm)] border border-hairline bg-canvas px-2 py-1 text-[12px] text-ink disabled:cursor-not-allowed disabled:opacity-60"
                                  />
                                  <Badge tone={markedClear ? 'warning' : acc.has_key ? 'success' : 'neutral'}>
                                    {markedClear ? '待清除 Key' : acc.has_key ? acc.key_masked : '未配 Key'}
                                  </Badge>
                                  {isEnvKey && (
                                    <Badge tone="neutral">环境变量</Badge>
                                  )}
                                  {acc.endpoint_invalid && (
                                    <Badge tone="warning">地址无效</Badge>
                                  )}
                                  {acc.cooldown_reason && (
                                    <Badge tone="warning">
                                      冷却中: {acc.cooldown_reason} ({acc.cooldown_remaining_s}s)
                                    </Badge>
                                  )}
                                </div>
                                <div className="flex items-center gap-1.5">
                                  <label className="inline-flex items-center gap-1 text-[12px] text-ink-muted">
                                    <input
                                      type="checkbox"
                                      checked={acc.enabled}
                                      disabled={busy}
                                      onChange={(e) =>
                                        updateProviderAccounts(provider, (list) =>
                                          list.map((item) => item.id === acc.id ? { ...item, enabled: e.target.checked } : item),
                                        )
                                      }
                                    />
                                    启用
                                  </label>
                                  <Button
                                    size="sm"
                                    variant="secondary"
                                    loading={testing === dKey}
                                    disabled={!!testing || busy || !acc.has_key || hasUnsavedKey || isDirty}
                                    onClick={() => void runTest(provider, acc.id, meta.testMode)}
                                  >
                                    测试
                                  </Button>
                                  {acc.has_key && !isEnvKey && (
                                    <Button
                                      size="sm"
                                      variant="ghost"
                                      disabled={busy}
                                      onClick={() => {
                                        if (!busy) {
                                          setPendingClearKeys((prev) => ({ ...prev, [dKey]: !prev[dKey] }));
                                        }
                                      }}
                                    >
                                      {markedClear ? '撤销' : '清 Key'}
                                    </Button>
                                  )}
                                  {accounts.length > 1 && (
                                    <Button
                                      size="sm"
                                      variant="ghost"
                                      disabled={busy}
                                      onClick={() => removeAccount(provider, acc.id)}
                                    >
                                      删除
                                    </Button>
                                  )}
                                </div>
                              </div>

                              <div className={`grid gap-2.5 ${provider === 'tinyfish' ? 'sm:grid-cols-3' : 'sm:grid-cols-2'}`}>
                                {provider !== 'tinyfish' ? (
                                  <label className="space-y-1 text-[11.5px] text-ink-muted">
                                    <span>API 地址（可选）</span>
                                    <input
                                      type="text"
                                      value={acc.api_base || ''}
                                      disabled={busy}
                                      onChange={(e) =>
                                        updateProviderAccounts(provider, (list) =>
                                          list.map((item) => item.id === acc.id ? { ...item, api_base: e.target.value } : item),
                                        )
                                      }
                                      placeholder={meta.defaultBase}
                                      className="w-full rounded-[var(--r-sm)] border border-hairline bg-canvas px-2.5 py-1.5 text-[12px] text-ink disabled:cursor-not-allowed disabled:opacity-60"
                                    />
                                  </label>
                                ) : (
                                  <>
                                    <label className="space-y-1 text-[11.5px] text-ink-muted">
                                      <span>Search URL（可选）</span>
                                      <input
                                        type="text"
                                        value={acc.search_url || ''}
                                        disabled={busy}
                                        onChange={(e) =>
                                          updateProviderAccounts(provider, (list) =>
                                            list.map((item) => item.id === acc.id ? { ...item, search_url: e.target.value } : item),
                                          )
                                        }
                                        placeholder={meta.defaultSearchUrl}
                                        className="w-full rounded-[var(--r-sm)] border border-hairline bg-canvas px-2.5 py-1.5 text-[12px] text-ink disabled:cursor-not-allowed disabled:opacity-60"
                                      />
                                    </label>
                                    <label className="space-y-1 text-[11.5px] text-ink-muted">
                                      <span>Fetch URL（可选）</span>
                                      <input
                                        type="text"
                                        value={acc.fetch_url || ''}
                                        disabled={busy}
                                        onChange={(e) =>
                                          updateProviderAccounts(provider, (list) =>
                                            list.map((item) => item.id === acc.id ? { ...item, fetch_url: e.target.value } : item),
                                          )
                                        }
                                        placeholder={meta.defaultFetchUrl}
                                        className="w-full rounded-[var(--r-sm)] border border-hairline bg-canvas px-2.5 py-1.5 text-[12px] text-ink disabled:cursor-not-allowed disabled:opacity-60"
                                      />
                                    </label>
                                  </>
                                )}
                                <label className="space-y-1 text-[11.5px] text-ink-muted">
                                  <span>{meta.keyLabel}</span>
                                  <input
                                    type="password"
                                    value={draftKeys[dKey] || ''}
                                    disabled={busy}
                                    onChange={(e) => {
                                      if (busy) return;
                                      const val = e.target.value;
                                      setDraftKeys((prev) => ({ ...prev, [dKey]: val }));
                                      if (val.trim()) {
                                        setPendingClearKeys((prev) => ({ ...prev, [dKey]: false }));
                                      }
                                    }}
                                    placeholder={
                                      isEnvKey
                                        ? '环境变量生效中，输入可覆盖'
                                        : acc.has_key
                                          ? '已保存，留空不修改'
                                          : `输入 ${meta.keyLabel}`
                                    }
                                    className="w-full rounded-[var(--r-sm)] border border-hairline bg-canvas px-2.5 py-1.5 text-[12px] text-ink disabled:cursor-not-allowed disabled:opacity-60"
                                  />
                                </label>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </>,
                );
              })}
            </div>
          </div>

          <div data-settings-subtopic="search-order">
            {embedded && (
              <div className="nova-settings-topic-head">
                <h3 className="nova-settings-topic-title">调用顺序与保存</h3>
              </div>
            )}
            {renderBox(
              undefined,
              'space-y-3',
              <>
                <div className="space-y-2 text-[12px] text-ink-muted">
                  {([
                    ['search_order', '搜索顺序'],
                    ['fetch_order', '抓取顺序'],
                    ['map_order', '站点地图'],
                  ] as [OrderKey, string][]).map(([orderKey, label]) => (
                    <div key={orderKey} className="flex flex-wrap items-center gap-1.5">
                      <span className="w-20 shrink-0 text-ink-faint">{label}</span>
                      {cfg[orderKey].map((item, idx) => (
                        <span
                          key={item}
                          className="inline-flex items-center gap-1 rounded-[var(--r-sm)] border border-hairline bg-well/55 px-2 py-0.5 font-mono text-[11px] text-ink"
                        >
                          <span>{item}</span>
                          {idx > 0 && (
                            <button
                              type="button"
                              aria-label={`${label}前移 ${item}`}
                              disabled={busy}
                              onClick={() => moveOrder(orderKey, idx, -1)}
                              className="text-ink-faint hover:text-ink disabled:cursor-not-allowed disabled:opacity-40"
                            >
                              ←
                            </button>
                          )}
                          {idx < cfg[orderKey].length - 1 && (
                            <button
                              type="button"
                              aria-label={`${label}后移 ${item}`}
                              disabled={busy}
                              onClick={() => moveOrder(orderKey, idx, 1)}
                              className="text-ink-faint hover:text-ink disabled:cursor-not-allowed disabled:opacity-40"
                            >
                              →
                            </button>
                          )}
                        </span>
                      ))}
                    </div>
                  ))}
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-hairline/70 pt-3">
                  <span className="text-[11.5px] text-ink-faint">
                    {saving ? '正在保存配置…' : reloading ? '正在重新加载配置…' : isDirty ? '有未保存的更改' : '配置已保存'}
                  </span>
                  <Button variant="primary" size="md" loading={saving} disabled={!!testing || busy} onClick={() => void save()}>
                    保存搜索配置
                  </Button>
                </div>
              </>,
            )}
          </div>
        </>
      )}

      {notice && <Notice tone="success" role="status">{notice}</Notice>}
      {testResult && (
        <Notice tone={testResult.ok ? 'success' : 'warning'} role="status">
          {testResult.provider}
          {testResult.account_used ? ` [${testResult.account_used}]` : ''}
          （{testResult.mode}）：{testResult.ok
            ? `连通正常，耗时 ${testResult.elapsed_ms} ms，返回 ${testResult.mode === 'fetch' ? `${testResult.chars ?? 0} 字符` : `${testResult.count ?? 0} 条结果`}`
            : `失败（${testResult.elapsed_ms} ms）：${testResult.error || '未知错误'}`}
        </Notice>
      )}
      {(error || reloading) && (
        <Notice tone={reloading ? 'info' : 'danger'} role={reloading ? 'status' : 'alert'}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span>{reloading ? '正在读取最新配置…' : error}</span>
            {conflictStale && (
              <Button size="sm" variant="secondary" disabled={busy} onClick={() => void reloadFromServer()}>
                重新加载最新配置
              </Button>
            )}
          </div>
        </Notice>
      )}
    </section>
  );
}
