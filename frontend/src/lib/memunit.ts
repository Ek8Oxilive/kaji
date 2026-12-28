/** Saisie de la mémoire vive en Go ou en Mo : conversion entre le texte tapé et les Mio entiers envoyés à l'API (1 Go = 1024 Mo). */
export type MemUnit = "go" | "mo";

/** Valeur canonique d'un champ mémoire : "" (vide), des Mio entiers ("1536"), ou `BAD_MEM` (saisie illisible, `Number()` donne NaN). */
export const BAD_MEM = "?";

const FACTOR: Record<MemUnit, number> = { go: 1024, mo: 1 };

/** Nombre saisi (virgule ou point) ; NaN si le texte n'est pas un nombre positif. */
export function readDecimal(text: string): number {
  const t = text.trim();
  return /^(\d+([.,]\d*)?|[.,]\d+)$/.test(t) ? Number(t.replace(",", ".")) : NaN;
}

/** Texte tapé → valeur canonique. En Go on arrondit au Mio le plus proche (jamais une quantité non nulle vers 0, qui couperait le ballooning) ; en Mo il faut un entier. */
export function toMio(text: string, unit: MemUnit): string {
  if (!text.trim()) return "";
  const n = readDecimal(text);
  const mio = Math.round(n * FACTOR[unit]);
  if (!Number.isSafeInteger(mio) || (unit === "mo" && !Number.isInteger(n)) || (n > 0 && mio === 0)) return BAD_MEM;
  return String(mio);
}

/** Valeur canonique → texte affiché, sans aucun arrondi (un entier divisé par 1024 a un développement décimal fini). */
export function fromMio(value: string, unit: MemUnit, comma: boolean): string {
  if (!value.trim() || !Number.isFinite(Number(value))) return "";
  const s = String(Number(value) / FACTOR[unit]);
  return comma ? s.replace(".", ",") : s;
}
