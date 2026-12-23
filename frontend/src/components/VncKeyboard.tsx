/** Clavier logiciel pour la session VNC active. Le champ est vidé à chaque saisie validée. */
import { useEffect, useRef, useState } from "react";
import { tr } from "../lib/i18n";
import { special, stroke, type SendKey } from "../lib/vncKeys";

export function VncKeyboard({ send, close }: { send: SendKey; close: () => void }) {
  const input = useRef<HTMLInputElement>(null);
  const composing = useRef(false);
  const [fr, setFr] = useState(true);
  const [ctrl, setCtrl] = useState(false), [alt, setAlt] = useState(false);
  const labels = {
    Escape: tr("Échap"), Tab: tr("Tab"), Enter: "↵", Backspace: "⌫", Delete: tr("Suppr"),
    ArrowLeft: "←", ArrowUp: "↑", ArrowRight: "→", ArrowDown: "↓",
    Home: "↖", End: tr("Fin"), PageUp: "⇞", PageDown: "⇟",
  };
  const names: Record<string, string> = {
    Enter: tr("Touche Entrée"), Backspace: tr("Retour arrière"), Home: tr("Début de ligne"),
    ArrowLeft: tr("Flèche gauche"), ArrowUp: tr("Flèche haut"), ArrowRight: tr("Flèche droite"), ArrowDown: tr("Flèche bas"),
    PageUp: tr("Page précédente"), PageDown: tr("Page suivante"),
  };
  const reset = () => { setCtrl(false); setAlt(false); };
  const press = (text: string, named = false) => {
    if (document.hidden || !navigator.onLine) return;
    let first = true;
    for (const key of named ? [text] : text.normalize()) {
      stroke(send, key, fr, first && ctrl, first && alt);
      first = false;
    }
    reset();
  };
  useEffect(() => {
    const blur = () => { reset(); composing.current = false; if (input.current) input.current.value = " "; };
    window.addEventListener("blur", blur);
    return () => window.removeEventListener("blur", blur);
  }, []);
  return <div className="vnc-keys">
    <button onClick={close} aria-label={tr("Fermer le clavier")} aria-keyshortcuts="Shift+Escape">✕</button>
    <label className="relative"><span className="pointer-events-none absolute inset-0 grid place-items-center" aria-hidden>⌨</span>
    <input ref={input} autoFocus inputMode="text" defaultValue=" " aria-label={tr("Saisie directe dans la VM")}
      autoCapitalize="off" autoCorrect="off" autoComplete="off" spellCheck={false}
      onPaste={(e) => e.preventDefault()} onDrop={(e) => e.preventDefault()}
      onFocus={(e) => e.currentTarget.setSelectionRange(1, 1)}
      onBlur={(e) => { e.currentTarget.value = " "; composing.current = false; reset(); }}
      onCompositionStart={() => { composing.current = true; }}
      onCompositionEnd={(e) => {
        if (!composing.current) return;
        composing.current = false;
        e.currentTarget.value = " ";
        press(e.data);
      }}
      onInput={(e) => {
        const event = e.nativeEvent as InputEvent;
        if (composing.current || event.isComposing) return;
        const field = e.currentTarget;
        const text = event.data ?? field.value.slice(1);
        field.value = " ";
        if (event.inputType === "deleteContentBackward") press("Backspace", true);
        else if (event.inputType !== "insertFromComposition") press(text);
      }}
      onKeyDown={(e) => {
        if (document.hidden || !navigator.onLine || e.nativeEvent.isComposing || e.key === "Process" || e.key === "Unidentified") return;
        if (e.key === "Escape" && e.shiftKey) { e.preventDefault(); close(); return; }
        if (Object.hasOwn(special, e.key)) {
          e.preventDefault();
          stroke(send, e.key, fr, ctrl || e.ctrlKey, alt || e.altKey);
          reset();
        } else if ((e.ctrlKey || e.altKey) && !e.getModifierState("AltGraph") && e.key.length === 1) {
          e.preventDefault();
          stroke(send, e.key, fr, ctrl || e.ctrlKey, alt || e.altKey);
          reset();
        }
      }} /></label>
    <div className="flex min-w-0 gap-1 overflow-x-auto" onPointerDown={(e) => { if (e.target instanceof HTMLButtonElement) e.preventDefault(); }}>
      <button aria-pressed={ctrl} onClick={() => setCtrl(!ctrl)}>{tr("Ctrl")}</button>
      <button aria-pressed={alt} onClick={() => setAlt(!alt)}>{tr("Alt")}</button>
      {Object.entries(labels).map(([key, label]) => <button key={key} aria-label={names[key] ?? label} onClick={() => press(key, true)}>{label}</button>)}
      <button aria-pressed={fr} onClick={() => setFr(!fr)}>{fr ? tr("AZERTY FR") : tr("Symboles VNC")}</button>
    </div>
  </div>;
}
