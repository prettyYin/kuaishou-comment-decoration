export type PasswordStrengthLevel = "weak" | "medium" | "strong";
export type PasswordStrengthLabel = "简单" | "中等" | "困难";

export interface PasswordStrengthResult {
  level: PasswordStrengthLevel;
  label: PasswordStrengthLabel;
  classes: number;
  isAcceptable: boolean;
}

/**
 * Deterministic password strength rule aligned with backend `evaluate_password_strength`:
 * - Character classes: lowercase [a-z], uppercase [A-Z], digit [0-9], special [^A-Za-z0-9]
 * - weak ("简单"): length < 8 || classes <= 1
 * - strong ("困难"): length >= 10 && classes >= 3
 * - medium ("中等"): all remaining cases (length >= 8 && classes >= 2)
 */
export function evaluatePasswordStrength(password: string): PasswordStrengthResult {
  const codePointLength = Array.from(password).length;

  let classes = 0;
  if (/[a-z]/.test(password)) classes += 1;
  if (/[A-Z]/.test(password)) classes += 1;
  if (/[0-9]/.test(password)) classes += 1;
  if (/[^A-Za-z0-9]/.test(password)) classes += 1;

  if (codePointLength < 8 || classes <= 1) {
    return {
      level: "weak",
      label: "简单",
      classes,
      isAcceptable: false,
    };
  }

  if (codePointLength >= 10 && classes >= 3) {
    return {
      level: "strong",
      label: "困难",
      classes,
      isAcceptable: true,
    };
  }

  return {
    level: "medium",
    label: "中等",
    classes,
    isAcceptable: true,
  };
}
