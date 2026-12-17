import { useLayoutEffect, useRef, type ReactNode } from "react";
import { Button } from "./ui";
import { tr } from "../lib/i18n";

/** Le dialogue natif confine le focus et le rend au déclencheur à la fermeture. */
export function ConfirmDialog({ title, children, confirmLabel, danger, onConfirm, onCancel }: {
  title: string; children: ReactNode; confirmLabel: string; danger?: boolean; onConfirm: () => void; onCancel: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return (
    <dialog ref={ref} aria-label={title} className="panel m-auto w-[min(28rem,92vw)] text-fg backdrop:bg-black/60"
      onCancel={(e) => { e.preventDefault(); onCancel(); }} onClick={(e) => { if (e.target === e.currentTarget) onCancel(); }}>
      <div className="space-y-4 p-6">
        <h2 className="text-lg font-semibold">{title}</h2>
        <div className="text-sm text-muted">{children}</div>
        <div className="flex flex-wrap justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onCancel}>{tr("Annuler")}</Button>
          <Button type="button" variant={danger ? "danger" : "primary"} onClick={onConfirm}>{confirmLabel}</Button>
        </div>
      </div>
    </dialog>
  );
}
