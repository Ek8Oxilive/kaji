import { tr } from "../lib/i18n";

/** K-dragon décoratif accompagné du nom de Kaji ou du titre de la page. */
export function KajiMark({ className = "size-6" }: { className?: string }) {
  return <img src="/kaji-128.png" alt="" className={className} />;
}

export function Logo() {
  return (
    <div className="flex items-center gap-2.5">
      <KajiMark className="size-9" />
      <span className="text-xl font-semibold tracking-tight">{tr("Kaji")}</span>
    </div>
  );
}
