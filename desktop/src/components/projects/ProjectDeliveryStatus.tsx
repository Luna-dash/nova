import type { ProjectDelivery } from '../../api';

export function ProjectDeliveryStatus({ delivery }: { delivery?: ProjectDelivery }) {
 if (!delivery) return <p className="rounded-[8px] border border-hairline bg-well/50 px-2.5 py-2 text-[12px] text-ink-soft shadow-[var(--shadow-well)]">独立审查：未查询；不影响普通任务交付</p>;
 return <div aria-label="可选独立审查信息" className="space-y-1 rounded-[8px] border border-hairline bg-well/50 p-2.5 text-[12px] text-ink shadow-[var(--shadow-well)]">
  <p className={`font-medium ${delivery.ready_to_deliver ? 'text-success' : 'text-amber-ink'}`}>{delivery.ready_to_deliver ? '独立审查条件已满足' : '独立审查条件尚未满足'}</p>
  <p className="tabular-nums text-ink-soft">缺少成果：{delivery.missing_artifacts.length} · 待评审：{delivery.pending_reviews.length} · 返工：{delivery.rework.length} · 验收过期：{delivery.stale_acceptance.length}</p>
  <p className={delivery.validation_current ? 'text-success' : 'text-amber-ink'}>当前版本集成验证：{delivery.validation_current ? '有效' : '缺失或已过期'}</p>
  {delivery.next_actions.map((step, index) => <p key={index} className="text-ink">下一步：{step.item ? `${step.item} · ` : ''}{step.next_step}</p>)}
  <p className="text-ink-faint">以上为显式查询的审查信息，不是通用交付门禁。任务完成不等于独立审查通过。</p>
 </div>;
}
