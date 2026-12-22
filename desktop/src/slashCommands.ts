export type CommandContext = { session: string; busy: boolean; stopping: boolean; pending: boolean; disconnected: boolean; hasImages: boolean };
export type CommandDefinition = {
 name: string; title: string; description: string; keywords: readonly string[];
 argument?: string; requiresSession?: boolean; requiresBusy?: boolean;
};

// One registry for discovery, validation and dispatch. These are existing UI actions,
// not prompts or model tools; adding an entry must also provide its typed handler.
export const commands = [
 { name: 'new', title: '新建会话', description: '打开新会话输入页', keywords: ['新建', '会话'] },
 { name: 'sessions', title: '查找会话', description: '聚焦侧栏会话搜索', keywords: ['搜索', '切换', '会话'] },
 { name: 'status', title: '会话状态', description: '打开控制台概览', keywords: ['状态', '概览'], requiresSession: true },
 { name: 'usage', title: '用量统计', description: '打开已有用量页面', keywords: ['统计', '用量', 'token'], requiresSession: true },
 { name: 'memories', title: '个人记忆', description: '打开个人记忆管理页', keywords: ['记忆', 'memory', '偏好', '手册'] },
 { name: 'memory-tidy', title: '协同整理记忆', description: '在当前空闲会话发起交互式长期记忆整理', keywords: ['记忆', '整理', 'memory', 'tidy'], requiresSession: true },
 { name: 'compact', title: '整理上下文', description: '在当前空闲会话手动压缩并归档较早历史上下文', keywords: ['压缩', '整理', '上下文', 'compact'], requiresSession: true },
 { name: 'trash', title: '回收站', description: '查看并恢复或彻底清理已删除会话', keywords: ['回收站', '删除', '清理', 'trash'] },
 { name: 'rename', title: '重命名会话', description: '修改当前会话名称', keywords: ['重命名', '名称'], argument: '新名称', requiresSession: true },
 { name: 'stop', title: '停止任务', description: '停止当前任务并暂停队列，不撤销已产生的影响', keywords: ['停止', '暂停'], requiresSession: true, requiresBusy: true },
] as const satisfies readonly CommandDefinition[];
export type CommandName = typeof commands[number]['name'];
export type CommandHandlers = { [K in CommandName]: (argument: string) => void | Promise<unknown> };
export type ParsedInput = { kind: 'message'; text: string } | { kind: 'command'; name: string; argument: string };

/** Resolve built-in commands merged with any extra commands contributed via FeaturePluginRegistry. */
export function resolveCommands(extra: readonly CommandDefinition[] = []): readonly CommandDefinition[] {
 if (!extra.length) return commands;
 const seen = new Set<string>(commands.map(c => c.name));
 const merged: CommandDefinition[] = [...commands];
 for (const cmd of extra) {
  if (!seen.has(cmd.name)) {
   seen.add(cmd.name);
   merged.push(cmd);
  }
 }
 return merged;
}

export function parseInput(text: string): ParsedInput {
 const leading = text.length - text.trimStart().length;
 const value = text.slice(leading);
 if (!value.startsWith('/')) return { kind: 'message', text };
 if (value.startsWith('//')) return { kind: 'message', text: text.slice(0, leading) + value.slice(1) };
 const match = /^\/([^\s]*)(?:\s+([\s\S]*))?$/.exec(value)!;
 return { kind: 'command', name: match[1].toLowerCase(), argument: (match[2] ?? '').trim() };
}

export function commandQuery(text: string): string | null {
 const value = text.trimStart();
 return /^\/[^\s/]*$/.test(value) ? value.slice(1).toLowerCase() : null;
}
export function searchCommands(query: string) {
 const value = query.toLowerCase();
 return commands.filter(command => [command.name, command.title, command.description, ...command.keywords].some(text => text.toLowerCase().includes(value)));
}
export function commandDisabled(command: CommandDefinition, context: CommandContext): string | null {
 if (context.disconnected) return '连接已断开';
 if (context.pending) return '请等待当前操作完成';
 if (context.hasImages) return '命令不接收图片，请先移除附件或使用 // 发送普通消息';
 if (command.requiresSession && !context.session) return '请先选择会话';
 if (command.requiresBusy && !context.busy) return '当前没有正在执行的任务';
 if (command.requiresBusy && context.stopping) return '任务正在停止';
 return null;
}

export async function dispatchCommand(input: Extract<ParsedInput, { kind: 'command' }>, context: CommandContext, handlers: CommandHandlers): Promise<void> {
 const command: CommandDefinition | undefined = commands.find(item => item.name === input.name);
 if (!command) throw new Error(`未知命令 /${input.name}。输入 / 查看命令，使用 // 发送以 / 开头的普通消息。`);
 const disabled = commandDisabled(command, context);
 if (disabled) throw new Error(disabled);
 if (command.argument && !input.argument) throw new Error(`用法：/${command.name} <${command.argument}>`);
 if (!command.argument && input.argument) throw new Error(`/${command.name} 不接受参数`);
 await handlers[command.name as CommandName](input.argument);
}
