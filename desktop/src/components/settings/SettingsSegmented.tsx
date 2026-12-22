/** Kiki settings segmented control; MIT, see LICENSE-KIKI. */
type SettingsChoice<T extends string> = { value: T; label: string; disabled?: boolean };
export function SettingsSegmented<T extends string>({ choices, value, onChange, disabled = false, ariaLabel, ariaLabelledBy, dataAttr }: {
  choices: readonly SettingsChoice<T>[];
  value: T;
  onChange: (value: T) => void;
  disabled?: boolean;
  ariaLabel?: string;
  ariaLabelledBy?: string;
  /** Per-button data attribute name (e.g. `data-theme-choice`) carrying the value. */
  dataAttr?: string;
}) {
  return <div role="group" aria-label={ariaLabel} aria-labelledby={ariaLabelledBy}
    className="inline-flex max-w-full flex-wrap items-center gap-0.5 rounded-md bg-ink/[0.04] p-0.5">
    {choices.map((choice) => {
      const selected = choice.value === value;
      return <button key={choice.value} type="button" aria-pressed={selected}
        disabled={disabled || choice.disabled === true}
        {...(dataAttr !== undefined ? { [dataAttr]: choice.value } : {})}
        onClick={() => { if (!selected) onChange(choice.value); }}
        className={`h-7 rounded-[5px] px-3 text-[13px] transition-colors disabled:cursor-not-allowed disabled:text-ink-faint ${
          selected
            ? 'bg-panel font-medium text-ink shadow-[var(--kiki-sheet-shadow)]'
            : 'text-ink-soft hover:text-ink'
        }`}>
        {choice.label}
      </button>;
    })}
  </div>;
}
