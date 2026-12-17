/** Traduction immédiate du clavier logiciel vers les touches noVNC. Aucune file de saisie. */
export type SendKey = (keysym: number, code: string, down?: boolean) => void;
export const special = {
  Escape: 0xff1b, Tab: 0xff09, Enter: 0xff0d, Backspace: 0xff08, Delete: 0xffff,
  ArrowLeft: 0xff51, ArrowUp: 0xff52, ArrowRight: 0xff53, ArrowDown: 0xff54,
  Home: 0xff50, End: 0xff57, PageUp: 0xff55, PageDown: 0xff56,
};
type Key = [number, string];
const ctrl: Key = [0xffe3, "ControlLeft"], alt: Key = [0xffe9, "AltLeft"];
const shift: Key = [0xffe1, "ShiftLeft"], altGr: Key = [0xfe03, "AltRight"];

// Positions physiques du clavier français classique pour l'extension QEMU (scancodes).
const french = new Map<string, { code: string; mod?: Key }>();
function row(codes: string[], normal: string, upper: string, third = "") {
  codes.forEach((code, i) => {
    french.set(normal[i], { code });
    french.set(upper[i], { code, mod: shift });
    if (third[i] && third[i] !== " ") french.set(third[i], { code, mod: altGr });
  });
}
row(Array.from("1234567890", n => "Digit" + n).concat("Minus", "Equal"), "&é\"'(-è_çà)=", "1234567890°+", " ~#{[|\x60\\^@]}");
row(Array.from("QWERTYUIOPASDFGHJKL", c => "Key" + c).concat("Semicolon"), "azertyuiopqsdfghjklm", "AZERTYUIOPQSDFGHJKLM");
row(["IntlBackslash", "KeyZ", "KeyX", "KeyC", "KeyV", "KeyB", "KeyN", "KeyM", "Comma", "Period", "Slash"],
  "<wxcvbn,;:!", ">WXCVBN?./§");
row(["Quote", "Backslash", "BracketRight"], "ù*$", "%µ£", "  ¤");
french.set(" ", { code: "Space" });

export function stroke(send: SendKey, key: string, azerty: boolean, control: boolean, alternate: boolean) {
  const named = Object.hasOwn(special, key);
  const point = key.codePointAt(0);
  if (!named && (!point || point < 32 || Array.from(key).length !== 1)) return;
  const sym = named ? special[key as keyof typeof special] : point! <= 255 ? point! : 0x01000000 + point!;
  const mapped = azerty ? french.get(key) : undefined;
  const mods: Key[] = [];
  if (control) mods.push(ctrl);
  if (alternate) mods.push(alt);
  if (mapped?.mod) mods.push(mapped.mod);
  try {
    for (const [value, code] of mods) send(value, code, true);
    send(sym, named ? key : mapped?.code ?? "Unidentified");
  } finally {
    for (const [value, code] of mods.reverse()) send(value, code, false);
  }
}
