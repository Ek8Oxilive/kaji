import { useId, useState } from "react";
import { getLang, tr } from "../lib/i18n";
import { BAD_MEM, fromMio, toMio, type MemUnit } from "../lib/memunit";

/** Champ de mémoire vive avec choix Go / Mo (Go par défaut). `value` et `onChange` sont en Mio ; une valeur non touchée n'est jamais réécrite. */
export function MemField({ label, value, onChange, min, max = 4_194_304, limit, hint, autoFocus }: {
  label: string; value: string; onChange: (mio: string) => void; min: number; max?: number;
  /** Plafond qui dépend d'un autre champ (le minimum du ballooning ne dépasse pas la mémoire). */
  limit?: number; hint?: string; autoFocus?: boolean;
}) {
  const id = useId();
  const comma = getLang() !== "en";
  const [unit, setUnit] = useState<MemUnit>("go");
  const [typed, setTyped] = useState(() => fromMio(value, "go", comma));
  // Le texte tapé reste tant qu'il dit la même chose que `value` ; sinon (bouton de préréglage) on réaffiche la valeur.
  const text = toMio(typed, unit) === value ? typed : fromMio(value, unit, comma);
  const names = comma ? { go: "Go", mo: "Mo" } : { go: "GB", mo: "MB" };
  const show = (mio: number) => `${fromMio(String(mio), unit, comma)} ${names[unit]}`;
  const n = value === "" ? NaN : Number(value);
  const error = value === BAD_MEM ? (unit === "go" ? tr("Nombre attendu, par exemple 1,5") : tr("Nombre entier de Mo attendu"))
    : n < min ? tr("Minimum : {v}", { v: show(min) })
    : n > max ? tr("Maximum : {v}", { v: show(max) })
    : limit !== undefined && n > limit ? tr("Doit rester ≤ à la mémoire ({v})", { v: show(limit) })
    : null;
  const same = Number.isFinite(n) ? (unit === "go" ? `= ${n} ${names.mo}` : `= ${fromMio(value, "go", comma)} ${names.go}`) : "";
  const note = [same, hint].filter(Boolean).join(" · ");
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="block text-sm text-muted">{label}</label>
      <div className="flex gap-2">
        <input id={id} className="field min-w-0 flex-1" type="text" inputMode="decimal" autoComplete="off" autoFocus={autoFocus} aria-invalid={!!error} aria-describedby={`${id}-note`}
          value={text} onChange={(e) => { setTyped(e.target.value); onChange(toMio(e.target.value, unit)); }} />
        <select aria-label={tr("Unité de {label}", { label })} className="field !w-20 shrink-0" value={unit}
          onChange={(e) => { const u = e.target.value as MemUnit; setUnit(u); setTyped(value === BAD_MEM ? text : fromMio(value, u, comma)); if (value === BAD_MEM) onChange(toMio(text, u)); }}>
          <option value="go">{names.go}</option><option value="mo">{names.mo}</option>
        </select>
      </div>
      <span id={`${id}-note`} className="block text-xs text-muted">{error ? <span role="alert" className="text-danger">{error}</span> : note}</span>
    </div>
  );
}
