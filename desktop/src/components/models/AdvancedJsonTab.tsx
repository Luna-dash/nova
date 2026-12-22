/** Advanced raw models.toml JSON editor tab. */
import { Button } from '../ui';

export interface AdvancedJsonTabProps {
  readonly value: string;
  readonly dirty: boolean;
  readonly busy: boolean;
  readonly onChange: (value: string) => void;
  readonly onSave: () => void;
}

export function AdvancedJsonTab({ value, dirty, busy, onChange, onSave }: AdvancedJsonTabProps) {
  return (
    <form
      className="mm-card"
      onSubmit={(e) => {
        e.preventDefault();
        onSave();
      }}
    >
      <h2>高级模型配置（models.toml JSON）</h2>
      <p className="model-muted">
        直接编辑 models / tags / defaults，保存前按后端完整规则校验；日常增删与改名建议在「渠道与模型」页操作以自动同步引用。
      </p>
      <fieldset className="mm-fieldset" disabled={busy}>
        <textarea
          className="tool-field font-mono"
          aria-label="高级模型配置 JSON"
          rows={22}
          spellCheck={false}
          disabled={busy}
          value={value}
          onChange={(e) => onChange(e.target.value)}
        />
        <div className="mm-card-actions">
          <Button type="submit" variant="primary" size="md" disabled={busy || !dirty}>
            {busy ? '处理中…' : '保存高级配置'}
          </Button>
          {dirty && <span className="text-xs text-ink-faint">有未保存修改</span>}
        </div>
      </fieldset>
    </form>
  );
}
