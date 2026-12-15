import React, { useState } from "react";
import { Eye, EyeOff } from "lucide-react";

export interface PasswordInputProps {
  value: string;
  onChange: (e: React.ChangeEvent<HTMLInputElement>) => void;
  placeholder?: string;
  autoComplete?: string;
  readOnly?: boolean;
  onFocus?: React.FocusEventHandler<HTMLInputElement>;
  disabled?: boolean;
  id?: string;
  name?: string;
  required?: boolean;
  leftIcon?: React.ReactNode;
  className?: string;
  inputClassName?: string;
}

export function PasswordInput({
  value,
  onChange,
  placeholder,
  autoComplete = "new-password",
  readOnly,
  onFocus,
  disabled = false,
  id,
  name,
  required,
  leftIcon,
  className = "",
  inputClassName = "px-3.5 py-2 rounded-xl theme-input text-sm",
}: PasswordInputProps) {
  const [visible, setVisible] = useState(false);

  const paddingClasses = leftIcon ? "pl-10 pr-10" : "pr-10";

  return (
    <div className={`relative ${className}`}>
      {leftIcon && (
        <span className="absolute left-3.5 top-1/2 -translate-y-1/2 pointer-events-none flex items-center">
          {leftIcon}
        </span>
      )}
      <input
        id={id}
        name={name}
        type={visible ? "text" : "password"}
        value={value}
        onChange={onChange}
        autoComplete={autoComplete}
        readOnly={readOnly}
        onFocus={onFocus}
        data-lpignore="true"
        data-1p-ignore="true"
        disabled={disabled}
        required={required}
        {...(placeholder !== undefined ? { placeholder } : {})}
        className={`w-full ${inputClassName} ${paddingClasses}`}
      />
      <button
        type="button"
        onClick={() => setVisible((v) => !v)}
        disabled={disabled}
        aria-label={visible ? "隐藏密码" : "显示密码"}
        title={visible ? "隐藏密码" : "显示密码"}
        className="absolute right-2.5 top-1/2 -translate-y-1/2 p-1 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-main)] hover:bg-[var(--surface-hover)] transition-colors cursor-pointer disabled:opacity-50"
      >
        {visible ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
      </button>
    </div>
  );
}
