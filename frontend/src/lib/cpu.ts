/** Chaîne `cpu` d'une VM : « x86-64-v2-AES,flags=+aes;-pcid » (le type peut s'écrire « cputype=… »). */
export function parseCpu(value: unknown): { type: string; flags: Record<string, "on" | "off"> } {
  let type = "";
  const flags: Record<string, "on" | "off"> = {};
  String(value ?? "").split(",").filter(Boolean).forEach((part, i) => {
    const eq = part.indexOf("=");
    if (eq < 0) { if (i === 0) type = part; return; }
    const k = part.slice(0, eq), v = part.slice(eq + 1);
    if (k === "cputype") type = v;
    if (k === "flags") for (const f of v.split(";")) if (f[0] === "+" || f[0] === "-") flags[f.slice(1)] = f[0] === "+" ? "on" : "off";
  });
  return { type, flags };
}
