// 기본 컴포넌트. 스타일은 styles/ui.css(토큰 변수만 사용). ADR 0012.
import { forwardRef, type ButtonHTMLAttributes, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes } from "react";
import { tx, useLang } from "../i18n/tx";

type Variant = "primary" | "secondary" | "ghost" | "danger";

export const Button = forwardRef<HTMLButtonElement, ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: "sm" | "md" }>(
  function Button({ variant = "secondary", size = "md", className = "", type = "button", ...rest }, ref) {
    return <button ref={ref} type={type} className={`btn btn--${variant} btn--${size} ${className}`} {...rest} />;
  },
);

export const IconButton = forwardRef<HTMLButtonElement, ButtonHTMLAttributes<HTMLButtonElement> & { label: string }>(
  function IconButton({ label, children, className = "", ...rest }, ref) {
    return (
      <button ref={ref} type="button" aria-label={label} title={label} className={`icon-btn ${className}`} {...rest}>
        {children}
      </button>
    );
  },
);

interface FieldProps {
  label: string;
  hint?: ReactNode;
  error?: string | null;
  warning?: string | null;
  id: string;
}

export function TextField({ label, hint, error, warning, id, className = "", ...rest }: FieldProps & InputHTMLAttributes<HTMLInputElement>) {
  const describedBy = [hint && `${id}-hint`, (error || warning) && `${id}-msg`].filter(Boolean).join(" ") || undefined;
  return (
    <div className="field">
      <label className="field__label" htmlFor={id}>
        {label}
      </label>
      <input id={id} className={`input ${error ? "input--error" : ""} ${className}`} aria-invalid={!!error} aria-describedby={describedBy} {...rest} />
      {hint && (
        <p id={`${id}-hint`} className="field__hint">
          {hint}
        </p>
      )}
      {(error || warning) && (
        <p id={`${id}-msg`} className={error ? "field__error" : "field__warning"} role={error ? "alert" : undefined}>
          {error || warning}
        </p>
      )}
    </div>
  );
}

export function SelectField({
  label,
  id,
  options,
  hint,
  error,
  warning,
  className = "",
  ...rest
}: FieldProps & SelectHTMLAttributes<HTMLSelectElement> & { options: { value: string; label: string }[] }) {
  const describedBy = [hint && `${id}-hint`, (error || warning) && `${id}-msg`].filter(Boolean).join(" ") || undefined;
  return (
    <div className="field">
      <label className="field__label" htmlFor={id}>
        {label}
      </label>
      <select id={id} className={`input select ${error ? "input--error" : ""} ${className}`} aria-invalid={!!error} aria-describedby={describedBy} {...rest}>
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
      {hint && (
        <p id={`${id}-hint`} className="field__hint">
          {hint}
        </p>
      )}
      {(error || warning) && (
        <p id={`${id}-msg`} className={error ? "field__error" : "field__warning"} role={error ? "alert" : undefined}>
          {error || warning}
        </p>
      )}
    </div>
  );
}

export function Checkbox({ label, id, ...rest }: { label: string; id: string } & InputHTMLAttributes<HTMLInputElement>) {
  return (
    <label className="checkbox" htmlFor={id}>
      <input id={id} type="checkbox" {...rest} />
      <span>{label}</span>
    </label>
  );
}

export type Tone = "progress" | "ok" | "warn" | "err" | "neutral";

/** 상태 배지: 파랑=진행, 초록=완료, 주황=확인 필요, 빨강=실패. 항상 글자를 넣는다(PART 07). */
export function Badge({ tone = "neutral", children }: { tone?: Tone; children: ReactNode }) {
  return <span className={`badge badge--${tone}`}>{children}</span>;
}

export function Card({ title, actions, children, emphasis = false, className = "" }: {
  title?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  emphasis?: boolean;
  className?: string;
}) {
  return (
    <section className={`card ${emphasis ? "card--emphasis" : ""} ${className}`}>
      {(title || actions) && (
        <header className="card__head">
          {title && <h2 className="card__title">{title}</h2>}
          {actions && <div className="card__actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}

export function EmptyState({ title, body, actions }: { title: string; body?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="empty" role="status">
      <p className="empty__title">{title}</p>
      {body && <p className="empty__body">{body}</p>}
      {actions && <div className="empty__actions">{actions}</div>}
    </div>
  );
}

export function Segmented<T extends string>({ label, value, options, onChange }: {
  label: string;
  value: T;
  options: { value: T; label: string }[];
  onChange: (v: T) => void;
}) {
  return (
    <div className="segmented" role="radiogroup" aria-label={label} onKeyDown={(e) => {
      const index = options.findIndex((o) => o.value === value);
      const delta = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1 : 0;
      if (!delta || !options.length) return;
      e.preventDefault();
      const next = (index + delta + options.length) % options.length;
      onChange(options[next].value);
      e.currentTarget.querySelectorAll<HTMLButtonElement>('[role="radio"]')[next]?.focus();
    }}>
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={o.value === value}
          tabIndex={o.value === value ? 0 : -1}
          className={`segmented__item ${o.value === value ? "is-active" : ""}`}
          onClick={() => onChange(o.value)}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

export function Notice({ tone = "neutral", children }: { tone?: Tone; children: ReactNode }) {
  return (
    <div className={`notice notice--${tone}`} role={tone === "err" ? "alert" : "status"}>
      {children}
    </div>
  );
}

export function Spinner({ label = tx("불러오는 중") }: { label?: string }) {
  useLang();
  return (
    <span className="spinner" role="status">
      {label}…
    </span>
  );
}
