import type { AgentAvatarRole, AgentAvatarStatus, AgentAvatarVariant, ToolIconName } from '../components/ui';
import type { DarkTone, MaterialPreset, PalettePreset } from '../theme';

export interface MockSidebarTool {
  id: ToolIconName;
  label: string;
  disabled?: boolean;
}

export const MOCK_SIDEBAR_TOOLS: readonly MockSidebarTool[] = [
  { id: 'workbench', label: '协作工作台' },
  { id: 'cron', label: '定时任务' },
  { id: 'memories', label: '记忆' },
  { id: 'personas', label: '角色' },
  { id: 'usage', label: '用量' },
  { id: 'capabilities', label: '模型' },
  { id: 'credentials', label: '凭证工具箱' },
  { id: 'discover', label: '发现', disabled: true },
];

export interface MockSessionItem {
  id: string;
  title: string;
  group: '今天' | '昨天';
  time: string;
  selected?: boolean;
  needsYou?: boolean;
  role: AgentAvatarRole;
}

export const MOCK_SESSIONS: readonly MockSessionItem[] = [
  {
    id: 's-design',
    title: 'NOVA 设计语言重构与 tokens 校验',
    group: '今天',
    time: '11:42',
    selected: true,
    needsYou: true,
    role: 'xiaomajiang',
  },
  {
    id: 's-workbench',
    title: '桌面端桥接协议稳定性核查',
    group: '今天',
    time: '09:18',
    role: 'general',
  },
  {
    id: 's-memory',
    title: '个人记忆条目归并策略',
    group: '昨天',
    time: '昨天',
    role: 'memory_curator',
  },
];

export interface MockSubagentItem {
  id: string;
  name: string;
  role: AgentAvatarRole;
  status: AgentAvatarStatus;
  task: string;
  tokens: string;
}

export const MOCK_SUBAGENTS: readonly MockSubagentItem[] = [
  {
    id: 'sub-1',
    name: '小码酱 · 样式核验',
    role: 'xiaomajiang',
    status: 'working',
    task: '核查 tokens.css WCAG 2.1 AA 对比度与边框层级',
    tokens: '12.4k',
  },
  {
    id: 'sub-2',
    name: '子代理 · 组件审计',
    role: 'subagent',
    status: 'waiting',
    task: '等待确认 Material 默认选项（hybrid / frosted）',
    tokens: '6.8k',
  },
  {
    id: 'sub-3',
    name: '记忆整理 · 规范摘要',
    role: 'memory_curator',
    status: 'done',
    task: '已写入 DESIGN_LANGUAGE.md 索引与 R3 红线',
    tokens: '5.5k',
  },
];

export interface PaletteMeta {
  id: PalettePreset;
  tag: string;
  title: string;
  subtitle: string;
  recommended?: boolean;
  swatches: { label: string; hex: string }[];
}

export const PALETTE_META: readonly PaletteMeta[] = [
  {
    id: 'porcelain',
    tag: 'Palette A',
    title: 'porcelain · 晨光白瓷',
    subtitle: '清亮暖杏白底 + 珊瑚橘焦点 + 晴空蓝选中态',
    recommended: true,
    swatches: [
      { label: 'Canvas', hex: '#faf5ee' },
      { label: 'Paper', hex: '#fffefc' },
      { label: 'Accent', hex: '#d94616' },
      { label: 'Selected', hex: '#1d4ed8' },
    ],
  },
  {
    id: 'botanical',
    tag: 'Palette B',
    title: 'botanical · 青柠暖纸',
    subtitle: '极亮奶霜白底 + 天青蓝主色 + 柑橘橙活力点缀',
    swatches: [
      { label: 'Canvas', hex: '#f8f7f2' },
      { label: 'Paper', hex: '#ffffff' },
      { label: 'Accent', hex: '#0277b6' },
      { label: 'Selected', hex: '#0369a1' },
    ],
  },
  {
    id: 'jade',
    tag: 'Palette C',
    title: 'jade · 暖玉翠青',
    subtitle: '温润暖玉底色 + 精工珊瑚橘 + 翠青绿选中态',
    swatches: [
      { label: 'Canvas', hex: '#f3ede3' },
      { label: 'Paper', hex: '#fffefc' },
      { label: 'Accent', hex: '#d44719' },
      { label: 'Selected', hex: '#0f6b63' },
    ],
  },
  {
    id: 'editorial',
    tag: 'Palette D',
    title: 'editorial · 经典暖纸',
    subtitle: '柔和书卷暖米纸 + 朱砂橙 + 靛蓝，低眩光耐看',
    swatches: [
      { label: 'Canvas', hex: '#f5f1e9' },
      { label: 'Paper', hex: '#fffdf9' },
      { label: 'Accent', hex: '#c8401a' },
      { label: 'Selected', hex: '#1d4d6d' },
    ],
  },
];

export interface MaterialMeta {
  id: MaterialPreset;
  tag: string;
  title: string;
  spec: string;
  subtitle: string;
  recommended?: boolean;
}

export const MATERIAL_META: readonly MaterialMeta[] = [
  {
    id: 'tactile',
    tag: 'Material M1',
    title: 'tactile · 纯实体微立体',
    spec: '100% 实底 · blur: none · 0.92 高光边',
    subtitle: '零半透明合成开销，依靠清晰顶部高光边与暖色双层阴影塑造文具触感',
  },
  {
    id: 'frosted',
    tag: 'Material M2',
    title: 'frosted · 轻透浮层磨砂',
    spec: '84% 面板底 · blur(10px) saturate(1.1)',
    subtitle: '顶栏与弹出层透出更明显的底层色块柔化光晕，透明通透感最强',
  },
  {
    id: 'hybrid',
    tag: 'Material M3',
    title: 'hybrid · 混合平衡态',
    spec: '92% 面板底 · blur(8px) saturate(1.06)',
    subtitle: '静态卡片实体微立体 + 顶栏与浮层克制轻透，兼顾层次与 WebView2 性能',
    recommended: true,
  },
];

export interface DarkToneMeta {
  id: DarkTone;
  tag: string;
  title: string;
  subtitle: string;
  recommended?: boolean;
  swatches: { label: string; hex: string }[];
}

export const DARK_TONE_META: readonly DarkToneMeta[] = [
  {
    id: 'espresso',
    tag: 'Dark B',
    title: 'espresso · 暖烘深褐',
    subtitle: '延续浅色温润编辑气质的深烘咖啡棕底色，对比柔和、夜间久看不冷硬',
    recommended: true,
    swatches: [
      { label: 'Canvas', hex: '#181613' },
      { label: 'Paper', hex: '#201d19' },
      { label: 'Panel', hex: '#292520' },
      { label: 'Accent', hex: '#eb946f' },
    ],
  },
  {
    id: 'inkstone',
    tag: 'Dark A',
    title: 'inkstone · 墨石冷炭',
    subtitle: '偏冷青石炭黑基调，代码与专业工具感更强，延续早期工程夜间气质',
    swatches: [
      { label: 'Canvas', hex: '#13191c' },
      { label: 'Paper', hex: '#1b2226' },
      { label: 'Panel', hex: '#252d31' },
      { label: 'Accent', hex: '#eb946f' },
    ],
  },
];

export const AVATAR_VARIANTS: readonly {
  id: AgentAvatarVariant;
  tag: string;
  title: string;
  subtitle: string;
  recommended?: boolean;
}[] = [
  {
    id: 'geometric',
    tag: 'Avatar V1',
    title: 'geometric · 微立体几何徽章',
    subtitle: '方圆底座 + 1px 高光边 + 双色符号图腾，工程工具一致性最强',
  },
  {
    id: 'companion',
    tag: 'Avatar V2',
    title: 'companion · 清亮萌趣伙伴',
    subtitle: '圆润拟人伙伴与猫耳极客造型，亲和活泼、角色一眼可辨',
    recommended: true,
  },
  {
    id: 'seal',
    tag: 'Avatar V3',
    title: 'seal · 活字印章徽记',
    subtitle: '双框朱印风格 + 中文单字印记 + 角落朱点，东方纸感编辑韵味',
  },
];

export const AVATAR_ROLES: readonly AgentAvatarRole[] = [
  'general',
  'xiaomajiang',
  'subagent',
  'workbench',
  'automation',
  'memory_curator',
  'custom',
];

export const AVATAR_STATUSES: readonly { id: AgentAvatarStatus; label: string }[] = [
  { id: 'idle', label: 'idle 空闲' },
  { id: 'working', label: 'working 运行' },
  { id: 'waiting', label: 'waiting 待确认' },
  { id: 'done', label: 'done 完成' },
  { id: 'error', label: 'error 异常' },
];
