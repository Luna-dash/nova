import { useEffect, useRef, useState } from 'react';
import type {
  ApprovalMode,
  BrowserBridgeStatus,
  FileScope,
  RuntimeOptions,
  SubagentBaseRole,
  SubagentMode,
  SubagentScenario,
  SubagentScenariosState,
} from '../../api';
import { formatCapacity, parseCapacity } from '../models/modelManagerLogic';
import { getBridgeClient, isDesktopHost, pickDirectory, useDomainStore } from '../../bridge';
import { getModelsStore, getRuntimeStore, getSubagentScenariosStore } from '../../bridge/stores';
import { ExtensionsSection } from './ExtensionsSection';
import {
  Badge,
  Button,
  Checkbox,
  FolderOpen,
  ICON_STROKE_WIDTH,
  Input,
  Notice,
  Pencil,
  Plus,
  RefreshCw,
  SegmentedControl,
  ShieldCheck,
  Switch,
  Textarea,
  Trash2,
  Wrench,
  X,
} from '../ui';

type ToolResultView = 'off' | 'compact' | 'table';
type CapabilityKey = 'enable_file_writes' | 'enable_code_run' | 'enable_web' | 'enable_gui' | 'subagent_host_execute' | 'auto_project_rules' | 'enable_automation' | 'enable_workbench' | 'enable_projects' | 'enable_skills' | 'enable_codegraph_plugin';

const CAPABILITY_ITEMS: readonly { key: CapabilityKey; label: string; note: string }[] = [
  { key: 'enable_file_writes', label: '文件编辑 (file_write / file_patch)', note: '允许修改代码和文档，并保留历史回滚点' },
  { key: 'enable_code_run', label: '本地命令与脚本 (code_run)', note: '允许运行 Python 或 PowerShell 命令' },
  { key: 'subagent_host_execute', label: '子代理执行命令', note: '开启「本地命令」后，子代理也可运行脚本' },
  { key: 'auto_project_rules', label: '自动读取项目约定 (NOVA.md / AGENTS.md)', note: '打开项目时自动读取根目录规则文件' },
  { key: 'enable_web', label: '浏览器桥接', note: '通过浏览器扩展读取或操作已登录网页' },
  { key: 'enable_gui', label: '窗口截图与文字识别', note: '截取桌面窗口画面并识别其中文字' },
  { key: 'enable_automation', label: '定时任务与监控', note: '在侧栏显示自动化入口并支持定时执行' },
  { key: 'enable_workbench', label: '协作工作台', note: '在侧栏显示双助手协作台入口' },
  { key: 'enable_projects', label: '项目管理', note: '在侧栏绑定工作区并记录项目进度' },
  { key: 'enable_skills', label: '技能包按需加载 (Skills)', note: '发现工作区或全局技能目录中的 SKILL.md' },
  { key: 'enable_codegraph_plugin', label: '代码图导航扩展 (CodeGraph)', note: '仅对中大型代码仓库提供手动初始化入口，初始化后自动跟进同步，小项目不开放' },
];

const SUBAGENT_MODE_NOTES: Record<SubagentMode, string> = {
  off: '仅单线执行，不自动委派子代理',
  auto: '按需要自动拆分任务交给子代理并行处理（推荐）',
};

const EMPTY_SCENARIO_DRAFT: SubagentScenario = {
  id: '',
  name: '',
  base: 'research',
  enabled: true,
  when: '',
  prompt: '',
  model: null,
};

const APPROVAL_NOTES: Record<ApprovalMode, string> = {
  trusted: '常规读写直接放行，仅删除、强推等高危操作需要确认（推荐）',
  auto: '所有操作直接执行，不再弹窗确认',
};

const FILE_SCOPE_NOTES: Record<FileScope, string> = {
  workspace: '仅允许访问当前工作区，外部路径需临时确认',
  trusted_paths: '可直接读写当前工作区及下方信任目录',
  full: '允许读写本机任意非系统保护目录',
};

const DEFAULT_CONTEXT_TRIGGER = 80_000;
const GLOBAL_TRIGGER_PRESETS: readonly { value: string; label: string }[] = [
  { value: '48K', label: '48K · 紧凑' },
  { value: '80K', label: '80K (默认)' },
  { value: '120K', label: '120K · 长文' },
  { value: '160K', label: '160K · 超长' },
];

export function RuntimeSettings({ embedded = false }: { embedded?: boolean } = {}) {
  const client = getBridgeClient();
  const runtimeStore = getRuntimeStore();
  const modelsStore = getModelsStore();
  const scenariosStore = getSubagentScenariosStore();
  const runtimeSnap = useDomainStore(runtimeStore);
  const modelsSnap = useDomainStore(modelsStore);
  const scenariosSnap = useDomainStore(scenariosStore);
  const runtime = (runtimeSnap.view?.options as RuntimeOptions | undefined) ?? null;
  const modelsView = modelsSnap.view;
  const modelProfiles = modelsView?.profiles ?? [];
  const [browserStatus, setBrowserStatus] = useState<BrowserBridgeStatus | null>(null);
  const [bridgeCopyTip, setBridgeCopyTip] = useState('');
  const scenariosState = scenariosSnap.view;
  const [scenariosLoadError, setScenariosLoadError] = useState('');
  const [editingScenario, setEditingScenario] = useState<{
    originalId: string | null;
    initial: SubagentScenario;
    draft: SubagentScenario;
  } | null>(null);
  const [scenarioFormError, setScenarioFormError] = useState('');
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [newTrustedPath, setNewTrustedPath] = useState('');
  const [contextTriggerText, setContextTriggerText] = useState('80K');
  const [toolView, setToolView] = useState<ToolResultView>('compact');
  const [plugins, setPlugins] = useState<string[]>([]);
  const [pluginsConfigured, setPluginsConfigured] = useState(false);
  const [maxSteps, setMaxSteps] = useState('180');
  const [runTimeout, setRunTimeout] = useState('0');
  const [execDirty, setExecDirty] = useState(false);
  const lastExecSigRef = useRef('');
  const mountedRef = useRef(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  useEffect(() => {
    const exec = runtimeSnap.view?.execution_settings;
    if (!exec) return;
    const legacyProf = exec.context_profile;
    const effectiveTrigger =
      typeof exec.context_trigger === 'number' && exec.context_trigger > 0
        ? exec.context_trigger
        : legacyProf === 'compact'
          ? 48_000
          : legacyProf === 'extended'
            ? 96_000
            : DEFAULT_CONTEXT_TRIGGER;
    const sig = JSON.stringify({
      rev: runtimeSnap.view?.settings_revision ?? '',
      context_trigger: effectiveTrigger,
      tool_result_view: exec.tool_result_view ?? 'compact',
      context_plugins: exec.context_plugins ?? null,
      max_steps: exec.max_steps ?? 180,
      run_timeout: exec.run_timeout ?? 0,
    });
    if (execDirty && lastExecSigRef.current !== '') return;
    if (sig === lastExecSigRef.current) return;
    lastExecSigRef.current = sig;
    setContextTriggerText(formatCapacity(effectiveTrigger) || '80K');
    setToolView((exec.tool_result_view as ToolResultView) || 'compact');
    const hasPlugins = Array.isArray(exec.context_plugins);
    setPlugins(hasPlugins ? exec.context_plugins!.map(String) : []);
    setPluginsConfigured(hasPlugins);
    setMaxSteps(String(exec.max_steps ?? 180));
    setRunTimeout(String(exec.run_timeout ?? 0));
  }, [runtimeSnap.view?.settings_revision, runtimeSnap.view?.execution_settings, execDirty]);

  useEffect(() => {
    if (runtimeSnap.error) setError(runtimeSnap.error.message);
  }, [runtimeSnap.error]);

  useEffect(() => {
    if (scenariosSnap.error) setScenariosLoadError(scenariosSnap.error.message);
  }, [scenariosSnap.error]);

  async function loadAll() {
    setError('');
    setScenariosLoadError('');
    try {
      const [, , scResult, brStatus] = await Promise.all([
        runtimeStore.refresh({ background: false }),
        modelsStore.refresh({ background: false }),
        scenariosStore.refresh({ background: false }).then(
          (value) => ({ ok: true as const, value }),
          (err) => ({ ok: false as const, err: String(err) }),
        ),
        client.call('web_search.browser_bridge_status', {}).catch(() => null),
      ]);
      if (!mountedRef.current) return;
      setBrowserStatus(brStatus as BrowserBridgeStatus | null);
      if (!scResult.ok) {
        setScenariosLoadError(scResult.err);
      }
    } catch (e) {
      if (!mountedRef.current) return;
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  useEffect(() => {
    void loadAll();
  }, []);

  async function copyExtensionDir() {
    if (!browserStatus?.extension_dir) return;
    try {
      await navigator.clipboard.writeText(browserStatus.extension_dir);
      setBridgeCopyTip('已复制扩展目录路径');
      setTimeout(() => { if (mountedRef.current) setBridgeCopyTip(''); }, 2500);
    } catch {
      setBridgeCopyTip('复制失败，请手动选中下方路径');
    }
  }

  async function copyPairingToken() {
    try {
      const res = await client.call('web_search.browser_bridge_pairing_token', {});
      await navigator.clipboard.writeText(res.token);
      setBridgeCopyTip(`已复制配对令牌（端口 ${res.port}），请在 NOVA WebLink 扩展弹窗粘贴保存`);
      void client.call('web_search.browser_bridge_status', {}).then(s => {
        if (mountedRef.current) setBrowserStatus(s as BrowserBridgeStatus);
      }).catch(() => {});
      setTimeout(() => { if (mountedRef.current) setBridgeCopyTip(''); }, 4000);
    } catch (e) {
      setBridgeCopyTip(`获取/复制令牌失败：${e instanceof Error ? e.message : String(e)}`);
    }
  }

  async function patchRuntime(options: Partial<RuntimeOptions>, okMessage: string) {
    if (!runtime || busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const saved = await client.call('runtime.update_options', { options: options as Record<string, unknown> });
      runtimeStore.acceptView(saved);
      setNotice(okMessage);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function addTrustedPath(rawPath?: string) {
    if (!runtime || busy) return;
    const target = (rawPath ?? newTrustedPath).trim();
    if (!target) return;
    const next = Array.from(new Set([...runtime.trusted_paths, target]));
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const saved = await client.call('runtime.update_options', { options: { trusted_paths: next } });
      runtimeStore.acceptView(saved);
      setNewTrustedPath('');
      setNotice('已添加信任目录。');
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function pickTrustedFolder() {
    if (!isDesktopHost()) return;
    try {
      const picked = await pickDirectory();
      if (picked) await addTrustedPath(picked);
    } catch (e) {
      setError(String(e));
    }
  }

  async function removeTrustedPath(path: string) {
    if (!runtime || busy) return;
    const next = runtime.trusted_paths.filter((item) => item !== path);
    await patchRuntime({ trusted_paths: next }, '已移除信任目录。');
  }

  const configuredModelIds = new Set(modelProfiles.map((p) => p.id));
  const missingScenarioModels = (scenariosState?.scenarios ?? []).filter(
    (s) => Boolean(s.model) && configuredModelIds.size > 0 && !configuredModelIds.has(s.model!),
  );
  const defaultModelMissing = Boolean(
    runtime?.default_subagent_model
    && configuredModelIds.size > 0
    && !configuredModelIds.has(runtime.default_subagent_model),
  );

  function isDraftDirty() {
    if (!editingScenario) return false;
    return JSON.stringify(editingScenario.draft) !== JSON.stringify(editingScenario.initial);
  }

  function confirmDiscardDraft(): boolean {
    if (!isDraftDirty()) return true;
    return typeof window === 'undefined' || window.confirm('当前场景编辑有未保存内容，确定放弃吗？');
  }

  function openScenarioEditor(target: SubagentScenario | null) {
    if (!confirmDiscardDraft()) return;
    setScenarioFormError('');
    setConfirmDeleteId(null);
    const initial = target ? { ...target } : { ...EMPTY_SCENARIO_DRAFT };
    setEditingScenario({
      originalId: target ? target.id : null,
      initial,
      draft: { ...initial },
    });
  }

  async function persistScenarios(
    next: SubagentScenario[],
    okMessage: string,
    options?: { inlineError?: boolean },
  ) {
    if (busy) return false;
    setBusy(true);
    setError('');
    setScenarioFormError('');
    setNotice('');
    try {
      const saved = await client.call('subagent_scenarios.save', { scenarios: next }) as unknown as SubagentScenariosState;
      scenariosStore.acceptView(saved);
      setNotice(okMessage);
      return true;
    } catch (e) {
      const msg = String(e);
      if (options?.inlineError) setScenarioFormError(msg);
      else setError(msg);
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function resetAllScenarios() {
    if (busy) return;
    if (!confirmDiscardDraft()) return;
    setBusy(true);
    setError('');
    setScenarioFormError('');
    setNotice('');
    try {
      const saved = await client.call('subagent_scenarios.reset', {}) as unknown as SubagentScenariosState;
      scenariosStore.acceptView(saved);
      setEditingScenario(null);
      setConfirmDeleteId(null);
      setNotice('子代理预设场景已恢复为默认配置，会话下一次发送即生效。');
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function submitScenarioDraft() {
    if (!scenariosState || !editingScenario) return;
    setScenarioFormError('');
    const id = editingScenario.draft.id.trim().toLowerCase();
    const name = editingScenario.draft.name.trim();
    const when = editingScenario.draft.when.trim();
    const prompt = editingScenario.draft.prompt.trim();
    const model = editingScenario.draft.model || null;

    if (!/^[a-z0-9][a-z0-9_-]{0,47}$/.test(id)) {
      setScenarioFormError('场景 ID 仅支持 1–48 位小写英文字母、数字、下划线或短横线，且须以字母或数字开头。');
      return;
    }
    if (!name) {
      setScenarioFormError('请填写场景显示名称。');
      return;
    }
    if (!when) {
      setScenarioFormError('请填写主线选用该场景的一句话触发条件。');
      return;
    }
    if (model && configuredModelIds.size > 0 && !configuredModelIds.has(model)) {
      setScenarioFormError(`所选模型「${model}」已不存在，请改选有效模型或切换为「跟随默认子代理模型」。`);
      return;
    }
    const dup = scenariosState.scenarios.some(
      (s) => s.id === id && s.id !== editingScenario.originalId,
    );
    if (dup) {
      setScenarioFormError(`场景 ID「${id}」已存在，请换一个唯一标识。`);
      return;
    }

    const draft: SubagentScenario = {
      ...editingScenario.draft,
      id,
      name,
      when,
      prompt,
      model,
    };
    const next = [...scenariosState.scenarios];
    if (editingScenario.originalId === null) {
      next.push(draft);
    } else {
      const targetIdx = next.findIndex((s) => s.id === editingScenario.originalId);
      if (targetIdx === -1) {
        setScenarioFormError('原场景已被删除，请重新新增。');
        return;
      }
      next[targetIdx] = draft;
    }
    const ok = await persistScenarios(
      next,
      editingScenario.originalId === null
        ? `已新增场景「${draft.name}」。`
        : `已更新场景「${draft.name}」。`,
      { inlineError: true },
    );
    if (ok) setEditingScenario(null);
  }

  function togglePlugin(name: 'json' | 'output', checked: boolean) {
    setExecDirty(true);
    setPluginsConfigured(true);
    setPlugins((prev) => {
      const next = prev.filter((item) => item !== name);
      if (checked) next.push(name);
      return next;
    });
  }

  async function saveContextAndLimits() {
    const rev = runtimeSnap.view?.settings_revision || modelsView?.revision;
    if (!rev || busy) return;
    const stepsRaw = maxSteps.trim();
    const timeoutRaw = runTimeout.trim();
    if (!/^\d+$/.test(stepsRaw)) {
      setError('最大步数必须是 1–500 之间的正整数');
      return;
    }
    const stepsNum = Number(stepsRaw);
    if (!Number.isSafeInteger(stepsNum) || stepsNum < 1 || stepsNum > 500) {
      setError('最大步数必须是 1–500 之间的正整数');
      return;
    }
    if (timeoutRaw === '' || !/^\d+(\.\d+)?$/.test(timeoutRaw)) {
      setError('单轮超时必须是非负数字（0 表示不限时，上限 7200 秒）');
      return;
    }
    const timeoutNum = Number(timeoutRaw);
    if (!Number.isFinite(timeoutNum) || timeoutNum < 0 || timeoutNum > 7200) {
      setError('单轮超时必须是非负数字（0 表示不限时，上限 7200 秒）');
      return;
    }
    const triggerParsed = parseCapacity(contextTriggerText);
    if (triggerParsed === null || (triggerParsed !== undefined && triggerParsed < 4000)) {
      setError('上下文触发水位需留空（默认 80K）或填 >= 4000 的正整数（如 80K / 120K）');
      return;
    }
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const values: Record<string, unknown> = {
        context_trigger: triggerParsed === undefined || triggerParsed === DEFAULT_CONTEXT_TRIGGER ? null : triggerParsed,
        context_profile: null,
        context_offset: null,
        tool_result_view: toolView,
        max_steps: stepsNum,
        run_timeout: timeoutNum,
      };
      if (pluginsConfigured) {
        // Avoid writing context_plugins=[] unless explicitly configured, since empty disables tool_result_view.
        values.context_plugins = plugins.length > 0 ? plugins : null;
      }
      const saved = await client.call('runtime.update_execution_settings', {
        revision: rev,
        values,
      });
      lastExecSigRef.current = '';
      setExecDirty(false);
      runtimeStore.acceptView(saved);
      const savedPlugins = saved.execution_settings?.context_plugins;
      setPluginsConfigured(Array.isArray(savedPlugins));
      setPlugins(Array.isArray(savedPlugins) ? savedPlugins.map(String) : []);
      setNotice('运行参数已保存，空闲会话立即生效。');
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section
      aria-label="运行时工具、权限与上下文优化"
      className={
        embedded
          ? 'space-y-6'
          : 'space-y-5 rounded-[14px] border border-hairline bg-panel p-5 shadow-[var(--shadow-rim-top),var(--shadow-card)]'
      }
    >
      {!embedded && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Wrench size={16} strokeWidth={ICON_STROKE_WIDTH} className="text-accent" />
            <h2 className="text-[14px] font-semibold text-ink">权限放权、运行时能力与上下文优化</h2>
          </div>
          <Badge tone="neutral">即时生效</Badge>
        </div>
      )}

      {error && <Notice tone="danger" role="alert">{error}</Notice>}
      {notice && <Notice tone="info" role="status">{notice}</Notice>}

      {runtime && (
        <div data-settings-subtopic="approval-and-scope">
          {embedded && (
            <div className="nova-settings-topic-head">
              <h3 className="nova-settings-topic-title">审批与目录范围</h3>
            </div>
          )}
          <div className={embedded ? 'nova-settings-card space-y-4 p-4 sm:p-5' : 'space-y-4 rounded-[12px] border border-hairline bg-well/40 p-4'}>
            {!embedded && (
              <div className="flex items-center gap-1.5 text-[13.5px] font-semibold text-ink">
                <ShieldCheck size={15} strokeWidth={ICON_STROKE_WIDTH} className="text-accent" />
                <span>审批与目录范围</span>
              </div>
            )}

            <div className="space-y-1.5">
              <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
                <div className="min-w-0 flex-1">
                  <span className="block text-[13px] font-medium text-ink">新会话默认审批</span>
                  <p className="mt-0.5 text-[11.5px] leading-relaxed text-ink-faint">{APPROVAL_NOTES[runtime.default_approval_mode]}</p>
                </div>
                <div className="shrink-0">
                  <SegmentedControl<ApprovalMode>
                    ariaLabel="新会话默认审批模式"
                    size="sm"
                    disabled={busy}
                    value={runtime.default_approval_mode}
                    onChange={(mode) => void patchRuntime({ default_approval_mode: mode }, '默认审批模式已保存，新建会话生效。')}
                    choices={[
                      { value: 'trusted', label: '护栏放权 (推荐)' },
                      { value: 'auto', label: '完全放权' },
                    ]}
                  />
                </div>
              </div>
            </div>

            <div className="space-y-2.5 border-t border-hairline/70 pt-3.5">
              <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
                <div className="min-w-0 flex-1">
                  <span className="block text-[13px] font-medium text-ink">文件访问范围</span>
                  <p className="mt-0.5 text-[11.5px] leading-relaxed text-ink-faint">{FILE_SCOPE_NOTES[runtime.file_scope]}</p>
                </div>
                <div className="shrink-0">
                  <SegmentedControl<FileScope>
                    ariaLabel="原生文件访问范围"
                    size="sm"
                    disabled={busy}
                    value={runtime.file_scope}
                    onChange={(scope) => void patchRuntime({ file_scope: scope }, '文件访问范围已更新，下一轮对话生效。')}
                    choices={[
                      { value: 'workspace', label: '仅工作区' },
                      { value: 'trusted_paths', label: '工作区 + 信任目录' },
                      { value: 'full', label: '本机全放行' },
                    ]}
                  />
                </div>
              </div>

              {runtime.file_scope === 'trusted_paths' && (
                <div className="space-y-2 pt-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <Input
                      size="sm"
                      value={newTrustedPath}
                      disabled={busy}
                      placeholder="输入目录绝对路径，例如 C:\projects"
                      className="min-w-0 flex-1"
                      onChange={(e) => setNewTrustedPath(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') {
                          e.preventDefault();
                          void addTrustedPath();
                        }
                      }}
                    />
                    <Button type="button" size="sm" variant="secondary" disabled={busy || !newTrustedPath.trim()} onClick={() => void addTrustedPath()}>
                      <Plus size={13} strokeWidth={ICON_STROKE_WIDTH} />添加
                    </Button>
                    {'__TAURI_INTERNALS__' in window && (
                      <Button type="button" size="sm" variant="secondary" disabled={busy} onClick={() => void pickTrustedFolder()}>
                        <FolderOpen size={13} strokeWidth={ICON_STROKE_WIDTH} />选择目录
                      </Button>
                    )}
                  </div>
                  {runtime.trusted_paths.length > 0 ? (
                    <div className="flex flex-wrap gap-1.5">
                      {runtime.trusted_paths.map((item) => (
                        <span
                          key={item}
                          className="inline-flex max-w-full items-center gap-1.5 rounded-full border border-hairline bg-well/60 px-2.5 py-1 text-[11.5px] text-ink-soft"
                        >
                          <FolderOpen size={12} strokeWidth={ICON_STROKE_WIDTH} className="shrink-0 text-accent" />
                          <span className="truncate font-mono">{item}</span>
                          <button
                            type="button"
                            disabled={busy}
                            aria-label={`移除信任目录 ${item}`}
                            onClick={() => void removeTrustedPath(item)}
                            className="rounded-full p-0.5 text-ink-faint hover:bg-hover hover:text-ink"
                          >
                            <X size={11} strokeWidth={ICON_STROKE_WIDTH} />
                          </button>
                        </span>
                      ))}
                    </div>
                  ) : (
                    <p className="text-[11px] text-ink-faint">尚未添加信任目录。</p>
                  )}
                </div>
              )}
            </div>

            <p className="border-t border-hairline/70 pt-2.5 text-[11px] text-ink-faint">
              凭据脱敏、系统配置保护与文件回滚点始终启用。
            </p>
          </div>
        </div>
      )}

      {runtime && (
        <div data-settings-subtopic="subagents">
          {embedded && (
            <div className="nova-settings-topic-head">
              <h3 className="nova-settings-topic-title">子代理与场景</h3>
            </div>
          )}
          <div className={embedded ? 'nova-settings-card space-y-4 p-4 sm:p-5' : 'space-y-4 rounded-[12px] border border-hairline bg-well/40 p-4'}>
            {!embedded && <div className="text-[13.5px] font-semibold text-ink">子代理与分工场景</div>}

            <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
              <div className="min-w-0 flex-1">
                <span className="block text-[13px] font-medium text-ink">自动使用子代理</span>
                <p className="mt-0.5 text-[11.5px] leading-relaxed text-ink-faint">{SUBAGENT_MODE_NOTES[runtime.default_subagent_mode === 'off' ? 'off' : 'auto']}</p>
              </div>
              <div className="shrink-0">
                <SegmentedControl<SubagentMode>
                  ariaLabel="新会话默认子代理模式"
                  size="sm"
                  disabled={busy}
                  value={runtime.default_subagent_mode === 'off' ? 'off' : 'auto'}
                  onChange={(mode) => void patchRuntime({ default_subagent_mode: mode }, '默认子代理设置已保存。')}
                  choices={[
                    { value: 'auto', label: '开启 (默认)' },
                    { value: 'off', label: '关闭' },
                  ]}
                />
              </div>
            </div>

            <div className="flex flex-col gap-2 border-t border-hairline/70 pt-3.5 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
              <div className="min-w-0 flex-1">
                <label htmlFor="default-subagent-model" className="block text-[13px] font-medium text-ink">子代理默认模型</label>
                <span className="mt-0.5 block text-[11.5px] text-ink-faint">未单独指定时使用的模型</span>
              </div>
              <div className="flex flex-wrap items-center gap-2 shrink-0">
                <select
                  id="default-subagent-model"
                  aria-label="全局默认子代理模型"
                  disabled={busy}
                  value={runtime.default_subagent_model ?? ''}
                  onChange={(e) => void patchRuntime(
                    { default_subagent_model: e.target.value || null },
                    e.target.value ? `子代理默认模型已设为 ${e.target.value}。` : '已改为跟随当前主模型。',
                  )}
                  className="min-w-[200px] rounded-[8px] border border-hairline bg-paper px-2.5 py-1.5 text-[12px] text-ink focus:border-selected-ink focus:outline-none"
                >
                  <option value="">跟随当前主模型</option>
                  {defaultModelMissing && runtime.default_subagent_model && (
                    <option value={runtime.default_subagent_model}>
                      {runtime.default_subagent_model}（已删除）
                    </option>
                  )}
                  {modelProfiles.map((p) => (
                    <option key={p.id} value={p.id}>{p.id}{p.model_id ? ` · ${p.model_id}` : ''}</option>
                  ))}
                </select>
                {defaultModelMissing && (
                  <Badge tone="warning">模型已删除，将回退主模型</Badge>
                )}
              </div>
            </div>

            {scenariosLoadError && (
              <Notice tone="danger" role="alert">加载预设场景失败：{scenariosLoadError}</Notice>
            )}

            {scenariosState && (
              <div className="space-y-3 border-t border-hairline/70 pt-3.5">
                {scenariosState.corrupted && (
                  <Notice tone="danger" role="alert">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span>subagent_scenarios.json 读取异常（{scenariosState.error || '格式错误'}），暂以默认展示。</span>
                      <Button type="button" size="sm" variant="secondary" disabled={busy} onClick={() => void resetAllScenarios()}>
                        <RefreshCw size={12} strokeWidth={ICON_STROKE_WIDTH} />恢复默认
                      </Button>
                    </div>
                  </Notice>
                )}
                {missingScenarioModels.length > 0 && (
                  <Notice tone="danger" role="alert">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span>
                        {missingScenarioModels.length} 个场景引用了已删除模型（{missingScenarioModels.map((s) => `${s.name}:${s.model}`).join('、')}）。
                      </span>
                      <Button
                        type="button"
                        size="sm"
                        variant="secondary"
                        disabled={busy}
                        onClick={() => {
                          const cleaned = scenariosState.scenarios.map((s) => (
                            s.model && !configuredModelIds.has(s.model) ? { ...s, model: null } : s
                          ));
                          void persistScenarios(cleaned, '已清理失效模型引用。');
                        }}
                      >
                        清理失效模型
                      </Button>
                    </div>
                  </Notice>
                )}
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="text-[12.5px] font-semibold text-ink-soft">预设分工场景</span>
                      <Badge tone="neutral">
                        已启用 {scenariosState.scenarios.filter((s) => s.enabled).length}/{scenariosState.scenarios.length}
                      </Badge>
                    </div>
                    <p className="mt-0.5 text-[11.5px] text-ink-faint">
                      按任务类型定制常用子代理模板；单会话单独设置的模型优先级更高。
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    {(scenariosState.customized || scenariosState.corrupted) && (
                      <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={() => void resetAllScenarios()}>
                        <RefreshCw size={12} strokeWidth={ICON_STROKE_WIDTH} />恢复默认
                      </Button>
                    )}
                    <Button
                      type="button"
                      size="sm"
                      variant="secondary"
                      disabled={busy || scenariosState.scenarios.length >= (scenariosState.limits?.max_scenarios ?? 12)}
                      onClick={() => openScenarioEditor(null)}
                    >
                      <Plus size={12} strokeWidth={ICON_STROKE_WIDTH} />新增场景
                    </Button>
                  </div>
                </div>

                <div className="space-y-2">
                  {scenariosState.scenarios.map((sc) => {
                    const modelMissing = Boolean(sc.model) && configuredModelIds.size > 0 && !configuredModelIds.has(sc.model!);
                    return (
                    <div
                      key={sc.id}
                      data-scenario-id={sc.id}
                      className="rounded-[10px] border border-hairline bg-well/50 px-3 py-2.5"
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0 flex-1 space-y-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className={`text-[12.5px] font-medium ${sc.enabled ? 'text-ink' : 'text-ink-faint line-through'}`}>
                              {sc.name}
                            </span>
                            <span className="rounded-[5px] border border-hairline bg-paper px-1.5 py-0.5 font-mono text-[10px] text-ink-faint">
                              {sc.id}
                            </span>
                            <Badge tone={sc.base === 'general' ? 'warning' : 'neutral'}>
                              {sc.base === 'general' ? '可执行脚本' : '只读查证'}
                            </Badge>
                            {sc.model && (
                              <Badge tone={modelMissing ? 'warning' : 'neutral'}>
                                {sc.model}{modelMissing ? '（已删除）' : ''}
                              </Badge>
                            )}
                          </div>
                          <p className="text-[11.5px] leading-snug text-ink-soft">{sc.when}</p>
                        </div>
                        <div className="flex shrink-0 items-center gap-1.5">
                          <Switch
                            checked={sc.enabled}
                            disabled={busy}
                            size="sm"
                            aria-label={`启用场景 ${sc.name}`}
                            onCheckedChange={(checked) => {
                              const next = scenariosState.scenarios.map((item) => (
                                item.id === sc.id ? { ...item, enabled: checked } : item
                              ));
                              void persistScenarios(next, checked ? `已启用「${sc.name}」。` : `已停用「${sc.name}」。`);
                            }}
                          />
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            disabled={busy}
                            aria-label={`编辑场景 ${sc.name}`}
                            onClick={() => openScenarioEditor(sc)}
                          >
                            <Pencil size={12} strokeWidth={ICON_STROKE_WIDTH} />
                          </Button>
                          {confirmDeleteId === sc.id ? (
                            <div className="flex items-center gap-1">
                              <Button
                                type="button"
                                size="sm"
                                variant="danger"
                                disabled={busy}
                                onClick={() => {
                                  const next = scenariosState.scenarios.filter((item) => item.id !== sc.id);
                                  void persistScenarios(next, `已删除「${sc.name}」。`).then((ok) => {
                                    if (ok) {
                                      setConfirmDeleteId(null);
                                      if (editingScenario?.originalId === sc.id) setEditingScenario(null);
                                    }
                                  });
                                }}
                              >
                                删除
                              </Button>
                              <Button
                                type="button"
                                size="sm"
                                variant="ghost"
                                disabled={busy}
                                onClick={() => setConfirmDeleteId(null)}
                              >
                                取消
                              </Button>
                            </div>
                          ) : (
                            <Button
                              type="button"
                              size="sm"
                              variant="ghost"
                              disabled={busy}
                              aria-label={`删除场景 ${sc.name}`}
                              onClick={() => setConfirmDeleteId(sc.id)}
                            >
                              <Trash2 size={12} strokeWidth={ICON_STROKE_WIDTH} />
                            </Button>
                          )}
                        </div>
                      </div>
                    </div>
                    );
                  })}
                  {scenariosState.scenarios.length === 0 && (
                    <p className="rounded-[8px] border border-dashed border-hairline py-3 text-center text-[11.5px] text-ink-faint">
                      暂无预设场景，点击右上角「新增场景」添加。
                    </p>
                  )}
                </div>

                {editingScenario && (
                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      void submitScenarioDraft();
                    }}
                    onKeyDown={(e) => {
                      if (e.key === 'Escape' && !busy && confirmDiscardDraft()) {
                        setEditingScenario(null);
                        setScenarioFormError('');
                      }
                    }}
                    className="space-y-2.5 rounded-[10px] border border-selected-ink/40 bg-paper p-3 shadow-[var(--shadow-card)]"
                  >
                    <div className="flex items-center justify-between">
                      <span className="text-[12px] font-medium text-ink">
                        {editingScenario.originalId === null ? '新增场景' : `编辑 · ${editingScenario.originalId}`}
                      </span>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => {
                          if (confirmDiscardDraft()) {
                            setEditingScenario(null);
                            setScenarioFormError('');
                          }
                        }}
                        aria-label="关闭场景编辑"
                        className="rounded p-0.5 text-ink-faint hover:bg-hover hover:text-ink"
                      >
                        <X size={13} strokeWidth={ICON_STROKE_WIDTH} />
                      </button>
                    </div>
                    {scenarioFormError && (
                      <Notice tone="danger" role="alert">{scenarioFormError}</Notice>
                    )}
                    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                      <label className="space-y-1 text-[11.5px] text-ink-faint">
                        <span>场景 ID（英文 / 数字 / _ / -）</span>
                        <Input
                          size="sm"
                          value={editingScenario.draft.id}
                          disabled={busy}
                          maxLength={scenariosState.limits?.max_id_len ?? 48}
                          placeholder="例如 sql_audit"
                          onChange={(e) => setEditingScenario((prev) => (
                            prev ? { ...prev, draft: { ...prev.draft, id: e.target.value } } : null
                          ))}
                        />
                      </label>
                      <label className="space-y-1 text-[11.5px] text-ink-faint">
                        <span>显示名称</span>
                        <Input
                          size="sm"
                          value={editingScenario.draft.name}
                          disabled={busy}
                          maxLength={scenariosState.limits?.max_name_len ?? 40}
                          placeholder="例如 SQL 性能审计"
                          onChange={(e) => setEditingScenario((prev) => (
                            prev ? { ...prev, draft: { ...prev.draft, name: e.target.value } } : null
                          ))}
                        />
                      </label>
                    </div>
                    <div className="flex flex-wrap items-center gap-4">
                      <div className="flex items-center gap-2">
                        <span className="text-[11.5px] text-ink-faint">权限范围：</span>
                        <SegmentedControl<SubagentBaseRole>
                          ariaLabel="场景能力底座"
                          size="sm"
                          disabled={busy}
                          value={editingScenario.draft.base}
                          onChange={(base) => setEditingScenario((prev) => (
                            prev ? { ...prev, draft: { ...prev.draft, base } } : null
                          ))}
                          choices={[
                            { value: 'research', label: '只读查证' },
                            { value: 'general', label: '可执行脚本' },
                          ]}
                        />
                      </div>
                      <label className="flex items-center gap-2 text-[11.5px] text-ink-faint">
                        <span>模型：</span>
                        <select
                          aria-label="场景专属模型"
                          disabled={busy}
                          value={editingScenario.draft.model ?? ''}
                          onChange={(e) => setEditingScenario((prev) => (
                            prev ? { ...prev, draft: { ...prev.draft, model: e.target.value || null } } : null
                          ))}
                          className="rounded-[8px] border border-hairline bg-paper px-2 py-1 text-[11.5px] text-ink focus:border-selected-ink focus:outline-none"
                        >
                          <option value="">跟随默认子代理模型</option>
                          {editingScenario.draft.model
                            && configuredModelIds.size > 0
                            && !configuredModelIds.has(editingScenario.draft.model) && (
                            <option value={editingScenario.draft.model}>
                              {editingScenario.draft.model}（已删除）
                            </option>
                          )}
                          {modelProfiles.map((p) => (
                            <option key={p.id} value={p.id}>{p.id}{p.model_id ? ` · ${p.model_id}` : ''}</option>
                          ))}
                        </select>
                      </label>
                    </div>
                    <label className="block space-y-1 text-[11.5px] text-ink-faint">
                      <span>何时选用（最多 {scenariosState.limits?.max_when_len ?? 160} 字）</span>
                      <Input
                        size="sm"
                        value={editingScenario.draft.when}
                        disabled={busy}
                        maxLength={scenariosState.limits?.max_when_len ?? 160}
                        placeholder="说明遇到哪类任务时自动选用此场景"
                        onChange={(e) => setEditingScenario((prev) => (
                          prev ? { ...prev, draft: { ...prev.draft, when: e.target.value } } : null
                        ))}
                      />
                    </label>
                    <label className="block space-y-1 text-[11.5px] text-ink-faint">
                      <span>执行要求（最多 {scenariosState.limits?.max_prompt_len ?? 2000} 字）</span>
                      <Textarea
                        rows={3}
                        value={editingScenario.draft.prompt}
                        disabled={busy}
                        maxLength={scenariosState.limits?.max_prompt_len ?? 2000}
                        placeholder="填写查证重点与结果汇报格式"
                        onChange={(e) => setEditingScenario((prev) => (
                          prev ? { ...prev, draft: { ...prev.draft, prompt: e.target.value } } : null
                        ))}
                      />
                    </label>
                    <div className="flex justify-end gap-2">
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        disabled={busy}
                        onClick={() => {
                          if (confirmDiscardDraft()) {
                            setEditingScenario(null);
                            setScenarioFormError('');
                          }
                        }}
                      >
                        取消
                      </Button>
                      <Button
                        type="submit"
                        size="sm"
                        variant="primary"
                        loading={busy}
                        disabled={busy || !editingScenario.draft.id.trim() || !editingScenario.draft.name.trim() || !editingScenario.draft.when.trim()}
                      >
                        保存场景
                      </Button>
                    </div>
                  </form>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      {runtime && (
        <div data-settings-subtopic="default-tools">
          {embedded && (
            <div className="nova-settings-topic-head">
              <h3 className="nova-settings-topic-title">默认工具开关</h3>
              <span className="text-[11.5px] text-ink-faint">下一轮对话生效</span>
            </div>
          )}
          <div className={embedded ? 'nova-settings-card p-4 sm:p-5' : 'space-y-2.5'}>
            {!embedded && (
              <div>
                <p className="text-[13.5px] font-semibold text-ink">默认工具与功能模块</p>
                <p className="mt-0.5 text-[11.5px] text-ink-faint">新会话默认启用勾选的功能，下一轮对话生效。</p>
              </div>
            )}
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              {CAPABILITY_ITEMS.map((item) => (
                <div
                  key={item.key}
                  className="rounded-[10px] border border-hairline bg-well/50 px-3 py-2.5"
                >
                  <Checkbox
                    checked={Boolean(runtime[item.key])}
                    disabled={busy}
                    onChange={(checked) => {
                      void patchRuntime({ [item.key]: checked }, '工具开关已保存，下一轮对话生效。')
                        .then(() => {
                          if (item.key === 'enable_web') {
                            void client.call('web_search.browser_bridge_status', {}).then(s => setBrowserStatus(s as BrowserBridgeStatus)).catch(() => {});
                          }
                        });
                    }}
                    label={item.label}
                  />
                  <p className="mt-1 pl-6 text-[11px] leading-snug text-ink-faint">{item.note}</p>
                  {item.key === 'enable_web' && runtime.enable_web && browserStatus && (
                    <div className="mt-2 space-y-1.5 pl-6 text-[11px] text-ink-faint">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge
                          tone={
                            !browserStatus.dependencies_ok ||
                            browserStatus.extension_update_required ||
                            Boolean(browserStatus.last_auth_error)
                              ? 'warning'
                              : browserStatus.connected
                                ? 'success'
                                : 'neutral'
                          }
                        >
                          {!browserStatus.dependencies_ok
                            ? `缺少依赖：${browserStatus.missing_dependencies.join(', ')}`
                            : browserStatus.connected && browserStatus.extension_update_required
                              ? `已连接 · ${browserStatus.tabs_count} 页 · 扩展需刷新（当前 ${browserStatus.extension_version ? `v${browserStatus.extension_version}` : '旧版'} / 需 v${browserStatus.expected_extension_version || '2.2'}）`
                              : browserStatus.connected
                                ? `已连接 · ${browserStatus.tabs_count} 个标签页${browserStatus.extension_version ? ` · v${browserStatus.extension_version}` : ''}`
                                : browserStatus.last_auth_error === 'invalid_pairing_token'
                                  ? `配对令牌不匹配（端口 ${browserStatus.port ?? 18765}）`
                                  : browserStatus.last_auth_error === 'unauthenticated_client'
                                    ? `检测到未认证旧版扩展（端口 ${browserStatus.port ?? 18765}）`
                                    : browserStatus.driver_started
                                      ? `等待扩展连接（端口 ${browserStatus.port ?? 18765}）`
                                      : `就绪（端口 ${browserStatus.port ?? 18765}）`}
                        </Badge>
                        <button
                          type="button"
                          onClick={() => void client.call('web_search.browser_bridge_status', {}).then(s => setBrowserStatus(s as BrowserBridgeStatus)).catch(() => {})}
                          className="text-[11px] text-accent hover:underline"
                        >
                          刷新
                        </button>
                        {browserStatus.extension_dir && (
                          <button
                            type="button"
                            onClick={() => void copyExtensionDir()}
                            className="text-[11px] text-accent hover:underline"
                          >
                            复制扩展路径
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => void copyPairingToken()}
                          className="text-[11px] text-accent hover:underline"
                        >
                          复制配对令牌
                        </button>
                      </div>
                      {browserStatus.extension_update_required && (
                        <p className="text-[11px] text-warning">
                          当前浏览器加载的扩展版本过旧，请打开 chrome://extensions 对 NOVA WebLink 点击刷新。
                        </p>
                      )}
                      {!browserStatus.connected && browserStatus.last_auth_error === 'invalid_pairing_token' && (
                        <p className="text-[11px] text-warning">
                          扩展令牌与本机不匹配：点击上方「复制配对令牌」，再打开浏览器 NOVA WebLink 弹窗粘贴保存。
                        </p>
                      )}
                      {!browserStatus.connected && browserStatus.last_auth_error === 'unauthenticated_client' && (
                        <p className="text-[11px] text-warning">
                          旧版 GA TMWD 扩展不兼容 nova-web-2 协议，请改用下方 NOVA WebLink 扩展目录并完成配对。
                        </p>
                      )}
                      {bridgeCopyTip && (
                        <p className="text-[11px] text-accent">{bridgeCopyTip}</p>
                      )}
                      {!browserStatus.connected && (
                        <p className="text-[10.5px] leading-snug text-ink-faint">
                          首次配对：1) 在 chrome://extensions（开发者模式）加载下方扩展目录；2) 点开扩展弹窗粘贴配对令牌并保存。
                        </p>
                      )}
                      {browserStatus.extension_dir && (
                        <p className="break-all font-mono text-[10.5px] text-ink-faint">
                          扩展目录：{browserStatus.extension_dir}
                        </p>
                      )}
                      {browserStatus.ws_secret_path && (
                        <p className="break-all font-mono text-[10.5px] text-ink-faint">
                          令牌文件：{browserStatus.ws_secret_path}
                        </p>
                      )}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {runtime && (
        <ExtensionsSection embedded={embedded} runtime={runtime} />
      )}

      {modelsView && (
        <div data-settings-subtopic="context-and-budget">
          {embedded && (
            <div className="nova-settings-topic-head">
              <h3 className="nova-settings-topic-title">上下文与运行预算</h3>
              <span className="text-[11.5px] text-ink-faint">调整后需点击底部保存</span>
            </div>
          )}
          <div className={embedded ? 'nova-settings-card space-y-4 p-4 sm:p-5' : 'space-y-3 border-t border-hairline pt-4'}>
            {!embedded && <p className="text-[12px] font-medium text-ink-soft">上下文与运行预算</p>}
            <div className="space-y-2">
              <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
                <div className="min-w-0 flex-1">
                  <label htmlFor="global-context-trigger" className="block text-[13px] font-medium text-ink">
                    全局上下文触发水位
                  </label>
                  <p className="mt-0.5 text-[11.5px] leading-relaxed text-ink-faint">
                    默认 80K 触发整理；单模型卡片或人设可单独扩展，始终受模型窗口 85% 封顶。
                  </p>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  <Input
                    id="global-context-trigger"
                    size="sm"
                    value={contextTriggerText}
                    disabled={busy}
                    placeholder="80K"
                    className="w-[112px] font-mono"
                    onChange={(e) => { setExecDirty(true); setContextTriggerText(e.target.value); }}
                  />
                </div>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {GLOBAL_TRIGGER_PRESETS.map((preset) => {
                  const active = contextTriggerText.trim().toUpperCase() === preset.value;
                  return (
                    <button
                      key={preset.value}
                      type="button"
                      disabled={busy}
                      onClick={() => { setExecDirty(true); setContextTriggerText(preset.value); }}
                      className={`rounded-full border px-2.5 py-0.5 text-[11px] transition-colors ${
                        active
                          ? 'border-selected-ink bg-selected-bg text-selected-ink font-medium'
                          : 'border-hairline bg-paper text-ink-soft hover:bg-hover'
                      }`}
                    >
                      {preset.label}
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="flex flex-col gap-2 border-t border-hairline/70 pt-3.5 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
              <div className="min-w-0 flex-1">
                <span className="block text-[13px] font-medium text-ink">工具输出显示</span>
                <span className="mt-0.5 block text-[11.5px] text-ink-faint">精简过长的工具返回内容以节省上下文</span>
              </div>
              <div className="shrink-0">
                <SegmentedControl<ToolResultView>
                  ariaLabel="工具输出投影模式"
                  size="sm"
                  disabled={busy}
                  value={toolView}
                  onChange={(v) => { setExecDirty(true); setToolView(v); }}
                  choices={[
                    { value: 'compact', label: '紧凑 (推荐)' },
                    { value: 'off', label: '原始' },
                    { value: 'table', label: '表格' },
                  ]}
                />
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-hairline/70 pt-3.5">
              <span className="text-[13px] font-medium text-ink">输出裁剪插件</span>
              <div className="flex flex-wrap items-center gap-4">
                <Checkbox
                  checked={plugins.includes('json')}
                  disabled={busy}
                  onChange={(checked) => togglePlugin('json', checked)}
                  label="JSON 压缩"
                />
                <Checkbox
                  checked={plugins.includes('output')}
                  disabled={busy}
                  onChange={(checked) => togglePlugin('output', checked)}
                  label="长输出裁剪"
                />
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 border-t border-hairline/70 pt-3.5 sm:grid-cols-2">
              <label className="space-y-1 text-[12px] text-ink-faint">
                <span>单轮最大步数</span>
                <Input
                  size="sm"
                  type="number"
                  min={1}
                  max={500}
                  value={maxSteps}
                  disabled={busy}
                  onChange={(e) => { setExecDirty(true); setMaxSteps(e.target.value); }}
                />
              </label>
              <label className="space-y-1 text-[12px] text-ink-faint">
                <span>单轮超时秒数（0 表示不限）</span>
                <Input
                  size="sm"
                  type="number"
                  min={0}
                  max={7200}
                  value={runTimeout}
                  disabled={busy}
                  onChange={(e) => { setExecDirty(true); setRunTimeout(e.target.value); }}
                />
              </label>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-hairline/70 pt-3">
              <span className="text-[11.5px] text-ink-faint">保存后对空闲会话立即生效</span>
              <Button type="button" size="sm" variant="primary" disabled={busy} onClick={() => void saveContextAndLimits()}>
                保存运行参数
              </Button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
