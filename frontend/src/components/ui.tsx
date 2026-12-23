import { useEffect, useRef } from "react";
import type { ButtonHTMLAttributes, InputHTMLAttributes, ReactNode } from "react";
import { tr } from "../lib/i18n";

export function Button({ variant = "primary", className = "", ...p }: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "ghost" | "danger" }) {
  const styles = {
    primary: "bg-accent text-accentfg font-medium hover:brightness-110",
    ghost: "bg-surface2 text-fg hover:brightness-125 border border-line",
    danger: "bg-danger/15 text-danger border border-danger/40 hover:bg-danger/25",
  }[variant];
  return <button {...p} className={`action-button rounded-xl px-4 py-2 text-sm transition disabled:cursor-not-allowed disabled:opacity-50 ${styles} ${className}`} />;
}

export function Field({ label, hint, ...p }: InputHTMLAttributes<HTMLInputElement> & { label: string; hint?: string }) {
  return (
    <label className="block space-y-1.5">
      <span className="text-sm text-muted">{label}</span>
      <input {...p} className="field" />
      {hint && <span className="block text-xs text-muted">{hint}</span>}
    </label>
  );
}

export function Notice({ kind, children }: { kind: "ok" | "error" | "warn"; children: ReactNode }) {
  const tone = kind === "ok" ? "border-ok/40 bg-ok/10 text-ok" : kind === "warn" ? "border-warn/40 bg-warn/10 text-warn" : "border-danger/40 bg-danger/10 text-danger";
  return (
    <div role={kind === "error" ? "alert" : "status"} className={`rounded-xl border px-3 py-2 text-sm ${tone}`}>
      {children}
    </div>
  );
}

/** Refus de droits (403 traduit par le backend) : Proxmox répond, c'est le jeton qui est limité. À ne pas présenter comme une panne. */
export const FORBIDDEN_PROBLEM = "Droits insuffisants";

export function ProxmoxProblem({ problem, resume }: { problem: string; resume?: boolean }) {
  if (problem.startsWith(FORBIDDEN_PROBLEM)) {
    return <Notice kind="warn">{tr("Droits limités : Proxmox répond, mais ton jeton ne donne pas accès à toutes les données (nœuds, RAM, disques…). Ce que tu peux voir reste affiché.")}</Notice>;
  }
  return <Notice kind="error">{resume
    ? tr("Proxmox ne répond pas ({problem}). Les dernières données connues restent affichées ; la reprise est automatique.", { problem })
    : tr("Proxmox ne répond pas ({problem}). Les dernières données connues restent affichées.", { problem })}</Notice>;
}

/** Un halo uniquement quand une machine ou un nœud change réellement d’état. */
export function StatusDot({ tone }: { tone: string }) {
  const ring = useRef<HTMLSpanElement>(null);
  const previous = useRef(tone);
  useEffect(() => {
    const changed = tone !== previous.current;
    previous.current = tone;
    if (!changed || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const animation = ring.current?.animate?.([
      { opacity: .45, transform: "scale(1)" }, { opacity: 0, transform: "scale(1.7)" },
    ], { duration: 400, easing: "ease-out" });
    return () => animation?.cancel();
  }, [tone]);
  return <span aria-hidden className={`relative size-2 rounded-full ${tone}`}>
    <span ref={ring} className="absolute -inset-0.5 rounded-full bg-inherit opacity-0" />
  </span>;
}
