/** Single declarative registry for NOVA frontend navigation, tool pages, settings tabs, and slash commands. */
import { FeaturePluginRegistry, type NovaFeaturePlugin } from '../bridge/featureRegistry';

export type ToolPageKey = 'workbench' | 'memories' | 'personas' | 'usage' | 'capabilities' | 'credentials' | 'cron';
export type SettingsTabId = 'appearance' | 'typography' | 'runtime' | 'storage' | 'web-search' | 'model-sync' | 'remote';

export const BUILTIN_FEATURE_PLUGINS: readonly NovaFeaturePlugin[] = [
  {
    id: 'workbench',
    requiredFeature: 'workbench',
    surfaces: ['desktop', 'remote'],
    navEntry: { icon: 'workbench', label: '协作工作台', order: 10 },
    toolPage: {
      title: '协作工作台',
      subtitle: 'AGENT WORKBENCH',
      description: 'AGY 主导、NOVA 助理。独立于 NOVA 单代理会话；仅手动连接官方 ACP 程序。接入尚未进行真实 AGY 兼容验证，登录和风控风险不因 ACP 消失。',
      disabledNotice: '协作工作台默认关闭，可在设置 → 权限与运行中开启。',
    },
    topics: ['workbench'],
  },
  {
    id: 'cron',
    requiredFeature: 'automation',
    surfaces: ['desktop'],
    navEntry: { icon: 'cron', label: '定时任务', order: 20 },
    toolPage: {
      title: '定时与 Reflect',
      subtitle: 'AUTOMATION & REFLECT',
      description: '持久日程、条件观察与完成反馈。模型只能提议草稿，自动执行由你启用。桌面打开时检查日程；关闭期间不执行，重启后合并错过的触发。任务使用独立会话。提醒模式不调用模型；自动模式按每次步数和时限执行，并非费用硬上限。',
      disabledNotice: '定时任务与文件监控默认关闭，可在设置 → 权限与运行中开启。',
    },
    topics: ['automation'],
  },
  {
    id: 'memories',
    surfaces: ['desktop', 'remote'],
    navEntry: { icon: 'memories', label: '记忆', order: 30 },
    toolPage: {
      title: '记忆',
      subtitle: 'PERSONAL MEMORY',
      description: '管理长期偏好、事实、操作手册与项目记忆。支持跨项目筛选、中文宽松检索、置顶核心规则、复核有效期、归档恢复、改动历史一键撤销与交互式协同整理；正文采用原子 Markdown 存储，变更在下一次模型请求生效。',
    },
    slashCommands: [
      { name: 'memories', title: '个人记忆', description: '打开个人记忆管理页', keywords: ['记忆', 'memory', '偏好', '手册'] },
      { name: 'memory-tidy', title: '协同整理记忆', description: '在当前空闲会话发起交互式长期记忆整理', keywords: ['记忆', '整理', 'memory', 'tidy'], requiresSession: true },
    ],
    topics: ['memory'],
  },
  {
    id: 'personas',
    surfaces: ['desktop', 'remote'],
    navEntry: { icon: 'personas', label: '角色', order: 40 },
    toolPage: {
      title: '角色',
      subtitle: 'PERSONA LIBRARY',
      description: '了解每个角色的职责与来源，为不同任务找到合适的协作方式。本页只读，不会切换当前会话角色或启动子代理。',
    },
  },
  {
    id: 'usage',
    surfaces: ['desktop', 'remote'],
    navEntry: { icon: 'usage', label: '用量', order: 50 },
    toolPage: {
      title: '用量',
      subtitle: 'USAGE INSIGHTS',
      description: '从整体趋势到单次运行，了解模型消耗与缓存表现。仅统计供应商已返回的用量，不估算费用。命中率 = 缓存读取 Token / 已报告缓存的输入 Token，不含缓存写入；未报告处断线。按本地时间分桶，周一为周起点。',
    },
    slashCommands: [
      { name: 'usage', title: '用量统计', description: '打开已有用量页面', keywords: ['统计', '用量', 'token'], requiresSession: true },
    ],
  },
  {
    id: 'capabilities',
    surfaces: ['desktop'],
    navEntry: { icon: 'capabilities', label: '模型', order: 60 },
    toolPage: {
      title: '模型',
      subtitle: 'MODEL SETTINGS',
      description: '按渠道管理模型，直接保存后端原有配置。常用池只精简会话菜单，可随时展开全部。上下文整理与文本、图像、审批用途分别指定；图像用途仅指定路由，不额外提供生图能力。高级参数遵循后端规则。API Key 不回显，留空保留。保存不打断正在运行的请求。',
    },
    topics: ['models', 'model_sync'],
  },
  {
    id: 'credentials',
    surfaces: ['desktop'],
    navEntry: { icon: 'credentials', label: '凭证工具箱', order: 70 },
    toolPage: {
      title: '凭证工具箱',
      subtitle: 'SECURE VAULT',
      description: '按网站或服务保存账号密码与 API 密钥，支持可读服务代号、标签、建议环境变量与输出脱敏控制。模型通过 credential_catalog 检索元数据并在 code_run 中单次注入，不能读取密值。可选记住派生解锁密钥到当前用户的 Windows 凭据管理器，实现桌面与 CLI 自动解锁，并可自由调整自动锁定时间。',
    },
    topics: ['credentials'],
  },
  {
    id: 'discover',
    surfaces: ['desktop'],
    navEntry: { icon: 'discover', label: '发现', order: 80, disabled: true, disabledTitle: '后端暂不支持' },
  },
  {
    id: 'settings-appearance',
    surfaces: ['desktop', 'remote'],
    settingsTab: {
      id: 'appearance',
      label: '外观与布局',
      subtitle: '布局 · 配色 · 质感',
      description: '选择侧栏布局、明暗配色与面板质感',
      icon: 'palette',
      order: 10,
    },
  },
  {
    id: 'settings-typography',
    surfaces: ['desktop', 'remote'],
    settingsTab: {
      id: 'typography',
      label: '字体与排版',
      subtitle: '字号 · 间距 · 字体',
      description: '调整正文字号、行距密度与中英文字体',
      icon: 'type',
      order: 20,
    },
    topics: ['fonts'],
  },
  {
    id: 'settings-runtime',
    surfaces: ['desktop'],
    settingsTab: {
      id: 'runtime',
      label: '权限与运行',
      subtitle: '权限 · 工具 · 预算',
      description: '管理审批方式、目录权限、默认工具与预算',
      icon: 'shield-check',
      order: 30,
    },
    topics: ['runtime', 'subagent_scenarios', 'extensions'],
  },
  {
    id: 'settings-storage',
    surfaces: ['desktop'],
    settingsTab: {
      id: 'storage',
      label: '存储与清理',
      subtitle: '空间 · 瘦身 · 回收站',
      description: '查看存储占用，配置自动瘦身、回收站与数据清理策略',
      icon: 'hard-drive',
      order: 35,
    },
    topics: ['storage'],
  },
  {
    id: 'settings-web-search',
    surfaces: ['desktop'],
    settingsTab: {
      id: 'web-search',
      label: '联网与搜索',
      subtitle: '代理 · 账号 · 顺序',
      description: '配置搜索账号、API Key 与网络代理',
      icon: 'search',
      order: 40,
    },
    topics: ['web_search'],
  },
  {
    id: 'settings-model-sync',
    surfaces: ['desktop'],
    settingsTab: {
      id: 'model-sync',
      label: '模型同步',
      subtitle: '域名 · 密钥 · 每日同步',
      description: '加密跨设备同步模型渠道、排序与路由配置',
      icon: 'cloud',
      order: 50,
    },
    topics: ['model_sync'],
  },
  {
    id: 'settings-remote',
    surfaces: ['desktop'],
    settingsTab: {
      id: 'remote',
      label: '远程连接',
      subtitle: 'NovaLink · 远程门户',
      description: '连接并管理网页或手机端远程访问',
      icon: 'globe',
      order: 60,
    },
    topics: ['novalink'],
  },
];

let defaultRegistry: FeaturePluginRegistry | null = null;

export function createBuiltinFeatureRegistry(): FeaturePluginRegistry {
  const reg = new FeaturePluginRegistry();
  for (const plugin of BUILTIN_FEATURE_PLUGINS) {
    reg.register(plugin);
  }
  return reg;
}

export function getBuiltinFeatureRegistry(): FeaturePluginRegistry {
  if (!defaultRegistry) {
    defaultRegistry = createBuiltinFeatureRegistry();
  }
  return defaultRegistry;
}
