type Call = { tool_name: string; state: string; effect?: string; result_json?: string | null };
function object(value: unknown): Record<string, unknown> {
 return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};
}
function parsed(value: string | null | undefined): Record<string, unknown> {
 try { return object(JSON.parse(value || '{}')); } catch { return {}; }
}
export function deliveryEvidence(call: Call): { summary: string; detail?: string } | null {
 if (call.effect === 'unknown' || call.state === 'unknown') return { summary: '执行效果未知：请先核查，不代表操作未发生。' };
 if (call.tool_name !== 'report_task') return null;
 if (call.state !== 'succeeded') return { summary: '交付声明未成功记录，不代表任务已验收。' };
 // calls.result_json stores ToolResult.content directly, not a ToolResult envelope.
 const outcome = parsed(call.result_json);
 const labels: Record<string, string> = { completed: '完成', partial: '部分完成', blocked: '受阻' };
 const claim = labels[String(outcome.status)];
 const verification = object(outcome.file_verification);
 const files = Array.isArray(verification.files) ? verification.files.map(object) : [];
 const observed = files.filter(f => f.status === 'observed').length;
 const prefix = claim ? `任务报告：${claim}` : '任务状态未说明';
 const count = observed === files.length ? String(observed) : `${observed}/${files.length}`;
 const fileStatus = files.length ? `文件已确认存在 ${count} 个` +
  (observed < files.length ? ` · ${files.length - observed} 个缺失或未确认` : '') : '无文件核对记录';
 return { summary: `${prefix} · ${fileStatus}`,
  detail: '任务状态由助手报告。文件核对记录当时的存在情况及字节信息，不代表文件内容正确或通过任务验收；后续修改需重新核对。' };
}
export function deliveryStatus(call: Call): string | null {
 return deliveryEvidence(call)?.summary ?? null;
}
export function failureText(value: string | null | undefined): string {
 if (!value) return '本次执行失败';
 const data = parsed(value);
 if (data.type !== 'model_error') return value;
 const labels: Record<string, string> = { rate_limit: '供应商限流', timeout: '模型请求超时', authentication: '模型认证失败', permission: '模型权限不足', server: '供应商服务错误', context_window: '上下文超限', stream_incomplete: '模型响应不完整' };
 return (labels[String(data.category)] || `模型请求失败（${String(data.category || 'unknown')}）`) +
  (data.recovery_event_failure ? '；恢复事件记录失败，已停止后续请求。' : '。') +
  '请检查配置或服务状态；不会自动重放工具操作。';
}
