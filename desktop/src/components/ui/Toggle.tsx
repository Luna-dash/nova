import { type InputHTMLAttributes, type ReactNode, type Ref, useId } from 'react';
import { Check } from './icons';

export interface CheckboxProps
  extends Omit<InputHTMLAttributes<HTMLInputElement>, 'type' | 'onChange' | 'checked'> {
  checked: boolean;
  onChange: (checked: boolean) => void;
  label?: ReactNode;
  ref?: Ref<HTMLInputElement>;
}

export function Checkbox({
  checked,
  onChange,
  disabled = false,
  label,
  id,
  className = '',
  ref,
  ...rest
}: CheckboxProps) {
  const control = (
    <span className="relative inline-flex shrink-0 items-center justify-center">
      <input
        ref={ref}
        id={id}
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
        className="peer sr-only"
        {...rest}
      />
      <span
        aria-hidden="true"
        className={`inline-flex h-[17px] w-[17px] items-center justify-center rounded-[5px] border transition-[background-color,border-color,box-shadow] duration-[var(--kiki-motion-quick)] peer-focus-visible:ring-2 peer-focus-visible:ring-selected-ink/35 peer-disabled:cursor-not-allowed peer-disabled:opacity-50 ${
          checked
            ? 'border-selected-ink bg-selected-ink shadow-[var(--shadow-rim-top)]'
            : 'border-hairline-strong bg-well shadow-[var(--shadow-well)]'
        }`}
      >
        {checked && (
          <Check
            size={12}
            strokeWidth={2.4}
            className="text-on-accent"
            aria-hidden="true"
          />
        )}
      </span>
    </span>
  );

  if (label === undefined) {
    return <label className={`inline-flex items-center cursor-pointer ${className}`}>{control}</label>;
  }

  return (
    <label
      htmlFor={id}
      className={`inline-flex items-center gap-2 select-none ${disabled ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'} ${className}`}
    >
      {control}
      <span className="text-[13px] text-ink">{label}</span>
    </label>
  );
}

export interface SwitchProps {
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  disabled?: boolean;
  label?: ReactNode;
  description?: ReactNode;
  'aria-label'?: string;
  'aria-labelledby'?: string;
  id?: string;
  size?: 'sm' | 'md';
  className?: string;
}

export function Switch({
  checked,
  onCheckedChange,
  disabled = false,
  label,
  description,
  'aria-label': ariaLabel,
  'aria-labelledby': ariaLabelledBy,
  id,
  size = 'md',
  className = '',
}: SwitchProps) {
  const autoId = useId();
  const resolvedId = id ?? `${autoId}-switch`;
  const labelId = `${autoId}-label`;
  const descId = `${autoId}-desc`;

  const trackSize = size === 'sm' ? 'h-4 w-7' : 'h-5 w-[34px]';
  const thumbSize = size === 'sm' ? 'h-3 w-3' : 'h-4 w-4';
  const thumbTranslate =
    size === 'sm'
      ? checked
        ? 'translate-x-3'
        : 'translate-x-0'
      : checked
        ? 'translate-x-[14px]'
        : 'translate-x-0';

  const button = (
    <button
      id={resolvedId}
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={ariaLabel}
      aria-labelledby={ariaLabelledBy ?? (label ? labelId : undefined)}
      aria-describedby={description ? descId : undefined}
      disabled={disabled}
      onClick={() => onCheckedChange(!checked)}
      className={`relative inline-flex shrink-0 items-center rounded-full p-0.5 transition-[background-color,box-shadow] duration-[var(--kiki-motion-quick)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-selected-ink disabled:cursor-not-allowed disabled:opacity-45 ${trackSize} ${
        checked
          ? 'bg-selected-ink shadow-[inset_0_1px_1px_rgb(0_0_0/0.14)]'
          : 'border border-hairline bg-well shadow-[var(--shadow-well)]'
      } ${label || description ? '' : className}`}
    >
      <span
        aria-hidden="true"
        className={`pointer-events-none block rounded-full bg-panel shadow-[var(--shadow-rim-top),0_1px_2px_rgb(var(--kiki-shadow-ink)/0.18)] transition-transform duration-[var(--kiki-motion-quick)] motion-reduce:transition-none ${thumbSize} ${thumbTranslate}`}
      />
    </button>
  );

  if (!label && !description) return button;

  return (
    <div className={`inline-flex items-start gap-2.5 ${className}`}>
      {button}
      <div className="min-w-0">
        {label && (
          <label
            id={labelId}
            htmlFor={resolvedId}
            className={`block text-[13px] font-medium leading-5 text-ink select-none ${
              disabled ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'
            }`}
          >
            {label}
          </label>
        )}
        {description && (
          <span id={descId} className="block text-[12px] leading-4 text-ink-soft">
            {description}
          </span>
        )}
      </div>
    </div>
  );
}

export interface SegmentedChoice<T extends string> {
  value: T;
  label: ReactNode;
  icon?: ReactNode;
  disabled?: boolean;
  badge?: ReactNode;
}

export interface SegmentedControlProps<T extends string> {
  choices: readonly SegmentedChoice<T>[];
  value: T;
  onChange: (value: T) => void;
  disabled?: boolean;
  size?: 'sm' | 'md';
  fullWidth?: boolean;
  ariaLabel?: string;
  ariaLabelledBy?: string;
  /** Per-button data attribute name (e.g. `data-theme-choice`) carrying the value. */
  dataAttr?: string;
  className?: string;
}

export function SegmentedControl<T extends string>({
  choices,
  value,
  onChange,
  disabled = false,
  size = 'md',
  fullWidth = false,
  ariaLabel,
  ariaLabelledBy,
  dataAttr,
  className = '',
}: SegmentedControlProps<T>) {
  const itemSize = size === 'sm' ? 'h-6 px-2.5 text-[12px]' : 'h-7 px-3 text-[13px]';
  return (
    <div
      role="group"
      aria-label={ariaLabel}
      aria-labelledby={ariaLabelledBy}
      className={`${fullWidth ? 'flex w-full' : 'inline-flex max-w-full'} flex-wrap items-center gap-0.5 rounded-[8px] border border-hairline/70 bg-well p-0.5 shadow-[var(--shadow-well)] ${className}`}
    >
      {choices.map((choice) => {
        const selected = choice.value === value;
        return (
          <button
            key={choice.value}
            type="button"
            aria-pressed={selected}
            disabled={disabled || choice.disabled === true}
            {...(dataAttr !== undefined ? { [dataAttr]: choice.value } : {})}
            onClick={() => {
              if (!selected) onChange(choice.value);
            }}
            className={`${fullWidth ? 'flex-1 justify-center' : ''} inline-flex items-center gap-1.5 rounded-[6px] cursor-pointer select-none transition-[background-color,color,box-shadow] duration-[var(--kiki-motion-quick)] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-selected-ink disabled:cursor-not-allowed disabled:text-ink-faint ${itemSize} ${
              selected
                ? 'bg-panel font-medium text-ink shadow-[var(--shadow-rim-top),var(--shadow-card)]'
                : 'text-ink-soft hover:text-ink'
            }`}
          >
            {choice.icon}
            <span>{choice.label}</span>
            {choice.badge}
          </button>
        );
      })}
    </div>
  );
}
